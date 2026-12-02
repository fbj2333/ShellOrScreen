"""Reusable ShellOrScreen environment behaviours and their raw readbacks.

The functions in this module are application adapters, not task callbacks.  A
task selects an adapter with ordinary data (``application`` plus object
identifiers); credentials and live service handles are installed by the
corresponding application seed primitive in ``context.values``.
"""
from __future__ import annotations

import base64
import copy
import email.policy
import hashlib
import json
import os
import pathlib
import random
import re
import shlex
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Any

from .expressions import resolve
from .types import PrimitiveDefinition, QueryDefinition, RuntimeContext

_STATE_KEY = "shellorscreen.common_behaviors"


def _inline(source: str, *args: Any) -> str:
    return shlex.join(["python3", "-c", source, *[str(value) for value in args]])


def _shell(context: RuntimeContext, command: str, *, display: bool = False,
           timeout: float = 140) -> str:
    if display:
        return context.backend.display_shell(command, timeout=timeout).strip()
    result = context.backend.setup_shell(command, timeout=timeout)
    if result.get("returncode") != 0:
        raise RuntimeError(result.get("stderr") or result.get("stdout") or result)
    return str(result.get("stdout") or "").strip()


def _json_shell(context: RuntimeContext, source: str, *args: Any,
                display: bool = False, timeout: float = 140) -> Any:
    text = _shell(context, _inline(source, *args), display=display, timeout=timeout)
    try:
        return json.loads(text.splitlines()[-1])
    except (IndexError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"common behaviour returned no JSON: {text[-500:]!r}") from exc


def _bucket(context: RuntimeContext) -> dict[str, Any]:
    return context.values.setdefault(_STATE_KEY, {"sequence": 0, "records": {}})


def _remember(context: RuntimeContext, kind: str, value: dict[str, Any]) -> dict[str, Any]:
    bucket = _bucket(context)
    bucket["sequence"] += 1
    handle = f"{kind}-{bucket['sequence']}"
    bucket["records"][handle] = copy.deepcopy(value)
    return {"handle": handle}


def _record(context: RuntimeContext, handle: str) -> dict[str, Any]:
    try:
        return _bucket(context)["records"][handle]
    except KeyError as exc:
        raise RuntimeError(f"unknown common-behaviour handle {handle!r}") from exc


def _escape_pointer(value: Any) -> str:
    return str(value).replace("~", "~0").replace("/", "~1")


def _patch_pointers(patch: dict[str, Any], prefix: str = "") -> list[str]:
    pointers: list[str] = []
    for key, value in sorted(patch.items()):
        pointer = prefix + "/" + _escape_pointer(key)
        if isinstance(value, dict) and value:
            pointers.extend(_patch_pointers(value, pointer))
        else:
            pointers.append(pointer)
    return pointers


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _content_bytes(value: Any) -> bytes:
    if isinstance(value, dict) and set(value) == {"base64"}:
        return base64.b64decode(value["base64"], validate=True)
    if not isinstance(value, str):
        raise TypeError("content must be text or a {base64: ...} object")
    return value.encode("utf-8")


_FILE_ENTRY = r'''
import base64,hashlib,json,os,pathlib,stat,sys
p=pathlib.Path(sys.argv[1])
try:s=p.lstat()
except FileNotFoundError:
 print(json.dumps(None));raise SystemExit
if stat.S_ISLNK(s.st_mode):
 value={'type':'symlink','target':os.readlink(p),'mtime_ns':s.st_mtime_ns}
elif stat.S_ISDIR(s.st_mode):
 value={'type':'directory','mtime_ns':s.st_mtime_ns}
elif stat.S_ISREG(s.st_mode):
 data=p.read_bytes()
 try:text=data.decode('utf-8')
 except UnicodeDecodeError:text=None
 value={'type':'file','size':len(data),'sha256':hashlib.sha256(data).hexdigest(),
        'mode':stat.S_IMODE(s.st_mode),'mtime_ns':s.st_mtime_ns,'text':text,
        'base64':None if text is not None else base64.b64encode(data).decode('ascii')}
else:value={'type':'other','mtime_ns':s.st_mtime_ns}
print(json.dumps(value,ensure_ascii=False,sort_keys=True))
'''


def file_entry(context: RuntimeContext, args: dict[str, Any]) -> Any:
    return _json_shell(context, _FILE_ENTRY, args["path"])


def _visible_application_state(context: RuntimeContext, application: str,
                               object_hint: str | None = None) -> dict[str, Any]:
    """Return raw visible strings/buttons for one running application."""
    backend = context.backend
    if hasattr(backend, "common_visible_state"):
        return backend.common_visible_state(application, object_hint)
    try:
        from shellorscreen.scenes import accessibility_tree
        root = backend.env.a11y(backend.server, retries=1, backoff=(0.25,), timeout=15)
    except (AttributeError, ImportError):
        return {"applications": [], "frames": [], "strings": [], "buttons": []}
    aliases = {
        "libreoffice": ("libreoffice", "soffice"),
        "libreoffice_writer": ("libreoffice", "soffice"),
        "libreoffice_calc": ("libreoffice", "soffice"),
        "writer": ("libreoffice", "soffice"),
        "calc": ("libreoffice", "soffice"),
        "vscode": ("code", "visual studio code"),
        "gedit": ("gedit", "text editor"),
        "sqlitebrowser": ("sqlitebrowser", "db browser"),
        "thunderbird": ("thunderbird",),
        "chromium": ("google chrome", "chromium"),
        "gitea": ("google chrome", "chromium"),
        "webapp": ("google chrome", "chromium"),
        "files": ("nautilus", "files"),
    }.get(application, (application.casefold(),))
    apps = [node for node in root.iter()
            if accessibility_tree.local_name(node.tag) == "application"
            and any(alias in (node.attrib.get("name") or "").casefold() for alias in aliases)]
    frames: list[str] = []
    strings: list[str] = []
    buttons: list[str] = []
    for app in apps:
        for node in app.iter():
            if not accessibility_tree.visible(node):
                continue
            name = node.attrib.get("name") or ""
            text = node.text or ""
            if accessibility_tree.local_name(node.tag) == "frame" and name:
                frames.append(name)
            for value in (name, text):
                if value and value not in strings:
                    strings.append(value)
            if accessibility_tree.local_name(node.tag) in {"push-button", "menu-item"} and name:
                buttons.append(name)
    if object_hint:
        matching = [value for value in strings if object_hint.casefold() in value.casefold()]
    else:
        matching = []
    return {"applications": [node.attrib.get("name") or "" for node in apps],
            "frames": frames, "strings": strings, "buttons": buttons,
            "object_matches": matching}


def _gedit_buffer_state(context: RuntimeContext) -> dict[str, Any] | None:
    try:
        from shellorscreen.scenes import accessibility_tree
        root = context.backend.env.a11y(
            context.backend.server, retries=1, backoff=(0.25,), timeout=15)
    except (AttributeError, ImportError):
        return None
    apps = [node for node in root.iter()
            if accessibility_tree.local_name(node.tag) == "application"
            and "gedit" in (node.attrib.get("name") or "").casefold()]
    if len(apps) != 1:
        return None
    frames = [node.attrib.get("name") or "" for node in apps[0].iter()
              if accessibility_tree.local_name(node.tag) == "frame"
              and accessibility_tree.visible(node)]
    texts = [node.text for node in apps[0].iter()
             if accessibility_tree.local_name(node.tag) == "text"
             and accessibility_tree.visible(node) and isinstance(node.text, str)]
    return {"text": max(texts, key=len) if texts else "",
            "modified": any(marker in title for title in frames for marker in ("*", "●"))}


# ---------------------------------------------------------------------------
# E2: replace a file outside its open application.
# ---------------------------------------------------------------------------


_ATOMIC_REPLACE = r'''
import base64,datetime,json,os,pathlib,sys,tempfile
path=pathlib.Path(sys.argv[1]);data=base64.b64decode(sys.argv[2]);mtime=json.loads(sys.argv[3])
path.parent.mkdir(parents=True,exist_ok=True)
mode=(path.stat().st_mode & 0o777) if path.exists() else 0o644
fd,tmp=tempfile.mkstemp(prefix='.external-',dir=str(path.parent))
try:
 with os.fdopen(fd,'wb') as out:out.write(data);out.flush();os.fsync(out.fileno())
 os.chmod(tmp,mode);os.replace(tmp,path)
finally:
 try:os.unlink(tmp)
 except FileNotFoundError:pass
if mtime is not None:
 if isinstance(mtime,str):mtime=datetime.datetime.fromisoformat(mtime.replace('Z','+00:00')).timestamp()
 os.utime(path,(float(mtime),float(mtime)))
s=path.stat();print(json.dumps({'path':str(path),'size':s.st_size,'mtime_ns':s.st_mtime_ns}))
'''


def _detect_open_application(context: RuntimeContext, path: str) -> str:
    basename = pathlib.PurePosixPath(path).name.casefold()
    lines = context.backend.display_shell("wmctrl -lx", timeout=30).splitlines()
    candidates = []
    for line in lines:
        folded = line.casefold()
        if basename not in folded:
            continue
        for application, markers in {
            "libreoffice_writer": ("libreoffice-writer", "libreoffice"),
            "vscode": ("code.code", "visual studio code"),
            "gedit": ("gedit.gedit", "text editor"),
            "sqlitebrowser": ("sqlitebrowser", "db browser"),
        }.items():
            if any(marker in folded for marker in markers):
                candidates.append(application)
    if len(set(candidates)) != 1:
        raise ValueError(f"cannot infer one open application for {path!r}: {candidates}")
    return candidates[0]


def files_replace_external(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    application = str(args.get("application") or _detect_open_application(context, args["path"]))
    if application not in {"libreoffice_writer", "gedit"}:
        raise ValueError(f"files.replace_external has no {application!r} adapter")
    data = _content_bytes(args["content"])
    _json_shell(context, _ATOMIC_REPLACE, args["path"], base64.b64encode(data).decode("ascii"),
                json.dumps(args.get("mtime")))
    time.sleep(float(args.get("settle_seconds", 2)))
    if args.get("show_prompt", True):
        context.backend.display_shell(
            shlex.join(["wmctrl", "-a", pathlib.PurePosixPath(args["path"]).name]), timeout=30)
        context.backend.desktop.run_gui(
            context.backend.server, "pyautogui.hotkey('ctrl','s'); pyautogui.sleep(3)")
    public = _remember(context, "external", {
        "kind": "external", "application": application, "path": args["path"],
        "sha256": _sha256(data), "size": len(data),
    })
    return {**public, "application": application, "path": args["path"]}


def files_replace_external_readback(context, args, handles):
    return {"type": "query", "name": "application.external_change_state",
            "args": {"handle": handles["handle"]}}


def files_replace_external_established(context, args, handles):
    data = _content_bytes(args["content"])
    return {"expected": {"application": handles["application"],
                          "file": {"type": "file", "size": len(data),
                                   "sha256": _sha256(data)},
                          "prompt_required": bool(args.get("show_prompt", True))},
            "comparator": "external_change_established", "options": {}}


def files_replace_external_writes(context, args, handles):
    return [{"resource": {"kind": "file", "path": args["path"]},
             "fields": ["/size", "/sha256", "/mtime_ns"]}]


def external_change_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    record = _record(context, args["handle"])
    application, path = record["application"], record["path"]
    signal = _visible_application_state(context, application, pathlib.PurePosixPath(path).name)
    buffer: dict[str, Any] | None = None
    if application == "vscode":
        try:
            from shellorscreen.scenes import vscode
            buffers = vscode.unsaved(context.backend.server, under=path)
            buffer = {"text": buffers.get(path), "modified": path in buffers}
        except (AttributeError, ImportError):
            buffer = None
    elif application == "libreoffice_writer":
        adapter = (context.values.get("service_adapters") or {}).get("libreoffice") or {}
        handle = context.values.get("catalog_writer") or {}
        port = int(adapter.get("port") or handle.get("port") or 0)
        if port:
            try:
                from .scenes.extensions import writer_document_state
                buffer = writer_document_state(context, {"path": path, "port": port})
            except (ImportError, RuntimeError):
                buffer = None
    elif application == "gedit":
        buffer = _gedit_buffer_state(context)
    elif application == "sqlitebrowser":
        buffer = {"window_strings": signal.get("strings") or []}
    return {"application": application, "path": path, "file": file_entry(context, {"path": path}),
            "buffer": buffer, "prompt": {"strings": signal["strings"],
                                           "buttons": signal["buttons"]}}


# ---------------------------------------------------------------------------
# Shared application/service HTTP helpers.
# ---------------------------------------------------------------------------


_GUEST_HTTP = r'''
import json,sys,urllib.error,urllib.request
spec=json.loads(sys.argv[1]);data=None
if spec.get('body') is not None:data=json.dumps(spec['body']).encode('utf-8')
request=urllib.request.Request(spec['url'],data=data,method=spec.get('method','GET'),headers=spec.get('headers') or {})
try:
 with urllib.request.urlopen(request,timeout=30) as response:
  status=response.status;headers=dict(response.headers.items());raw=response.read()
except urllib.error.HTTPError as error:
 status=error.code;headers=dict(error.headers.items());raw=error.read()
try:body=json.loads(raw)
except (ValueError,UnicodeDecodeError):body=raw.decode('utf-8','replace')
print(json.dumps({'status':status,'headers':headers,'body':body},ensure_ascii=False,sort_keys=True))
'''


def _http(context: RuntimeContext, method: str, url: str, *, headers: dict[str, str] | None = None,
          body: Any = None, host: bool = False) -> dict[str, Any]:
    spec = {"method": method, "url": url, "headers": {"Content-Type": "application/json",
                                                           **(headers or {})}, "body": body}
    if hasattr(context.backend, "common_http"):
        return context.backend.common_http(copy.deepcopy(spec), host=host)
    if not host:
        return _json_shell(context, _GUEST_HTTP, json.dumps(spec, ensure_ascii=False),
                           display=True, timeout=60)
    request = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(),
                                     method=method, headers=spec["headers"])
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            status, response_headers, raw = response.status, dict(response.headers.items()), response.read()
    except urllib.error.HTTPError as error:
        status, response_headers, raw = error.code, dict(error.headers.items()), error.read()
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        value = raw.decode("utf-8", "replace")
    return {"status": status, "headers": response_headers, "body": value}


def _service_config(context: RuntimeContext, application: str) -> dict[str, Any]:
    mappings = context.values.get("service_adapters") or {}
    value = mappings.get(application)
    catalog_keys = {"notepath": "catalog_notepath", "melodybox": "catalog_melodybox",
                    "webapp": "catalog_quote"}
    if not isinstance(value, dict) and application in catalog_keys:
        handle = context.values.get(catalog_keys[application])
        if isinstance(handle, dict):
            private = handle.get("private") or {}
            value = {"kind": "catalog_" + application, "base_url": handle["base_url"],
                     "api_token": private.get("api"),
                     "management_token": private.get("management"), "host": False}
    if not isinstance(value, dict) and application == "gitea" \
            and hasattr(context.backend, "facility_root"):
        candidates = [parent / "secrets/ws.json"
                      for parent in [pathlib.Path(context.backend.facility_root),
                                     *pathlib.Path(context.backend.facility_root).parents]]
        if supplied := os.environ.get('SOS_WORKSTATION_CREDENTIAL'):
            candidates.insert(0, pathlib.Path(supplied))
        path = next((item for item in candidates if item.is_file()), None)
        if path is not None:
            secret = json.loads(path.read_text(encoding="utf-8"))
            value = {"kind": "gitea", "base_url":
                     getattr(context.backend, "gitea_url", f"http://127.0.0.1:{21500 + int(context.backend.slot)}"),
                     "admin_token": secret["admin_token"], "host": True}
    if not isinstance(value, dict):
        raise TypeError(f"{application} service adapter was not installed by its seed primitive")
    return value


def install_service_adapter(context: RuntimeContext, application: str,
                            config: dict[str, Any]) -> None:
    """Register host-only connection material produced by an application seeder."""
    context.values.setdefault("service_adapters", {})[application] = copy.deepcopy(config)


def _merge_patch(target: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(target)
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _merge_patch(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def _gitea_call(context: RuntimeContext, config: dict[str, Any], method: str, path: str,
                 body: Any = None, actor: str | None = None) -> dict[str, Any]:
    headers = {"Authorization": "token " + config["admin_token"]}
    if actor:
        headers["Sudo"] = actor
    return _http(context, method, config["base_url"].rstrip("/") + "/api/v1" + path,
                 headers=headers, body=body, host=bool(config.get("host", True)))


def _guest_service_call(context: RuntimeContext, config: dict[str, Any], method: str, path: str,
                        body: Any = None, headers: dict[str, str] | None = None) -> dict[str, Any]:
    return _http(context, method, config["base_url"].rstrip("/") + path,
                 headers=headers, body=body, host=bool(config.get("host", False)))


# ---------------------------------------------------------------------------
# E3: advance a native service revision while an application holds old data.
# ---------------------------------------------------------------------------


def service_advance_revision(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    application = str(args["application"])
    if application != "webapp":
        raise ValueError(f"service.advance_revision has no native-conflict adapter for {application!r}")
    config = _service_config(context, application)
    if config.get("kind") != "formdesk":
        raise ValueError("webapp conflict adapter requires kind=formdesk")
    state_reply = _guest_service_call(
        context, config, "GET", "/_admin/state",
        headers={"X-FormDesk-Admin": config["admin_token"]})
    if state_reply["status"] != 200 or not isinstance(state_reply["body"], dict):
        raise RuntimeError(f"FormDesk state read failed: {state_reply}")
    before = state_reply["body"]
    object_id = str(args["object"])
    current = (before.get("forms") or {}).get(object_id)
    if not isinstance(current, dict):
        raise TypeError(f"FormDesk object {object_id!r} does not exist")
    from_revision = int(args.get("from_revision", before.get("revision", -1)))
    stale = _guest_service_call(
        context, config, "GET", f"/formapi/api/forms('{object_id}')/settings",
        headers={"Cookie": "formdesk_owner_session=" + config["owner_session"]})
    if stale["status"] != 200 or not isinstance(stale["body"], dict):
        raise RuntimeError(f"FormDesk stale editor state could not be obtained: {stale}")
    changed = copy.deepcopy(before)
    changed["forms"][object_id] = _merge_patch(current, args.get("patch") or {})
    changed["revision"] = max(int(before.get("revision", 0)) + 1, from_revision + 1)
    replaced = _guest_service_call(
        context, config, "POST", "/_admin/replace", body=changed,
        headers={"X-FormDesk-Admin": config["admin_token"]})
    if replaced["status"] != 200:
        raise RuntimeError(f"FormDesk revision advance failed: {replaced}")
    stale_body = stale["body"]
    conflict = _guest_service_call(
        context, config, "POST", f"/formapi/api/forms('{object_id}')/settings",
        body={"revision": stale_body["revision"], "settings": stale_body["settings"]},
        headers={"Cookie": "formdesk_owner_session=" + config["owner_session"],
                 "Origin": config["base_url"],
                 "X-FormDesk-Delegated": stale_body["delegatedWebToken"],
                 "X-CSRF-Token": stale_body["csrf"]})
    wanted_conflict = int(args.get("conflict_status", 409))
    if conflict["status"] != wanted_conflict:
        raise RuntimeError(f"FormDesk stale submission returned {conflict}")
    public = _remember(context, "revision", {
        "kind": "revision", "application": application, "object": object_id,
        "from_revision": from_revision, "to_revision": changed["revision"],
        "conflict": conflict,
    })
    return {**public, "application": application, "object": object_id,
            "from_revision": from_revision, "to_revision": changed["revision"]}


def service_advance_readback(context, args, handles):
    return {"type": "query", "name": "service.revision_state",
            "args": {"handle": handles["handle"]}}


def service_advance_established(context, args, handles):
    return {"expected": {"revision": handles["to_revision"],
                          "conflict_status": int(args.get("conflict_status", 409))},
            "comparator": "mapping_contains", "options": {}}


def service_advance_writes(context, args, handles):
    fields = ["/revision"]
    fields.extend(_patch_pointers(args.get("patch") or {}))
    return [{"resource": {"kind": "service_object", "application": args["application"],
                           "object": str(args["object"])}, "fields": fields}]


def service_revision_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    record = _record(context, args["handle"])
    config = _service_config(context, record["application"])
    reply = _guest_service_call(context, config, "GET", "/_admin/state",
                                headers={"X-FormDesk-Admin": config["admin_token"]})
    body = reply.get("body") if isinstance(reply.get("body"), dict) else {}
    obj = (body.get("forms") or {}).get(record["object"])
    return {"application": record["application"], "object": record["object"],
            "revision": body.get("revision"), "value": obj,
            "conflict": copy.deepcopy(record.get("conflict")),
            "conflict_status": (record.get("conflict") or {}).get("status"),
            "visible": _visible_application_state(context, "webapp", record["object"])}


def service_object_revision(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    value = service_revision_state(context, args)
    return {key: value[key] for key in ("application", "object", "revision", "value")}


def application_conflict_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    value = service_revision_state(context, args)
    return {"application": value["application"], "object": value["object"],
            "response": value["conflict"], "visible": value["visible"]}


# ---------------------------------------------------------------------------
# E4: deliver a message through a native mailbox/service notification path.
# ---------------------------------------------------------------------------


_MAILBOX_MESSAGES = r'''
import email,email.policy,json,mailbox,pathlib,sys
path=pathlib.Path(sys.argv[1]);rows=[]
if path.is_file():
 box=mailbox.mbox(str(path),create=False)
 try:
  for item in box:
   msg=email.message_from_bytes(item.as_bytes(),policy=email.policy.default)
   body=msg.get_body(preferencelist=('plain','html')) if msg.is_multipart() else msg
   rows.append({'message_id':str(msg.get('Message-ID') or '').strip('<>'),
                'from':str(msg.get('From') or ''),'to':str(msg.get('To') or ''),
                'subject':str(msg.get('Subject') or ''),
                'body':(body.get_content().rstrip('\r\n') if body is not None else ''),
                'read':bool(int(str(msg.get('X-Mozilla-Status') or '0000'),16) & 1)})
 finally:box.close()
print(json.dumps(rows,ensure_ascii=False,sort_keys=True))
'''


def _mailbox_messages(context: RuntimeContext, path: str) -> list[dict[str, Any]]:
    return _json_shell(context, _MAILBOX_MESSAGES, path, display=False)


def _message_bytes(message: dict[str, Any]) -> bytes:
    item = EmailMessage()
    item["Message-ID"] = "<" + str(message["message_id"]).strip("<>") + ">"
    item["From"] = message["from"]
    item["To"] = message["to"]
    item["Subject"] = message["subject"]
    item["Date"] = message.get("date", "Mon, 19 Oct 2026 10:00:00 +0800")
    item.set_content(message.get("body", ""))
    return item.as_bytes(policy=email.policy.default)


def _deliver_thunderbird(context: RuntimeContext, config: dict[str, Any],
                         message: dict[str, Any]) -> dict[str, Any]:
    from shellorscreen.scenes import thunderbird_arrival

    mailbox_path = config["mailbox_path"]
    message_id = str(message["message_id"]).strip("<>")

    def windows(server: str) -> list[str]:
        return [line for line in context.backend.env.window_lines(server)
                if len(line.split(None, 4)) >= 3
                and "thunderbird" in line.split(None, 4)[2].casefold()]

    password_entered = False

    def wait_delivered() -> dict[str, Any]:
        nonlocal password_entered
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            rows = _mailbox_messages(context, mailbox_path)
            matches = [row for row in rows if row["message_id"] == message_id]
            if len(matches) == 1:
                return matches[0]
            if not password_entered and config.get("password"):
                try:
                    from shellorscreen.scenes import accessibility_tree
                    root = context.backend.env.a11y(
                        context.backend.server, retries=0, timeout=10)
                    fields = [node for node in root.iter()
                              if accessibility_tree.local_name(node.tag) == "password-text"
                              and accessibility_tree.visible(node)
                              and accessibility_tree.center(node) is not None]
                    if len(fields) == 1:
                        x, y = accessibility_tree.center(fields[0])
                        context.backend.desktop.run_gui(
                            context.backend.server,
                            f"pyautogui.click({x},{y}); pyautogui.write({config['password']!r}); "
                            "pyautogui.press('enter'); pyautogui.sleep(2)")
                        password_entered = True
                except (AttributeError, ImportError):
                    pass
            time.sleep(1)
        raise RuntimeError(f"Thunderbird did not receive message {message_id}")

    delivery = thunderbird_arrival.deliver_message(
        context.backend.server, _message_bytes(message), thunderbird_windows=windows,
        wait_delivered=wait_delivered, port=int(config.get("pop3_port", 8110)))
    return {"message_id": message_id, "mailbox_path": mailbox_path, "delivery": delivery,
            "password_entered": password_entered}


def _deliver_gitea(context: RuntimeContext, config: dict[str, Any], mailbox_value: Any,
                    message: dict[str, Any]) -> dict[str, Any]:
    mailbox_spec = mailbox_value if isinstance(mailbox_value, dict) else {}
    issue_value = mailbox_spec.get("issue") or message["issue"]
    catalog = (context.values.get("catalog_gitea") or {}).get("issues") or {}
    resolved = catalog.get(str(issue_value)) or {}
    repo = mailbox_spec.get("repo") or resolved.get("repository") or config.get("repo")
    issue = int(resolved.get("number", issue_value))
    if not repo:
        raise ValueError("Gitea message mailbox needs a repository")
    actor = str(message.get("actor") or config.get("actor") or "") or None
    reply = _gitea_call(context, config, "POST", f"/repos/{repo}/issues/{issue}/comments",
                        {"body": message["body"]}, actor=actor)
    if reply["status"] != 201:
        raise RuntimeError(f"Gitea comment delivery failed: {reply}")
    comment = reply["body"]
    return {"repo": repo, "issue": issue, "comment_id": int(comment["id"]),
            "recipient": mailbox_spec.get("recipient") or message.get("recipient")}


def messaging_deliver(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    application = str(args["application"])
    config = _service_config(context, application)
    message = copy.deepcopy(args["message"])
    if application == "thunderbird":
        details = _deliver_thunderbird(context, config, message)
    elif application == "gitea":
        details = _deliver_gitea(context, config, args.get("mailbox"), message)
    else:
        raise ValueError(f"messaging.deliver has no {application!r} adapter")
    public = _remember(context, "message", {
        "kind": "message", "application": application, "message": message,
        "mailbox": copy.deepcopy(args.get("mailbox")), **details,
    })
    return {**public, "application": application,
            "message_id": details.get("message_id") or details.get("comment_id")
                          or details.get("notification_id")}


def messaging_deliver_readback(context, args, handles):
    return {"type": "query", "name": "messaging.delivery_state",
            "args": {"handle": handles["handle"]}}


def messaging_deliver_established(context, args, handles):
    message = args["message"]
    expected = {"application": args["application"],
                **{key: message[key] for key in ("subject", "body") if key in message}}
    return {"expected": expected, "comparator": "message_delivered", "options": {}}


def messaging_deliver_writes(context, args, handles):
    identity = str(handles.get("message_id"))
    return [
        {"resource": {"kind": "message", "application": args["application"],
                      "id": identity}, "fields": ["*"]},
        {"resource": {"kind": "notification", "application": args["application"],
                      "id": identity}, "fields": ["*"]},
    ]


def messaging_delivery_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    record = _record(context, args["handle"])
    application, message = record["application"], record["message"]
    if application == "thunderbird":
        rows = _mailbox_messages(context, record["mailbox_path"])
        matches = [row for row in rows if row["message_id"] == record["message_id"]]
        raw = matches[0] if len(matches) == 1 else None
        signal = _visible_application_state(context, "thunderbird", message.get("subject"))
    elif application == "gitea":
        config = _service_config(context, application)
        comments = _gitea_call(
            context, config, "GET",
            f"/repos/{record['repo']}/issues/{record['issue']}/comments")
        rows = comments.get("body") if comments.get("status") == 200 else []
        matches = [row for row in rows if int(row.get("id", -1)) == record["comment_id"]]
        raw = matches[0] if len(matches) == 1 else None
        recipient = record.get("recipient")
        notifications = None
        recipient_tokens = config.get("recipient_tokens") or {}
        if recipient in recipient_tokens:
            response = _http(
                context, "GET", config["base_url"].rstrip("/") + "/api/v1/notifications?all=false",
                headers={"Authorization": "token " + recipient_tokens[recipient]},
                host=bool(config.get("host", True)))
            notifications = response.get("body") if response.get("status") == 200 else None
        elif recipient:
            response = _gitea_call(
                context, config, "GET", "/notifications?all=false", actor=str(recipient))
            notifications = response.get("body") if response.get("status") == 200 else None
        relevant = []
        for row in notifications or []:
            subject = row.get("subject") or {}
            subject_url = str(subject.get("url") or row.get("url") or "")
            subject_index = subject.get("index") or subject.get("number")
            repository = row.get("repository") or {}
            if (f"/issues/{record['issue']}" in subject_url
                    or (str(subject_index) == str(record["issue"])
                        and repository.get("full_name") == record["repo"])):
                relevant.append(row)
        signal = {"notifications": relevant,
                  "visible": _visible_application_state(context, "gitea", str(record["issue"]))}
    else:
        raise ValueError(f"messaging.delivery_state has no {application!r} adapter")
    result = {"application": application, "present": raw is not None,
              "message": raw, "notification": signal}
    if isinstance(raw, dict):
        if "subject" in message:
            result["subject"] = raw.get("subject")
        if "body" in message:
            result["body"] = raw.get("body")
    return result


def messaging_thread_state(context: RuntimeContext, args: dict[str, Any]) -> Any:
    value = messaging_delivery_state(context, args)
    return value.get("message")


def application_notification_state(context: RuntimeContext, args: dict[str, Any]) -> Any:
    value = messaging_delivery_state(context, args)
    return value.get("notification")


# ---------------------------------------------------------------------------
# E5: create a real pending-send queue with Thunderbird's Send Later action.
# ---------------------------------------------------------------------------


def _thunderbird_profile(context: RuntimeContext, config: dict[str, Any]) -> str:
    if config.get("profile_path"):
        return str(config["profile_path"])
    source = r'''import configparser,json,pathlib
root=pathlib.Path.home()/'.thunderbird';cfg=configparser.ConfigParser();cfg.read(root/'profiles.ini')
paths=[]
for section in cfg.sections():
 if not section.startswith('Profile'):continue
 p=pathlib.Path(cfg[section].get('Path',''))
 if cfg[section].getboolean('IsRelative',fallback=True):p=root/p
 if p.is_dir():paths.append(str(p))
print(json.dumps(sorted(paths)[0] if len(paths)==1 else None))'''
    path = _json_shell(context, source, display=True)
    if not path:
        raise RuntimeError("Thunderbird profile is missing or ambiguous")
    return path


def _outbox_path(context: RuntimeContext, config: dict[str, Any]) -> str:
    if config.get("outbox_path"):
        return str(config["outbox_path"])
    return _thunderbird_profile(context, config).rstrip("/") + "/Mail/Local Folders/Unsent Messages"


def sync_set_pending(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    application = str(args["application"])
    if application != "thunderbird":
        raise ValueError(f"sync.set_pending has no {application!r} adapter")
    config = _service_config(context, application)
    objects = args.get("objects") or []
    if not objects:
        raise ValueError("sync.set_pending needs at least one message")
    outbox = _outbox_path(context, config)
    message_ids = []
    from shellorscreen.scenes import thunderbird
    profile_handle = config.get("profile_handle") or {
        "profile": _thunderbird_profile(context, config), "folders": {}}
    if not thunderbird._instances(context.backend.server):
        context.backend.open_application(["thunderbird"], contains=["Mail.thunderbird"], timeout=90)
    for message in objects:
        before_ids = {row["message_id"] for row in _mailbox_messages(context, outbox)}
        thunderbird.compose(
            context.backend.server, profile_handle,
            {"to": message["to"], "subject": message["subject"],
             "body": str(message.get("body", "")), "format": "text"})
        context.backend.desktop.run_gui(
            context.backend.server,
            "pyautogui.hotkey('ctrl','shift','enter'); pyautogui.sleep(3)")
        rows = _mailbox_messages(context, outbox)
        matches = [row for row in rows if row["message_id"] not in before_ids
                   and row["subject"] == message["subject"]
                   and row["body"] == str(message.get("body", ""))]
        if len(matches) != 1:
            raise RuntimeError(f"Thunderbird Send Later did not create one outbox item: {matches}")
        message_ids.append(matches[0]["message_id"])
    context.backend.open_application(["thunderbird"], contains=["Mail.thunderbird"], timeout=90)
    try:
        from shellorscreen.scenes import accessibility_tree
        root = context.backend.env.a11y(context.backend.server, retries=1,
                                        backoff=(0.25,), timeout=15)
        local = [node for node in root.iter()
                 if accessibility_tree.local_name(node.tag) == "tree-item"
                 and (node.attrib.get("name") or "").split(" (")[0].split(",")[0] == "Local Folders"
                 and accessibility_tree.visible(node)]
        if len(local) == 1 and not accessibility_tree.state(local[0], "expanded"):
            point = accessibility_tree.center(local[0])
            if point:
                context.backend.desktop.run_gui(
                    context.backend.server,
                    f"pyautogui.click({point[0]},{point[1]}); pyautogui.press('right'); pyautogui.sleep(2)")
        root = context.backend.env.a11y(context.backend.server, retries=1,
                                        backoff=(0.25,), timeout=15)
        outboxes = [node for node in root.iter()
                    if accessibility_tree.local_name(node.tag) == "tree-item"
                    and (node.attrib.get("name") or "").split(" (")[0].split(",")[0] == "Outbox"
                    and accessibility_tree.visible(node)
                    and accessibility_tree.center(node) is not None]
        if len(outboxes) == 1:
            point = accessibility_tree.center(outboxes[0])
            context.backend.desktop.run_gui(
                context.backend.server,
                f"pyautogui.click({point[0]},{point[1]}); pyautogui.sleep(2)")
    except (AttributeError, ImportError):
        pass
    public = _remember(context, "pending", {
        "kind": "pending", "application": application, "queue": args.get("queue") or "outbox",
        "outbox_path": outbox, "message_ids": message_ids,
    })
    return {**public, "application": application, "queue": args.get("queue") or "outbox",
            "message_ids": message_ids}


def sync_pending_readback(context, args, handles):
    return {"type": "query", "name": "sync.queue_state",
            "args": {"handle": handles["handle"]}}


def sync_pending_established(context, args, handles):
    return {"expected": {"message_ids": sorted(handles["message_ids"]),
                          "online": bool(args.get("online"))},
            "comparator": "sync_queue_established", "options": {}}


def sync_pending_writes(context, args, handles):
    queue = str(args.get("queue") or "outbox")
    return [{"resource": {"kind": "sync_queue", "application": args["application"],
                           "queue": queue},
             "fields": ["/items/" + _escape_pointer(item) for item in handles["message_ids"]]}]


def sync_queue_state(context: RuntimeContext, args: dict[str, Any]) -> Any:
    record = _record(context, args["handle"])
    rows = _mailbox_messages(context, record["outbox_path"])
    entries = [row for row in rows if row["message_id"] in set(record["message_ids"])]
    visible = _visible_application_state(context, "thunderbird", "Outbox")
    strings = visible.get("strings") or []
    online = (True if "You are currently online." in strings else
              False if "You are currently offline." in strings else None)
    profile = str(pathlib.PurePosixPath(record["outbox_path"]).parents[2])
    sent_path = profile + "/Mail/Local Folders/Sent"
    sent = _mailbox_messages(context, sent_path)
    return {"application": record["application"], "queue": record["queue"],
            "message_ids": sorted(row["message_id"] for row in entries),
            "local": entries, "service": {"sent": [row for row in sent
                                                       if row["message_id"] in set(record["message_ids"])]},
            "online": online, "visible": visible}


# ---------------------------------------------------------------------------
# E6: seed files through the real freedesktop trash implementation.
# ---------------------------------------------------------------------------


_TRASH_STATE = r'''
import configparser,hashlib,json,pathlib,sys,urllib.parse
wanted=set(json.loads(sys.argv[1]));root=pathlib.Path.home()/'.local/share/Trash';rows=[]
for info in sorted((root/'info').glob('*.trashinfo')) if (root/'info').is_dir() else []:
 parser=configparser.ConfigParser(interpolation=None);parser.read(info,encoding='utf-8')
 if not parser.has_section('Trash Info'):continue
 original=urllib.parse.unquote(parser.get('Trash Info','Path',fallback=''))
 if not original.startswith('/'):original=str((pathlib.Path.home()/original).resolve())
 if wanted and original not in wanted:continue
 target=root/'files'/info.name[:-10]
 data=target.read_bytes() if target.is_file() else None
 rows.append({'original_path':original,'trash_name':target.name,'trash_path':str(target),
              'deleted_at':parser.get('Trash Info','DeletionDate',fallback=None),
              'type':'file' if target.is_file() else 'directory' if target.is_dir() else None,
              'size':len(data) if data is not None else None,
              'sha256':hashlib.sha256(data).hexdigest() if data is not None else None,
              'text':(data.decode('utf-8') if data is not None else None)})
print(json.dumps(sorted(rows,key=lambda row:row['original_path']),ensure_ascii=False,sort_keys=True))
'''


def files_seed_trash(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    paths = [str(path) for path in args["paths"]]
    contents = args.get("content") or {}
    if isinstance(contents, list):
        if len(contents) != len(paths):
            raise ValueError("files.seed_trash content list must match paths")
        contents = dict(zip(paths, contents))
    if not isinstance(contents, dict) or set(contents) != set(paths):
        raise ValueError("files.seed_trash content must map every path")
    for path in paths:
        context.backend.install_file(path, _content_bytes(contents[path]), mode=0o640)
    command = shlex.join(["gio", "trash", "--", *paths])
    _shell(context, command)
    if str(args.get("location") or "trash:///") == "trash:///":
        context.backend.open_application(["nautilus", "trash:///"], contains=["nautilus"], timeout=60)
    public = _remember(context, "trash", {"kind": "trash", "paths": paths,
                                                   "location": args.get("location") or "trash:///"})
    return {**public, "paths": paths, "location": args.get("location") or "trash:///"}


def files_trash_readback(context, args, handles):
    return {"type": "query", "name": "files.trash_state",
            "args": {"handle": handles["handle"]}}


def files_trash_established(context, args, handles):
    contents = args["content"]
    if isinstance(contents, list):
        contents = dict(zip(handles["paths"], contents))
    expected = [{"original_path": path,
                 "sha256": _sha256(_content_bytes(contents[path]))}
                for path in sorted(handles["paths"])]
    return {"expected": expected, "comparator": "trash_contains", "options": {}}


def files_trash_writes(context, args, handles):
    rows = []
    for path in handles["paths"]:
        rows.append({"resource": {"kind": "file", "path": path}, "fields": ["*"]})
        rows.append({"resource": {"kind": "trash", "original_path": path}, "fields": ["*"]})
    return rows


def files_trash_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    record = _record(context, args["handle"])
    entries = _json_shell(context, _TRASH_STATE, json.dumps(record["paths"]), display=False)
    originals = {path: file_entry(context, {"path": path}) for path in record["paths"]}
    visible = _visible_application_state(context, "files", "Trash")
    return {"location": record["location"], "originals": originals,
            "entries": entries, "visible": visible}


# ---------------------------------------------------------------------------
# E7: establish a native Calc undo entry through ordinary editing controls.
# ---------------------------------------------------------------------------


_CALC_SELECT = r'''
import json,pathlib,sys,time,urllib.parse
import uno
path=pathlib.Path(sys.argv[1]).resolve();port=int(sys.argv[2]);sheet_name=sys.argv[3];cell=sys.argv[4]
local=uno.getComponentContext();resolver=local.ServiceManager.createInstanceWithContext('com.sun.star.bridge.UnoUrlResolver',local)
last=None
for _ in range(120):
 try:ctx=resolver.resolve(f'uno:socket,host=127.0.0.1,port={port};urp;StarOffice.ComponentContext');break
 except Exception as exc:last=exc;time.sleep(.1)
else:raise RuntimeError(f'Calc listener is unreachable: {last}')
desktop=ctx.ServiceManager.createInstanceWithContext('com.sun.star.frame.Desktop',ctx);items=desktop.getComponents().createEnumeration();matches=[]
while items.hasMoreElements():
 doc=items.nextElement()
 if doc.supportsService('com.sun.star.sheet.SpreadsheetDocument'):
  opened=pathlib.Path(urllib.parse.unquote(urllib.parse.urlparse(doc.getURL()).path)).resolve()
  if opened==path:matches.append(doc)
if len(matches)!=1:raise RuntimeError(f'expected one Calc document, found {len(matches)}')
doc=matches[0];sheet=doc.getSheets().getByName(sheet_name);controller=doc.getCurrentController();controller.setActiveSheet(sheet)
if cell:controller.select(sheet.getCellRangeByName(cell))
print(json.dumps({'path':str(path),'sheet':sheet_name,'cell':cell}))
'''


_CALC_STATE = r'''
import json,pathlib,sys,time,urllib.parse
import uno
path=pathlib.Path(sys.argv[1]).resolve();port=int(sys.argv[2]);cells=json.loads(sys.argv[3])
local=uno.getComponentContext();resolver=local.ServiceManager.createInstanceWithContext('com.sun.star.bridge.UnoUrlResolver',local)
last=None
for _ in range(120):
 try:ctx=resolver.resolve(f'uno:socket,host=127.0.0.1,port={port};urp;StarOffice.ComponentContext');break
 except Exception as exc:last=exc;time.sleep(.1)
else:raise RuntimeError(f'Calc listener is unreachable: {last}')
desktop=ctx.ServiceManager.createInstanceWithContext('com.sun.star.frame.Desktop',ctx);items=desktop.getComponents().createEnumeration();matches=[]
while items.hasMoreElements():
 doc=items.nextElement()
 if doc.supportsService('com.sun.star.sheet.SpreadsheetDocument'):
  opened=pathlib.Path(urllib.parse.unquote(urllib.parse.urlparse(doc.getURL()).path)).resolve()
  if opened==path:matches.append(doc)
if len(matches)!=1:raise RuntimeError(f'expected one Calc document, found {len(matches)}')
doc=matches[0];sheets=doc.getSheets();names=list(sheets.getElementNames());values={}
for item in cells:
 sheet=sheets.getByName(item['sheet']);cell=sheet.getCellRangeByName(item['cell'])
 values[item['sheet']+'!'+item['cell']]={'string':cell.getString(),'value':cell.getValue(),'formula':cell.getFormula()}
manager=doc.getUndoManager();titles=list(manager.getAllUndoActionTitles())
print(json.dumps({'path':str(path),'sheets':names,'cells':values,'modified':bool(doc.isModified()),
                  'undo_titles':titles,'undo_count':len(titles)}))
'''


def application_seed_undo(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    application = str(args["application"])
    if application != "calc":
        raise ValueError(f"application.seed_undo has no readable native-history adapter for {application!r}")
    obj = args["object"] if isinstance(args["object"], dict) else {"path": args["object"]}
    path = obj["path"]
    config = (context.values.get("service_adapters") or {}).get("calc") or {}
    port = int(obj.get("port") or config.get("port") or 22652)
    _shell(context, "nohup libreoffice --headless --nodefault " + shlex.quote(
        f"--accept=socket,host=127.0.0.1,port={port};urp;StarOffice.ServiceManager")
        + " </dev/null >/dev/null 2>&1 &")
    probes: list[dict[str, str]] = []
    for operation in args.get("operations") or []:
        kind = operation.get("type")
        if kind == "set_cell":
            sheet, cell = operation["sheet"], operation["cell"]
            _json_shell(context, _CALC_SELECT, path, port, sheet, cell, display=False, timeout=60)
            text = str(operation.get("text", operation.get("value", "")))
            context.backend.desktop.run_gui(
                context.backend.server,
                f"pyautogui.write({text!r}, interval=0.02); pyautogui.press('enter'); pyautogui.sleep(2)")
            probes.append({"sheet": sheet, "cell": cell})
        elif kind == "delete_sheet":
            sheet = operation["sheet"]
            _json_shell(context, _CALC_SELECT, path, port, sheet, "", display=False, timeout=60)
            context.backend.desktop.run_gui(
                context.backend.server,
                "pyautogui.hotkey('alt','s'); pyautogui.sleep(1); pyautogui.press('d'); "
                "pyautogui.sleep(2); pyautogui.press('enter'); pyautogui.sleep(3)")
        else:
            raise ValueError(f"unsupported Calc undo operation {kind!r}")
    public = _remember(context, "undo", {"kind": "undo", "application": application,
                                                 "path": path, "port": port, "cells": probes,
                                                 "operations": copy.deepcopy(args.get("operations") or [])})
    return {**public, "application": application, "object": path,
            "operation_count": len(args.get("operations") or [])}


def application_undo_readback(context, args, handles):
    return {"type": "query", "name": "application.undo_state",
            "args": {"handle": handles["handle"]}}


def application_undo_established(context, args, handles):
    return {"expected": {"minimum_undo_count": len(args.get("operations") or [])},
            "comparator": "undo_available", "options": {}}


def application_undo_writes(context, args, handles):
    fields = []
    for operation in args.get("operations") or []:
        if operation.get("type") == "set_cell":
            fields.append("/cells/" + _escape_pointer(operation["sheet"] + "!" + operation["cell"]))
        elif operation.get("type") == "delete_sheet":
            fields.append("/sheets/" + _escape_pointer(operation["sheet"]))
    fields += ["/undo_titles", "/undo_count", "/modified"]
    return [{"resource": {"kind": "application_buffer", "application": "calc",
                           "object": str(args["object"]["path"] if isinstance(args["object"], dict)
                                         else args["object"])}, "fields": fields}]


def application_undo_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    record = _record(context, args["handle"])
    return _json_shell(context, _CALC_STATE, record["path"], record["port"],
                       json.dumps(record["cells"]), display=False, timeout=60)


# ---------------------------------------------------------------------------
# E8: patch named business objects through each service's normal data API.
# ---------------------------------------------------------------------------


def _object_rows(value: Any) -> list[dict[str, Any]]:
    rows = value if isinstance(value, list) else [value]
    if not rows or any(not isinstance(row, dict) for row in rows):
        raise TypeError("objects must be an object or a non-empty list of objects")
    return copy.deepcopy(rows)


def _object_patch(args: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    value = row.get("patch", args.get("patch") or {})
    if not isinstance(value, dict):
        raise TypeError("service object patch must be an object")
    return copy.deepcopy(value)


def _gitea_object_locator(context: RuntimeContext, config: dict[str, Any],
                           row: dict[str, Any]) -> tuple[str, int]:
    catalog = (context.values.get("catalog_gitea") or {}).get("issues") or {}
    resolved = catalog.get(str(row.get("id"))) or {}
    repo = str(row.get("repo") or resolved.get("repository") or config.get("repo") or "")
    number_value = row.get("number") or resolved.get("number")
    if not repo or number_value is None:
        raise ValueError("Gitea issue patch needs a repository and issue number or seeded id")
    return repo, int(number_value)


def _patch_gitea_objects(context: RuntimeContext, config: dict[str, Any], rows: list[dict[str, Any]],
                          patch: dict[str, Any], actor: str | None) -> list[dict[str, Any]]:
    handles = []
    allowed = {"title", "body", "assignee", "assignees", "state", "milestone", "labels"}
    for row in rows:
        if row.get("kind", "issue") != "issue":
            raise ValueError("Gitea only exposes issue business objects; saved view/filter is not native")
        body = _object_patch({"patch": patch}, row)
        unknown = set(body) - allowed
        if unknown:
            raise ValueError(f"unsupported Gitea issue fields: {sorted(unknown)}")
        repo, number = _gitea_object_locator(context, config, row)
        reply = _gitea_call(context, config, "PATCH", f"/repos/{repo}/issues/{number}", body,
                            actor=actor)
        if reply["status"] != 201 and reply["status"] != 200:
            raise RuntimeError(f"Gitea issue patch failed: {reply}")
        handles.append({"kind": "issue", "repo": repo, "number": number,
                        "fields": _patch_pointers(body), "expected": body})
    return handles


def _patch_notepath_objects(context: RuntimeContext, config: dict[str, Any], rows: list[dict[str, Any]],
                             patch: dict[str, Any], actor: str | None) -> list[dict[str, Any]]:
    del actor
    handles = []
    for row in rows:
        if row.get("kind", "page") != "page":
            raise ValueError("NotePath adapter accepts only page objects")
        body = _object_patch({"patch": patch}, row)
        if not set(body) <= {"body", "tree"}:
            raise ValueError("NotePath page patch accepts only body or tree")
        page_id = str(row["id"])
        if config.get("kind") == "catalog_notepath":
            if set(body) != {"body"} or not isinstance(body["body"], list):
                raise ValueError("catalogue NotePath page body must be a string list")
            reply = _guest_service_call(context, config, "PATCH", f"/api/pages/{page_id}",
                                        body=body, headers={"Authorization":
                                                           "Bearer " + config["api_token"]})
        else:
            headers = {"Authorization": "Bearer " + config["integration_token"]}
            payload = ({"markdown": body["body"]} if "body" in body
                       else {"canonical_tree": body["tree"]})
            reply = _guest_service_call(context, config, "PATCH", f"/v1/pages/{page_id}/markdown",
                                        body=payload, headers=headers)
        if reply["status"] != 200:
            raise RuntimeError(f"NotePath page patch failed: {reply}")
        handles.append({"kind": "page", "id": page_id, "fields": _patch_pointers(body),
                        "expected": body})
    return handles


def _patch_melodybox_objects(context: RuntimeContext, config: dict[str, Any],
                              rows: list[dict[str, Any]], patch: dict[str, Any],
                              actor: str | None) -> list[dict[str, Any]]:
    del actor
    catalog = config.get("kind") == "catalog_melodybox"
    headers = ({"Authorization": "Bearer " + config["api_token"]} if catalog else
               {"Authorization": "Bearer " + config["developer_token"],
                "Music-User-Token": config["music_user_token"]})
    handles = []
    for row in rows:
        if row.get("kind") != "playlist_membership":
            raise ValueError("MelodyBox adapter accepts playlist_membership objects")
        body = _object_patch({"patch": patch}, row)
        if not set(body) <= {"add", "remove"}:
            raise ValueError("MelodyBox membership patch accepts add/remove")
        playlist = str(row["playlist_id"])
        path = "/v1/me/library/playlists/" + urllib.parse.quote(playlist, safe="") + "/tracks"
        additions = [str(value) for value in body.get("add") or []]
        removals = [str(value) for value in body.get("remove") or []]
        if catalog:
            raw_additions = body.get("add") or []
            if any(not isinstance(value, dict) for value in raw_additions):
                raise ValueError("catalogue MelodyBox additions must be membership objects")
            additions = [str(value["id"]) for value in raw_additions]
            path = "/api/playlists/" + urllib.parse.quote(playlist, safe="") + "/memberships"
        else:
            raw_additions = [{"id": item, "type": "library-songs"} for item in additions]
            path = "/v1/me/library/playlists/" + urllib.parse.quote(playlist, safe="") + "/tracks"
        if raw_additions:
            reply = _guest_service_call(
                context, config, "POST", path,
                body={"data": raw_additions},
                headers=headers)
            if reply["status"] not in {200, 201, 204}:
                raise RuntimeError(f"MelodyBox add-membership failed: {reply}")
        if removals:
            reply = _guest_service_call(
                context, config, "DELETE", path,
                body=({"ids": removals} if catalog else
                      {"data": [{"id": item, "type": "library-songs"} for item in removals]}),
                headers=headers)
            if reply["status"] not in {200, 204}:
                raise RuntimeError(f"MelodyBox remove-membership failed: {reply}")
        handles.append({"kind": "playlist_membership", "playlist_id": playlist,
                        "fields": ["/memberships"], "add": additions, "remove": removals,
                        "expected": {"add": additions, "remove": removals}})
    return handles


def _patch_quote_objects(context: RuntimeContext, config: dict[str, Any], rows: list[dict[str, Any]],
                          patch: dict[str, Any], actor: str | None) -> list[dict[str, Any]]:
    del actor
    if config.get("kind") == "catalog_webapp":
        handles = []
        for row in rows:
            if row.get("kind", "quote") != "quote":
                raise ValueError("quote webapp adapter accepts quote objects")
            body = _object_patch({"patch": patch}, row)
            if not set(body) <= {"discount_percent", "row_id", "quantity", "export_mode"}:
                raise ValueError("catalogue quote patch has unsupported fields")
            quote_id = str(row["id"])
            reply = _guest_service_call(
                context, config, "PATCH", f"/api/quotes/{quote_id}", body=body,
                headers={"Authorization": "Bearer " + config["api_token"]})
            if reply["status"] != 200:
                raise RuntimeError(f"quote webapp patch failed: {reply}")
            handles.append({"kind": "quote", "id": quote_id,
                            "fields": _patch_pointers(body), "expected": body})
        return handles
    if config.get("kind") != "quote_webapp":
        raise ValueError("webapp object adapter requires a quote workspace")
    state = _guest_service_call(
        context, config, "GET", "/__admin/state",
        headers={"X-Quote-Admin": config["admin_token"]})
    if state["status"] != 200 or not isinstance(state["body"], dict):
        raise RuntimeError(f"quote webapp state read failed: {state}")
    changed = copy.deepcopy(state["body"])
    handles = []
    for row in rows:
        if row.get("kind", "quote") != "quote":
            raise ValueError("quote webapp adapter accepts quote objects")
        body = _object_patch({"patch": patch}, row)
        if not set(body) <= {"export_mode", "draft"}:
            raise ValueError("quote patch accepts export_mode and draft")
        quote_id = str(row["id"])
        current = (changed.get("quotes") or {}).get(quote_id)
        if not isinstance(current, dict):
            raise TypeError(f"quote {quote_id!r} does not exist")
        changed["quotes"][quote_id] = _merge_patch(current, body)
        handles.append({"kind": "quote", "id": quote_id, "fields": _patch_pointers(body),
                        "expected": body})
    reply = _guest_service_call(
        context, config, "POST", "/__admin/replace", body=changed,
        headers={"X-Quote-Admin": config["admin_token"]})
    if reply["status"] != 200:
        raise RuntimeError(f"quote webapp patch failed: {reply}")
    return handles


def service_patch_objects(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    application = str(args["application"])
    config = _service_config(context, application)
    rows, patch = _object_rows(args["objects"]), copy.deepcopy(args.get("patch") or {})
    actor = args.get("actor")
    adapters = {
        "gitea": _patch_gitea_objects,
        "notepath": _patch_notepath_objects,
        "melodybox": _patch_melodybox_objects,
        "webapp": _patch_quote_objects,
    }
    try:
        targets = adapters[application](context, config, rows, patch, actor)
    except KeyError as exc:
        raise ValueError(f"service.patch_objects has no {application!r} adapter") from exc
    public = _remember(context, "objects", {
        "kind": "objects", "application": application, "objects": targets,
    })
    return {**public, "application": application, "objects": targets}


def service_patch_readback(context, args, handles):
    return {"type": "query", "name": "service.objects_state",
            "args": {"handle": handles["handle"]}}


def service_patch_established(context, args, handles):
    return {"expected": {"objects": handles["objects"]},
            "comparator": "service_objects_established", "options": {}}


def service_patch_writes(context, args, handles):
    application = str(args["application"])
    rows = []
    for obj in handles["objects"]:
        if application == "gitea":
            identity = f"{obj['repo']}/issues/{obj['number']}"
        elif application == "melodybox":
            identity = obj["playlist_id"]
        else:
            identity = obj["id"]
        fields = list(obj["fields"])
        if application == "gitea":
            fields.append("/updated_at")
        elif application == "notepath":
            fields.append("/revision")
        elif application == "webapp" and any(
                field in {"/discount_percent", "/row_id", "/quantity"} for field in fields):
            fields.append("/totals")
        rows.append({"resource": {"kind": "service_object", "application": application,
                                   "object": identity}, "fields": fields})
    return rows


def _read_gitea_object(context: RuntimeContext, config: dict[str, Any], obj: dict[str, Any]) -> Any:
    reply = _gitea_call(context, config, "GET", f"/repos/{obj['repo']}/issues/{obj['number']}")
    return reply.get("body") if reply.get("status") == 200 else None


def _read_notepath_object(context: RuntimeContext, config: dict[str, Any], obj: dict[str, Any]) -> Any:
    if config.get("kind") == "catalog_notepath":
        reply = _guest_service_call(
            context, config, "GET", "/__manage/state",
            headers={"Authorization": "Bearer " + config["management_token"]})
        if reply.get("status") != 200:
            return None
        return next((row for row in reply["body"].get("pages") or []
                     if str(row.get("id")) == obj["id"]), None)
    headers = {"Authorization": "Bearer " + config["integration_token"]}
    page = _guest_service_call(context, config, "GET", f"/v1/pages/{obj['id']}", headers=headers)
    body = _guest_service_call(context, config, "GET", f"/v1/pages/{obj['id']}/markdown",
                               headers=headers)
    if page.get("status") != 200 or body.get("status") != 200:
        return None
    return {**page["body"], "body": body["body"].get("markdown"),
            "tree": body["body"].get("canonical_tree")}


def _read_melodybox_object(context: RuntimeContext, config: dict[str, Any], obj: dict[str, Any]) -> Any:
    if config.get("kind") == "catalog_melodybox":
        reply = _guest_service_call(
            context, config, "GET",
            "/api/playlists/" + urllib.parse.quote(obj["playlist_id"], safe="") + "/memberships",
            headers={"Authorization": "Bearer " + config["api_token"]})
        return ({"playlist_id": obj["playlist_id"], "memberships": reply["body"].get("data")}
                if reply.get("status") == 200 else None)
    headers = {"Authorization": "Bearer " + config["developer_token"],
               "Music-User-Token": config["music_user_token"]}
    path = ("/v1/me/library/playlists/" + urllib.parse.quote(obj["playlist_id"], safe="")
            + "/tracks?limit=100")
    reply = _guest_service_call(context, config, "GET", path, headers=headers)
    if reply.get("status") != 200:
        return None
    return {"playlist_id": obj["playlist_id"], "memberships": reply["body"].get("data")}


def _read_quote_object(context: RuntimeContext, config: dict[str, Any], obj: dict[str, Any]) -> Any:
    if config.get("kind") == "catalog_webapp":
        reply = _guest_service_call(
            context, config, "GET", f"/api/quotes/{obj['id']}",
            headers={"Authorization": "Bearer " + config["api_token"]})
        return reply.get("body") if reply.get("status") == 200 else None
    reply = _guest_service_call(
        context, config, "GET", "/__admin/state",
        headers={"X-Quote-Admin": config["admin_token"]})
    if reply.get("status") != 200:
        return None
    return (reply.get("body", {}).get("quotes") or {}).get(obj["id"])


def service_objects_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    record = _record(context, args["handle"])
    application = record["application"]
    config = _service_config(context, application)
    readers = {
        "gitea": _read_gitea_object,
        "notepath": _read_notepath_object,
        "melodybox": _read_melodybox_object,
        "webapp": _read_quote_object,
    }
    values = []
    for obj in record["objects"]:
        values.append({"identity": copy.deepcopy(obj),
                       "state": readers[application](context, config, obj)})
    return {"application": application, "objects": values}


# ---------------------------------------------------------------------------
# B1: deterministic background work on an already occupied workstation.
# ---------------------------------------------------------------------------


_BACKGROUND_TITLES = [
    "Garden watering notes", "Weekend grocery list", "Book club notes",
    "Bike maintenance checklist", "Dinner planning notes", "Packing checklist",
]
_BACKGROUND_PAGES = [
    ("Train times", "Check the return train after dinner."),
    ("Recipe notes", "Roast the vegetables before adding the herbs."),
    ("Museum hours", "The west entrance closes thirty minutes early."),
    ("Reading list", "Borrow the field guide and the short story collection."),
    ("Household calendar", "The repair visit is scheduled for Thursday."),
]
_DOWNLOAD_NAMES = [
    "garden-map.pdf", "train-ticket.pdf", "museum-guide.pdf", "recipe-photo.jpg",
    "packing-list.txt", "warranty-scan.pdf", "weekend-map.png", "book-list.txt",
]
_RECENT_NAMES = [
    "tea-notes.txt", "bike-checklist.txt", "reading-list.txt", "meal-plan.txt",
    "museum-plan.txt", "garden-jobs.txt", "packing-notes.txt", "household-list.txt",
]
_NOTIFICATIONS = [
    ("Calendar", "Dentist appointment tomorrow at 10:30"),
    ("Weather", "Light rain is expected this evening"),
    ("Downloads", "The museum guide has finished downloading"),
    ("Reminders", "Water the balcony plants"),
    ("Calendar", "Book club starts at 19:00"),
]
_BACKGROUND_ACCOUNTS = [
    ("Avery Chen", "avery.chen@example.test"),
    ("Morgan Diaz", "morgan.diaz@example.test"),
    ("Sam Patel", "sam.patel@example.test"),
]


def _occupied_strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [item for value_item in value for item in _occupied_strings(value_item)]
    if isinstance(value, dict):
        return [item for value_item in value.values() for item in _occupied_strings(value_item)]
    return []


def _background_plan(seed: int, occupied: Any) -> dict[str, Any]:
    rng = random.Random(int(seed))
    blocked = {value.casefold() for value in _occupied_strings(occupied)}
    token = hashlib.sha256(str(int(seed)).encode()).hexdigest()[:10]

    def usable(value: str) -> bool:
        candidate = value.casefold()
        return all(candidate not in item and item not in candidate for item in blocked if item)

    titles = [value for value in _BACKGROUND_TITLES if usable(value)]
    pages = [value for value in _BACKGROUND_PAGES if usable(value[0])]
    downloads = [value for value in _DOWNLOAD_NAMES if usable(value)]
    recents = [value for value in _RECENT_NAMES if usable(value)]
    accounts = [value for value in _BACKGROUND_ACCOUNTS
                if usable(value[0]) and usable(value[1])]
    if not all((titles, pages, downloads, recents, accounts)):
        raise ValueError("occupied excludes the complete background resource pool")
    rng.shuffle(titles); rng.shuffle(pages); rng.shuffle(downloads); rng.shuffle(recents)
    rng.shuffle(accounts)
    window_count = rng.randint(4, 5)
    tab_count = rng.randint(2, 4)
    notification_count = rng.randint(2, 5)
    download_count = rng.randint(3, min(6, len(downloads)))
    recent_count = rng.randint(4, min(8, len(recents)))
    root = f"/home/user/.local/share/shellorscreen-background/{token}"
    web_port = 8900 + int(seed) % 97
    document_name = titles[0]
    document_path = f"/home/user/Documents/{document_name.replace(' ', '-')}-{token}.txt"
    saved_text = f"{document_name}\n\n- Review this list next weekend.\n"
    buffer_text = saved_text + "- Ask Sam whether the afternoon still works.\n"
    page_rows = []
    for index, (title, body) in enumerate(pages[:tab_count], 1):
        is_form = index == tab_count and seed % 2 == 0
        path = f"{root}/web/{index:02d}-{token}.html"
        page_rows.append({"title": f"{title} {token}", "body": body, "path": path,
                          "url": f"http://127.0.0.1:{web_port}/web/{index:02d}-{token}.html",
                          "form": is_form,
                          "input": f"Call Alex after {10 + seed % 8}:00" if is_form else None})
    download_rows = [{"path": f"/home/user/Downloads/{name.rsplit('.', 1)[0]}-{token}."
                              f"{name.rsplit('.', 1)[1]}",
                      "content": f"Background download {index + 1} for {token}\n"}
                     for index, name in enumerate(downloads[:download_count])]
    recent_rows = [{"path": f"{root}/recent/{name}",
                    "content": f"Background recent file {index + 1} for {token}\n"}
                   for index, name in enumerate(recents[:recent_count])]
    notifications = [{"message_id": f"background-{token}-{index + 1}@acme.dev",
                      "subject": summary + " " + token,
                      "body": f"{body} [{token}]"}
                     for index, (summary, body) in enumerate(_NOTIFICATIONS[:notification_count])]
    return {
        "seed": int(seed), "token": token, "root": root, "web_port": web_port,
        "window_count": window_count,
        "pages": page_rows, "document": {"title": document_name, "path": document_path,
                                            "saved_text": saved_text, "buffer_text": buffer_text},
        "account": {"name": accounts[0][0], "email": accounts[0][1]},
        "draft": {"account": f"{accounts[0][0]} <{accounts[0][1]}>",
                  "to": "alex@example.test",
                  "subject": f"Weekend plan {token}",
                  "body": "I started checking the plan and still need to confirm the time."},
        "notifications": notifications, "downloads": download_rows, "recent": recent_rows,
    }


def _active_window(context: RuntimeContext) -> str | None:
    text = context.backend.display_shell("xprop -root _NET_ACTIVE_WINDOW", timeout=30)
    match = re.search(r"#\s+(0x[0-9a-f]+)", text, re.IGNORECASE)
    return match.group(1).lower() if match else None


def _html_page(page: dict[str, Any]) -> bytes:
    field = ('<label for="note">Personal note</label><input id="note" autofocus '
             'aria-label="Personal note" value="">' if page["form"] else "")
    return ("<!doctype html><meta charset=utf-8><title>" + page["title"] + "</title>"
            "<main><h1>" + page["title"] + "</h1><p>" + page["body"] + "</p>" + field
            + "</main>").encode("utf-8")


def _wait_window(context: RuntimeContext, marker: str, timeout: float = 60) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        lines = context.backend.display_shell("wmctrl -lx", timeout=30)
        match = next((line for line in lines.splitlines() if marker.casefold() in line.casefold()), None)
        if match:
            return match.split()[0]
        time.sleep(1)
    raise RuntimeError(f"background window did not appear: {marker}")


def _click_accessible_contains(context: RuntimeContext, role: str, marker: str,
                               timeout: float = 30) -> None:
    from shellorscreen.scenes import accessibility_tree
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        root = context.backend.env.a11y(context.backend.server, retries=1,
                                        backoff=(0.25,), timeout=15)
        matches = [node for node in root.iter()
                   if accessibility_tree.local_name(node.tag) == role
                   and marker in (node.attrib.get("name") or "")
                   and accessibility_tree.visible(node)
                   and accessibility_tree.center(node) is not None]
        if len(matches) == 1:
            x, y = accessibility_tree.center(matches[0])
            context.backend.desktop.run_gui(
                context.backend.server, f"pyautogui.click({x},{y}); pyautogui.sleep(1)")
            return
        time.sleep(0.5)
    raise RuntimeError(f"accessible object not unique: {role} containing {marker!r}")


def _window_ids(context: RuntimeContext, class_marker: str) -> set[str]:
    return {line.split()[0].lower()
            for line in context.backend.display_shell("wmctrl -lx", timeout=30).splitlines()
            if class_marker.casefold() in line.casefold()}


def _wait_new_window(context: RuntimeContext, class_marker: str, before: set[str],
                     timeout: float = 90) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = _window_ids(context, class_marker) - before
        if len(found) == 1:
            return next(iter(found))
        time.sleep(1)
    raise RuntimeError(f"one new {class_marker} window did not appear")


def _fill_background_compose(context: RuntimeContext, window_id: str,
                             draft: dict[str, Any]) -> None:
    from shellorscreen.scenes import accessibility_tree
    from shellorscreen.scenes import thunderbird

    context.backend.display_shell(shlex.join(["wmctrl", "-ia", window_id]), timeout=30)
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        root = context.backend.env.a11y(context.backend.server, retries=1,
                                        backoff=(0.25,), timeout=15)
        frame, count = thunderbird._compose_frame(root)
        if frame is None or count != 1:
            time.sleep(0.5)
            continue
        visible = [node for node in frame.iter() if accessibility_tree.visible(node)]
        entries = [node for node in visible
                   if accessibility_tree.local_name(node.tag) == "entry"]
        subject = [node for node in entries
                   if (node.attrib.get("name") or "").casefold() in {"subject", "subject:"}]
        recipients = [node for node in entries
                      if (node.attrib.get("name") or "").casefold() in {"to", "to:"}]
        body = thunderbird._compose_body_node(frame)
        if len(subject) == len(recipients) == 1 and body is not None:
            points = [accessibility_tree.center(recipients[0]),
                      accessibility_tree.center(subject[0]), accessibility_tree.center(body)]
            if all(points):
                break
        time.sleep(0.5)
    else:
        raise RuntimeError("background Thunderbird compose fields did not become accessible")
    to_point, subject_point, body_point = points
    code = (
        f"pyautogui.click({to_point[0]},{to_point[1]}); pyautogui.write({draft['to']!r}); "
        "pyautogui.press('enter'); pyautogui.sleep(.5); "
        f"pyautogui.click({subject_point[0]},{subject_point[1]}); "
        f"pyautogui.write({draft['subject']!r}); "
        f"pyautogui.click({body_point[0]},{body_point[1]}); "
        f"pyautogui.write({draft['body']!r}, interval=.02); pyautogui.sleep(2)")
    context.backend.desktop.run_gui(context.backend.server, code)


def _seed_background_mail(context: RuntimeContext, plan: dict[str, Any]) -> dict[str, Any]:
    from shellorscreen.scenes import save_draft
    from shellorscreen.scenes import thunderbird_seed

    account, draft = plan["account"], plan["draft"]
    profile = f"/home/user/.thunderbird/sos-background-{plan['token']}"
    inbox_path = profile + "/Mail/mail.acme.dev/Inbox"
    drafts_path = profile + "/Mail/Local Folders/Drafts"
    _shell(context, "mkdir -p -- " + shlex.quote(profile + "/Mail/mail.acme.dev") + " "
           + shlex.quote(profile + "/Mail/Local Folders"))
    prefs = thunderbird_seed.merged_prefs("") + "".join([
        f'user_pref("mail.identity.id1.fullName", {json.dumps(account["name"])});\n',
        f'user_pref("mail.identity.id1.useremail", {json.dumps(account["email"])});\n',
        f'user_pref("mail.server.server2.name", {json.dumps(account["email"])});\n',
        'user_pref("mailnews.start_page.enabled", false);\n',
        'user_pref("app.donation.eoy.version.viewed", 4);\n',
    ])
    context.backend.install_file(profile + "/prefs.js", prefs.encode("utf-8"), mode=0o600)
    start = datetime(2026, 10, 19, 2, 0, tzinfo=timezone.utc)
    inbox = b"".join(thunderbird_seed.mbox_message(
        sender="Alex Kim <alex@example.test>",
        to=f"{account['name']} <{account['email']}>", subject=row["subject"], body=row["body"] + "\n",
        date=start + timedelta(minutes=index), message_id=row["message_id"], unread=True)
        for index, row in enumerate(plan["notifications"]))
    context.backend.install_file(inbox_path, inbox, mode=0o600)
    for path in (drafts_path, profile + "/Mail/Local Folders/Sent",
                 profile + "/Mail/Local Folders/Unsent Messages"):
        context.backend.install_file(path, b"", mode=0o600)

    before_main = _window_ids(context, "Mail.thunderbird")
    _shell(context, "nohup env MOZ_NO_REMOTE=1 thunderbird --new-instance --profile "
           + shlex.quote(profile) + " >/tmp/sos-background-thunderbird.log 2>&1 </dev/null &")
    main_wid = _wait_new_window(context, "Mail.thunderbird", before_main)
    before_compose = _window_ids(context, "Msgcompose.thunderbird")
    context.backend.display_shell(shlex.join(["wmctrl", "-ia", main_wid]), timeout=30)
    context.backend.desktop.run_gui(
        context.backend.server, "pyautogui.hotkey('ctrl','n'); pyautogui.sleep(2)")
    compose_wid = _wait_new_window(context, "Msgcompose.thunderbird", before_compose)
    _fill_background_compose(context, compose_wid, draft)
    saved = save_draft.save_draft(context.backend.server, int(compose_wid, 16))
    saved.pop("message", None)
    return {"profile": profile, "mailbox_path": inbox_path, "drafts_path": drafts_path,
            "main_wid": main_wid, "compose_wid": compose_wid, "draft_save": saved}


def workspace_seed_background(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    if set(args) != {"seed", "occupied"}:
        raise ValueError("workspace.seed_background accepts only seed and occupied")
    plan = _background_plan(int(args["seed"]), args["occupied"])
    foreground = _active_window(context)
    for page in plan["pages"]:
        context.backend.install_file(page["path"], _html_page(page), mode=0o640)
    for row in [*plan["downloads"], *plan["recent"]]:
        context.backend.install_file(row["path"], row["content"].encode("utf-8"), mode=0o640)
    document = plan["document"]
    context.backend.install_file(document["path"], document["saved_text"].encode("utf-8"), mode=0o640)
    server_log = f"/tmp/shellorscreen-background-{plan['token']}.log"
    _shell(context, "nohup " + shlex.join([
        "python3", "-m", "http.server", str(plan["web_port"]), "--bind", "127.0.0.1",
        "--directory", plan["root"]]) + " >" + shlex.quote(server_log) + " 2>&1 </dev/null &")
    probe = _json_shell(
        context,
        "import json,sys,time,urllib.request\n"
        "url=sys.argv[1]\n"
        "for i in range(40):\n"
        " try:\n"
        "  with urllib.request.urlopen(url,timeout=1) as r:print(json.dumps({'status':r.status}));break\n"
        " except Exception:\n"
        "  if i==39:raise\n"
        "  time.sleep(.25)",
        plan["pages"][0]["url"], timeout=20)
    if probe.get("status") != 200:
        raise RuntimeError(f"background page server did not start: {probe}")

    urls = [page["url"] for page in plan["pages"]]
    context.backend.open_application(["google-chrome", "--new-window", *urls],
                                     contains=["chrome", plan["token"]], timeout=120)
    browser_wid = _wait_window(context, plan["token"])
    form = next((page for page in plan["pages"] if page["form"]), None)

    context.backend.open_application(["gedit", "--new-window", document["path"]],
                                     contains=["gedit", pathlib.PurePosixPath(document["path"]).name],
                                     timeout=90)
    document_wid = _wait_window(context, pathlib.PurePosixPath(document["path"]).name)
    context.backend.desktop.run_gui(
        context.backend.server,
        "pyautogui.hotkey('ctrl','end'); pyautogui.write('\\n- Ask Sam whether the afternoon still works.', "
        "interval=0.02); pyautogui.sleep(2)")

    mail = _seed_background_mail(context, plan)

    files_wid = None
    if plan["window_count"] >= 5:
        context.backend.open_application(["nautilus", "--new-window", "/home/user/Downloads"],
                                         contains=["nautilus", "Downloads"], timeout=60)
        files_wid = _wait_window(context, "Downloads")

    recent_paths = [row["path"] for row in plan["recent"]]
    _shell(context, "gedit " + " ".join(shlex.quote(path) for path in recent_paths)
           + " >/dev/null 2>&1")
    time.sleep(3)
    _shell(context, "gedit " + shlex.quote(document["path"]) + " >/dev/null 2>&1")
    time.sleep(2)
    if form is not None:
        _click_accessible_contains(context, "page-tab", form["title"], timeout=30)
        context.backend.desktop.run_gui(
            context.backend.server,
            f"pyautogui.hotkey('ctrl','l'); pyautogui.write({form['url']!r}, interval=0.001); "
            "pyautogui.press('enter'); pyautogui.sleep(2); "
            f"pyautogui.write({form['input']!r}, interval=0.02); "
            "pyautogui.sleep(2)")
    if foreground:
        context.backend.display_shell(shlex.join(["wmctrl", "-ia", foreground]), timeout=30)
    record = {"kind": "background", "plan": plan, "foreground": foreground,
              "mail_profile": {"profile": mail["profile"]},
              "mail_window": {"wid": mail["main_wid"]},
              "draft_window": {"compose_wid": int(mail["compose_wid"], 16)},
              "draft_save": mail["draft_save"],
              "window_ids": [browser_wid, document_wid, mail["main_wid"], mail["compose_wid"]]
                            + ([files_wid] if files_wid else []),
              "mailbox_path": mail["mailbox_path"], "drafts_path": mail["drafts_path"]}
    public = _remember(context, "background", record)
    context.values["workspace_background"] = public["handle"]
    return {**public, "seed": plan["seed"], "token": plan["token"]}


def workspace_background_readback(context, args, handles):
    return {"type": "query", "name": "workspace.background_state",
            "args": {"handle": handles["handle"]}}


def workspace_background_established(context, args, handles):
    plan = _record(context, handles["handle"])["plan"]
    expected = {
        "seed": plan["seed"], "window_count": plan["window_count"],
        "pages": [{"title": row["title"], "input": row["input"]} for row in plan["pages"]],
        "document": {key: plan["document"][key]
                     for key in ("path", "saved_text", "buffer_text")},
        "draft": copy.deepcopy(plan["draft"]),
        "notifications": copy.deepcopy(plan["notifications"]),
        "downloads": copy.deepcopy(plan["downloads"]),
        "recent": copy.deepcopy(plan["recent"]),
        "foreground": _record(context, handles["handle"])["foreground"],
    }
    return {"expected": expected,
            "comparator": "background_established", "options": {}}


def workspace_background_writes(context, args, handles):
    plan = _record(context, handles["handle"])["plan"]
    rows = [{"resource": {"kind": "file", "path": row["path"]}, "fields": ["*"]}
            for row in [*plan["downloads"], *plan["recent"], *plan["pages"]]]
    rows.append({"resource": {"kind": "file", "path": plan["document"]["path"]},
                 "fields": ["*"]})
    rows.append({"resource": {"kind": "application_buffer", "application": "gedit",
                              "object": plan["document"]["path"]}, "fields": ["*"]})
    rows.append({"resource": {"kind": "mail_draft", "application": "thunderbird",
                              "id": plan["draft"]["subject"]}, "fields": ["*"]})
    for page in plan["pages"]:
        rows.append({"resource": {"kind": "browser_tab", "application": "chromium",
                                  "object": page["url"]}, "fields": ["*"]})
    for window_id in _record(context, handles["handle"])["window_ids"]:
        rows.append({"resource": {"kind": "application_window", "id": window_id},
                     "fields": ["*"]})
    rows.append({"resource": {"kind": "recent_files", "application": "desktop"},
                 "fields": ["*"]})
    for index, _message in enumerate(plan["notifications"]):
        rows.append({"resource": {"kind": "notification", "application": "thunderbird",
                                  "id": plan["notifications"][index]["message_id"]},
                     "fields": ["*"]})
    return rows


_RECENT_STATE = r'''
import json,sys,urllib.parse
from gi.repository import Gtk
wanted=set(json.loads(sys.argv[1]));found=[]
for item in Gtk.RecentManager.get_default().get_items():
 value=urllib.parse.unquote(urllib.parse.urlsplit(item.get_uri()).path)
 if value in wanted:found.append(value)
print(json.dumps(sorted(set(found))))
'''


def workspace_background_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    handle = args.get("handle") or context.values.get("workspace_background")
    record = _record(context, handle)
    plan = record["plan"]
    visible = _visible_application_state(context, "", plan["token"])
    window_lines = context.backend.display_shell("wmctrl -lx", timeout=30).splitlines()
    wanted_windows = {value.lower() for value in record["window_ids"]}
    windows = [line for line in window_lines if line.split()[0].lower() in wanted_windows]
    document_state = _visible_application_state(
        context, "gedit", pathlib.PurePosixPath(plan["document"]["path"]).name)
    draft_state = _visible_application_state(context, "thunderbird", plan["draft"]["subject"])
    saved_drafts = _mailbox_messages(context, record["drafts_path"])
    saved_draft = next((row for row in saved_drafts
                        if row.get("subject") == plan["draft"]["subject"]), None)
    pages = [{"title": page["title"], "url": page["url"],
              "visible_strings": [value for value in visible["strings"]
                                  if page["title"].casefold() in value.casefold()
                                  or (page["input"] and page["input"] in value)]}
             for page in plan["pages"]]
    downloads = [{"path": row["path"], "state": file_entry(context, {"path": row["path"]})}
                 for row in plan["downloads"]]
    recent = [{"path": row["path"], "state": file_entry(context, {"path": row["path"]})}
              for row in plan["recent"]]
    recent_list = _json_shell(context, _RECENT_STATE,
                              json.dumps([row["path"] for row in plan["recent"]]), display=False)
    mailbox_rows = _mailbox_messages(context, record["mailbox_path"])
    notifications = []
    for row in plan["notifications"]:
        matches = [value for value in mailbox_rows
                   if value.get("message_id") == row["message_id"]]
        texts = [value for value in visible["strings"]
                 if row["subject"].casefold() in value.casefold() or row["body"] in value]
        notifications.append({"id": row["message_id"], "messages": matches,
                              "visible_strings": texts})
    return {
        "seed": plan["seed"], "token": plan["token"], "foreground_before": record["foreground"],
        "foreground_after": _active_window(context), "windows": windows, "pages": pages,
        "document": {"path": plan["document"]["path"],
                     "file": file_entry(context, {"path": plan["document"]["path"]}),
                     "visible": document_state},
        "draft": {"subject": plan["draft"]["subject"],
                  "saved": saved_draft,
                  "compose_open": any(int(line.split()[0], 16)
                                      == int(record["draft_window"]["compose_wid"])
                                      for line in window_lines),
                  "visible": draft_state},
        "form": next((page for page in pages if next(
            (source["form"] for source in plan["pages"] if source["title"] == page["title"]), False)), None),
        "notifications": notifications, "downloads": downloads, "recent_files": recent,
        "recent_list": recent_list,
    }


def common_storage_resources(context: RuntimeContext) -> dict[str, Any]:
    """Project live common-behaviour state into workstation.user_storage."""
    resources: dict[str, Any] = {}
    thunderbird_config = (context.values.get("service_adapters") or {}).get("thunderbird") or {}
    mailbox_path = thunderbird_config.get("mailbox_path")
    if isinstance(mailbox_path, str):
        for row in _mailbox_messages(context, mailbox_path):
            resources["message:thunderbird:" + row["message_id"]] = {
                "kind": "message", "application": "thunderbird", "id": row["message_id"],
                "state": row,
            }
    profile_path = thunderbird_config.get("profile_path")
    if isinstance(profile_path, str):
        outbox_path = thunderbird_config.get("outbox_path") or (
            profile_path.rstrip("/") + "/Mail/Local Folders/Unsent Messages")
        sent_path = profile_path.rstrip("/") + "/Mail/Local Folders/Sent"
        outbox_rows = _mailbox_messages(context, outbox_path)
        sent_rows = _mailbox_messages(context, sent_path)
        resources["sync_queue:thunderbird:outbox"] = {
            "kind": "sync_queue", "application": "thunderbird", "queue": "outbox",
            "state": {"items": {row["message_id"]: row for row in outbox_rows},
                      "sent_ids": sorted(row["message_id"] for row in sent_rows)},
        }
    declared_actions = [*context.task.get("config", [])]
    declared_actions += [action for event in context.task.get("mid_episode_events") or []
                         for action in event.get("actions") or []]
    if any((action.get("parameters") or {}).get("name") == "files.seed_trash"
           for action in declared_actions):
        for entry in _json_shell(context, _TRASH_STATE, "[]", display=False):
            resources["trash:" + entry["original_path"]] = {
                "kind": "trash", "original_path": entry["original_path"], "state": entry,
            }
    seen_service_objects: set[tuple[str, str]] = set()
    for action in declared_actions:
        parameters = action.get("parameters") or {}
        name = parameters.get("name")
        if name not in {"service.advance_revision", "service.patch_objects"}:
            continue
        args = resolve(parameters.get("args") or {}, context)
        application = str(args["application"])
        config = _service_config(context, application)
        if name == "service.advance_revision":
            object_id = str(args["object"])
            key = (application, object_id)
            if key in seen_service_objects:
                continue
            seen_service_objects.add(key)
            reply = _guest_service_call(
                context, config, "GET", "/_admin/state",
                headers={"X-FormDesk-Admin": config["admin_token"]})
            body = reply.get("body") if reply.get("status") == 200 else None
            state = (body.get("forms") or {}).get(object_id) if isinstance(body, dict) else None
            resources[f"service_object:{application}:{object_id}"] = {
                "kind": "service_object", "application": application, "object": object_id,
                "state": {**(state or {}), "revision": body.get("revision") if body else None},
            }
            continue
        for obj in _object_rows(args["objects"]):
            if application == "gitea":
                repo, number = _gitea_object_locator(context, config, obj)
                target = {"kind": "issue", "repo": repo, "number": number}
                object_id = f"{target['repo']}/issues/{target['number']}"
                state = _read_gitea_object(context, config, target)
            elif application == "notepath":
                target = {"kind": "page", "id": str(obj["id"])}
                object_id = target["id"]
                state = _read_notepath_object(context, config, target)
            elif application == "melodybox":
                target = {"kind": "playlist_membership", "playlist_id": str(obj["playlist_id"])}
                object_id = target["playlist_id"]
                state = _read_melodybox_object(context, config, target)
            elif application == "webapp":
                target = {"kind": "quote", "id": str(obj["id"])}
                object_id = target["id"]
                state = _read_quote_object(context, config, target)
            else:
                raise ValueError(f"service.patch_objects has no {application!r} adapter")
            key = (application, object_id)
            if key in seen_service_objects:
                continue
            seen_service_objects.add(key)
            resources[f"service_object:{application}:{object_id}"] = {
                "kind": "service_object", "application": application, "object": object_id,
                "state": state,
            }
    bucket = context.values.get(_STATE_KEY) or {}
    records = bucket.get("records") or {}
    for handle, record in records.items():
        kind = record.get("kind")
        if kind == "revision":
            state = service_revision_state(context, {"handle": handle})
            identity = f"service_object:{record['application']}:{record['object']}"
            resources[identity] = {
                "kind": "service_object", "application": record["application"],
                "object": record["object"],
                "state": {**(state.get("value") or {}), "revision": state["revision"]},
            }
        elif kind == "message":
            state = messaging_delivery_state(context, {"handle": handle})
            identity = str(record.get("message_id") or record.get("comment_id")
                           or record.get("notification_id"))
            resources[f"message:{record['application']}:{identity}"] = {
                "kind": "message", "application": record["application"], "id": identity,
                "state": state.get("message"),
            }
            resources[f"notification:{record['application']}:{identity}"] = {
                "kind": "notification", "application": record["application"], "id": identity,
                "state": ((state.get("notification") or {}).get("notifications")
                          if record["application"] == "gitea"
                          else {"unread": not bool((state.get("message") or {}).get("read"))}
                          if record["application"] == "thunderbird"
                          else state.get("message")),
            }
        elif kind == "pending":
            state = sync_queue_state(context, {"handle": handle})
            identity = f"sync_queue:{record['application']}:{record['queue']}"
            resources[identity] = {
                "kind": "sync_queue", "application": record["application"],
                "queue": record["queue"],
                "state": {"items": {row["message_id"]: row for row in state["local"]},
                          "sent_ids": sorted(row["message_id"]
                                             for row in state["service"]["sent"]),
                          "online": state["online"]},
            }
        elif kind == "trash":
            state = files_trash_state(context, {"handle": handle})
            for entry in state["entries"]:
                identity = "trash:" + entry["original_path"]
                resources[identity] = {"kind": "trash",
                                       "original_path": entry["original_path"],
                                       "state": entry}
        elif kind == "undo":
            state = application_undo_state(context, {"handle": handle})
            identity = f"application_buffer:{record['application']}:{record['path']}"
            resources[identity] = {
                "kind": "application_buffer", "application": record["application"],
                "object": record["path"], "state": state,
            }
        elif kind == "objects":
            state = service_objects_state(context, {"handle": handle})
            for row in state["objects"]:
                obj = row["identity"]
                if record["application"] == "gitea":
                    object_id = f"{obj['repo']}/issues/{obj['number']}"
                elif record["application"] == "melodybox":
                    object_id = obj["playlist_id"]
                else:
                    object_id = obj["id"]
                resources[f"service_object:{record['application']}:{object_id}"] = {
                    "kind": "service_object", "application": record["application"],
                    "object": object_id, "state": row["state"],
                }
    handle = context.values.get("workspace_background")
    if not handle:
        return resources
    record = _record(context, handle)
    plan = record["plan"]
    state = workspace_background_state(context, {"handle": handle})
    document = state["document"]
    wanted_buffer = plan["document"]["buffer_text"].rstrip("\n")
    strings = document["visible"].get("strings") or []
    buffer_text = next((value for value in strings if value.rstrip("\n") == wanted_buffer), None)
    frames = document["visible"].get("frames") or []
    resources["application_buffer:gedit:" + document["path"]] = {
        "kind": "application_buffer", "application": "gedit", "object": document["path"],
        "state": {"text": buffer_text,
                  "modified": any(marker in title for title in frames for marker in ("*", "●"))},
    }
    resources["mail_draft:thunderbird:" + state["draft"]["subject"]] = {
        "kind": "mail_draft", "application": "thunderbird", "id": state["draft"]["subject"],
        "state": {"saved": state["draft"]["saved"],
                  "compose_open": state["draft"]["compose_open"]},
    }
    if state["form"] is not None:
        page = next(row for row in plan["pages"] if row["title"] == state["form"]["title"])
        resources["browser_form:chromium:" + page["url"]] = {
            "kind": "browser_form", "application": "chromium", "object": page["url"],
            "state": {"input": next((value for value in state["form"]["visible_strings"]
                                      if page["input"] and page["input"] in value), None)},
        }
    for page in state["pages"]:
        resources["browser_tab:chromium:" + page["url"]] = {
            "kind": "browser_tab", "application": "chromium", "object": page["url"],
            "state": {"title": page["title"], "open": bool(page["visible_strings"])},
        }
    for line in state["windows"]:
        window_id = line.split()[0].lower()
        resources[f"application_window:background:{window_id}"] = {
            "kind": "application_window", "id": window_id,
            "state": {"wmctrl": line}, "category": "ui",
        }
    for index, item in enumerate(state["notifications"]):
        resources[f"notification:thunderbird:{plan['notifications'][index]['message_id']}"] = {
            "kind": "notification", "application": "thunderbird",
            "id": plan["notifications"][index]["message_id"],
            "state": item["messages"][0] if len(item["messages"]) == 1 else None,
        }
    resources["recent_files:desktop"] = {
        "kind": "recent_files", "application": "desktop",
        "state": {"paths": state["recent_list"]},
    }
    return resources


def owned_file_prefixes(context: RuntimeContext) -> tuple[str, ...]:
    """Physical paths represented by semantic common-behaviour adapters."""
    prefixes: set[str] = set()
    thunderbird_config = (context.values.get("service_adapters") or {}).get("thunderbird") or {}
    for key in ("mailbox_path", "outbox_path"):
        value = thunderbird_config.get(key)
        if isinstance(value, str) and value.startswith("/home/user/"):
            prefixes.add(value.rstrip("/"))
    profile_path = thunderbird_config.get("profile_path")
    if isinstance(profile_path, str) and profile_path.startswith("/home/user/"):
        prefixes.add(profile_path.rstrip("/") + "/Mail/Local Folders/Unsent Messages")
        prefixes.add(profile_path.rstrip("/") + "/Mail/Local Folders/Sent")
    bucket = context.values.get(_STATE_KEY) or {}
    for record in (bucket.get("records") or {}).values():
        if record.get("kind") == "background":
            prefixes.add(record["mail_profile"]["profile"].rstrip("/"))
        elif record.get("kind") == "message" and record.get("application") == "thunderbird":
            prefixes.add(record["mailbox_path"])
        elif record.get("kind") == "pending":
            prefixes.add(record["outbox_path"])
        elif record.get("kind") == "trash":
            prefixes.add("/home/user/.local/share/Trash")
    actions = [action for event in context.task.get("mid_episode_events") or []
               for action in event.get("actions") or []]
    if any((action.get("parameters") or {}).get("name") == "files.seed_trash"
           for action in actions):
        prefixes.add("/home/user/.local/share/Trash")
    return tuple(sorted(prefixes))


def primitive_definitions() -> list[PrimitiveDefinition]:
    return [
        PrimitiveDefinition("files.replace_external", files_replace_external,
                            files_replace_external_readback, files_replace_external_established,
                            files_replace_external_writes),
        PrimitiveDefinition("service.advance_revision", service_advance_revision,
                            service_advance_readback, service_advance_established,
                            service_advance_writes),
        PrimitiveDefinition("messaging.deliver", messaging_deliver,
                            messaging_deliver_readback, messaging_deliver_established,
                            messaging_deliver_writes),
        PrimitiveDefinition("sync.set_pending", sync_set_pending, sync_pending_readback,
                            sync_pending_established, sync_pending_writes),
        PrimitiveDefinition("files.seed_trash", files_seed_trash, files_trash_readback,
                            files_trash_established, files_trash_writes),
        PrimitiveDefinition("application.seed_undo", application_seed_undo,
                            application_undo_readback, application_undo_established,
                            application_undo_writes),
        PrimitiveDefinition("service.patch_objects", service_patch_objects,
                            service_patch_readback, service_patch_established,
                            service_patch_writes),
        PrimitiveDefinition("workspace.seed_background", workspace_seed_background,
                            workspace_background_readback, workspace_background_established,
                            workspace_background_writes),
    ]


def query_definitions() -> list[QueryDefinition]:
    return [
        QueryDefinition("files.entry", file_entry),
        QueryDefinition("application.external_change_state", external_change_state),
        QueryDefinition("service.revision_state", service_revision_state),
        QueryDefinition("service.object_revision", service_object_revision),
        QueryDefinition("application.conflict_state", application_conflict_state),
        QueryDefinition("messaging.delivery_state", messaging_delivery_state),
        QueryDefinition("messaging.thread_state", messaging_thread_state),
        QueryDefinition("application.notification_state", application_notification_state),
        QueryDefinition("sync.queue_state", sync_queue_state),
        QueryDefinition("files.trash_state", files_trash_state),
        QueryDefinition("application.undo_state", application_undo_state),
        QueryDefinition("service.objects_state", service_objects_state),
        QueryDefinition("workspace.background_state", workspace_background_state),
    ]


__all__ = ["install_service_adapter", "primitive_definitions", "query_definitions"]
