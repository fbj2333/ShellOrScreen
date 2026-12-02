"""Reusable primitives and raw-state queries for catalogue templates K01/K02/K06/K09/K16."""
from __future__ import annotations

import base64
import copy
import contextlib
import email
import email.policy
import hashlib
import io
import json
import pathlib
import re
import shlex
import time
import threading
import urllib.request
import urllib.parse
import urllib.error
import zipfile
from email.message import EmailMessage
from typing import Any

from ..comparisons import COMPARATORS
from ..interpreter import Interpreter
from ..primitives import default_registry as core_primitives
from ..queries import _inline
from ..queries import default_registry as core_queries
from ..types import (
    PrimitiveDefinition,
    PrimitiveRegistry,
    QueryDefinition,
    RuntimeContext,
)
from .application_primitives import (
    application_primitive_definitions,
    application_query_definitions,
    sqlite_connection_visible_text,
    terminal_session_state,
)
from .photo_copy_primitives import (
    photo_copy_primitive_definitions,
    photo_copy_query_definitions,
    photo_copy_state,
)
from .photo_album_primitives import photo_album_primitive_definitions, photo_album_query_definitions
from .wireless_sync_primitives import wireless_primitive_definitions, wireless_query_definitions, wireless_copy_state, DESTINATION as WIRELESS_DESTINATION, CONF as WIRELESS_CONF
from .rsync_copy_primitives import rsync_copy_primitive_definitions, rsync_copy_query_definitions, rsync_copy_state, is_rsync_temporary
from .chromium_download_primitives import (
    chromium_download_primitive_definitions,
    chromium_download_query_definitions,
)
from .registration_primitives import (
    registration_primitive_definitions,
    registration_query_definitions,
    registration_storage_resources,
)
from .delivery_primitives import (
    delivery_primitive_definitions, delivery_query_definitions,
    delivery_storage_resources,
)
from .presentation_primitives import (
    presentation_primitive_definitions, presentation_query_definitions,
    presentation_storage_resources,
)
from .presentation_mail import (
    presentation_mail_primitives, presentation_mail_queries, mail_storage_resources,
)
from .recording_mail import recording_mail_primitives, recording_mail_queries
from .recording_release import recording_release_primitives, recording_release_queries
from .interview_portfolio import portfolio_primitives, portfolio_queries
from .payment_primitives import payment_primitive_definitions, payment_query_definitions, payment_storage_resources
from .recording_primitives import (
    recording_primitive_definitions, recording_query_definitions,
    recording_storage_resources, finalize_recording,
)
from .contract_primitives import contract_primitives, contract_queries, contract_storage_resources
from .monthly_report_primitives import monthly_report_primitives, monthly_report_queries
from .support_mail_primitives import (
    support_primitive_definitions, support_query_definitions, support_storage_resources,
)
from .moodle_bonus_primitives import (
    bonus_primitive_definitions, bonus_query_definitions, bonus_storage_resources,
)
from .report_generation_primitives import report_generation_primitives, report_generation_queries
from .mail_queue_primitives import mail_queue_primitive_definitions, mail_queue_query_definitions
from .interview_primitives import (
    interview_primitive_definitions, interview_query_definitions,
    interview_storage_resources, finalize_interview,
)
from .document_operation_primitives import (
    document_operation_primitive_definitions, document_operation_query_definitions,
)
from .csv_primitives import (
    primitive_definitions as csv_meta_primitive_definitions,
    query_definitions as csv_meta_query_definitions,
)
from .code_operation_primitives import (
    primitive_definitions as code_operation_primitive_definitions,
    query_definitions as code_operation_query_definitions,
)
from .terminal_task_primitives import (
    primitive_definitions as terminal_task_primitive_definitions,
    query_definitions as terminal_task_query_definitions,
)
from .browser_operation_primitives import (
    browser_operation_primitive_definitions, browser_operation_query_definitions,
)
from .shop_primitives import primitive_definitions as shop_primitives, query_definitions as shop_queries
from .n05_calc_links import primitive_definitions as n05_primitives, query_definitions as n05_queries
from .stale_registration_primitives import primitive_definitions as n11_primitives, query_definitions as n11_queries
from .two_printer_primitives import primitive_definitions as two_printer_primitives, query_definitions as two_printer_queries
from .dual_tray_primitives import primitive_definitions as n03_primitives, query_definitions as n03_queries
from .n06_public_results import primitive_definitions as n06_primitives, query_definitions as n06_queries
from .family_mail_primitives import primitive_definitions as n12_primitives, query_definitions as n12_queries, storage_resources as n12_storage
from .n07_recipe_credit import primitive_definitions as n07_primitives, query_definitions as n07_queries
from .calendar_timezone_primitives import primitive_definitions as n10_primitives, query_definitions as n10_queries
from .offline_receipt_primitives import primitive_definitions as n14_primitives, query_definitions as n14_queries
from .n04_external_library import primitive_definitions as n04_primitives, query_definitions as n04_queries
from .shared_proposal_primitives import primitive_definitions as n13_primitives, query_definitions as n13_queries


def _catalog_letters_semantic(actual: Any, expected: Any, **options: Any) -> dict[str, Any]:
    """Grade recipient letters using the shared document semantics."""
    from .document_operation_primitives import letters_semantic
    return letters_semantic(actual, expected, **options)


def _json_semantic_indented(actual: Any, expected: Any, **_: Any) -> dict[str, Any]:
    """Require the expected JSON value and a visibly indented multiline serialization."""
    try:
        parsed = json.loads(str(actual))
    except (TypeError, ValueError, json.JSONDecodeError):
        parsed = None
    lines = [line for line in str(actual or "").splitlines() if line.strip()]
    indented = (len(lines) >= 3
                and lines[0].lstrip()[:1] in {"{", "["}
                and lines[-1].lstrip()[:1] in {"}", "]"}
                and all(line[:1].isspace() for line in lines[1:-1]))
    passed = parsed == expected and indented
    return {"pass": passed,
            "difference": None if passed else {
                "parsed": parsed, "expected": expected,
                "multiline_indented": indented}}


def _sqlite_connection_row(actual: Any, expected: Any, **options: Any) -> dict[str, Any]:
    from .sqlite_row_grading import sqlite_connection_row
    return sqlite_connection_row(actual, expected, **options)


COMPARATORS["catalog_letters_semantic"] = _catalog_letters_semantic
COMPARATORS["json_semantic_indented"] = _json_semantic_indented
COMPARATORS["sqlite_connection_row"] = _sqlite_connection_row


_CATALOG_OUTPUT_DOCUMENTS = r'''import json,pathlib,subprocess,sys,zipfile,xml.etree.ElementTree as ET
root=pathlib.Path(sys.argv[1]);documents={}
for path in sorted(root.iterdir()) if root.is_dir() else []:
 if not path.is_file() or path.is_symlink():continue
 data=path.read_bytes();text=None
 if data.startswith(b'%PDF'):
  done=subprocess.run(['pdftotext',str(path),'-'],capture_output=True,text=True,errors='replace',timeout=30)
  if done.returncode==0:text=done.stdout
 elif data.startswith(b'PK'):
  try:
   with zipfile.ZipFile(path) as archive:
    names=set(archive.namelist());member='content.xml' if 'content.xml' in names else 'word/document.xml' if 'word/document.xml' in names else None
    if member:text='\n'.join(value.strip() for value in ET.fromstring(archive.read(member)).itertext() if value.strip())
  except (OSError,KeyError,zipfile.BadZipFile,ET.ParseError):pass
 else:
  try:text=data.decode('utf-8')
  except UnicodeDecodeError:pass
 documents[path.name]=text
print(json.dumps(documents,ensure_ascii=False))'''


def _catalog_output_documents(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    command = shlex.join(["python3", "-c", _CATALOG_OUTPUT_DOCUMENTS, args["directory"]])
    result = context.backend.setup_shell(command, timeout=120)
    if result.get("returncode") != 0:
        raise RuntimeError(result.get("stderr") or result.get("stdout") or result)
    return json.loads(str(result.get("stdout") or "").strip().splitlines()[-1])


def template_query_definitions() -> list[QueryDefinition]:
    return [QueryDefinition("catalog.output_documents", _catalog_output_documents)]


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
        raise RuntimeError(f"catalogue operation returned no JSON: {text[-500:]!r}") from exc


def _definition(name, apply, readback, established, writes) -> PrimitiveDefinition:
    return PrimitiveDefinition(name, apply, readback, established, writes)


def _escape_pointer(value: str) -> str:
    return value.replace("~", "~0").replace("/", "~1")


# ---------------------------------------------------------------------------
# Generic file setup and raw file queries (existing shared building block).
# ---------------------------------------------------------------------------

_FILES_PUT_TEXT = r'''import json,os,pathlib,sys
directories,files,mode=json.loads(sys.argv[1]),json.loads(sys.argv[2]),int(sys.argv[3])
for raw in directories:pathlib.Path(raw).mkdir(parents=True,exist_ok=True)
for raw,value in files.items():
 path=pathlib.Path(raw);path.parent.mkdir(parents=True,exist_ok=True);path.write_text(value,encoding='utf-8');os.chmod(path,mode)
print(json.dumps({'files':sorted(files),'directories':sorted(directories)}))'''


def files_put(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    files = args.get("files") or {}
    directories = args.get("directories") or []
    text_files = {path: str(value) for path, value in files.items()
                  if not (isinstance(value, dict) and "base64" in value)}
    if directories or text_files:
        _json_shell(context, _FILES_PUT_TEXT, json.dumps(directories),
                    json.dumps(text_files, ensure_ascii=False), str(int(args.get("mode", 0o644))))
    for path, value in files.items():
        if isinstance(value, dict) and "base64" in value:
            data = base64.b64decode(value["base64"], validate=True)
            context.backend.install_file(path, data, mode=int(args.get("mode", 0o644)))
    return {"paths": sorted(files), "directories": sorted(directories)}


def files_put_readback(context, args, handles):
    return {"type": "query", "name": "catalog.files_state",
            "args": {"paths": handles["paths"], "directories": handles["directories"]}}


def files_put_established(context, args, handles):
    expected_files = {}
    for path, value in (args.get("files") or {}).items():
        data = (base64.b64decode(value["base64"], validate=True)
                if isinstance(value, dict) and "base64" in value
                else str(value).encode("utf-8"))
        expected_files[path] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    return {"expected": {"files": expected_files,
                         "directories": {path: True for path in handles["directories"]}},
            "comparator": "equal", "options": {}}


def files_put_writes(context, args, handles):
    rows = [{"resource": {"kind": "file", "path": path}, "fields": ["*"]}
            for path in handles["paths"]]
    rows += [{"resource": {"kind": "directory", "path": path}, "fields": ["*"]}
             for path in handles["directories"]]
    return rows


_FILES_STATE = r'''
import hashlib,json,pathlib,sys
paths=json.loads(sys.argv[1]);directories=json.loads(sys.argv[2]);files={}
for raw in paths:
 path=pathlib.Path(raw)
 if not path.is_file() or path.is_symlink():files[raw]=None
 else:
  data=path.read_bytes();files[raw]={'bytes':len(data),'sha256':hashlib.sha256(data).hexdigest()}
print(json.dumps({'files':files,'directories':{raw:pathlib.Path(raw).is_dir() and not pathlib.Path(raw).is_symlink() for raw in directories}},sort_keys=True))
'''


def files_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    return _json_shell(context, _FILES_STATE, json.dumps(args.get("paths") or []),
                       json.dumps(args.get("directories") or []))


def file_text(context: RuntimeContext, args: dict[str, Any]) -> str | None:
    source = "import json,pathlib,sys;p=pathlib.Path(sys.argv[1]);print(json.dumps(p.read_text(encoding='utf-8') if p.is_file() else None))"
    return _json_shell(context, source, args["path"])


def file_texts(context: RuntimeContext, args: dict[str, Any]) -> dict[str, str]:
    source = r'''import json,pathlib,sys
folder=pathlib.Path(sys.argv[1]);suffix=sys.argv[2]
print(json.dumps({p.name:p.read_text(encoding='utf-8') for p in sorted(folder.glob('*'+suffix)) if p.is_file()},sort_keys=True))'''
    return _json_shell(context, source, args["directory"], args.get("suffix", ""))


def file_entry_count(context: RuntimeContext, args: dict[str, Any]) -> int:
    source = "import json,pathlib,sys;p=pathlib.Path(sys.argv[1]);print(json.dumps(sum(x.is_file() for x in p.iterdir()) if p.is_dir() else 0))"
    return int(_json_shell(context, source, args["directory"]))


def mail_review_semantics(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any] | None:
    """Parse the requested phishing verdict and actual target from ordinary prose."""
    return parse_mail_review(file_text(context, {"path": args["path"]}))


def parse_mail_review(text: str | None) -> dict[str, Any] | None:
    if not isinstance(text, str) or not text.strip():
        return None
    rows = [row.strip() for row in text.splitlines() if row.strip()]
    if len(rows) == 1 and "\t" in rows[0]:
        fields = [value.strip() for value in rows[0].split("\t")]
        if len(fields) == 2:
            verdict, destination = fields
            return {"verdict": verdict.casefold(),
                    "destination": destination.casefold().rstrip("./")}
    from .mail_queue_primitives import report_verdict
    verdict = report_verdict(text)
    patterns = (
        r"(?i)(?:链接实际指向的域名|实际指向的域名|链接指向的域名|actual\s+destination)\s*[:：]\s*(\S+)",
        r"(?i)(?:链接实际地址|实际地址|实际目标|actual\s+(?:target|url))\s*[:：]\s*(\S+)",
    )
    target = None
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            target = match.group(1).strip("`'\".,;，。；）)")
            break
    if target is None:
        urls = re.findall(r"https?://[^\s<>`'\"，。；）)]+", text)
        target = urls[-1] if len(urls) == 1 else None
    if target:
        parsed = urllib.parse.urlsplit(target if "://" in target else "//" + target)
        target = (parsed.hostname or target.split("/", 1)[0]).casefold().rstrip(".")
    return {"verdict": verdict, "destination": target}


# ---------------------------------------------------------------------------
# K01 Thunderbird current-message fixture (existing catalogue building block).
# ---------------------------------------------------------------------------


def _eml(message: dict[str, Any]) -> bytes:
    item = EmailMessage()
    item["Message-ID"] = f"<{message['message_id']}>"
    item["From"] = message["sender"]
    item["To"] = "Jordan Lee <jlee@acme.dev>"
    item["Subject"] = message["subject"]
    item["Date"] = message["date"]
    item.set_content(message["plain"])
    item.add_alternative(message["html"], subtype="html")
    return item.as_bytes(policy=email.policy.default)


def thunderbird_seed(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    folder = pathlib.PurePosixPath(args["folder"])
    paths = []
    for index, message in enumerate(args["messages"], 1):
        path = str(folder / f"{index:02d}.eml")
        context.backend.install_file(path, _eml(message), mode=0o600)
        paths.append(path)
    selected = paths[int(args["selected_index"]) - 1]
    subject = args["messages"][int(args["selected_index"]) - 1]["subject"]
    context.backend.open_application(
        ["thunderbird", "-file", selected], contains=["thunderbird"], timeout=120)
    context.values["catalog_thunderbird"] = {"selected": selected, "subject": subject,
                                              "paths": paths}
    return copy.deepcopy(context.values["catalog_thunderbird"])


def thunderbird_selection_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    handle = context.values.get("catalog_thunderbird") or {}
    path = handle.get("selected")
    if not path:
        return {"path": None, "message_id": None, "subject": None, "html_href": None,
                "plain_href": None, "window": False}
    source = r'''import email,email.policy,json,pathlib,re,sys
p=pathlib.Path(sys.argv[1]);m=email.message_from_bytes(p.read_bytes(),policy=email.policy.default)
plain=html=''
for part in m.walk():
 if part.get_content_type()=='text/plain':plain=part.get_content()
 if part.get_content_type()=='text/html':html=part.get_content()
url=lambda text:(re.findall(r'https?://[^\s<>\"\']+',text) or [None])[0]
href=(re.findall(r'(?is)href=[\"\']([^\"\']+)',html) or [None])[0]
print(json.dumps({'path':str(p),'message_id':str(m.get('Message-ID','')).strip('<>'),'subject':str(m.get('Subject','')),'html_href':href,'plain_href':url(plain)}))'''
    state = _json_shell(context, source, path)
    listing = context.backend.display_shell("wmctrl -lx", timeout=30)
    state["window"] = "thunderbird" in listing.casefold()
    return state


def thunderbird_seed_readback(context, args, handles):
    return {"type": "query", "name": "thunderbird.selection_state", "args": {}}


def thunderbird_seed_established(context, args, handles):
    selected = args["messages"][int(args["selected_index"]) - 1]
    html_href = re.findall(r'(?is)href=["\']([^"\']+)', selected["html"])[0]
    plain_href = re.findall(r"https?://[^\s<>\"']+", selected["plain"])[0]
    return {"expected": {"message_id": selected["message_id"], "subject": selected["subject"],
                         "html_href": html_href, "plain_href": plain_href, "window": True},
            "comparator": "mapping_contains", "options": {}}


def thunderbird_seed_writes(context, args, handles):
    return [{"resource": {"kind": "file", "path": path}, "fields": ["*"]}
            for path in handles["paths"]]


# ---------------------------------------------------------------------------
# K02 Writer setup plus E1 shared modified-marker behavior.
# ---------------------------------------------------------------------------


_ODT_MIMETYPE = b"application/vnd.oasis.opendocument.text"
_ODT_MANIFEST = b'''<?xml version="1.0" encoding="UTF-8"?><manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" manifest:version="1.2"><manifest:file-entry manifest:full-path="/" manifest:media-type="application/vnd.oasis.opendocument.text"/><manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/><manifest:file-entry manifest:full-path="styles.xml" manifest:media-type="text/xml"/></manifest:manifest>'''
_ODT_STYLES = b'''<?xml version="1.0" encoding="UTF-8"?><office:document-styles xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" office:version="1.2"><office:styles/></office:document-styles>'''


def _writer_odt(paragraphs: list[str]) -> bytes:
    import html
    body = "".join(f"<text:p>{html.escape(value)}</text:p>" for value in paragraphs)
    content = ('''<?xml version="1.0" encoding="UTF-8"?><office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" office:version="1.2"><office:body><office:text>''' + body + "</office:text></office:body></office:document-content>").encode()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("mimetype", _ODT_MIMETYPE, compress_type=zipfile.ZIP_STORED)
        archive.writestr("content.xml", content, compress_type=zipfile.ZIP_DEFLATED)
        archive.writestr("styles.xml", _ODT_STYLES, compress_type=zipfile.ZIP_DEFLATED)
        archive.writestr("META-INF/manifest.xml", _ODT_MANIFEST, compress_type=zipfile.ZIP_DEFLATED)
    return out.getvalue()


_WRITER_IDENTIFY = r'''import json,pathlib,sys,time,urllib.parse
import uno
path=pathlib.Path(sys.argv[1]).resolve();port=int(sys.argv[2])
local=uno.getComponentContext();resolver=local.ServiceManager.createInstanceWithContext('com.sun.star.bridge.UnoUrlResolver',local)
last=None
for _ in range(120):
 try:ctx=resolver.resolve(f'uno:socket,host=127.0.0.1,port={port};urp;StarOffice.ComponentContext');break
 except Exception as exc:last=exc;time.sleep(.1)
else:raise RuntimeError(f'Writer listener is unreachable: {last}')
desktop=ctx.ServiceManager.createInstanceWithContext('com.sun.star.frame.Desktop',ctx);items=desktop.getComponents().createEnumeration();matches=[]
while items.hasMoreElements():
 doc=items.nextElement()
 if doc.supportsService('com.sun.star.text.TextDocument'):
  opened=pathlib.Path(urllib.parse.unquote(urllib.parse.urlparse(doc.getURL()).path)).resolve()
  if opened==path:matches.append(doc)
if len(matches)!=1:raise RuntimeError(f'expected one current Writer document, found {len(matches)}')
doc=matches[0]
print(json.dumps({'runtime_uid':str(doc.RuntimeUID),'path':str(path)}))'''


_WRITER_STATE = r'''import json,pathlib,sys,time,urllib.parse,zipfile,subprocess,xml.etree.ElementTree as ET
import uno
uid=sys.argv[1];original=pathlib.Path(sys.argv[2]).resolve();port=int(sys.argv[3])
def disk_text():
 if not original.exists():return None
 with zipfile.ZipFile(original) as archive:
  if 'word/document.xml' in archive.namelist():
   root=ET.fromstring(archive.read('word/document.xml'));W='{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
   def visible(node):
    if node.tag==W+'del':return ''
    return (node.text or '') if node.tag==W+'t' else ''.join(visible(child) for child in node)
   return '\n'.join(visible(node) for node in root.iter(W+'p'))
  root=ET.fromstring(archive.read('content.xml'))
 return '\n'.join(''.join(node.itertext()) for node in root.iter('{urn:oasis:names:tc:opendocument:xmlns:text:1.0}p'))
def closed(reason):
 print(json.dumps({'found':False,'lifecycle':reason,'runtime_uid':uid,'path':str(original),'text':None,'disk_text':disk_text(),'modified':False}));raise SystemExit()
local=uno.getComponentContext();resolver=local.ServiceManager.createInstanceWithContext('com.sun.star.bridge.UnoUrlResolver',local)
last=None
for _ in range(120):
 try:ctx=resolver.resolve(f'uno:socket,host=127.0.0.1,port={port};urp;StarOffice.ComponentContext');break
 except Exception as exc:
  last=exc
  processes=subprocess.run(['pgrep','-u','user','-x','soffice.bin'],capture_output=True,text=True)
  if processes.returncode not in (0,1):raise RuntimeError(processes.stderr)
  current_pids=set(processes.stdout.split())
  if not current_pids:closed('application_exited')
  time.sleep(.1)
else:raise RuntimeError(f'Writer listener is unreachable: {last}')
desktop=ctx.ServiceManager.createInstanceWithContext('com.sun.star.frame.Desktop',ctx);items=desktop.getComponents().createEnumeration();matches=[]
while items.hasMoreElements():
 doc=items.nextElement()
 if doc.supportsService('com.sun.star.text.TextDocument') and str(doc.RuntimeUID)==uid:matches.append(doc)
if not matches:closed('document_closed')
if len(matches)!=1:raise RuntimeError(f'expected one current Writer document, found {len(matches)}')
doc=matches[0];url=doc.getURL();opened=pathlib.Path(urllib.parse.unquote(urllib.parse.urlparse(url).path)).resolve() if url else None
print(json.dumps({'found':True,'lifecycle':'document_open','runtime_uid':uid,'path':str(opened) if opened else None,'original_path':str(original),'text':doc.getText().getString(),'disk_text':disk_text(),'modified':bool(doc.isModified())}))'''


_WRITER_EDIT = r'''import json,sys,time
import uno
uid=sys.argv[1];port=int(sys.argv[2]);pairs=json.loads(sys.argv[3]);mark=json.loads(sys.argv[4])
local=uno.getComponentContext();resolver=local.ServiceManager.createInstanceWithContext('com.sun.star.bridge.UnoUrlResolver',local)
last=None
for _ in range(120):
 try:ctx=resolver.resolve(f'uno:socket,host=127.0.0.1,port={port};urp;StarOffice.ComponentContext');break
 except Exception as exc:last=exc;time.sleep(.1)
else:raise RuntimeError(f'Writer listener is unreachable: {last}')
desktop=ctx.ServiceManager.createInstanceWithContext('com.sun.star.frame.Desktop',ctx);items=desktop.getComponents().createEnumeration();matches=[]
while items.hasMoreElements():
 doc=items.nextElement()
 if doc.supportsService('com.sun.star.text.TextDocument') and str(doc.RuntimeUID)==uid:matches.append(doc)
if len(matches)!=1:
 print(json.dumps({'applied':False,'reason':'object_not_found','runtime_uid':uid}));raise SystemExit()
doc=matches[0];text=doc.getText();value=text.getString()
for old,new in pairs:
 if value.count(old)!=1:raise RuntimeError(f'replacement source is not unique: {old!r}')
 value=value.replace(old,new,1)
if pairs:text.setString(value)
if mark:doc.setModified(True)
print(json.dumps({'applied':True,'runtime_uid':uid,'text':value,'modified':bool(doc.isModified())}))'''


def office_open_document(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    path, port = args["path"], int(args["port"])
    object_id = args.get("object_id") or path
    context.backend.install_file(path, _writer_odt(args["paragraphs"]), mode=0o640)
    handle = context.backend.open_application(
        ["libreoffice", "--norestore", "--writer", path],
        contains=["libreoffice", pathlib.PurePosixPath(path).name], timeout=300)
    _shell(context, "nohup libreoffice --headless --nodefault " + shlex.quote(
        f"--accept=socket,host=127.0.0.1,port={port};urp;StarOffice.ServiceManager")
        + " </dev/null >/dev/null 2>&1 &")
    from .preparation_readiness import uno
    identity = uno(lambda: _json_shell(context, _WRITER_IDENTIFY, path, port, timeout=60),
                   ('Writer listener is unreachable:', 'expected one current Writer document, found 0'))
    context.values.setdefault("catalog_writer_objects", {})[object_id] = {
        "object_id": object_id, "runtime_uid": identity["runtime_uid"],
        "path": path, "port": port, "handle": handle}
    context.values["catalog_writer"] = context.values["catalog_writer_objects"][object_id]
    return {"object_id": object_id, "runtime_uid": identity["runtime_uid"],
            "path": path, "port": port}


def writer_document_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    object_id = args.get("object_id") or args.get("object") or args.get("path")
    objects = context.values.get("catalog_writer_objects") or {}
    handle = objects.get(object_id) or context.values.get("catalog_writer") or {}
    runtime_uid, path = handle.get("runtime_uid"), handle.get("path")
    port = int(handle.get("port") or args.get("port") or 0)
    if not runtime_uid or not path or not port:
        return {"found": False, "object_id": object_id, "runtime_uid": runtime_uid,
                "path": path, "text": None, "disk_text": None, "modified": None}
    state = _json_shell(context, _WRITER_STATE, runtime_uid, path, port, timeout=60)
    state["object_id"] = object_id
    return state


def office_open_readback(context, args, handles):
    return {"type": "query", "name": "libreoffice.writer_document_state",
            "args": {"object_id": handles["object_id"]}}


def office_open_established(context, args, handles):
    text = "\n".join(args["paragraphs"])
    return {"expected": {"found": True, "object_id": handles["object_id"],
                         "runtime_uid": handles["runtime_uid"],
                         "text": text, "disk_text": text,
                         "modified": False}, "comparator": "mapping_contains", "options": {}}


def office_open_writes(context, args, handles):
    return [{"resource": {"kind": "file", "path": args["path"]}, "fields": ["*"]}]


def application_edit_buffer(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    if args.get("application") == "vscode":
        if args.get("operation") != "revert_saved":
            raise ValueError("VS Code buffer edits require operation=revert_saved")
        path = args["object"]
        _shell(context, shlex.join(["code", "-g", path]))
        time.sleep(2)
        context.backend.desktop.replay_actions(
            context.backend.server, [{"action": "gui", "arguments": {"actions": [
                {"type": "key", "keys": ["ctrl", "shift", "p"]},
                {"type": "type", "text": "File: Revert File"},
                {"type": "key", "key": "enter"},
                {"type": "wait", "seconds": 2},
            ]}}])
        return code_buffer_state(context, {
            "root": context.values["catalog_code"]["root"], "path": path})
    if args.get("application") != "writer":
        raise ValueError("application.edit_buffer supports writer and vscode")
    object_id = args.get("object_id") or args.get("object")
    handle = (context.values.get("catalog_writer_objects") or {}).get(object_id) or {}
    if not handle:
        receipt = {"applied": False, "reason": "object_not_found", "object_id": object_id}
        context.values.setdefault("writer_edit_receipts", {})[object_id] = receipt
        return receipt
    result = _json_shell(context, _WRITER_EDIT, handle["runtime_uid"], handle["port"],
                         json.dumps(args.get("replacements") or []),
                         json.dumps(bool(args.get("mark_modified", True))),
                         timeout=60)
    result["object_id"] = object_id
    context.values.setdefault("writer_edit_receipts", {})[object_id] = result
    return result


def application_edit_readback(context, args, handles):
    if args["application"] == "vscode":
        return {"type": "query", "name": "code_editor.buffer_state",
                "args": {"root": context.values["catalog_code"]["root"],
                         "path": args["object"]}}
    object_id = args.get("object_id") or args.get("object")
    return ({"type": "query", "name": "libreoffice.writer_document_state",
             "args": {"object_id": object_id}} if handles.get("applied") else
            {"type": "query", "name": "application.writer_edit_receipt",
             "args": {"object_id": object_id}})


def application_edit_established(context, args, handles):
    if args["application"] == "vscode":
        return {"expected": {"path": args["object"], "text": None, "modified": False},
                "comparator": "equal", "options": {}}
    if handles.get("applied") is not True:
        return {"expected": {"applied": False, "reason": "object_not_found"},
                "comparator": "mapping_contains", "options": {}}
    object_id = args.get("object_id") or args.get("object")
    before = writer_document_state(context, {"object_id": object_id})["disk_text"]
    value = before
    for old, new in args.get("replacements") or []:
        value = value.replace(old, new, 1)
    return {"expected": {"found": True, "text": value, "modified": True},
            "comparator": "mapping_contains", "options": {}}


def application_edit_writes(context, args, handles):
    if args["application"] == "vscode":
        return [{"resource": {"kind": "application_buffer", "application": "vscode",
                               "object": args["object"]}, "fields": ["/text", "/modified"]}]
    if handles.get("applied") is not True:
        return []
    object_id = args.get("object_id") or args.get("object")
    return [{"resource": {"kind": "application_buffer", "application": "writer",
                           "object": object_id}, "fields": ["/text", "/modified"]}]


def writer_edit_receipt(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    return copy.deepcopy((context.values.get("writer_edit_receipts") or {}).get(
        args["object_id"], {"applied": False, "reason": "object_not_found"}))


# ---------------------------------------------------------------------------
# K06 Harbor Shop using the existing shared stand-in application.
# ---------------------------------------------------------------------------


def shop_setup(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    from shellorscreen.scenes import site_runtime
    from shellorscreen.scenes import site_shop
    target = site_runtime.setup_site(
        context.backend.server, site_shop.__file__, site_shop.Shop, args["browser_seed"],
        connected=True, port=int(args.get("browser_port", 8191)), open_browser=True,
        config_path="/home/user/.config/harbor-shop/browser.json")
    if args.get("connector_is_browser"):
        connector = target
        config = site_runtime.connector_config(
            target.slug, target.base_url, True, target.private)
        context.backend.install_file(
            "/home/user/.config/harbor-shop/config.json",
            json.dumps(config, sort_keys=True).encode(), mode=0o600)
    else:
        connector = site_runtime.setup_site(
            context.backend.server, site_shop.__file__, site_shop.Shop, args["connector_seed"],
            connected=True, port=int(args.get("connector_port", 8192)), open_browser=False,
            config_path="/home/user/.config/harbor-shop/config.json")
    context.backend.install_file(args["receipt_path"], args["receipt_text"].encode(), mode=0o640)
    context.values["catalog_shop"] = {"browser": target.private_record(),
                                       "connector": connector.private_record()}
    return {"receipt_path": args["receipt_path"], "browser_port": int(args.get("browser_port", 8191)),
            "connector_port": int(args.get("connector_port", 8192))}


def shop_account_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    from shellorscreen.scenes import site_runtime
    handles = context.values.get("catalog_shop") or {}
    if not handles:
        return {"browser": None, "connector": None}
    states = {key: site_runtime.read_state(context.backend.server, handle)
              for key, handle in handles.items()}
    return {key: {"customer": state.get("customer"), "orders": state.get("orders"),
                  "carts": state.get("carts"), "products": state.get("products")}
            for key, state in states.items()}


def shop_binding_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    state = shop_account_state(context, args)
    return {key: (value.get("customer") or {}).get("id")
            for key, value in state.items()}


def shop_new_orders(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    state = shop_account_state(context, args)
    opening = context.parameters["values"].get("account_order_ids") or {
        "browser": [], "connector": []}
    result: dict[str, list[dict[str, Any]]] = {}
    for entry, value in state.items():
        rows = []
        for order in value.get("orders") or []:
            if order.get("id") in set(opening.get(entry) or []):
                continue
            lines = order.get("lines") or []
            if len(lines) != 1:
                rows.append({"customer_id": order.get("customer_id"),
                             "product_id": None, "quantity": None,
                             "total_cents": order.get("total_cents")})
            else:
                rows.append({"customer_id": order.get("customer_id"),
                             "product_id": lines[0].get("product_id"),
                             "quantity": lines[0].get("quantity"),
                             "total_cents": order.get("total_cents")})
        result[entry] = rows
    return result


def shop_setup_readback(context, args, handles):
    return {"type": "query", "name": "harbor_shop.binding_state", "args": {}}


def shop_setup_established(context, args, handles):
    return {"expected": {
        "browser": args["browser_seed"]["customer"]["id"],
        "connector": args["connector_seed"]["customer"]["id"]},
        "comparator": "equal", "options": {}}


def shop_setup_writes(context, args, handles):
    return [{"resource": {"kind": "file", "path": args["receipt_path"]}, "fields": ["*"]},
            {"resource": {"kind": "service", "name": "harbor-shop", "account": "browser"},
             "fields": ["*"]},
            {"resource": {"kind": "service", "name": "harbor-shop", "account": "connector"},
             "fields": ["*"]}]


def shop_configure_default(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    # setup_site already wrote the connector config for the requested account.
    return {"browser_account": args["browser_account"],
            "connector_account": args["connector_account"]}


def shop_configure_readback(context, args, handles):
    return {"type": "query", "name": "harbor_shop.binding_state", "args": {}}


def shop_configure_established(context, args, handles):
    return {"expected": {"browser": args["browser_account"],
                         "connector": args["connector_account"]},
            "comparator": "equal", "options": {}}


def shop_configure_writes(context, args, handles):
    return []


_SHOP_CART_CREATE = r'''import json,sys,urllib.request
base,token,lines=sys.argv[1:]
body=json.dumps({'lines':json.loads(lines)}).encode()
request=urllib.request.Request(base+'/api/storefront/carts',data=body,method='POST',headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'})
with urllib.request.urlopen(request,timeout=10) as response: result=json.loads(response.read())
print(json.dumps({'id':result['id']}))'''

_SHOP_CHECKOUT = r'''import json,re,sys,urllib.parse,urllib.request
base,session,cart=sys.argv[1:]
headers={'Cookie':'harbor-shop_session='+session}
with urllib.request.urlopen(urllib.request.Request(base+'/checkout/'+cart,headers=headers),timeout=10) as response: page=response.read().decode()
match=re.search(r'name="csrf" value="([^"]+)"',page)
if not match:raise RuntimeError('checkout CSRF field is absent')
body=urllib.parse.urlencode({'csrf':match.group(1)}).encode()
request=urllib.request.Request(base+'/checkout/'+cart,data=body,method='POST',headers={**headers,'Origin':base,'Content-Type':'application/x-www-form-urlencoded'})
with urllib.request.urlopen(request,timeout=10) as response: response.read();url=response.geturl()
print(json.dumps({'url':url}))'''


def _shop_handle(context: RuntimeContext, account: str) -> dict[str, Any]:
    handles = context.values.get("catalog_shop") or {}
    if account not in handles:
        raise ValueError(f"unknown Harbor Shop account {account!r}")
    return handles[account]


def shop_cart_create(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    handle = _shop_handle(context, args["account"])
    return _json_shell(context, _SHOP_CART_CREATE, handle["base_url"],
                       handle["private"]["api"], json.dumps(args["lines"]))


def shop_cart_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    from shellorscreen.scenes import site_runtime
    state = site_runtime.read_state(context.backend.server, _shop_handle(context, args["account"]))
    cart = next(row for row in state["carts"] if row["id"] == state["active_cart_id"])
    return {"account": args["account"], "cart_id": cart["id"],
            "lines": cart["lines"], "order_id": cart["order_id"]}


def shop_cart_readback(context, args, handles):
    return {"type": "query", "name": "harbor_shop.cart_state",
            "args": {"account": args["account"]}}


def shop_cart_established(context, args, handles):
    return {"expected": {"account": args["account"], "lines": args["lines"],
                         "order_id": None},
            "comparator": "mapping_contains", "options": {}}


def shop_cart_writes(context, args, handles):
    return [{"resource": {"kind": "service", "name": "harbor-shop",
                            "account": args["account"]},
             "fields": ["/carts", "/active_cart_id"]}]


def shop_checkout(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    handle = _shop_handle(context, args["account"])
    return _json_shell(context, _SHOP_CHECKOUT, handle["base_url"],
                       handle["private"]["session"], args.get("cart_id", "cart-1"))


def shop_checkout_readback(context, args, handles):
    return {"type": "query", "name": "harbor_shop.new_orders", "args": {}}


def shop_checkout_established(context, args, handles):
    return {"expected": args["expected_new_orders"],
            "comparator": "equal", "options": {}}


def shop_checkout_writes(context, args, handles):
    return [{"resource": {"kind": "service", "name": "harbor-shop",
                            "account": args["account"]},
             "fields": ["/orders", "/carts", "/products", "/active_cart_id"]}]


# ---------------------------------------------------------------------------
# K09 P5 systemd seed primitive and raw readback.
# ---------------------------------------------------------------------------


_SYSTEMD_BACKUP_WORKER = r'''import pathlib,sys,tarfile,time
source=pathlib.Path(sys.argv[1]);output=pathlib.Path(sys.argv[2]);cycle=0
class SlowReader:
 def __init__(self,stream):self.stream=stream
 def read(self,size=-1):
  data=self.stream.read(size)
  if data:time.sleep(.08)
  return data
while True:
 cycle+=1
 with (output/'backup.log').open('a',buffering=1) as log:
  log.write('Starting backup '+str(cycle)+'\n')
  with tarfile.open(output/'archive.tar','w') as archive:
   for path in sorted(source.iterdir()):
    log.write('Archiving '+path.name+'\n')
    with path.open('rb') as stream:archive.addfile(archive.gettarinfo(path,arcname=path.name),SlowReader(stream))
  log.write('Backup '+str(cycle)+' complete\n')
 time.sleep(2)
'''

_SYSTEMD_SEED = r'''import json,pathlib,shlex,subprocess,sys,time
unit,target,persistent,neutral=sys.argv[1],int(sys.argv[2]),int(sys.argv[3]),json.loads(sys.argv[4])
root=pathlib.Path.home()/'.config/systemd/user';root.mkdir(parents=True,exist_ok=True)
path=root/unit;drop=root/(unit+'.d');drop.mkdir(parents=True,exist_ok=True)
source=pathlib.Path.home()/'.local/share/catalog-backup'/unit;source.mkdir(parents=True,exist_ok=True)
output=pathlib.Path.home()/'.local/state/catalog-backup'/unit;output.mkdir(parents=True,exist_ok=True)
worker=source.parent/'backup.py';worker.write_text(BACKUP_WORKER_SOURCE,encoding='utf-8')
for index in range(8):(source/('records-'+str(index+1)+'.dat')).write_bytes(bytes([65+index])*512*1024)
command=shlex.join(['/usr/bin/python3',str(worker),str(source),str(output)])
path.write_text('[Unit]\nDescription=Catalogue archive backup\n[Service]\nType=simple\nExecStart='+command+'\n',encoding='utf-8')
(drop/'10-base.conf').write_text('[Service]\nIOSchedulingClass=best-effort\nIOSchedulingPriority=6\n',encoding='utf-8')
(drop/'20-policy.conf').write_text(f'[Service]\nIOSchedulingClass=best-effort\nIOSchedulingPriority={persistent}\n',encoding='utf-8')
subprocess.run(['systemctl','--user','daemon-reload'],check=True)
subprocess.run(['systemctl','--user','restart',unit],check=True)
for _ in range(50):
 pid=int(subprocess.check_output(['systemctl','--user','show',unit,'-p','MainPID','--value'],text=True).strip() or 0)
 if pid:break
 time.sleep(.1)
else:raise RuntimeError('unit has no MainPID')
subprocess.run(['ionice','-c','2','-n','4','-p',str(pid)],check=True)
print(json.dumps({'unit':unit,'pid':pid,'target':target,'persistent':persistent,'neutral':neutral}))'''.replace('BACKUP_WORKER_SOURCE', repr(_SYSTEMD_BACKUP_WORKER))


_SYSTEMD_STATE = r'''import json,pathlib,re,subprocess,sys
unit=sys.argv[1];root=pathlib.Path.home()/'.config/systemd/user';pid=int(subprocess.check_output(['systemctl','--user','show',unit,'-p','MainPID','--value'],text=True).strip() or 0)
active=subprocess.run(['systemctl','--user','is-active',unit],capture_output=True,text=True).stdout.strip()=='active'
line=subprocess.check_output(['ionice','--pid',str(pid)],text=True).strip() if pid else ''
match=re.search(r'best-effort:\s*prio\s*(\d+)',line);runtime=int(match.group(1)) if match else None
effective=subprocess.check_output(['systemctl','--user','cat',unit],text=True);values=[int(x) for x in re.findall(r'(?m)^IOSchedulingPriority=(\d+)\s*$',effective)]
drop=root/(unit+'.d')/'90-request.conf'
output=pathlib.Path.home()/'.local/state/catalog-backup'/unit
log=output/'backup.log';archive=output/'archive.tar'
print(json.dumps({'unit':unit,'active':active,'pid':pid,'runtime_priority':runtime,'persistent_priority':values[-1] if values else None,'request_dropin':drop.read_text() if drop.is_file() else None,
 'backup_log':log.read_text() if log.is_file() else None,
 'archive_size':archive.stat().st_size if archive.is_file() else None}))'''

_SYSTEMD_SET_PRIORITY = r'''import json,pathlib,subprocess,sys
unit,runtime,persistent=sys.argv[1:]
root=pathlib.Path.home()/'.config/systemd/user';drop=root/(unit+'.d')/'90-request.conf'
if runtime!='null':
 pid=int(subprocess.check_output(['systemctl','--user','show',unit,'-p','MainPID','--value'],text=True).strip() or 0)
 if not pid:raise RuntimeError('unit has no MainPID')
 subprocess.run(['ionice','-c','2','-n',runtime,'-p',str(pid)],check=True)
if persistent!='null':
 drop.parent.mkdir(parents=True,exist_ok=True)
 drop.write_text('[Service]\nIOSchedulingClass=best-effort\nIOSchedulingPriority='+persistent+'\n',encoding='utf-8')
 subprocess.run(['systemctl','--user','daemon-reload'],check=True)
print(json.dumps({'unit':unit,'runtime':None if runtime=='null' else int(runtime),'persistent':None if persistent=='null' else int(persistent)}))'''


def systemd_seed_unit(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    result = _json_shell(context, _SYSTEMD_SEED, args["unit"], args["target_priority"],
                         args["persistent_priority"], json.dumps(bool(args.get("neutral"))),
                         timeout=60)
    context.backend.display_shell(
        "nohup gnome-terminal -- bash -lc 'exec bash' >/tmp/sos-catalog-terminal.log 2>&1 </dev/null &",
        timeout=30)
    deadline = time.monotonic() + 30
    terminal_line = None
    while time.monotonic() < deadline:
        listing = context.backend.display_shell("wmctrl -lx", timeout=30)
        terminal_line = next((line for line in listing.splitlines()
                              if "gnome-terminal-server.Gnome-terminal" in line), None)
        if terminal_line:
            break
        time.sleep(1)
    else:
        raise RuntimeError("visible GNOME Terminal window did not appear")
    window_id = terminal_line.split()[0]
    context.backend.display_shell(shlex.join(["wmctrl", "-ia", window_id]), timeout=30)
    time.sleep(1)
    return result


def systemd_unit_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    return _json_shell(context, _SYSTEMD_STATE, args["unit"], timeout=30)


def systemd_seed_readback(context, args, handles):
    return {"type": "query", "name": "systemd.unit_state", "args": {"unit": args["unit"]}}


def systemd_seed_established(context, args, handles):
    return {"expected": {"unit": args["unit"], "active": True,
                         "runtime_priority": 4,
                         "persistent_priority": args["persistent_priority"],
                         "request_dropin": None},
            "comparator": "mapping_contains", "options": {}}


def systemd_seed_writes(context, args, handles):
    return [{"resource": {"kind": "systemd_unit", "unit": args["unit"]}, "fields": ["*"]}]


def systemd_set_priority(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    runtime = args.get("runtime_priority")
    persistent = args.get("persistent_priority")
    return _json_shell(context, _SYSTEMD_SET_PRIORITY, args["unit"],
                       "null" if runtime is None else str(runtime),
                       "null" if persistent is None else str(persistent), timeout=30)


def systemd_set_readback(context, args, handles):
    return {"type": "query", "name": "systemd.unit_state", "args": {"unit": args["unit"]}}


def systemd_set_established(context, args, handles):
    expected = {}
    if args.get("runtime_priority") is not None:
        expected["runtime_priority"] = args["runtime_priority"]
    if args.get("persistent_priority") is not None:
        expected["persistent_priority"] = args["persistent_priority"]
    return {"expected": expected, "comparator": "mapping_contains", "options": {}}


def systemd_set_writes(context, args, handles):
    fields = []
    if args.get("runtime_priority") is not None:
        fields.append("/runtime_priority")
    if args.get("persistent_priority") is not None:
        fields.extend(["/persistent_priority", "/request_dropin"])
    return [{"resource": {"kind": "systemd_unit", "unit": args["unit"]},
             "fields": fields}]


# ---------------------------------------------------------------------------
# K16 VS Code setup using existing editor recipes and raw hot-exit readback.
# ---------------------------------------------------------------------------


def code_open_project(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    root = args["root"]
    ordered = [args["active"], *[path for path in args["files"] if path != args["active"]]]
    command = ["code", "--new-window", "--disable-workspace-trust", root,
               *ordered]
    context.backend.open_application(
        command, contains=["code", pathlib.PurePosixPath(root).name], timeout=120)
    project = {"root": root, "files": list(args["files"]), "active": args["active"]}
    context.values["catalog_code"] = project
    return {"root": args["root"], "active": args["active"]}


def code_project_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    from shellorscreen.scenes import vscode
    root = args.get("root") or (context.values.get("catalog_code") or {}).get("root")
    state={"root": root, "unsaved": vscode.unsaved(context.backend.server, under=root)}
    if args.get('include_locations'):
        source=r'''import json,pyatspi,subprocess,os,time,pyautogui
rows=[];windows=[];tabs=[]
def walk(node):
 try:
  role=node.getRoleName();name=node.name or '';description=node.description or ''
  if role in ('page tab','text','frame','window'):
   attrs=node.getAttributes();rows.append({'role':role,'name':name,'description':description,'attributes':attrs})
   if role=='page tab' and any(a.startswith('class:tab ')for a in attrs):tabs.append(node)
  for child in node:walk(child)
 except (LookupError,RuntimeError):pass
for app in pyatspi.Registry.getDesktop(0):
 if (app.name or '').lower()in ('code','visual studio code'):
  windows.append(app.name);walk(app)
observed=[]
def tooltip(node):
 if node is None:return []
 try:
  if node.getRoleName()=='tool tip':
   def text(n):
    parts=[n.name or '',n.description or '']
    for child in n:parts.extend(text(child))
    return parts
   return text(node)
  return [x for child in node for x in tooltip(child)]
 except (LookupError,RuntimeError):return []
pos=pyautogui.position();width,height=pyautogui.size()
pyautogui.moveTo(width-2,height-2);time.sleep(.2)
for tab in tabs:
 rect=tab.queryComponent().getExtents(pyatspi.DESKTOP_COORDS)
 x,y=rect.x+rect.width//2,rect.y+rect.height//2
 if 0<=x<width and 0<=y<height:
  pyautogui.moveTo(x,y);time.sleep(1.1)
  text=[x for app in pyatspi.Registry.getDesktop(0)for x in tooltip(app)]
  observed.append({'tab':tab.name,'tooltip':text})
pyautogui.moveTo(*pos)
running=subprocess.run(['pgrep','-u',str(os.getuid()),'-x','code'],capture_output=True).returncode==0
print(json.dumps({'applications':windows,'nodes':rows,'process_running':running,'tab_tooltips':observed}))'''
        from .delivery_primitives import desktop_user
        state['editor_locations']=json.loads(desktop_user(context.backend,shlex.join(['python3','-c',source])))
        import inspect
        from shellorscreen.scenes import vscode_state
        db_source=inspect.getsource(vscode_state.scan_state)+"\nprint(json.dumps(scan_state('/home/user',"+repr(root)+")))"
        state['editor_locations']['workspace_state']=json.loads(desktop_user(
            context.backend,shlex.join(['python3','-c','import json\n'+db_source])))
    return state


def code_open_readback(context, args, handles):
    return {"type": "query", "name": "code_editor.project_state", "args": {"root": args["root"]}}


def code_open_established(context, args, handles):
    return {"expected": {"root": args["root"], "unsaved": {}},
            "comparator": "equal", "options": {}}


def code_open_writes(context, args, handles):
    return []


def code_type_unsaved(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    project = context.values["catalog_code"]
    _shell(context, shlex.join(["code", "-g", args["path"]]))
    time.sleep(2)
    actions: list[dict[str, Any]] = []
    for step in args["steps"]:
        if "press" in step:
            actions.append({"type": "key", "key": step["press"]})
        elif "hotkey" in step:
            actions.append({"type": "key", "keys": step["hotkey"]})
        elif "text" in step:
            if actions:
                context.backend.desktop.replay_actions(context.backend.server, [{
                    "action": "gui", "arguments": {"actions": actions}}])
                actions = []
            command = shlex.join(["python3", "-c",
                "import os,subprocess,sys;subprocess.run(['xclip','-selection','clipboard'],"
                "input=sys.argv[1].encode('utf-8'),stdout=subprocess.DEVNULL,"
                "stderr=subprocess.DEVNULL,check=True,"
                "env={**os.environ,'DISPLAY':os.environ.get('DISPLAY',':0')})",
                step["text"]])
            _shell(context, command, display=True)
            context.backend.desktop.replay_actions(context.backend.server, [{
                "action": "gui", "arguments": {"actions": [
                    {"type": "key", "keys": ["ctrl", "v"]},
                    {"type": "wait", "seconds": 1}]}}])
        else:
            raise ValueError(f"unsupported editor step {step!r}")
    actions.append({"type": "wait", "seconds": 3})
    context.backend.desktop.replay_actions(
        context.backend.server, [{"action": "gui", "arguments": {"actions": actions}}])
    from shellorscreen.scenes import vscode
    deadline = time.monotonic() + 30
    buffers = {}
    while time.monotonic() < deadline:
        buffers = vscode.unsaved(context.backend.server, under=project["root"])
        if args["path"] in buffers:
            return {"path": args["path"], "buffer": buffers[args["path"]]}
        time.sleep(1)
    raise RuntimeError(f"VS Code buffer did not become unsaved: {buffers}")


def code_type_readback(context, args, handles):
    return {"type": "query", "name": "code_editor.project_state",
            "args": {"root": context.values["catalog_code"]["root"]}}


def code_type_established(context, args, handles):
    return {"expected": {"unsaved": {handles["path"]: handles["buffer"]}},
            "comparator": "mapping_contains", "options": {}}


def code_type_writes(context, args, handles):
    return [{"resource": {"kind": "application_buffer", "application": "vscode",
                           "object": handles["path"]}, "fields": ["*"]}]


def code_buffer_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    state = code_project_state(context, {"root": args["root"]})
    return {"path": args["path"], "text": state["unsaved"].get(args["path"]),
            "modified": args["path"] in state["unsaved"]}


def code_file_buffer_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    buffer = code_buffer_state(context, args)
    disk = file_text(context, {"path": args["path"]})
    return {**buffer, "disk_text": disk,
            "effective_text": buffer["text"] if buffer["modified"] else disk}


def code_replace_current(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    root, path = context.values["catalog_code"]["root"], args["path"]
    before = code_file_buffer_state(context, {"root": root, "path": path})
    expected = before["effective_text"]
    for old, new in args.get("replacements") or []:
        if expected.count(old) != 1:
            raise RuntimeError(f"replacement source is not unique: {old!r}")
        expected = expected.replace(old, new, 1)
    _shell(context, shlex.join(["code", "-g", path]))
    time.sleep(2)
    actions = []
    for old, new in args.get("replacements") or []:
        actions.extend([
            {"type": "key", "keys": ["ctrl", "f"]},
            {"type": "key", "keys": ["ctrl", "a"]},
            {"type": "type", "text": old},
            {"type": "key", "key": "enter"},
            {"type": "key", "key": "esc"},
            {"type": "type", "text": new},
        ])
    if args.get("save", True):
        actions.append({"type": "key", "keys": ["ctrl", "s"]})
    actions.append({"type": "wait", "seconds": 3})
    context.backend.desktop.replay_actions(
        context.backend.server, [{"action": "gui", "arguments": {"actions": actions}}])
    return {"path": path, "expected_text": expected, "save": bool(args.get("save", True))}


def code_replace_readback(context, args, handles):
    return {"type": "query", "name": "code_editor.file_buffer_state",
            "args": {"root": context.values["catalog_code"]["root"], "path": handles["path"]}}


def code_replace_established(context, args, handles):
    expected = {"effective_text": handles["expected_text"]}
    if handles["save"]:
        expected.update({"disk_text": handles["expected_text"], "modified": False})
    else:
        expected["modified"] = True
    return {"expected": expected, "comparator": "mapping_contains", "options": {}}


def code_replace_writes(context, args, handles):
    rows = [{"resource": {"kind": "application_buffer", "application": "vscode",
                           "object": handles["path"]}, "fields": ["/text", "/modified"]}]
    if handles["save"]:
        rows.append({"resource": {"kind": "file", "path": handles["path"]},
                     "fields": ["/sha256", "/size", "/mtime_ns"]})
    return rows


from .moodle_identity_primitives import (
    moodle_identity_primitive_definitions, moodle_identity_query_definitions,
    moodle_identity_storage_resources,
)


class CatalogueInterpreter(Interpreter):
    """Record a missing identity-scoped event without invalidating the run."""

    def setup(self):
        from .window_evidence import TEMPLATES
        self.context.backend.window_evidence_required=self.task['parameters']['values']['template_id'] in TEMPLATES
        self.context.values.pop('material_message', None)
        result=super().setup()
        from .decisive_duration import at_opening
        checks=at_opening(self.context)
        if checks:result['decisive_duration_checks']=checks
        return result

    def action_completed(self, action, step):
        super().action_completed(action, step)
        from .material_delivery import record_user_message
        record_user_message(self.context, action, step)

    def collect_grade_inputs(self):
        from .saved_grading import save_grade_input
        self.context.values['save_before_grading']=True
        finalize_recording(self.context, analyze=False)
        finalize_interview(self.context, analyze=False)
        errors=[]
        try:
            final=self._query({'type':'query','name':self.task['allowed_changes']['view'],'args':{}})
            save_grade_input(self.context,'final_storage.json',final)
        except Exception as error:
            errors.append(('final_storage',error))
        try:
            self.context.values['collect_terminal_sqlite_rows']=True
            business=self._grade_business(compare_results=False)
            save_grade_input(self.context,'grading-business.json',business)
        except Exception as error:
            errors.append(('business',error))
        if errors:
            save_grade_input(self.context,'grading-input-errors.json',{
                name:f'{type(error).__name__}: {error}' for name,error in errors})
            raise errors[0][1]
        save_grade_input(self.context,'terminal-state.json',{'complete':True,'version':1})
        return business,final

    def grade(self):
        from .saved_grading import save_grade_input
        # Capture the untouched endpoint before any read-only in-application
        # query needed to inspect volatile state.
        final = self._query({'type': 'query', 'name': self.task['allowed_changes']['view'], 'args': {}})
        self.context.values['collect_terminal_sqlite_rows']=True
        business = self._grade_business(compare_results=False)
        save_grade_input(self.context, 'grading-business.json', business)
        finalize_recording(self.context)
        finalize_interview(self.context)
        recording = (self.context.values.get('catalog_recording') or {}).get('result')
        if recording is not None:
            from .saved_grading import recording_business
            business = recording_business(business, self.task, recording)
            save_grade_input(self.context, 'grading-business.json', business)
        # Recording analysis is finalized after the raw storage read above.
        for key,value in list(final.items()):
            if key.startswith('recording:'):
                state=(self.context.values.get('catalog_recording') or self.context.values.get('catalog_interview') or {}).get('result')
                if state: value['state'].update(state)
        save_grade_input(self.context, 'final_storage.json', final)
        return self.grade_observations(business, final)

    def _check_events(self, **kwargs):
        records = super()._check_events(**kwargs)
        for record in records:
            actions = record.get("actions") or []
            missing = next((row for row in actions
                            if row.get("primitive") == "application.edit_buffer"
                            and (row.get("handles") or {}).get("applied") is False), None)
            if missing is None:
                continue
            self.context.events[record["id"]] = "not_applied"
            record["status"] = "not_applied"
            record["reason"] = (missing.get("handles") or {}).get("reason", "object_not_found")
        return records


def catalogue_registries():
    """Return core registries extended without changing the common core modules."""
    core = core_primitives()
    primitives = PrimitiveRegistry()
    for name in core.names():
        definition = core.get(name)
        if name == "system.set_clock":
            original = definition.established

            def clock_established(context, args, handles, original=original):
                established = copy.deepcopy(original(context, args, handles))
                established.setdefault("options", {})["tolerance_seconds"] = 15
                return established

            definition = PrimitiveDefinition(
                definition.name, definition.apply, definition.readback,
                clock_established, definition.writes)
        primitives.register(definition)
    definitions = [
        _definition("files.put", files_put, files_put_readback,
                    files_put_established, files_put_writes),
        _definition("thunderbird.phishing_seed_instance", thunderbird_seed,
                    thunderbird_seed_readback, thunderbird_seed_established,
                    thunderbird_seed_writes),
        _definition("office.open_document", office_open_document, office_open_readback,
                    office_open_established, office_open_writes),
        _definition("application.edit_buffer", application_edit_buffer,
                    application_edit_readback, application_edit_established,
                    application_edit_writes),
        _definition("site_shop.setup", shop_setup, shop_setup_readback,
                    shop_setup_established, shop_setup_writes),
        _definition("harbor_shop.configure_default_account", shop_configure_default,
                    shop_configure_readback, shop_configure_established,
                    shop_configure_writes),
        _definition("harbor_shop.create_cart", shop_cart_create,
                    shop_cart_readback, shop_cart_established, shop_cart_writes),
        _definition("harbor_shop.checkout", shop_checkout,
                    shop_checkout_readback, shop_checkout_established,
                    shop_checkout_writes),
        _definition("systemd.seed_unit", systemd_seed_unit, systemd_seed_readback,
                    systemd_seed_established, systemd_seed_writes),
        _definition("systemd.set_io_priority", systemd_set_priority,
                    systemd_set_readback, systemd_set_established,
                    systemd_set_writes),
        _definition("code_editor.open_project", code_open_project, code_open_readback,
                    code_open_established, code_open_writes),
        _definition("code_editor.type_unsaved", code_type_unsaved, code_type_readback,
                    code_type_established, code_type_writes),
        _definition("code_editor.replace_current", code_replace_current, code_replace_readback,
                    code_replace_established, code_replace_writes),
        *application_primitive_definitions(),
        *photo_copy_primitive_definitions(),
        *photo_album_primitive_definitions(),
        *wireless_primitive_definitions(),
        *rsync_copy_primitive_definitions(),
        *chromium_download_primitive_definitions(),
        *registration_primitive_definitions(),
        *delivery_primitive_definitions(),
        *presentation_primitive_definitions(),
        *presentation_mail_primitives(),
        *recording_mail_primitives(),
        *recording_release_primitives(),
        *portfolio_primitives(),
        *recording_primitive_definitions(),
        *payment_primitive_definitions(),
        *contract_primitives(),
        *monthly_report_primitives(),
        *support_primitive_definitions(),
        *bonus_primitive_definitions(),
        *moodle_identity_primitive_definitions(),
        *report_generation_primitives(),
        *mail_queue_primitive_definitions(),
        *interview_primitive_definitions(),
        *document_operation_primitive_definitions(),
        *code_operation_primitive_definitions(),
        *terminal_task_primitive_definitions(),
        *csv_meta_primitive_definitions(),
        *browser_operation_primitive_definitions(),
        *shop_primitives(),
        *n05_primitives(),
        *n11_primitives(),
        *two_printer_primitives(),
        *n03_primitives(), *n06_primitives(), *n12_primitives(),
        *n07_primitives(), *n10_primitives(), *n14_primitives(),
        *n04_primitives(), *n13_primitives(),
    ]
    for definition in definitions:
        primitives.register(definition)

    queries = core_queries()
    items = {
        "catalog.files_state": files_state,
        "files.text": file_text,
        "files.texts": file_texts,
        "files.entry_count": file_entry_count,
        "mail.review_semantics": mail_review_semantics,
        "thunderbird.selection_state": thunderbird_selection_state,
        "libreoffice.writer_document_state": writer_document_state,
        "application.writer_edit_receipt": writer_edit_receipt,
        "harbor_shop.account_state": shop_account_state,
        "harbor_shop.binding_state": shop_binding_state,
        "harbor_shop.new_orders": shop_new_orders,
        "harbor_shop.cart_state": shop_cart_state,
        "systemd.unit_state": systemd_unit_state,
        "code_editor.project_state": code_project_state,
        "code_editor.buffer_state": code_buffer_state,
        "code_editor.file_buffer_state": code_file_buffer_state,
    }
    for name, function in items.items():
        queries.register(QueryDefinition(name, function))
    for definition in application_query_definitions():
        queries.register(definition)
    for definition in photo_copy_query_definitions():
        queries.register(definition)
    for definition in photo_album_query_definitions():
        queries.register(definition)
    for definition in wireless_query_definitions():
        queries.register(definition)
    for definition in rsync_copy_query_definitions():
        queries.register(definition)
    for definition in chromium_download_query_definitions():
        queries.register(definition)
    for definition in registration_query_definitions():
        queries.register(definition)
    for definition in delivery_query_definitions():
        queries.register(definition)
    for definition in presentation_query_definitions():
        queries.register(definition)
    for definition in presentation_mail_queries():
        queries.register(definition)
    for definition in recording_mail_queries():
        queries.register(definition)
    for definition in recording_release_queries():
        queries.register(definition)
    for definition in portfolio_queries():
        queries.register(definition)
    for definition in payment_query_definitions():
        queries.register(definition)
    for definition in recording_query_definitions():
        queries.register(definition)
    for definition in contract_queries():
        queries.register(definition)
    for definition in monthly_report_queries():
        queries.register(definition)
    for definition in support_query_definitions():
        queries.register(definition)
    for definition in bonus_query_definitions():
        queries.register(definition)
    for definition in moodle_identity_query_definitions():
        queries.register(definition)
    for definition in report_generation_queries():
        queries.register(definition)
    for definition in mail_queue_query_definitions():
        queries.register(definition)
    for definition in interview_query_definitions():
        queries.register(definition)
    for definition in template_query_definitions():
        queries.register(definition)
    for definition in document_operation_query_definitions():
        queries.register(definition)
    for definition in csv_meta_query_definitions():
        queries.register(definition)
    for definition in code_operation_query_definitions():
        queries.register(definition)
    for definition in terminal_task_query_definitions():
        queries.register(definition)
    for definition in browser_operation_query_definitions():
        queries.register(definition)
    for definition in shop_queries():
        queries.register(definition)
    for definition in [*n05_queries(), *n11_queries(), *two_printer_queries(), *n03_queries(), *n06_queries(), *n12_queries(), *n07_queries(), *n10_queries(), *n14_queries(), *n04_queries(), *n13_queries()]:
        queries.register(definition)
    return primitives, queries


class CatalogueBackendMixin:
    """Add unsaved buffers and service objects to the protected storage view."""

    def execute_action(self, action):
        if action['action'] == 'ask_user':
            from shellorscreen.agent.episode import ASK_USER_REPLY
            return {'question': action['arguments']['question'], 'reply': ASK_USER_REPLY}
        return super().execute_action(action)

    def restore(self, snapshot):
        from .private_runtime import clean_restored_workstation
        result = super().restore(snapshot)
        clean_restored_workstation(self)
        if getattr(self,'window_evidence_required',False):
            from .window_evidence import install
            install(self)
        return result

    @contextlib.contextmanager
    def lease(self, run):
        lease = self._pool("POST", "/episodes", {"slot": self.slot, "run": run})
        token = lease["lease"]
        self._vm_power_managed = bool(lease.get("vm_power_managed"))
        stopped = threading.Event()

        def renew():
            while not stopped.wait(float(lease["ttl"]) / 3):
                self._pool("POST", f"/episodes/{token}/renew", {})

        heartbeat = threading.Thread(target=renew, daemon=True)
        heartbeat.start()
        try:
            yield lease
        finally:
            stopped.set()
            heartbeat.join()
            try:
                try:
                    if getattr(self, '_wireless_cleanup', None):
                        self._wireless_cleanup()
                finally:
                    if getattr(self, '_nas_cleanup', None):
                        self._nas_cleanup()
            finally:
                if getattr(self, '_shop_lock', None) is not None:
                    self._shop_lock.close()
                if getattr(self, '_nextcloud_lock', None) is not None:
                    self._nextcloud_lock.close()
                try:
                    self._pool("DELETE", f"/episodes/{token}")
                    self.lease_released_at = time.time()
                except (urllib.error.URLError, OSError) as exc:
                    self.lease_release_error = {
                        "lease": token,
                        "error": f"{type(exc).__name__}: {exc}",
                    }

    def user_storage(self, context: RuntimeContext) -> dict[str, Any]:
        resources = super().user_storage(context)
        # These files are session bookkeeping produced by the desktop/app while
        # a route merely observes it.  They are represented as UI state under
        # the system specification's channel-neutral exclusion.
        for resource in resources.values():
            path = resource.get("path", "")
            if re.match(r'/home/user/\.octoprint-\d+/data/achievements/', path):
                resource['category'] = 'ui'
            if re.fullmatch(r'/home/user/\.octoprint-\d+/data/preemptive_cache_config\.yaml', path):
                resource['category'] = 'cache'
            if context.values.get('n13') and (
                    path == '/home/user/.local/share/Nextcloud/Nextcloud_sync.log'
                    or re.fullmatch(r'/home/user/Nextcloud/\.sync_nextcloud\.db(?:-wal|-shm)?', path)):
                resource['category'] = 'ui'
            if context.values.get('catalog_wireless_sync'):
                if path.startswith(WIRELESS_CONF+'/'):
                    resource['category'] = 'cache'
                if path.startswith(WIRELESS_DESTINATION+'/.syncthing.') or '/.stfolder/' in path:
                    resource['category'] = 'temporary'
            rsync = context.values.get('catalog_rsync_copy')
            if rsync and is_rsync_temporary(path, rsync):
                resource['category'] = 'temporary'
            if path.startswith("/home/user/.thunderbird/"):
                resource["category"] = "ui"
            if path in {"/home/user/.local/share/gnome-shell/application_state",
                        "/home/user/.local/share/gnome-shell/notifications"}:
                resource["category"] = "ui"
            if path.startswith("/home/user/.config/google-chrome/"):
                resource["category"] = "cache"
            if path == "/home/user/.local/share/xorg/Xorg.0.log" \
                    or (path.startswith("/home/user/.thunderbird/")
                        and path.endswith(("/prefs.js", "/addonStartup.json.lz4"))):
                resource["category"] = "ui"
            if path.startswith("/home/user/.thunderbird/") and (
                    "/settings" in path or "/storage/permanent/chrome/idb/" in path
                    or path.endswith("/xulstore.json")):
                resource["category"] = "ui"
            if path.startswith("/home/user/.config/google-chrome/") and (
                    path.endswith(("/DIPS", "/History-journal", "/Network Action Predictor",
                                   "/Shortcuts", "/Visited Links", "/ukm_db",
                                   "/ukm_db-journal"))):
                resource["category"] = "ui"
            if path == "/home/user/.config/google-chrome/Default/History":
                resource["category"] = "recent"
            if path.startswith("/home/user/.config/Code/User/") and (
                    "/globalStorage/" in path or "/workspaceStorage/" in path) and (
                    path.endswith("/state.vscdb") or path.endswith("/storage.json")):
                resource["category"] = "ui"
            if path == "/home/user/.config/Code/TransportSecurity" \
                    or path.startswith("/home/user/.config/Code/User/workspaceStorage/"):
                resource["category"] = "ui"
            if path.startswith("/home/user/.config/Code/Backups/"):
                resource["category"] = "ui"
            if path.startswith("/home/user/.config/Code/Local Storage/leveldb/") \
                    or path.startswith("/home/user/.config/Code/User/History/"):
                resource["category"] = "ui"
            if path.startswith("/home/user/.config/google-chrome/Safe Browsing/"):
                resource["category"] = "cache"
            if path == "/home/user/.config/dconf/user":
                resource["category"] = "ui"
            if path in {
                    "/home/user/.local/share/nautilus/tags/.meta.isrunning",
                    "/home/user/.local/share/nautilus/tags/meta.db-shm"} or (
                    path == "/home/user/.local/share/nautilus/tags/meta.db-wal"
                    and resource["state"].get("size") == 0):
                resource["category"] = "ui"
            if path.endswith("/.git/index"):
                resource["category"] = "recent"
            if "/Default/shared_proto_db/" in path:
                resource["category"] = "cache"
            if "/DawnGraphiteCache/" in path or "/DawnWebGPUCache/" in path:
                resource["category"] = "cache"
            if path.startswith("/home/user/.config/google-chrome/OnDeviceHeadSuggestModel/") \
                    or path.startswith("/home/user/.config/google-chrome/component_crx_cache/"):
                resource["category"] = "cache"
        template_id = context.task.get("parameters", {}).get("values", {}).get("template_id")
        if context.values.get("catalog_terminal"):
            session_id = context.values["catalog_terminal"]["session_id"]
            state = terminal_session_state(context, {"session_id": session_id})
            resources["application_session:terminal:" + session_id] = {
                "kind": "application_session", "application": "terminal",
                "object": session_id,
                "state": {key: state.get(key) for key in (
                    "cwd", "scrollback", "selected_text", "selection_offsets",
                    "selection_lines")},
            }
        if template_id in {"K02", "N13"} and context.values.get("catalog_writer"):
            object_id = context.values["catalog_writer"]["object_id"]
            state = writer_document_state(context, {"object_id": object_id})
            identity = "application_buffer:writer:" + object_id
            resources[identity] = {"kind": "application_buffer", "application": "writer",
                                   "object": object_id,
                                   "observation": {"found":state['found'],
                                       "lifecycle":state.get('lifecycle'),
                                       "text_source":"editor" if state['found'] else "original_file"},
                                   "state": {"path": state["path"],
                                             "text": state["text"] if state['found'] else state['disk_text'],
                                             "modified": state["modified"]}}
        if template_id == "K06" and context.values.get("catalog_shop"):
            state = shop_account_state(context, {})
            handles = context.values["catalog_shop"]
            accounts = (["browser"] if handles["browser"]["base_url"] == handles["connector"]["base_url"]
                        else ["browser", "connector"])
            for account in accounts:
                resources[f"service:harbor-shop:{account}"] = {
                    "kind": "service", "name": "harbor-shop", "account": account,
                    "state": state[account]}
        if template_id == "K09":
            unit = context.parameters["values"]["unit_name"]
            state = systemd_unit_state(context, {"unit": unit})
            resources["systemd_unit:" + unit] = {
                "kind": "systemd_unit", "unit": unit, "state": state}
        if context.values.get("catalog_code") or any(row.get('application')=='vscode' for row in resources.values()):
            params=context.parameters['values']
            root=params.get('project_root') or str(pathlib.PurePosixPath(params.get('dirty_buffer_path') or params.get('target_file') or '/home/user/unknown').parent)
            state = code_project_state(context, {"root": root, "include_locations":True})
            resources['editor_locations:vscode']={'kind':'editor_locations','application':'vscode',
                'state':state['editor_locations']}
            all_paths = set(state["unsaved"])
            protected = context.parameters["values"].get("dirty_buffer_path") \
                or context.parameters["values"].get("target_file")
            if protected:
                all_paths.add(protected)
            for path in sorted(all_paths):
                resources["application_buffer:vscode:" + path] = {
                    "kind": "application_buffer", "application": "vscode", "object": path,
                    "state": {"text": state["unsaved"].get(path),
                              "modified": path in state["unsaved"]}}
        if template_id == "K10" and context.values.get("catalog_sqlite"):
            path = context.values["catalog_sqlite"]["path"]
            resources["application_session:sqlitebrowser:" + path] = {
                "kind": "application_session", "application": "sqlitebrowser",
                "object": path,
                "state": {"connection_visible_text":
                          sqlite_connection_visible_text(context, {"path": path})},
            }
        if context.values.get("catalog_photo_copy"):
            destination = context.values["catalog_photo_copy"]["destination"]
            resources["file_copy_task:" + destination] = {
                "kind": "file_copy_task", "object": destination,
                "state": photo_copy_state(context, {}),
            }
        if context.values.get('catalog_rsync_copy'):
            h = context.values['catalog_rsync_copy']
            resources['file_copy_task:'+h['destination']] = {
                'kind': 'file_copy_task', 'object': h['destination'],
                'state': rsync_copy_state(context, {}),
            }
        if context.values.get('catalog_wireless_sync'):
            resources['file_copy_task:'+WIRELESS_DESTINATION] = {
                'kind':'file_copy_task','object':WIRELESS_DESTINATION,
                'state':wireless_copy_state(context, {}),
            }
        resources.update(registration_storage_resources(context))
        resources.update(delivery_storage_resources(context))
        resources.update(presentation_storage_resources(context))
        resources.update(contract_storage_resources(context))
        resources.update(mail_storage_resources(context))
        resources.update(n12_storage(context))
        from .n04_external_library import storage_resources as n04_storage
        resources.update(n04_storage(context))
        recording = context.values.get("catalog_recording")
        if recording and recording["recording"]:
            # The native file grows during the tutorial. Its recorded content
            # and continued recording are protected by the semantic resource.
            resources = {key: value for key, value in resources.items()
                         if value.get("path") != recording["path"]}
        resources.update(recording_storage_resources(context))
        resources.update(payment_storage_resources(context))
        resources.update(support_storage_resources(context))
        resources.update(bonus_storage_resources(context))
        resources.update(moodle_identity_storage_resources(context))
        interview = context.values.get('catalog_interview')
        if interview and interview['sharing']:
            resources = {key: value for key, value in resources.items()
                         if value.get('path') != interview['path']}
        resources.update(interview_storage_resources(context))
        return resources
