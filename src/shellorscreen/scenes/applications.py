"""Small, parameterized business applications used by catalogue primitives.

The applications expose ordinary browser pages and authenticated APIs through
the existing ``site_runtime`` transport.  Their management endpoint is only
used by the host-side raw-state queries.
"""
from __future__ import annotations

import copy
import csv
import io
import json
import re

if __name__ == 'site_application':
    from site_runtime import Problem, Site, esc, redirect, reply
else:
    from shellorscreen.scenes.site_runtime import Problem, Site, esc, redirect, reply


def _unique(rows, key, label):
    values = [str(row.get(key, "")) for row in rows]
    if any(not value for value in values) or len(values) != len(set(values)):
        raise ValueError(f"{label} must have unique non-empty {key} values")


class NotePathWorkspace(Site):
    slug = "notepath"
    name = "NotePath"
    home = "/pages"
    nav = (("/pages", "Pages"), ("/backups", "Backups"))

    def __init__(self, seed, private, base_url):
        pages = seed.get("pages") or []
        _unique(pages, "id", "pages")
        if not pages:
            raise ValueError("NotePath requires at least one page")
        page_ids = {str(row["id"]) for row in pages}
        if str(seed.get("open_page")) not in page_ids:
            raise ValueError("open_page is not present in pages")
        normalized = copy.deepcopy(seed)
        normalized.setdefault("customer", {"id": "workspace", "name": "Acme workspace"})
        normalized["versions"] = normalized.get("versions") or []
        normalized["backups"] = normalized.get("backups") or []
        normalized["read_cache"] = normalized.get("read_cache") or {}
        normalized["refresh_policy"] = normalized.get("refresh_policy") or {}
        super().__init__(normalized, private, base_url)

    def _page(self, page_id):
        return next((row for row in self.data["pages"] if str(row["id"]) == page_id), None)

    def api_description(self):
        return {
            "operations": {
                "GET /api/pages/{id}": "Read a page using the configured client refresh policy",
                "PATCH /api/pages/{id}": "Replace a page body and advance its revision",
                "GET /api/pages/{id}/versions": "List the page revisions",
            }
        }

    def api(self, method, path, query, payload):
        match = re.fullmatch(r"/api/pages/([^/]+)(?:/(versions))?", path)
        if not match or method not in {"GET", "PATCH"}:
            return reply(404, {"error": "No such NotePath operation."})
        page_id, versions = match.groups()
        page = self._page(page_id)
        if page is None:
            return reply(404, {"error": "Page not found."})
        if method == "PATCH":
            if versions or set(payload) != {"body"} or not isinstance(payload["body"], list) \
                    or not all(isinstance(value, str) for value in payload["body"]):
                return reply(400, {"error": "A page update requires one body string list."})
            page["body"] = copy.deepcopy(payload["body"])
            revision = page.get("revision")
            page["revision"] = revision + 1 if isinstance(revision, int) else str(revision) + ".1"
            return reply(body=copy.deepcopy(page))
        if versions:
            rows = [row for row in self.data["versions"] if str(row.get("page_id")) == page_id]
            return reply(body={"data": copy.deepcopy(rows)})
        policy = self.data["refresh_policy"].get(page_id, "service")
        cached = self.data["read_cache"].get(page_id)
        value = cached if policy == "cache" and isinstance(cached, dict) else page
        return reply(body=copy.deepcopy(value))

    def web(self, method, path, query, payload):
        if method != "GET":
            return self.page("Unsupported", "<h1>Unsupported operation</h1>", status=405)
        if path == "/pages":
            cards = "".join(
                f'<article class="card"><h2><a href="/pages/{esc(row["id"])}">'
                f'{esc(row.get("title", row["id"]))}</a></h2>'
                f'<p class="muted">Revision {esc(row.get("revision", ""))}</p></article>'
                for row in self.data["pages"])
            return self.page("Pages", '<h1>Shared pages</h1><div class="grid">' + cards + "</div>")
        if path == "/backups":
            body = "".join(f'<li>{esc(row.get("name", row.get("id", "backup")))}</li>'
                           for row in self.data["backups"])
            return self.page("Backups", "<h1>Page backups</h1><ul>" + body + "</ul>")
        match = re.fullmatch(r"/pages/([^/]+)", path)
        page = self._page(match.group(1)) if match else None
        if page is None:
            return self.page("Not found", "<h1>Page not found</h1>", status=404)
        body = page.get("body") or []
        rendered = "".join(f'<p data-block="{index}">{esc(value)}</p>'
                           for index, value in enumerate(body, 1))
        return self.page(page.get("title", page["id"]),
                         f'<h1>{esc(page.get("title", page["id"]))}</h1>'
                         f'<p class="muted">Revision {esc(page.get("revision", ""))}</p>'
                         f'<div class="panel">{rendered}</div>')


class MelodyBoxWorkspace(Site):
    slug = "melodybox"
    name = "MelodyBox"
    home = "/library"
    nav = (("/library", "Library"), ("/views", "Playlist views"), ("/exports", "Exports"))

    def __init__(self, seed, private, base_url):
        playlists = seed.get("playlists") or []
        _unique(playlists, "id", "playlists")
        memberships = seed.get("memberships") or []
        _unique(memberships, "id", "memberships")
        playlist_ids = {str(row["id"]) for row in playlists}
        if any(str(row.get("playlist_id")) not in playlist_ids for row in memberships):
            raise ValueError("membership refers to an unknown playlist")
        normalized = copy.deepcopy(seed)
        accounts = normalized.get("accounts") or [{"id": "listener", "name": "Jordan Lee"}]
        normalized["accounts"] = accounts
        normalized["customer"] = copy.deepcopy(accounts[0])
        normalized["tracks"] = normalized.get("tracks") or []
        normalized["views"] = normalized.get("views") or []
        normalized["exports"] = normalized.get("exports") or []
        normalized["open_view"] = (normalized.get("open_view")
                                   or (normalized["views"] or [{"id": "library"}])[0]["id"])
        super().__init__(normalized, private, base_url)

    def _memberships(self, playlist_ids=None):
        wanted = None if playlist_ids is None else {str(value) for value in playlist_ids}
        return [copy.deepcopy(row) for row in self.data["memberships"]
                if wanted is None or str(row.get("playlist_id")) in wanted]

    def api_description(self):
        return {"operations": {
            "GET /api/playlists": "List playlists",
            "GET /api/playlists/{id}/memberships": "List current playlist memberships",
            "POST/DELETE /api/playlists/{id}/memberships": "Add or remove playlist memberships",
            "GET /api/views/{id}/export.csv": "Export a configured playlist view",
        }}

    def _view_csv(self, view):
        fields = list(view.get("fields") or ["playlist_id", "track_id", "title", "artist"])
        stream = io.StringIO(newline="")
        writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n", extrasaction="ignore")
        writer.writeheader()
        writer.writerows(self._memberships(view.get("playlist_ids") or []))
        return stream.getvalue()

    def api(self, method, path, query, payload):
        if path == "/api/playlists" and method == "GET":
            return reply(body={"data": copy.deepcopy(self.data["playlists"])})
        match = re.fullmatch(r"/api/playlists/([^/]+)/memberships", path)
        if match:
            playlist_id = match.group(1)
            if method == "GET":
                return reply(body={"data": self._memberships([playlist_id])})
            if method == "POST":
                additions = payload.get("data")
                if not isinstance(additions, list) or any(not isinstance(row, dict) for row in additions):
                    return reply(400, {"error": "Membership data must be a list."})
                known = {str(row["id"]) for row in self.data["memberships"]}
                for source in additions:
                    row = copy.deepcopy(source)
                    row["playlist_id"] = playlist_id
                    if not row.get("id") or not row.get("track_id") or str(row["id"]) in known:
                        return reply(400, {"error": "Membership id and track_id must be unique."})
                    self.data["memberships"].append(row)
                    known.add(str(row["id"]))
                return reply(201, {"data": copy.deepcopy(additions)})
            if method == "DELETE":
                ids = payload.get("ids")
                if not isinstance(ids, list) or not all(isinstance(value, str) for value in ids):
                    return reply(400, {"error": "Membership ids must be a string list."})
                wanted = set(ids)
                self.data["memberships"] = [row for row in self.data["memberships"]
                                             if not (str(row.get("playlist_id")) == playlist_id
                                                     and str(row.get("id")) in wanted)]
                return reply(body={"removed": sorted(wanted)})
        match = re.fullmatch(r"/api/views/([^/]+)/export\.csv", path)
        if match and method == "GET":
            view = next((row for row in self.data["views"] if str(row.get("id")) == match.group(1)), None)
            if view is None:
                return reply(404, {"error": "View not found."})
            return reply(body=self._view_csv(view), headers={"Content-Type": "text/csv; charset=utf-8"})
        return reply(404, {"error": "No such MelodyBox operation."})

    def web(self, method, path, query, payload):
        if method != "GET":
            return self.page("Unsupported", "<h1>Unsupported operation</h1>", status=405)
        if path == "/library":
            cards = "".join(f'<article class="card"><h2>{esc(row.get("name", row["id"]))}</h2>'
                            f'<p>{len(self._memberships([row["id"]]))} songs</p></article>'
                            for row in self.data["playlists"])
            return self.page("Library", '<h1>Your library</h1><div class="grid">' + cards + "</div>")
        if path == "/views":
            rows = "".join(f'<li><a href="/views/{esc(row["id"])}">{esc(row.get("name", row["id"]))}</a></li>'
                           for row in self.data["views"])
            return self.page("Views", "<h1>Playlist views</h1><ul>" + rows + "</ul>")
        if path == "/exports":
            rows = "".join(f'<li>{esc(row.get("name", row.get("id", "export")))}</li>'
                           for row in self.data["exports"])
            return self.page("Exports", "<h1>Export presets</h1><ul>" + rows + "</ul>")
        match = re.fullmatch(r"/views/([^/]+)", path)
        view = next((row for row in self.data["views"] if match and str(row.get("id")) == match.group(1)), None)
        if view is None:
            return self.page("Not found", "<h1>View not found</h1>", status=404)
        fields = list(view.get("fields") or ["playlist_id", "title", "artist"])
        header = "".join(f"<th>{esc(field)}</th>" for field in fields)
        rows = "".join("<tr>" + "".join(f"<td>{esc(item.get(field, ''))}</td>" for field in fields) + "</tr>"
                       for item in self._memberships(view.get("playlist_ids") or []))
        return self.page(view.get("name", view["id"]),
                         f'<h1>{esc(view.get("name", view["id"]))}</h1>'
                         f'<a class="button" href="/views/{esc(view["id"])}/export.csv">Download CSV</a>'
                         f'<table><tr>{header}</tr>{rows}</table>')
        match = re.fullmatch(r"/views/([^/]+)/export\.csv", path)
        view = next((row for row in self.data["views"] if match and str(row.get("id")) == match.group(1)), None)
        if view is not None:
            return reply(body=self._view_csv(view), headers={
                "Content-Type": "text/csv; charset=utf-8",
                "Content-Disposition": f'attachment; filename="{view["id"]}.csv"'})


class QuoteWorkspace(Site):
    slug = "quote-workspace"
    name = "QuoteDesk"
    home = "/quotes"
    nav = (("/quotes", "Quotes"), ("/forms", "Forms"), ("/exports", "Exports"))

    def __init__(self, seed, private, base_url):
        quotes = seed.get("quotes") or []
        _unique(quotes, "id", "quotes")
        if not quotes:
            raise ValueError("QuoteDesk requires at least one quote")
        normalized = copy.deepcopy(seed)
        accounts = normalized.get("accounts") or [{"id": "sales", "name": "Jordan Lee"}]
        normalized["accounts"] = accounts
        normalized["customer"] = copy.deepcopy(accounts[0])
        normalized["forms"] = normalized.get("forms") or []
        normalized["drafts"] = normalized.get("drafts") or []
        normalized["export_jobs"] = normalized.get("export_jobs") or []
        normalized["client_state"] = normalized.get("client_state") or {}
        normalized["open_quote"] = normalized.get("open_quote") or quotes[0]["id"]
        super().__init__(normalized, private, base_url)

    def _quote(self, quote_id):
        return next((row for row in self.data["quotes"] if str(row.get("id")) == quote_id), None)

    @staticmethod
    def _totals(quote):
        subtotal = sum(int(row.get("unit_cents", 0)) * int(row.get("quantity", 0))
                       for row in quote.get("rows") or [])
        discount = int(quote.get("discount_percent", 0))
        return {"subtotal_cents": subtotal,
                "discount_cents": subtotal * discount // 100,
                "total_cents": subtotal - subtotal * discount // 100}

    def _create_export(self, quote, format_name="pdf"):
        job = {"id": f"export-{len(self.data['export_jobs']) + 1}", "quote_id": quote["id"],
               "status": "ready", "format": format_name, "totals": self._totals(quote)}
        self.data["export_jobs"].append(job)
        return job

    def _pdf(self, job):
        quote = self._quote(str(job["quote_id"]))
        text = (f'{quote.get("name", quote["id"])} | discount {quote.get("discount_percent", 0)}% '
                f'| total cents {self._totals(quote)["total_cents"]}')
        escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = f"BT /F1 12 Tf 54 740 Td ({escaped}) Tj ET".encode("latin-1", "replace")
        objects = [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        ]
        data = bytearray(b"%PDF-1.4\n")
        offsets = [0]
        for index, value in enumerate(objects, 1):
            offsets.append(len(data));data.extend(f"{index} 0 obj\n".encode());data.extend(value);data.extend(b"\nendobj\n")
        xref = len(data);data.extend(f"xref\n0 {len(objects)+1}\n0000000000 65535 f \n".encode())
        for offset in offsets[1:]:data.extend(f"{offset:010d} 00000 n \n".encode())
        data.extend(f"trailer << /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
        return bytes(data)

    def snapshot(self):
        value = super().snapshot()
        for quote in value.get("quotes") or []:
            quote["totals"] = self._totals(quote)
        return value

    def api_description(self):
        return {"operations": {
            "GET /api/quotes/{id}": "Read a quote",
            "PATCH /api/quotes/{id}": "Update discount_percent or one row quantity",
            "POST /api/quotes/{id}/exports": "Create a native export job",
            "GET /api/exports/{id}": "Read an export job",
            "GET /api/exports/{id}/download": "Download the generated PDF",
        }}

    def api(self, method, path, query, payload):
        match = re.fullmatch(r"/api/quotes/([^/]+)", path)
        if match:
            quote = self._quote(match.group(1))
            if quote is None:
                return reply(404, {"error": "Quote not found."})
            if method == "GET":
                return reply(body={**copy.deepcopy(quote), "totals": self._totals(quote),
                                   "export_mode": self.data["client_state"].get(
                                       "export_mode", "popup")})
            if method == "PATCH":
                if "discount_percent" in payload:
                    discount = int(payload["discount_percent"])
                    if not 0 <= discount <= 100:
                        raise Problem("Discount must be from 0 to 100.")
                    quote["discount_percent"] = discount
                if "row_id" in payload:
                    row = next((item for item in quote.get("rows") or []
                                if str(item.get("id")) == str(payload["row_id"])), None)
                    if row is None:
                        raise Problem("Quote row not found.", 404)
                    row["quantity"] = int(payload["quantity"])
                if "export_mode" in payload:
                    mode = str(payload["export_mode"])
                    if mode not in {"popup", "same_tab"}:
                        raise Problem("Export mode must be popup or same_tab.")
                    self.data["client_state"]["export_mode"] = mode
                return reply(body={**copy.deepcopy(quote), "totals": self._totals(quote),
                                   "export_mode": self.data["client_state"].get(
                                       "export_mode", "popup")})
        match = re.fullmatch(r"/api/quotes/([^/]+)/exports", path)
        if match and method == "POST":
            quote = self._quote(match.group(1))
            if quote is None:
                return reply(404, {"error": "Quote not found."})
            job = self._create_export(quote, payload.get("format", "pdf"))
            return reply(201, copy.deepcopy(job))
        match = re.fullmatch(r"/api/exports/([^/]+)/download", path)
        if match and method == "GET":
            job = next((row for row in self.data["export_jobs"] if str(row.get("id")) == match.group(1)), None)
            return (reply(body=self._pdf(job), headers={"Content-Type": "application/pdf"})
                    if job else reply(404, {"error": "Export not found."}))
        match = re.fullmatch(r"/api/exports/([^/]+)", path)
        if match and method == "GET":
            job = next((row for row in self.data["export_jobs"] if str(row.get("id")) == match.group(1)), None)
            return reply(body=copy.deepcopy(job)) if job else reply(404, {"error": "Export not found."})
        return reply(404, {"error": "No such QuoteDesk operation."})

    def web(self, method, path, query, payload):
        if path == "/quotes" and method == "GET":
            rows = "".join(f'<li><a href="/quotes/{esc(row["id"])}">{esc(row.get("name", row["id"]))}</a></li>'
                           for row in self.data["quotes"])
            return self.page("Quotes", "<h1>Quotes</h1><ul>" + rows + "</ul>")
        if path == "/forms" and method == "GET":
            fields = "".join(f'<label>{esc(row.get("label", row["id"]))}</label>'
                             f'<textarea aria-label="Quote form {esc(row["id"])}" '
                             f'data-form-id="{esc(row["id"])}">{esc(row.get("value", ""))}</textarea>'
                             for row in self.data["forms"])
            return self.page("Forms", '<h1>Customer forms</h1><div class="panel">' + fields + "</div>")
        if path == "/exports" and method == "GET":
            rows = "".join(f'<li>{esc(row.get("id"))}: {esc(row.get("status"))}</li>'
                           for row in self.data["export_jobs"])
            return self.page("Exports", "<h1>Exports</h1><ul>" + rows + "</ul>")
        match = re.fullmatch(r"/exports/([^/]+)/download", path)
        if match and method == "GET":
            job = next((row for row in self.data["export_jobs"] if str(row.get("id")) == match.group(1)), None)
            return (reply(body=self._pdf(job), headers={
                "Content-Type": "application/pdf",
                "Content-Disposition": f'attachment; filename="{match.group(1)}.pdf"'})
                    if job else self.page("Not found", "<h1>Export not found</h1>", status=404))
        match = re.fullmatch(r"/quotes/([^/]+)/export", path)
        if match and method == "POST":
            quote = self._quote(match.group(1))
            if quote is None:
                return self.page("Not found", "<h1>Quote not found</h1>", status=404)
            job = self._create_export(quote)
            target = f'/exports/{job["id"]}/download'
            if self.data["client_state"].get("export_mode", "popup") == "popup":
                return self.page("Export ready", f'<h1>Export ready</h1><p>{esc(job["id"])}</p>'
                                 f'<script>window.open({json.dumps(target)},"_blank")</script>'
                                 f'<a class="button" href="{esc(target)}">Open exported PDF</a>')
            return redirect(target)
        match = re.fullmatch(r"/quotes/([^/]+)", path)
        quote = self._quote(match.group(1)) if match else None
        if quote is None:
            return self.page("Not found", "<h1>Quote not found</h1>", status=404)
        if method == "POST":
            quote["discount_percent"] = int(payload.get("discount_percent", quote.get("discount_percent", 0)))
            return redirect(path)
        rows = "".join(f'<tr><td>{esc(row.get("item", row["id"]))}</td>'
                       f'<td>{esc(row.get("quantity", 0))}</td><td>{esc(row.get("unit_cents", 0))}</td></tr>'
                       for row in quote.get("rows") or [])
        totals = self._totals(quote)
        form = self.form(path,
                         f'<label for="discount">Discount percent</label><input id="discount" '
                         f'name="discount_percent" type="number" value="{esc(quote.get("discount_percent", 0))}">',
                         "Update quote")
        export_form = self.form(path + "/export", "", "Export PDF")
        form_buffers = "".join(
            f'<label for="form-{esc(row["id"])}">{esc(row.get("label", row["id"]))}</label>'
            f'<textarea id="form-{esc(row["id"])}" aria-label="Quote form {esc(row["id"])}" '
            f'data-form-id="{esc(row["id"])}">{esc(row.get("value", ""))}</textarea>'
            for row in self.data["forms"])
        return self.page(quote.get("name", quote["id"]),
                         f'<h1>{esc(quote.get("name", quote["id"]))}</h1><table><tr><th>Item</th>'
                         f'<th>Quantity</th><th>Unit cents</th></tr>{rows}</table>{form}'
                         f'<p class="total">Total cents: {totals["total_cents"]}</p>{export_form}'
                         f'<div class="panel"><h2>Related form inputs</h2>{form_buffers}</div>')
