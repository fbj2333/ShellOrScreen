"""Self-contained registration-draft site and attachment primitives for K25.

The whole file is suitable for ``site_runtime.setup_site``: the guest executes
it as the application module, while the host uses the primitive and query
definitions at the bottom.  It therefore deliberately has no dependency on
``catalog.applications`` or another catalogue primitive module.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import json
import pathlib
import re
import shlex
import time
import urllib.parse
from typing import Any

if __name__ == 'site_application':
    from site_runtime import Problem, Site, esc, redirect, reply
else:
    from shellorscreen.scenes.site_runtime import Problem, Site, esc, redirect, reply

try:  # The in-memory guest application has no catalogue package.
    from ..types import PrimitiveDefinition, QueryDefinition, RuntimeContext
except ImportError:  # pragma: no cover - exercised by site_runtime in the guest
    PrimitiveDefinition = QueryDefinition = RuntimeContext = object


def _unique(rows, key, label):
    values = [str(row.get(key, "")) for row in rows]
    if any(not value for value in values) or len(values) != len(set(values)):
        raise ValueError(f"{label} must have unique non-empty {key} values")


class RegistrationWorkspace(Site):
    """One filled registration draft with a replaceable PDF attachment."""

    slug = "camp-registration"
    name = "Camp Registration"
    home = "/drafts"
    nav = (("/drafts", "Drafts"),)

    def __init__(self, seed, private, base_url):
        drafts = copy.deepcopy(seed.get("drafts") or [])
        _unique(drafts, "id", "drafts")
        if not drafts:
            raise ValueError("Camp Registration requires at least one draft")
        open_draft = str(seed.get("open_draft") or drafts[0]["id"])
        if open_draft not in {str(row["id"]) for row in drafts}:
            raise ValueError("open_draft is not present in drafts")
        for draft in drafts:
            fields = draft.setdefault("fields", {})
            if not isinstance(fields, dict) or not all(
                    isinstance(key, str) and isinstance(value, str)
                    for key, value in fields.items()):
                raise ValueError("registration fields must be strings")
            attachment = self._attachment(**(draft.get("attachment") or {}))
            draft["attachment"] = attachment
            draft["submitted"] = bool(draft.get("submitted", False))
            draft.setdefault("submitted_attachment", None)
        normalized = {
            "customer": copy.deepcopy(seed.get("customer") or {
                "id": "camp", "name": "Jordan Lee"}),
            "drafts": drafts,
            "open_draft": open_draft,
        }
        super().__init__(normalized, private, base_url)

    def _draft(self, draft_id):
        return next((row for row in self.data["drafts"]
                     if str(row["id"]) == str(draft_id)), None)

    @staticmethod
    def _attachment(filename=None, content_base64=None, **_metadata):
        try:
            raw = base64.b64decode(content_base64 or "", validate=True)
        except (ValueError, TypeError):
            raise Problem("The attachment is not valid base64.") from None
        if not filename or not raw.startswith(b"%PDF-"):
            raise Problem("Choose a non-empty PDF attachment.")
        return {
            "filename": pathlib.PurePath(str(filename)).name,
            "content_base64": base64.b64encode(raw).decode("ascii"),
            "size": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
        }

    @staticmethod
    def _public(draft):
        result = copy.deepcopy(draft)
        result["attachment"].pop("content_base64", None)
        if result.get("submitted_attachment"):
            result["submitted_attachment"].pop("content_base64", None)
        return result

    def api_description(self):
        return {"operations": {
            "GET /api/drafts/{id}": "Read the filled draft and attachment metadata",
            "PATCH /api/drafts/{id}": "Save changed draft fields without submitting",
            "POST /api/drafts/{id}/submit": (
                "Optionally replace the PDF attachment, then submit the filled draft"),
        }}

    def _submit(self, draft, payload):
        fields = payload.get("fields")
        if fields is not None:
            if not isinstance(fields, dict) or not all(
                    isinstance(key, str) and isinstance(value, str)
                    for key, value in fields.items()):
                raise Problem("Registration fields must be strings.")
            draft["fields"] = copy.deepcopy(fields)
        if payload.get("attachment_base64") is not None:
            draft["attachment"] = self._attachment(
                filename=payload.get("filename", "registration.pdf"),
                content_base64=payload["attachment_base64"])
        draft["submitted"] = True
        draft["submitted_attachment"] = copy.deepcopy(draft["attachment"])
        return self._public(draft)

    def api(self, method, path, query, payload):
        match = re.fullmatch(r"/api/drafts/([^/]+)(?:/(submit))?", path)
        if not match:
            return reply(404, {"error": "No such registration operation."})
        draft = self._draft(match.group(1))
        if draft is None:
            return reply(404, {"error": "Draft not found."})
        if method == "GET" and not match.group(2):
            return reply(body=self._public(draft))
        if method == "PATCH" and not match.group(2):
            fields = payload.get("fields")
            if not isinstance(fields, dict) or not all(
                    isinstance(key, str) and isinstance(value, str)
                    for key, value in fields.items()):
                raise Problem("Registration fields must be strings.")
            draft["fields"].update(fields)
            return reply(body=self._public(draft))
        if method == "POST" and match.group(2) == "submit":
            return reply(body=self._submit(draft, payload))
        return reply(405, {"error": "Unsupported registration operation."})

    def web(self, method, path, query, payload):
        if path == "/drafts" and method == "GET":
            rows = "".join(
                f'<li><a href="/drafts/{esc(row["id"])}">'
                f'{esc(row.get("title", row["id"]))}</a></li>'
                for row in self.data["drafts"])
            return self.page(
                "Drafts", "<h1>Registration drafts</h1><ul>" + rows + "</ul>")

        attachment_match = re.fullmatch(r"/drafts/([^/]+)/attachment", path)
        if attachment_match and method in {"GET", "HEAD"}:
            draft = self._draft(attachment_match.group(1))
            if draft is None:
                return reply(404, "Draft not found")
            attachment = draft["attachment"]
            return reply(body=base64.b64decode(attachment["content_base64"]), headers={
                "Content-Type": "application/pdf",
                "Content-Disposition":
                    f'inline; filename="{attachment["filename"]}"',
            })

        match = re.fullmatch(r"/drafts/([^/]+)(?:/(submit))?", path)
        draft = self._draft(match.group(1)) if match else None
        if draft is None:
            return self.page("Not found", "<h1>Draft not found</h1>", status=404)
        if method == "POST" and match.group(2) == "submit":
            fields = {
                key.removeprefix("field_"): str(value)
                for key, value in payload.items() if key.startswith("field_")
            }
            upload = (payload.get("attachment") or [None])[0]
            request = {"fields": fields}
            if upload:
                request.update(filename=upload["filename"],
                               attachment_base64=upload["data"])
            self._submit(draft, request)
            return redirect(f'/drafts/{draft["id"]}')
        if method not in {"GET", "HEAD"}:
            return self.page(
                "Unsupported", "<h1>Unsupported operation</h1>", status=405)

        fields = "".join(
            f'<label for="field-{esc(key)}">'
            f'{esc(key.replace("_", " ").title())}</label>'
            f'<input id="field-{esc(key)}" name="field_{esc(key)}" '
            f'type="text" value="{esc(value)}">'
            for key, value in draft["fields"].items())
        attachment = draft["attachment"]
        draft_id = esc(draft["id"])
        status = "Submitted" if draft["submitted"] else "Draft not submitted"
        body = (
            '<style>.registration-layout{display:grid;grid-template-columns:minmax(330px,1fr) '
            'minmax(440px,1.25fr);gap:20px;align-items:start}'
            '.pdf-preview{width:100%;height:500px;border:1px solid #a6b9b3;border-radius:8px}'
            '@media(max-width:900px){.registration-layout{grid-template-columns:1fr}}</style>'
            f'<h1>{esc(draft.get("title", draft["id"]))}</h1>'
            f'<p class="badge">{status}</p><div class="registration-layout">'
            '<section class="panel"><h2>Registration details</h2>'
            f'<form method="post" action="/drafts/{draft_id}/submit" '
            'enctype="multipart/form-data">'
            f'<input type="hidden" name="csrf" value="{esc(self.csrf)}">{fields}'
            '<label for="attachment">Replace attachment</label>'
            '<input id="attachment" name="attachment" type="file" '
            'accept="application/pdf" autofocus>'
            '<button type="submit">Submit registration</button></form></section>'
            '<section class="panel"><h2>Uploaded attachment preview</h2>'
            f'<p><strong>{esc(attachment["filename"])}</strong> · '
            f'{attachment["size"]} bytes</p>'
            f'<object class="pdf-preview" aria-label="Uploaded registration.pdf preview" '
            f'data="/drafts/{draft_id}/attachment#view=FitH" type="application/pdf">'
            f'<a target="_blank" href="/drafts/{draft_id}/attachment">'
            'Open uploaded PDF preview</a></object></section></div>')
        return self.page(draft.get("title", draft["id"]), body)


def _definition(name, apply, readback, established, writes):
    return PrimitiveDefinition(name, apply, readback, established, writes)


def _query(name: str, **args: Any) -> dict[str, Any]:
    return {"type": "query", "name": name, "args": args}


def _json_shell(context, source: str, *args: Any, timeout: float = 140) -> Any:
    command = shlex.join(["python3", "-c", source, *(str(arg) for arg in args)])
    result = context.backend.setup_shell(command, timeout=timeout)
    if result.get("returncode") != 0:
        raise RuntimeError(result.get("stderr") or result.get("stdout") or result)
    text = str(result.get("stdout") or "").strip()
    try:
        return json.loads(text.splitlines()[-1])
    except (IndexError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"registration operation returned no JSON: {text[-500:]!r}") from exc


def _open_url(context, url: str, title: str) -> None:
    context.backend.desktop.replay_actions(context.backend.server, [{
        "action": "gui", "arguments": {"actions": [
            {"type": "key", "keys": ["ctrl", "l"]},
            {"type": "type", "text": url},
            {"type": "key", "key": "enter"},
            {"type": "wait", "seconds": 3},
        ]},
    }])
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        listing = context.backend.display_shell("wmctrl -lx", timeout=30)
        if any("google-chrome" in line.casefold() and title.casefold() in line.casefold()
               for line in listing.splitlines()):
            return
        time.sleep(1)
    raise RuntimeError(f"registration page did not appear: {title!r}")


_LOCAL_FILE_STATE = r'''import hashlib,json,pathlib,sys
path=pathlib.Path(sys.argv[1]);data=path.read_bytes() if path.is_file() else None
print(json.dumps({'path':str(path),'exists':data is not None,'size':len(data) if data is not None else None,'sha256':hashlib.sha256(data).hexdigest() if data is not None else None}))'''


def registration_draft_state(context, args):
    from shellorscreen.scenes import site_runtime
    handles = context.values.get("catalog_registration") or {}
    if not handles:
        return None
    service_handle = {key: handles[key] for key in (
        "slug", "base_url", "connected", "config_path", "initial", "private")}
    service = site_runtime.read_state(context.backend.server, service_handle)
    draft_id = str(args.get("draft_id") or handles["open_draft"])
    draft = next((row for row in service["drafts"]
                  if str(row["id"]) == draft_id), None)
    if draft is None:
        return None
    local_path = str(args.get("local_path") or handles["local_path"])
    local = _json_shell(context, _LOCAL_FILE_STATE, local_path)
    attachment = draft["attachment"]
    submitted = draft.get("submitted_attachment")
    browser = context.backend.display_shell("wmctrl -lx", timeout=30)
    return {
        "draft_id": draft_id,
        "fields": copy.deepcopy(draft["fields"]),
        "submitted": bool(draft["submitted"]),
        "attachment": {key: attachment.get(key)
                       for key in ("filename", "size", "sha256")},
        "submitted_attachment": (
            {key: submitted.get(key) for key in ("filename", "size", "sha256")}
            if submitted else None),
        "local_file": local,
        "preview_path": f"/drafts/{urllib.parse.quote(draft_id, safe='')}/attachment",
        "browser_open": ("google-chrome" in browser.casefold()
                         and "camp registration" in browser.casefold()),
    }


def registration_seed(context, args):
    from shellorscreen.scenes import site_runtime
    local_path = str(args["local_path"])
    local_data = base64.b64decode(args["local_content_base64"], validate=True)
    context.backend.install_file(local_path, local_data, mode=0o600)
    seed = {
        "customer": copy.deepcopy(args.get("customer") or {
            "id": "camp", "name": "Jordan Lee"}),
        "drafts": copy.deepcopy(args["drafts"]),
        "open_draft": str(args["open_draft"]),
    }
    open_draft = str(args["open_draft"])
    draft = next(row for row in args["drafts"] if str(row["id"]) == open_draft)
    port = int(args.get("port", 8214))
    config_path = str(args.get(
        "config_path", "/home/user/.config/camp-registration/config.json"))
    handle = site_runtime.setup_site(
        context.backend.server, __file__, RegistrationWorkspace, seed,
        connected=True, port=port, open_browser=True, config_path=config_path)
    page_path = "/drafts/" + urllib.parse.quote(open_draft, safe="")
    _open_url(context, handle.base_url + page_path,
              str(draft.get("title", open_draft)))
    record = handle.private_record()
    record.update({"open_draft": open_draft, "local_path": local_path,
                   "page_path": page_path, "port": port})
    context.values["catalog_registration"] = record
    return {"port": port, "config_path": config_path, "page_path": page_path,
            "open_draft": open_draft, "local_path": local_path}


def registration_readback(context, args, handles):
    return _query("registration.draft_state", draft_id=handles["open_draft"],
                  local_path=handles["local_path"])


def registration_established(context, args, handles):
    draft = next(row for row in args["drafts"]
                 if str(row["id"]) == handles["open_draft"])
    uploaded = base64.b64decode(
        draft["attachment"]["content_base64"], validate=True)
    local = base64.b64decode(args["local_content_base64"], validate=True)
    return {"expected": {
        "draft_id": handles["open_draft"],
        "fields": draft["fields"],
        "submitted": bool(draft.get("submitted", False)),
        "attachment": {
            "filename": draft["attachment"]["filename"],
            "size": len(uploaded),
            "sha256": hashlib.sha256(uploaded).hexdigest(),
        },
        "local_file": {
            "path": args["local_path"], "exists": True, "size": len(local),
            "sha256": hashlib.sha256(local).hexdigest(),
        },
        "preview_path": "/drafts/" + urllib.parse.quote(
            handles["open_draft"], safe="") + "/attachment",
        "browser_open": True,
    }, "comparator": "mapping_contains", "options": {}}


def registration_writes(context, args, handles):
    return [
        {"resource": {"kind": "file", "path": handles["local_path"]},
         "fields": ["*"]},
        {"resource": {"kind": "service", "name": "camp-registration",
                      "object": "draft", "id": handles["open_draft"]},
         "fields": ["*"]},
        {"resource": {"kind": "application_session", "application": "chromium",
                      "object": "camp-registration:" + handles["open_draft"]},
         "fields": ["*"]},
    ]


_SUBMIT_REGISTRATION = r'''import base64,json,pathlib,sys,urllib.request
config=json.loads(pathlib.Path(sys.argv[1]).read_text());draft,source,path,fields_raw=sys.argv[2:];payload={}
if source=='local':
 data=pathlib.Path(path).read_bytes();payload={'filename':pathlib.Path(path).name,'attachment_base64':base64.b64encode(data).decode()}
if fields_raw:payload['fields']=json.loads(fields_raw)
request=urllib.request.Request(config['base_url']+'/api/drafts/'+draft+'/submit',data=json.dumps(payload).encode(),method='POST',headers={'Authorization':'Bearer '+config['access_token'],'Content-Type':'application/json'})
print(urllib.request.urlopen(request,timeout=10).read().decode())'''


def registration_submit(context, args):
    handles = context.values["catalog_registration"]
    source = str(args.get("attachment", "existing"))
    if source not in {"existing", "local"}:
        raise ValueError("attachment must be existing or local")
    fields = args.get("fields")
    if fields is not None and (not isinstance(fields, dict) or not all(
            isinstance(key, str) and isinstance(value, str)
            for key, value in fields.items())):
        raise ValueError("fields must be a string mapping")
    _json_shell(context, _SUBMIT_REGISTRATION, handles["config_path"],
                handles["open_draft"], source, handles["local_path"],
                json.dumps(fields, ensure_ascii=False) if fields is not None else "")
    return copy.deepcopy(handles)


def registration_submit_readback(context, args, handles):
    return _query("registration.draft_state", draft_id=handles["open_draft"],
                  local_path=handles["local_path"])


def registration_submit_established(context, args, handles):
    initial = next(row for row in handles["initial"]["drafts"]
                   if str(row["id"]) == handles["open_draft"])
    if args.get("attachment") == "local":
        raw = pathlib.PurePath(handles["local_path"])
        local_state = registration_draft_state(
            context, {"draft_id": handles["open_draft"]})["local_file"]
        expected_attachment = {
            "filename": raw.name, "size": local_state["size"],
            "sha256": local_state["sha256"],
        }
    else:
        expected_attachment = {key: initial["attachment"][key]
                               for key in ("filename", "size", "sha256")}
    return {"expected": {
        "fields": args.get("fields", initial["fields"]),
        "submitted": True,
        "attachment": expected_attachment,
        "submitted_attachment": expected_attachment,
    }, "comparator": "mapping_contains", "options": {}}


def registration_submit_writes(context, args, handles):
    return [{
        "resource": {"kind": "service", "name": "camp-registration",
                     "object": "draft", "id": handles["open_draft"]},
        "fields": ["/fields", "/submitted", "/attachment",
                   "/submitted_attachment"],
    }]


def registration_storage_resources(context):
    """Expose the in-memory draft to the workstation storage ledger.

    ``CatalogueBackendMixin`` calls this small hook after the main session
    registers K25.  Keeping the projection here means the backend integration
    does not duplicate the registration data model.
    """
    handles = context.values.get("catalog_registration") or {}
    if not handles:
        return {}
    state = registration_draft_state(
        context, {"draft_id": handles["open_draft"],
                  "local_path": handles["local_path"]})
    draft_state = {key: copy.deepcopy(state[key]) for key in (
        "fields", "submitted", "attachment", "submitted_attachment")}
    identity = "service:camp-registration:draft:" + handles["open_draft"]
    return {identity: {
        "kind": "service", "name": "camp-registration", "object": "draft",
        "id": handles["open_draft"], "state": draft_state,
    }}


def registration_primitive_definitions():
    return [
        _definition("registration.seed_draft", registration_seed,
                    registration_readback, registration_established,
                    registration_writes),
        _definition("registration.submit_draft", registration_submit,
                    registration_submit_readback,
                    registration_submit_established,
                    registration_submit_writes),
    ]


def registration_query_definitions():
    return [QueryDefinition("registration.draft_state", registration_draft_state)]
