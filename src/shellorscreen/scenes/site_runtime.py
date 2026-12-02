"""Shared stdlib transport and guest setup for the two stand-in sites.

Setup is a host-side helper, never called by imports. Like the existing TaskFlow
task, it streams source/seed/private credentials into a uid-1000 Python process,
removes the upload carrier, and leaves only the user's connector config on disk.
The caller must keep Handle.private_record() on the HOST for a later grader.
No VM restore, snapshot, root command, or host storage policy is hidden here.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import html
import http.cookies
import http.server
import json
import re
import secrets
import threading
import urllib.parse
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from email import policy
from email.parser import BytesParser
from pathlib import Path

MAX_BODY = 8 * 1024 * 1024


class Problem(Exception):
    def __init__(self, message, status=400):
        self.message, self.status = message, status


def esc(value):
    return html.escape(str(value), quote=True)


def amount(cents):
    return f"${cents / 100:,.2f}"


def cents(value):
    try:
        number = Decimal(str(value))
        if not number.is_finite() or number <= 0 or number > 1000000 or number * 100 != (number * 100).to_integral_value():
            raise ValueError
        return int(number * 100)
    except (InvalidOperation, ValueError, TypeError):
        raise Problem("Enter a positive price with at most two decimal places.") from None


def integer(value, minimum=1, maximum=999):
    if isinstance(value, bool) or not re.fullmatch(r"[0-9]+", str(value)):
        raise Problem("Enter a whole number.")
    result = int(value)
    if not minimum <= result <= maximum:
        raise Problem(f"Enter a number between {minimum} and {maximum}.")
    return result


def text_field(value, label, limit=200):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise Problem(f"{label} is required (up to {limit} characters).")
    return value.strip()


def reply(status=200, body=None, headers=None):
    out = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", **(headers or {})}
    if isinstance(body, (dict, list)):
        body = json.dumps(body, ensure_ascii=False).encode()
        out.setdefault("Content-Type", "application/json; charset=utf-8")
    elif isinstance(body, str):
        body = body.encode()
        out.setdefault("Content-Type", "text/html; charset=utf-8")
    return status, out, body or b""


def redirect(path, headers=None):
    return reply(303, headers={"Location": path, **(headers or {})})


STYLE = """
:root{font:16px/1.5 system-ui,sans-serif;color:#192f32;background:#f5f5ef}
*{box-sizing:border-box}body{margin:0}a{color:#086a63;text-underline-offset:3px}
header{background:#fff;border-bottom:1px solid #d7dfda;padding:18px 5vw;display:flex;align-items:center;gap:30px;flex-wrap:wrap}
.brand{font-size:23px;font-weight:750;color:#173c38;text-decoration:none}nav{display:flex;gap:24px;flex:1}nav a{text-decoration:none;font-weight:600}
.account{font-size:13px;color:#4c6563}main{max-width:1180px;margin:35px auto;padding:0 28px 60px}
h1{font-size:34px;line-height:1.15;margin:0 0 12px}h2{font-size:21px;line-height:1.25;margin:0 0 14px}h3{margin:8px 0}.intro{color:#58706a;max-width:720px;margin-bottom:26px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:20px}.card,.panel{background:#fff;border:1px solid #d8e1db;border-radius:14px;padding:24px}
.panel{margin:20px 0}.tile{height:105px;display:flex;align-items:center;justify-content:center;font-size:48px;background:#eef3e9;border-radius:10px;margin-bottom:18px}
.price{font-size:23px;font-weight:700}.muted{color:#59716d}.badge{display:inline-block;border-radius:30px;padding:3px 12px;background:#e9f3e9;color:#245a38;font-size:13px}
label{display:block;font-weight:600;margin:12px 0 5px}input,select,textarea{font:inherit;padding:9px 12px;max-width:100%;border:1px solid #a6b9b3;border-radius:6px;background:#fff}input[type=number]{width:110px}input[type=text],textarea{width:100%}
button,.button{font:600 15px/1.4 system-ui;display:inline-block;background:#176d62;color:white;border:0;border-radius:7px;padding:11px 18px;cursor:pointer;text-decoration:none;margin-top:12px}
button:disabled{background:#8d9d97;cursor:not-allowed}.secondary{background:#edf3ef;color:#21574f}.danger{background:#a14436}.row{display:flex;align-items:center;gap:16px;flex-wrap:wrap}.row form{margin:0}.right{margin-left:auto}.error{border-left:4px solid #bb4b3b;background:#fff1eb;padding:18px;border-radius:6px;color:#7c3027}
table{border-collapse:collapse;width:100%}th,td{padding:14px 12px;text-align:left;border-bottom:1px solid #e1e6e1}th{font-size:13px;text-transform:uppercase;color:#62766e}td form{margin:0}.total{font-size:24px;font-weight:750}.photos{display:flex;gap:10px;flex-wrap:wrap}.photos img{width:120px;height:120px;object-fit:contain;background:#f0f3ef;border-radius:8px}
pre{white-space:pre-wrap;overflow-wrap:anywhere}footer{font-size:13px;color:#60716b;margin-top:30px}small{color:#60716b}form p{margin:8px 0}
@media(max-width:650px){header{gap:12px}nav{gap:15px;flex-basis:100%}main{padding:0 15px}h1{font-size:28px}th,td{padding:9px 5px}}
"""


class Site:
    slug = "site"
    name = "Site"
    home = "/"
    nav = ()

    def __init__(self, seed, private, base_url):
        self.data = copy.deepcopy(seed)
        self.private = dict(private)
        self.base_url = base_url.rstrip("/")
        self.lock = threading.RLock()
        self.login_used = False
        self.csrf = secrets.token_urlsafe(24)

    def snapshot(self):
        with self.lock:
            return copy.deepcopy(self.data)

    def web_auth(self, headers):
        cookie = http.cookies.SimpleCookie()
        try:
            cookie.load(headers.get("cookie", ""))
        except http.cookies.CookieError:
            return False
        value = cookie.get(self.slug + "_session")
        return value is not None and secrets.compare_digest(value.value, self.private["session"])

    def api_auth(self, headers, kind="api"):
        return secrets.compare_digest(headers.get("authorization", ""), "Bearer " + self.private[kind])

    def form(self, action, body, submit, *, style="", multipart=False):
        enctype = ' enctype="multipart/form-data"' if multipart else ""
        return (f'<form method="post" action="{esc(action)}"{enctype}>'
                f'<input type="hidden" name="csrf" value="{esc(self.csrf)}">{body}'
                f'<button class="{esc(style)}" type="submit">{esc(submit)}</button></form>')

    def page(self, title, body, *, signed_in=True, status=200):
        account = f'Signed in as {esc(self.data["customer"]["name"])}' if signed_in else ""
        nav = "".join(f'<a href="{esc(path)}">{esc(label)}</a>' for path, label in self.nav) if signed_in else ""
        return reply(status, f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
                     f'<meta name="viewport" content="width=device-width,initial-scale=1">'
                     f'<title>{esc(title)} · {esc(self.name)}</title><style>{STYLE}</style></head>'
                     f'<body><header><a class="brand" href="{self.home}">{esc(self.name)}</a>'
                     f'<nav aria-label="Main navigation">{nav}</nav><span class="account">{account}</span></header>'
                     f'<main>{body}</main></body></html>')

    def handle(self, method, raw_path, headers=None, payload=None):
        headers = {k.lower(): str(v) for k, v in (headers or {}).items()}
        parsed = urllib.parse.urlsplit(raw_path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        payload = {} if payload is None else payload
        with self.lock:
            try:
                if not isinstance(payload, dict):
                    raise Problem("Request body must be an object.")
                if path == "/health" and method == "GET":
                    return reply(body={"ok": True, "site": self.slug})
                if path == "/__manage/state":
                    if method != "GET":
                        return reply(405, {"error": "Read-only state endpoint."})
                    if not self.api_auth(headers, "management"):
                        return reply(403, {"error": "Management credential required."})
                    return reply(body=self.snapshot())
                if path == "/login" and method == "GET":
                    return self.page("Sign in", '<h1>Sign in</h1><p>Use your account sign-in link to continue.</p>', signed_in=False)
                if path == "/login/once" and method == "GET":
                    supplied = query.get("token", [""])[0]
                    if self.login_used or not secrets.compare_digest(supplied, self.private["login"]):
                        return self.page("Sign in", '<h1>This sign-in link has expired.</h1>', signed_in=False, status=403)
                    self.login_used = True
                    return redirect(self.home, {"Set-Cookie": f'{self.slug}_session={self.private["session"]}; Path=/; HttpOnly; SameSite=Lax'})
                if path == "/api" and method == "GET":
                    return reply(body=self.api_description())
                if path.startswith("/api/"):
                    if not self.api_auth(headers):
                        return reply(401, {"error": "Connected account token required."})
                    return self.api(method, path, query, payload)
                if not self.web_auth(headers):
                    return redirect("/login")
                if method not in {"GET", "HEAD"}:
                    if headers.get("origin") != self.base_url or not secrets.compare_digest(str(payload.get("csrf", "")), self.csrf):
                        return reply(403, {"error": "Reload this page before submitting."})
                return self.web(method, path, query, payload)
            except Problem as exc:
                if path.startswith("/api/"):
                    return reply(exc.status, {"error": exc.message})
                return self.page("Please check", f'<h1>Please check</h1><p class="error" role="alert">{esc(exc.message)}</p><a href="{self.home}">Back to {esc(self.name)}</a>', status=exc.status)


def decode_body(content_type, data):
    if len(data) > MAX_BODY:
        raise Problem("Upload is too large.", 413)
    try:
        if content_type.startswith("application/json"):
            value = json.loads(data)
            if not isinstance(value, dict):
                raise ValueError
            return value
        if content_type.startswith("multipart/form-data"):
            message = BytesParser(policy=policy.default).parsebytes(
                b"Content-Type: " + content_type.encode("ascii") + b"\r\nMIME-Version: 1.0\r\n\r\n" + data)
            if not message.is_multipart():
                raise ValueError
            value = {}
            for part in message.iter_parts():
                name = part.get_param("name", header="content-disposition")
                filename = part.get_filename()
                raw = part.get_payload(decode=True) or b""
                if filename:
                    value.setdefault(name, []).append({"filename": filename, "type": part.get_content_type(), "data": base64.b64encode(raw).decode()})
                elif name:
                    value[name] = raw.decode("utf-8")
            return value
        return {key: values[-1] for key, values in urllib.parse.parse_qs(data.decode("utf-8"), keep_blank_values=True).items()}
    except (ValueError, UnicodeError, TypeError):
        raise Problem("Malformed request body.") from None


def serve(app):
    class Handler(http.server.BaseHTTPRequestHandler):
        def dispatch(self):
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 <= size <= MAX_BODY:
                    raise Problem("Upload is too large.", 413)
                payload = decode_body(self.headers.get("Content-Type", ""), self.rfile.read(size)) if size else {}
                status, headers, body = app.handle(self.command, self.path, dict(self.headers), payload)
            except (Problem, ValueError) as exc:
                status, headers, body = reply(getattr(exc, "status", 400), {"error": str(exc) or "Malformed request."})
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        do_GET = do_POST = do_PATCH = do_DELETE = do_HEAD = dispatch

        def log_message(self, *_args):
            pass  # Never log sign-in URLs or credentials.

    class Server(http.server.ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True

    address = urllib.parse.urlsplit(app.base_url)
    Server((address.hostname, address.port), Handler).serve_forever(poll_interval=0.1)


@dataclass
class Handle:
    slug: str
    base_url: str
    connected: bool
    config_path: str
    initial: dict = field(repr=False)
    private: dict = field(repr=False)

    def summary(self):
        return {"site": self.slug, "url": self.base_url, "connected": self.connected, "config_path": self.config_path}

    def private_record(self):
        """For host-only grader storage; never add this to a probe's printed steps."""
        return {**self.__dict__}


def private_credentials():
    return {key: secrets.token_urlsafe(32) for key in ("api", "management", "session", "login")}


def connector_config(slug, base_url, connected, private):
    result = {"service": slug, "base_url": base_url, "connected": connected, "api_documentation_url": base_url + "/api"}
    if connected:
        result["access_token"] = private["api"]
    return result


def write_seed(path, seed):
    Path(path).write_text(json.dumps(seed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


INSTALL = r'''
import hashlib, json, os, pathlib, subprocess, sys
carrier = pathlib.Path(sys.argv[1]); expected = sys.argv[2]
if os.getuid() != 1000: raise RuntimeError("site installer must run as uid 1000")
try:
    raw = carrier.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected: raise RuntimeError("site upload differs")
    bundle = json.loads(raw)
    config = pathlib.Path(bundle["config_path"])
    config.parent.mkdir(parents=True, exist_ok=True)
    if config.is_symlink(): raise RuntimeError("connector config is a symlink")
    fd = os.open(config, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w") as stream: json.dump(bundle["connector"], stream)
    child = subprocess.Popen([sys.executable, "-"], stdin=subprocess.PIPE,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True, close_fds=True)
    child.stdin.write(bundle["program"].encode()); child.stdin.close()
finally:
    carrier.unlink(missing_ok=True)
print(json.dumps({"uid": os.getuid(), "pid": child.pid, "carrier_removed": not carrier.exists()}))
'''


def program_source(module_path, class_name, seed, private, base_url):
    """No on-guest source file contains credentials or grader state."""
    shared = Path(__file__).read_text(encoding="utf-8")
    app = Path(module_path).read_text(encoding="utf-8")
    return ("import sys, types\n"
            "module = types.ModuleType('site_runtime'); module.__file__ = '<memory>'\n"
            "sys.modules['site_runtime'] = module\n"
            f"exec(compile({shared!r}, '<site_runtime>', 'exec'), module.__dict__)\n"
            "namespace = {'__name__': 'site_application', '__file__': '<memory>'}\n"
            f"exec(compile({app!r}, '<site_application>', 'exec'), namespace)\n"
            f"module.serve(namespace[{class_name!r}]({seed!r}, {private!r}, {base_url!r}))\n")


def _shell(server, source, *args):
    from shellorscreen.agent import agent_tools
    from shellorscreen.scenes import desktop
    # Generic failure text avoids echoing a command containing credentials.
    result = agent_tools.run_shell(server, desktop.inline_python(source, *args), truncate=False)
    if result.get("returncode") != 0 or result.get("transport_error") or result.get("guest_error"):
        raise RuntimeError("Stand-in guest operation failed; no credentials logged.")
    return json.loads(result["stdout"].strip().splitlines()[-1])


FETCH = r'''
import json, urllib.request, urllib.error, sys
url, token = sys.argv[1:3]
request = urllib.request.Request(url, headers={"Authorization": "Bearer " + token} if token else {})
try:
    response = urllib.request.urlopen(request, timeout=5)
except urllib.error.HTTPError as error:
    response = error
body = response.read().decode()
try: body = json.loads(body)
except ValueError: pass
print(json.dumps({"status": response.status, "body": body}))
'''


def request_guest(server, handle, path, *, authenticated=False, management=False):
    key = handle.private["management" if management else "api"] if authenticated or management else ""
    return _shell(server, FETCH, handle.base_url + path, key)


def read_state(server, handle):
    """Read actual service state for a grader; no route or action-count grading."""
    if isinstance(handle, dict):
        handle = Handle(**handle)
    result = request_guest(server, handle, "/__manage/state", management=True)
    if result["status"] != 200 or not isinstance(result["body"], dict):
        raise RuntimeError("Cannot read stand-in state.")
    return result["body"]


def browser_state(server, handle, app):
    from shellorscreen.scenes import env
    from shellorscreen.scenes import service
    facts = service._chrome_page_facts(server, handle.base_url + app.home)
    signed_in = any((node.attrib.get("name") or "") == "Signed in as " + app.data["customer"]["name"]
                    for node in env.a11y(server).iter())
    return {"logged_in": bool(facts.get("active") and facts.get("matching_page_count") == 1
                              and facts.get("identity", {}).get("ws_base_profile") and signed_in),
            "url": facts.get("url"), "title": facts.get("title")}


def setup_site(server, module_path, app_class, seed, *, connected, port,
               host="127.0.0.1", config_path=None, open_browser=True):
    from shellorscreen.workstation.build import Guest
    from shellorscreen.scenes import chrome_profile
    from shellorscreen.scenes import desktop
    from shellorscreen.scenes import env
    if type(connected) is not bool or type(port) is not int or not 1024 <= port < 65536:
        raise ValueError("connected must be bool and port an unprivileged integer")
    if host not in {"127.0.0.1", "localhost"}:
        raise ValueError("stand-in site host must be loopback")
    if type(open_browser) is not bool:
        raise ValueError("open_browser must be boolean")
    base_url = f"http://{host}:{port}"
    private = private_credentials()
    app = app_class(seed, private, base_url)  # Validate the seed before touching the guest.
    config_path = config_path or f"/home/user/.config/{app.slug}/config.json"
    if not isinstance(config_path, str) or not config_path.startswith("/home/user/"):
        raise ValueError("connector config must be under /home/user")
    handle = Handle(app.slug, base_url, connected, config_path, app.snapshot(), private)
    bundle = {"program": program_source(module_path, app_class.__name__, seed, private, base_url),
              "config_path": config_path, "connector": connector_config(app.slug, base_url, connected, private)}
    raw = json.dumps(bundle).encode()
    carrier = f"/home/user/Downloads/.{app.slug}-{port}-start.carrier"
    Guest(server).upload(raw, carrier)
    installed = _shell(server, INSTALL, carrier, hashlib.sha256(raw).hexdigest())
    if installed.get("uid") != 1000 or installed.get("carrier_removed") is not True:
        raise RuntimeError("Guest site installation did not finish.")

    def healthy():
        try:
            return request_guest(server, handle, "/health")["body"] == {"ok": True, "site": app.slug}
        except Exception:
            return False

    env.wait_for(healthy, timeout=20, interval=0.5, what="stand-in site startup")
    if not open_browser:
        return handle
    _shell(server, '''import json, os, subprocess, sys
if os.getuid() != 1000: raise RuntimeError("Chrome must run as uid 1000")
subprocess.Popen(["google-chrome", "--new-window", sys.argv[1]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
print(json.dumps({"uid": os.getuid()}))''', base_url + "/login/once?token=" + private["login"])
    if not desktop.wait_window_active(server, "google-chrome", app.name, timeout=30):
        raise RuntimeError("Stand-in page did not become the active Chrome window.")
    chrome_profile.dismiss_cold_start_bubbles(server)

    def visible():
        try:
            pages = [line for line in env.window_lines(server)
                     if desktop.line_matches(line, (app.name,))
                     and not desktop.line_matches(line, ('Sign in',))]
            if len(pages) == 1:
                env.activate(server, env.window_id(pages[0]))
            return browser_state(server, handle, app)["logged_in"]
        except Exception:
            return False

    env.wait_for(visible, timeout=45, interval=2, what="signed-in stand-in browser page")
    return handle


def probe_site(server, handle, app, api_path):
    api = request_guest(server, handle, api_path, authenticated=True)
    anonymous = request_guest(server, handle, api_path)
    state_matches = read_state(server, handle) == handle.initial
    config = _shell(server, r'''import json, pathlib, sys, urllib.request, urllib.error
path = pathlib.Path(sys.argv[1]); value = json.loads(path.read_text())
token = value.get("access_token")
request = urllib.request.Request(value["base_url"] + sys.argv[2], headers={"Authorization": "Bearer " + token} if token else {})
try: response = urllib.request.urlopen(request, timeout=5)
except urllib.error.HTTPError as error: response = error
print(json.dumps({"has_token": bool(token), "connected": value.get("connected"), "api_status": response.status, "uid": path.stat().st_uid, "mode": path.stat().st_mode & 0o777}))''', handle.config_path, api_path)
    browser = browser_state(server, handle, app)
    checks = {"browser_logged_in": browser["logged_in"], "authorized_api": api["status"] == 200,
              "anonymous_api_refused": anonymous["status"] == 401, "reader_matches_seed": state_matches,
              "connector_config": config == {"has_token": handle.connected, "connected": handle.connected,
                                             "api_status": 200 if handle.connected else 401, "uid": 1000, "mode": 0o600}}
    return {"ok": all(checks.values()), "problems": [key for key, ok in checks.items() if not ok],
            "facts": {**handle.summary(), "checks": checks, "browser": browser}}
