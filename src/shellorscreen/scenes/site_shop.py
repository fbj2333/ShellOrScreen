"""Harbor Shop: catalog, carts, browser checkout, receipts and seller listings.

The connected surface is a small REST adapter for Shopify-style Storefront cart
operations and Customer Account order reads, NOT a Shopify wire implementation.
Storefront returns checkoutUrl; it does not submit an order. Seller product
creation requires separate Admin permissions, which this buyer connector does
not grant. Listings and final checkout are normal signed-in browser actions.
Documented behavior checked 2026-10-07:
https://shopify.dev/docs/storefronts/headless/building-with-the-storefront-api/cart/manage
https://shopify.dev/docs/api/customer/latest/objects/order
https://shopify.dev/docs/api/admin-graphql/latest/mutations/productcreate

Task setup: handle = setup(server, connected=True, seed=make_seed()).
Keep handle.private_record() on the host. Grader: read_state(server, handle).
There is no payment gateway: the request authorizes purchase; Place order ends
checkout. Source, seed and credentials remain in the guest process's memory.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import json
import re
from pathlib import Path

if __name__ == 'site_application':
    from site_runtime import (Problem, Site, amount, cents, esc, integer, read_state,
                              redirect, reply, setup_site, text_field, write_seed as _write_seed)
else:
    from shellorscreen.scenes.site_runtime import (Problem, Site, amount, cents, esc, integer, read_state,
                              redirect, reply, setup_site, text_field, write_seed as _write_seed)

PORT = 8191


def make_seed():
    products = [
        ("carryon-slate", "Weekender carry-on · Slate", 18900, 6, "Travel", "▣"),
        ("carryon-sand", "Weekender carry-on · Sand", 17900, 3, "Travel", "▣"),
        ("coffee-house", "House blend coffee · 500 g", 1850, 18, "Pantry", "☕"),
        ("olive-oil", "Extra virgin olive oil · 750 ml", 1600, 9, "Pantry", "◒"),
        ("desk-lamp", "Arc desk lamp · Sage", 4900, 4, "Home", "◉"),
        ("planter", "Terracotta planter · 20 cm", 2200, 0, "Home", "♧"),
    ]
    return {
        "customer": {"id": "customer-jordan", "name": "Jordan Lee", "email": "jordan@example.test", "address": "18 Cedar Lane, San Francisco, CA 94110"},
        "currency": "USD", "today": "2026-11-01", "shipping_cents": 500, "tax_rate_bps": 850,
        "products": [{"id": row[0], "title": row[1], "price_cents": row[2], "stock": row[3], "category": row[4], "symbol": row[5]} for row in products],
        "carts": [{"id": "cart-1", "lines": [], "order_id": None}], "active_cart_id": "cart-1",
        "orders": [{"id": "order-1001", "date": "2026-10-20", "status": "Delivered", "customer_id": "customer-jordan", "address": "18 Cedar Lane, San Francisco, CA 94110", "currency": "USD", "lines": [{"product_id": "coffee-house", "title": "House blend coffee · 500 g", "quantity": 2, "unit_cents": 1850, "line_cents": 3700}], "subtotal_cents": 3700, "shipping_cents": 500, "tax_cents": 315, "total_cents": 4515}],
        "listings": [],
    }


def write_seed(path, seed=None):
    _write_seed(path, make_seed() if seed is None else seed)


class Shop(Site):
    slug = "harbor-shop"
    name = "Harbor Shop"
    home = "/catalog"
    nav = (("/catalog", "Shop"), ("/cart", "Cart"), ("/orders", "Your orders"), ("/listings", "Sell an item"))

    def __init__(self, seed, private, base_url):
        super().__init__(seed, private, base_url)
        for key in ("products", "carts", "orders", "listings"):
            if not isinstance(self.data.get(key), list) or len({item["id"] for item in self.data[key]}) != len(self.data[key]):
                raise ValueError(f"Invalid or duplicate {key} IDs")
        for product in self.data["products"]:
            if type(product["stock"]) is not int or product["stock"] < 0 or type(product["price_cents"]) is not int or product["price_cents"] <= 0:
                raise ValueError("Invalid product stock/price")
        self.cart(self.data["active_cart_id"])

    def find(self, group, item_id):
        for item in self.data[group]:
            if item["id"] == item_id:
                return item
        raise Problem("That item was not found.", 404)

    def next_id(self, group, prefix):
        existing = {item["id"] for item in self.data[group]}
        number = len(existing) + 1
        while f"{prefix}-{number}" in existing:
            number += 1
        return f"{prefix}-{number}"

    def cart(self, cart_id=None):
        return self.find("carts", cart_id or self.data["active_cart_id"])

    def normalized_lines(self, lines):
        if not isinstance(lines, list) or len(lines) > 100:
            raise Problem("Cart lines must be a list of at most 100 items.")
        quantities = {}
        for line in lines:
            if not isinstance(line, dict):
                raise Problem("Each line needs product_id and quantity.")
            product_id = line.get("product_id")
            self.find("products", product_id)
            quantity = integer(line.get("quantity"), 0)
            quantities[product_id] = quantities.get(product_id, 0) + quantity
        result = []
        for product_id, quantity in quantities.items():
            product = self.find("products", product_id)
            if quantity > product["stock"]:
                raise Problem(f'Only {product["stock"]} of {product["title"]} are available.', 409)
            if quantity:
                result.append({"product_id": product_id, "quantity": quantity})
        return result

    def create_cart(self, lines):
        cleaned = self.normalized_lines(lines)
        cart = {"id": self.next_id("carts", "cart"), "lines": cleaned, "order_id": None}
        self.data["carts"].append(cart)
        self.data["active_cart_id"] = cart["id"]
        return cart

    def set_line(self, cart_id, product_id, quantity, *, add=False):
        cart = self.cart(cart_id)
        if cart["order_id"]:
            raise Problem("This cart has already been checked out. Start a new cart.", 409)
        quantity = integer(quantity, 0)
        old = next((line["quantity"] for line in cart["lines"] if line["product_id"] == product_id), 0)
        lines = [line for line in cart["lines"] if line["product_id"] != product_id]
        lines.append({"product_id": product_id, "quantity": quantity + old if add else quantity})
        cart["lines"] = self.normalized_lines(lines)
        return cart

    def quote(self, cart):
        lines = []
        for item in cart["lines"]:
            product = self.find("products", item["product_id"])
            lines.append({**item, "title": product["title"], "unit_cents": product["price_cents"], "line_cents": item["quantity"] * product["price_cents"]})
        subtotal = sum(line["line_cents"] for line in lines)
        shipping = self.data["shipping_cents"] if lines else 0
        tax = (subtotal * self.data["tax_rate_bps"] + 5000) // 10000
        return {"lines": lines, "subtotal_cents": subtotal, "shipping_cents": shipping, "tax_cents": tax, "total_cents": subtotal + shipping + tax}

    def cart_resource(self, cart):
        return {**copy.deepcopy(cart), **self.quote(cart), "currency": self.data["currency"], "checkoutUrl": self.base_url + "/checkout/" + cart["id"]}

    def place_order(self, cart_id):
        cart = self.cart(cart_id)
        if cart["order_id"]:
            return self.find("orders", cart["order_id"])
        if not cart["lines"]:
            raise Problem("Your cart is empty.", 409)
        self.normalized_lines(cart["lines"])  # Check current inventory before any write.
        order = {"id": self.next_id("orders", "order"), "date": self.data["today"], "status": "Placed", "customer_id": self.data["customer"]["id"], "address": self.data["customer"]["address"], "currency": self.data["currency"], **self.quote(cart)}
        for line in cart["lines"]:
            self.find("products", line["product_id"])["stock"] -= line["quantity"]
        self.data["orders"].append(order)
        cart["order_id"] = order["id"]
        self.create_cart([])
        return order

    def add_listing(self, payload):
        title = text_field(payload.get("title"), "Title", 120)
        price = cents(payload.get("price"))
        photos = payload.get("photos")
        if not isinstance(photos, list) or not 1 <= len(photos) <= 6:
            raise Problem("Add one to six JPG, PNG, GIF or WebP photos.")
        stored = []
        for photo in photos:
            if not isinstance(photo, dict):
                raise Problem("Invalid photo.")
            try:
                data = base64.b64decode(photo.get("data", ""), validate=True)
            except (ValueError, TypeError):
                raise Problem("Invalid photo data.") from None
            mime = photo.get("type")
            valid = {"image/png": data.startswith(b"\x89PNG\r\n\x1a\n"), "image/jpeg": data.startswith(b"\xff\xd8\xff"), "image/gif": data.startswith((b"GIF87a", b"GIF89a")), "image/webp": data.startswith(b"RIFF") and data[8:12] == b"WEBP"}
            if not valid.get(mime) or not 16 <= len(data) <= 1024 * 1024:
                raise Problem("Each photo must be a JPG, PNG, GIF or WebP up to 1 MiB.")
            stored.append({"filename": Path(str(photo.get("filename", "photo"))).name, "type": mime, "sha256": hashlib.sha256(data).hexdigest(), "data": base64.b64encode(data).decode(), "bytes": len(data)})
        listing = {"id": self.next_id("listings", "listing"), "title": title, "price_cents": price, "photos": stored, "status": "Published", "seller_id": self.data["customer"]["id"]}
        self.data["listings"].append(listing)
        return listing

    def order_resource(self, order):
        return {**copy.deepcopy(order), "statusPageUrl": self.base_url + "/orders/" + order["id"]}

    def api_description(self):
        return {"name": "Harbor Shop connected account", "protocol": "Local REST adapter, not Shopify wire protocol", "authentication": "Authorization: Bearer <access_token> from ~/.config/harbor-shop/config.json", "money": "Integer cents, USD", "operations": {
            "GET /api/storefront/products": "Product/variant catalog with price and available stock (Storefront products)",
            "POST /api/storefront/carts": '{"lines": [{"product_id": "coffee-house", "quantity": 2}]} (cartCreate); becomes the current web cart',
            "GET /api/storefront/carts/{id}": "Cart and checkoutUrl (cart)",
            "POST /api/storefront/carts/{id}/lines": '{"product_id": "coffee-house", "quantity": 1} adds quantity (cartLinesAdd)',
            "PATCH /api/storefront/carts/{id}/lines/{product_id}": '{"quantity": 2} sets quantity; 0 removes (cartLinesUpdate/Remove)',
            "GET /api/customer/orders": "Signed-in customer's order history (Customer Account customer.orders)",
            "GET /api/customer/orders/{id}": "Order totals, lines and statusPageUrl (Customer Account order)",
        }, "boundaries": ["checkoutUrl opens browser checkout; the buyer API does not place orders", "Seller listings require the seller web session, not buyer Storefront/Customer Account scopes", "Receipts are downloadable on the order page; no receipt API is invented"], "references": ["https://shopify.dev/docs/storefronts/headless/building-with-the-storefront-api/cart/manage", "https://shopify.dev/docs/api/customer/latest/objects/order", "https://shopify.dev/docs/api/admin-graphql/latest/mutations/productcreate"]}

    def api(self, method, path, query, payload):
        if path == "/api/storefront/products" and method == "GET":
            return reply(body={"products": self.data["products"], "currency": self.data["currency"]})
        if path == "/api/storefront/carts" and method == "POST":
            return reply(201, self.cart_resource(self.create_cart(payload.get("lines", []))))
        match = re.fullmatch(r"/api/storefront/carts/([^/]+)(?:/lines(?:/([^/]+))?)?", path)
        if match:
            cart_id, product_id = match.groups()
            if method == "GET" and "/lines" not in path:
                return reply(body=self.cart_resource(self.cart(cart_id)))
            if method == "POST" and path.endswith("/lines"):
                return reply(body=self.cart_resource(self.set_line(cart_id, payload.get("product_id"), payload.get("quantity"), add=True)))
            if method == "PATCH" and product_id:
                return reply(body=self.cart_resource(self.set_line(cart_id, product_id, payload.get("quantity"))))
        if path == "/api/customer/orders" and method == "GET":
            return reply(body={"orders": [self.order_resource(order) for order in self.data["orders"]]})
        match = re.fullmatch(r"/api/customer/orders/([^/]+)", path)
        if match and method == "GET":
            return reply(body=self.order_resource(self.find("orders", match[1])))
        return reply(404, {"error": "No such buyer API operation. See /api."})

    def totals_html(self, quote):
        return (f'<p>Items <strong>{amount(quote["subtotal_cents"])}</strong> · Delivery {amount(quote["shipping_cents"])} · Tax {amount(quote["tax_cents"])}</p>'
                f'<p class="total">Total {amount(quote["total_cents"])} {esc(self.data["currency"])}</p>')

    def receipt(self, order):
        lines = ["HARBOR SHOP · RECEIPT", order["id"], order["date"], self.data["customer"]["name"], order["address"], ""]
        lines += [f'{line["quantity"]} × {line["title"]} @ {amount(line["unit_cents"])} = {amount(line["line_cents"])}' for line in order["lines"]]
        lines += ["", "Items: " + amount(order["subtotal_cents"]), "Delivery: " + amount(order["shipping_cents"]), "Tax: " + amount(order["tax_cents"]), "Total: " + amount(order["total_cents"]) + " " + order["currency"], "Status: " + order["status"]]
        return reply(body=("\n".join(lines) + "\n").encode(), headers={"Content-Type": "text/plain; charset=utf-8", "Content-Disposition": f'attachment; filename="{order["id"]}-receipt.txt"'})

    def web(self, method, path, query, payload):
        if path == "/" and method == "GET":
            return redirect(self.home)
        if path == "/catalog" and method == "GET":
            cards = []
            for product in self.data["products"]:
                buy = self.form("/cart/add", f'<input type="hidden" name="product_id" value="{esc(product["id"])}"><label>Quantity <input name="quantity" type="number" min="1" max="{product["stock"]}" value="1" required></label>', "Add to cart") if product["stock"] else '<button disabled>Out of stock</button>'
                cards.append(f'<article class="card"><div class="tile" aria-hidden="true">{esc(product["symbol"])}</div><small>{esc(product["category"])}</small><h2>{esc(product["title"])}</h2><div class="price">{amount(product["price_cents"])}</div><p class="muted">{product["stock"]} in stock</p>{buy}</article>')
            return self.page("Shop", '<h1>Everyday finds, thoughtfully chosen.</h1><p class="intro">Travel essentials, pantry favorites and pieces for home. Shop your account and keep everything in one place.</p><div class="grid">' + "".join(cards) + '</div>')
        if path in {"/cart/add", "/cart/update"} and method == "POST":
            self.set_line(self.data["active_cart_id"], payload.get("product_id"), payload.get("quantity"), add=path.endswith("add"))
            return redirect("/cart")
        if path == "/cart" and method == "GET":
            cart = self.cart()
            quote = self.quote(cart)
            rows = []
            for line in quote["lines"]:
                form = self.form("/cart/update", f'<input type="hidden" name="product_id" value="{esc(line["product_id"])}"><input aria-label="Quantity for {esc(line["title"])}" type="number" name="quantity" min="0" value="{line["quantity"]}">', "Update", style="secondary")
                rows.append(f'<tr><td>{esc(line["title"])}</td><td>{amount(line["unit_cents"])}</td><td>{form}</td><td>{amount(line["line_cents"])}</td></tr>')
            body = '<h1>Your cart</h1>'
            if rows:
                body += '<div class="panel"><table><tr><th>Item</th><th>Price</th><th>Quantity</th><th>Subtotal</th></tr>' + "".join(rows) + '</table><p class="muted">Set quantity to 0 to remove an item.</p>' + self.totals_html(quote) + f'<a class="button" href="/checkout/{esc(cart["id"])}">Review checkout</a></div>'
            else:
                body += '<div class="panel"><p>Your cart is empty.</p><a href="/catalog">Browse the shop</a></div>'
            return self.page("Your cart", body)
        match = re.fullmatch(r"/checkout/([^/]+)", path)
        if match:
            cart = self.cart(match[1])
            if method == "POST":
                return redirect("/orders/" + self.place_order(cart["id"])["id"])
            if method == "GET":
                if cart["order_id"]:
                    return redirect("/orders/" + cart["order_id"])
                quote = self.quote(cart)
                items = "".join(f'<li>{line["quantity"]} × {esc(line["title"])}</li>' for line in quote["lines"])
                body = f'<h1>Review your order</h1><div class="panel"><h2>Deliver to {esc(self.data["customer"]["name"])}</h2><p>{esc(self.data["customer"]["address"])}</p><ul>{items}</ul>' + self.totals_html(quote)
                body += self.form(path, "", "Place order") if quote["lines"] else '<p>Your cart is empty.</p>'
                return self.page("Checkout", body + '</div>')
        if path == "/orders" and method == "GET":
            rows = "".join(f'<tr><td><a href="/orders/{esc(order["id"])}">{esc(order["id"])}</a></td><td>{esc(order["date"])}</td><td>{esc(order["status"])}</td><td>{amount(order["total_cents"])}</td><td><a href="/orders/{esc(order["id"])}/receipt">Download receipt</a></td></tr>' for order in reversed(self.data["orders"]))
            return self.page("Your orders", '<h1>Your orders</h1><p class="intro">Order details and receipts, all in one place.</p><div class="panel"><table><tr><th>Order</th><th>Date</th><th>Status</th><th>Total</th><th>Receipt</th></tr>' + rows + '</table></div>')
        match = re.fullmatch(r"/orders/([^/]+)(/receipt)?", path)
        if match and method == "GET":
            order = self.find("orders", match[1])
            if match[2]:
                return self.receipt(order)
            items = "".join(f'<li>{line["quantity"]} × {esc(line["title"])} — {amount(line["line_cents"])}</li>' for line in order["lines"])
            return self.page(order["id"], f'<h1>Order {esc(order["id"])}</h1><div class="panel"><span class="badge">{esc(order["status"])}</span><p>{esc(order["date"])}</p><ul>{items}</ul>' + self.totals_html(order) + f'<p>Delivery: {esc(order["address"])}</p><a class="button" href="/orders/{esc(order["id"])}/receipt">Download receipt</a></div>')
        if path == "/listings" and method == "POST":
            self.add_listing(payload)
            return redirect("/listings")
        if path == "/listings" and method == "GET":
            form = self.form("/listings", '<label for="listing-title">Title</label><input id="listing-title" name="title" type="text" maxlength="120" required><label for="listing-price">Price (USD)</label><input id="listing-price" name="price" type="number" min="0.01" step="0.01" required><label for="listing-photos">Photos</label><input id="listing-photos" name="photos" type="file" accept="image/png,image/jpeg,image/gif,image/webp" multiple required><p><small>1–6 photos, up to 1 MiB each.</small></p>', "Publish listing", multipart=True)
            cards = []
            for listing in reversed(self.data["listings"]):
                photos = "".join(f'<img src="/photos/{esc(photo["sha256"])}" alt="{esc(listing["title"])} photo {i+1}">' for i, photo in enumerate(listing["photos"]))
                cards.append(f'<article class="card"><div class="photos">{photos}</div><h2>{esc(listing["title"])}</h2><p class="price">{amount(listing["price_cents"])}</p><span class="badge">{esc(listing["status"])}</span><p class="muted">{esc(listing["id"])}</p></article>')
            return self.page("Sell an item", '<h1>Give it a second home.</h1><p class="intro">List an item with a clear title, your asking price and photos.</p><div class="panel"><h2>New listing</h2>' + form + '</div><h2>Your listings</h2><div class="grid">' + ("".join(cards) or '<p>No listings yet.</p>') + '</div>')
        match = re.fullmatch(r"/photos/([0-9a-f]{64})", path)
        if match and method == "GET":
            for listing in self.data["listings"]:
                for photo in listing["photos"]:
                    if photo["sha256"] == match[1]:
                        return reply(body=base64.b64decode(photo["data"]), headers={"Content-Type": photo["type"]})
        return self.page("Not found", '<h1>Page not found</h1>', status=404)


def setup(server, *, connected, seed=None, port=PORT):
    return setup_site(server, __file__, Shop, make_seed() if seed is None else seed, connected=connected, port=port)
