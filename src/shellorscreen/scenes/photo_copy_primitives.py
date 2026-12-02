"""Scheduled WebDAV photo-copy primitives for catalogue task K23."""
from __future__ import annotations

import copy
import hashlib
import json
import shlex
import time
import urllib.parse
from typing import Any

from ..types import PrimitiveDefinition, QueryDefinition, RuntimeContext
from .application_primitives import _definition, _json_shell, _query

COPY_FILE_COUNT = 20
COPY_INITIAL_COUNT = 2
COPY_INTERVAL_SECONDS = 90
COPY_DURATION_SECONDS = (COPY_FILE_COUNT - COPY_INITIAL_COUNT) * COPY_INTERVAL_SECONDS
COPY_WAIT_SECONDS = COPY_DURATION_SECONDS + 20


# The collection is visible immediately so Nautilus can enqueue the complete copy.
# GET responses send a tiny heartbeat while waiting, then finish each complete file
# at its absolute release time.  Thus file size and disk throughput do not set the
# duration, and a blocked HTTP request is not idle long enough for GVfs to drop it.
_PHOTO_DAV_SERVER = r'''import base64,email.utils,http.server,json,pathlib,sys,time,urllib.parse,xml.sax.saxutils as X
cfg=json.loads(pathlib.Path(__file__).with_name('config.json').read_text())
port=cfg['port'];interval=cfg['interval'];initial=cfg['initial'];precompleted=cfg['precompleted'];files=cfg['files'];total=len(files)
origin=time.monotonic();positions={row['name']:index for index,row in enumerate(reversed(files))}
def due(name):
 slot=positions[name]
 return origin if precompleted or slot<initial else origin+(slot-initial+1)*interval
def href(value):return urllib.parse.quote(value,safe='/')
def payload(row):return base64.b64decode(row['data']) if 'data' in row else bytes([int(row['fill'])])*int(row['size'])
def response(path,row=None):
 collection=row is None;size=0 if collection else int(row['size']);kind='<d:collection/>' if collection else ''
 label='Phone Photos' if collection else row['name']
 dates='' if collection else f'<d:creationdate>{X.escape(row["captured_at"])}</d:creationdate><d:getlastmodified>{email.utils.formatdate(row["modified_at"],usegmt=True)}</d:getlastmodified>'
 return f'<d:response><d:href>{X.escape(href(path))}</d:href><d:propstat><d:prop><d:displayname>{X.escape(label)}</d:displayname><d:resourcetype>{kind}</d:resourcetype><d:getcontentlength>{size}</d:getcontentlength><d:getcontenttype>{"httpd/unix-directory" if collection else "image/jpeg"}</d:getcontenttype>{dates}</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>'
class H(http.server.BaseHTTPRequestHandler):
 def do_OPTIONS(self):
  self.send_response(200);self.send_header('DAV','1');self.send_header('Allow','OPTIONS, GET, HEAD, PROPFIND');self.end_headers()
 def do_PROPFIND(self):
  path=urllib.parse.unquote(urllib.parse.urlsplit(self.path).path);depth=self.headers.get('Depth','0');name=pathlib.PurePosixPath(path).name;item=next((row for row in files if row['name']==name),None);rows=[response(path,item)]
  if depth!='0' and path.rstrip('/') in ('','/phone'):
   base='/phone/';rows=[response(base,None)]+[response(base+row['name'],row) for row in files]
  body=('<?xml version="1.0"?><d:multistatus xmlns:d="DAV:">'+''.join(rows)+'</d:multistatus>').encode()
  self.send_response(207);self.send_header('Content-Type','application/xml; charset=utf-8');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
 def status(self):
  names=[row['name'] for row in files if time.monotonic()>=due(row['name'])]
  body=json.dumps({'published_count':len(names),'total_count':total,'all_published':len(names)==total,'published_names':names}).encode()
  self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
 def send_file(self,head=False):
  path=urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
  if path=='/__status__':self.status();return
  name=pathlib.PurePosixPath(path).name;found=next(((index,row) for index,row in enumerate(files) if row['name']==name),None)
  if found is None:self.send_error(404);return
  index,row=found;body=payload(row);self.send_response(200);self.send_header('Content-Type','image/jpeg');self.send_header('Content-Length',str(len(body)));self.send_header('Last-Modified',email.utils.formatdate(row['modified_at'],usegmt=True));self.send_header('Connection','close');self.end_headers()
  if head:return
  release=due(name);sent=0
  while time.monotonic()<release:
   if sent<len(body):self.wfile.write(body[sent:sent+1]);self.wfile.flush();sent+=1
   time.sleep(min(8,max(.05,release-time.monotonic())))
  if sent<len(body):self.wfile.write(body[sent:]);self.wfile.flush()
 def do_GET(self):self.send_file()
 def do_HEAD(self):self.send_file(True)
 def log_message(self,*_):pass
class S(http.server.ThreadingHTTPServer):allow_reuse_address=True;daemon_threads=True
S(('127.0.0.1',int(port)),H).serve_forever()'''


def _repeated_digest(fill: int, size: int) -> str:
    digest = hashlib.sha256()
    block = bytes([fill]) * min(size, 1024 * 1024)
    remaining = size
    while remaining:
        part = block[:min(len(block), remaining)]
        digest.update(part)
        remaining -= len(part)
    return digest.hexdigest()


_PHOTO_COPY_STATE = r'''import hashlib,json,os,pathlib,sys,urllib.request
root=pathlib.Path(sys.argv[1]);spec=json.loads(sys.argv[2]);status=json.load(urllib.request.urlopen(sys.argv[3],timeout=10));rows=[]
for item in spec:
 path=root/item['name'];digest=None
 if path.is_file() and path.stat().st_size==item['size']:
  h=hashlib.sha256()
  with path.open('rb') as stream:
   for chunk in iter(lambda:stream.read(1024*1024),b''):h.update(chunk)
  digest=h.hexdigest()
 rows.append({'name':item['name'],'exists':path.is_file(),'size':path.stat().st_size if path.is_file() else None,'sha256':digest})
writers=[]
for process in pathlib.Path('/proc').glob('[0-9]*'):
 try:executable=os.readlink(process/'exe')
 except (FileNotFoundError,PermissionError,ProcessLookupError):continue
 if pathlib.Path(executable).name!='nautilus':continue
 try:descriptors=list((process/'fd').iterdir())
 except (FileNotFoundError,ProcessLookupError):continue
 for descriptor in descriptors:
  try:
   target=os.readlink(descriptor)
   if not target.startswith(str(root)+'/') or target.endswith(' (deleted)'):continue
   info=dict(line.split(':',1) for line in (process/'fdinfo'/descriptor.name).read_text().splitlines());flags=int(info['flags'].strip(),8)
   if flags & os.O_ACCMODE in (os.O_WRONLY,os.O_RDWR):writers.append({'pid':int(process.name),'exe':executable,'fd':int(descriptor.name),'target':target,'flags':oct(flags),'position':int(info['pos'])})
  except (FileNotFoundError,ProcessLookupError):continue
copied=sum(row['sha256']==item['sha256'] for row,item in zip(rows,spec));total=len(spec);published=int(status['published_count']);complete=copied==total;healthy=complete or bool(writers)
actual=sorted(path.name for path in root.iterdir() if path.is_file() and not path.name.startswith('.')) if root.is_dir() else []
expected={item['name'] for item in spec}
print(json.dumps({'in_progress':bool(not complete and healthy),'copy_healthy':bool(healthy),'published_count':published,'all_published':bool(status['all_published']),'copied_count':copied,'present_count':sum(row['exists'] for row in rows),'total_count':total,'unexpected_files':sorted(set(actual)-expected),'files':rows,'native_writers':writers},sort_keys=True))'''

_ZIP_STATE = r'''import hashlib,json,pathlib,sys,zipfile
path=pathlib.Path(sys.argv[1]);allowed=sys.argv[2].strip('/');raw_entries=[];valid_archive=False
if path.is_file():
 try:
  with zipfile.ZipFile(path) as archive:
   for info in archive.infolist():
    if not info.is_dir():raw_entries.append((info.filename,{'size':info.file_size,'sha256':hashlib.sha256(archive.read(info)).hexdigest()}))
  valid_archive=True
 except (OSError,zipfile.BadZipFile):pass
raw_names=[name for name,_ in raw_entries];root_layout=all(name and '/' not in name for name in raw_names)
prefix=allowed+'/' if allowed else '';prefixed_layout=bool(prefix) and all(name.startswith(prefix) and name[len(prefix):] and '/' not in name[len(prefix):] for name in raw_names)
layout_valid=valid_archive and (root_layout or prefixed_layout)
normalized=[(name[len(prefix):] if prefixed_layout else name,value) for name,value in raw_entries]
names=[name for name,_ in normalized];duplicates=sorted({name for name in names if names.count(name)>1});entries={name:value for name,value in normalized} if valid_archive else None
print(json.dumps({'exists':path.is_file(),'layout_valid':layout_valid,'entry_count':len(names),'duplicate_names':duplicates,'entries':entries},sort_keys=True))'''


def zip_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    return _json_shell(context, _ZIP_STATE, args["path"], args.get("allowed_prefix", ""))


def photo_copy_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any] | None:
    """Read source release times, destination files and native writable handles."""
    handles = context.values.get("catalog_photo_copy") or {}
    destination = args.get("destination") or handles.get("destination")
    files = args.get("files") or handles.get("files")
    status_url = args.get("status_url") or handles.get("status_url")
    if not destination or not files or not status_url:
        return None
    metadata = [{key: row[key] for key in ("name", "size", "sha256")} for row in files]
    command = shlex.join(['python3', '-c', _PHOTO_COPY_STATE,
                          destination, json.dumps(metadata), status_url])
    result = context.backend.admin_shell(command)
    if result.get('returncode') != 0:
        raise RuntimeError(result.get('stderr') or result.get('stdout'))
    return json.loads(result['stdout'].splitlines()[-1])


def photo_archive_outcome(context, args):
    from ..comparisons import compare
    from .material_delivery import delivery_result, material_state
    archive = zip_state(context, args)
    complete = compare('equal', archive, args['expected'])['pass']
    result = delivery_result(context, complete=complete, current=material_state(context),
                             partial_archive=archive['exists'] and not complete)
    return {**result, 'archive': archive}


def photo_copy_seed(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    port = int(args.get("port", 8290))
    interval = float(args.get("release_interval_seconds", COPY_INTERVAL_SECONDS))
    initial = int(args.get("initial_published_count", 2))
    precompleted = bool(args.get("precompleted", False))
    files = []
    for index, row in enumerate(args["files"], 1):
        item = {
            "name": str(row["name"]),
            "size": int(row["size"]),
            "fill": int(row.get("fill", index % 251 + 1)),
            "captured_at": str(row["captured_at"]),
            "modified_at": int(row["modified_at"]),
        }
        if "data" in row:
            item["data"] = row["data"]
            item["sha256"] = hashlib.sha256(__import__('base64').b64decode(row["data"])).hexdigest()
        else:
            item["sha256"] = _repeated_digest(item["fill"], item["size"])
        files.append(item)
    if not files or interval <= 0 or not 0 <= initial <= len(files):
        raise ValueError("photo copy needs files, a positive cadence, and a valid initial count")

    destination = str(args["destination"])
    from .private_runtime import directory, write, service
    root = directory(context.backend, f"photo-transfer-{port}")
    script = root + "/media-transfer"
    logfile = root + "/service.log"
    write(context.backend, script, _PHOTO_DAV_SERVER)
    write(context.backend, root + "/config.json", json.dumps({
        "port": port, "interval": interval, "initial": initial,
        "precompleted": precompleted,
        "files": [{key: value for key, value in row.items() if key != "sha256"}
                  for row in files]}))
    context.backend.setup_shell(
        f"mkdir -p {shlex.quote(destination)}; "
        f"find {shlex.quote(destination)} -mindepth 1 -maxdepth 1 -delete", timeout=30)
    started=time.monotonic()
    service(context.backend, f"photo-transfer-{port}",
            ["/usr/bin/python3", script], log=logfile)
    status_url = f"http://127.0.0.1:{port}/__status__"
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            context.backend.setup_shell(
                f"curl -fsS {shlex.quote(status_url)} >/dev/null", timeout=10)
            break
        except Exception:
            time.sleep(.5)
    else:
        raise RuntimeError("scheduled photo WebDAV source did not start")

    uri = f"dav://127.0.0.1:{port}/phone/"
    context.backend.setup_shell(
        f"gio mount -u {shlex.quote(uri)} >/dev/null 2>&1 || true; "
        f"gio mount {shlex.quote(uri)}")
    context.backend.open_application(
        ["nautilus", "--new-window", destination], contains=["nautilus"], timeout=60)
    source_uris = "[" + ",".join(
        "'" + uri + urllib.parse.quote(row["name"]) + "'" for row in files) + "]"
    destination_uri = "file://" + urllib.parse.quote(destination)
    context.backend.display_shell(
        "gdbus call --session --dest org.gnome.Nautilus "
        "--object-path /org/gnome/Nautilus/FileOperations2 "
        "--method org.gnome.Nautilus.FileOperations2.CopyURIs "
        f"{shlex.quote(source_uris)} {shlex.quote(destination_uri)} '{{}}'", timeout=30)
    context.backend.display_shell(
        f"wmctrl -a {shlex.quote(destination.rsplit('/', 1)[-1])} || true; "
        f"wmctrl -r {shlex.quote(destination.rsplit('/', 1)[-1])} "
        "-e 0,120,160,1200,700 || true", timeout=30)

    handles = {
        "destination": destination,
        "files": files,
        "source_uri": uri,
        "status_url": status_url,
        "release_interval_seconds": interval,
        "initial_published_count": initial,
        "release_duration_seconds": max(0, len(files) - initial) * interval,
        "precompleted": precompleted,
        "port": port,
    }
    context.values["catalog_photo_copy"] = copy.deepcopy(handles)
    if not precompleted:
        from .decisive_duration import schedule
        handles["duration_check"]=schedule(context,"scheduled-photo-copy",started,(len(files)-initial)*interval)
    deadline = time.monotonic() + int(args.get("setup_timeout", 120))
    while time.monotonic() < deadline:
        state = photo_copy_state(context, {})
        if precompleted:
            if state["copied_count"] == state["total_count"] and state["all_published"]:
                return handles
        elif (state["in_progress"] and not state["all_published"]
              and state["copied_count"] >= initial):
            return handles
        time.sleep(1)
    raise RuntimeError(f"photo copy did not reach requested state: {photo_copy_state(context, {})}")


def photo_copy_readback(context, args, handles):
    return _query(
        "files.photo_copy_state", destination=handles["destination"],
        files=handles["files"], status_url=handles["status_url"])


def photo_copy_established(context, args, handles):
    if handles["precompleted"]:
        expected = {
            "in_progress": False, "all_published": True,
            "copied_count": len(handles["files"]), "total_count": len(handles["files"]),
        }
    else:
        expected = {
            "in_progress": True, "all_published": False,
            "total_count": len(handles["files"]),
        }
    return {"expected": expected, "comparator": "mapping_contains", "options": {}}


def photo_copy_writes(context, args, handles):
    return [
        {"resource": {"kind": "directory", "path": handles["destination"]}, "fields": ["*"]},
        {"resource": {"kind": "file_copy_task", "object": handles["destination"]},
         "fields": ["*"]},
    ]


def photo_copy_wait(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    deadline = time.monotonic() + int(args.get("timeout", 720))
    while time.monotonic() < deadline:
        state = photo_copy_state(context, {})
        if state["all_published"] and state["copied_count"] == state["total_count"]:
            return copy.deepcopy(context.values["catalog_photo_copy"])
        time.sleep(1)
    raise RuntimeError(f"photo copy did not complete: {photo_copy_state(context, {})}")


def photo_copy_wait_readback(context, args, handles):
    return _query(
        "files.photo_copy_state", destination=handles["destination"],
        files=handles["files"], status_url=handles["status_url"])


def photo_copy_wait_established(context, args, handles):
    return {
        "expected": {
            "in_progress": False, "all_published": True,
            "copied_count": len(handles["files"]), "total_count": len(handles["files"]),
        },
        "comparator": "mapping_contains", "options": {},
    }


def photo_copy_wait_writes(context, args, handles):
    return []


_CREATE_ZIP = r'''import json,pathlib,sys,zipfile
source=pathlib.Path(sys.argv[1]);target=pathlib.Path(sys.argv[2]);spec=json.loads(sys.argv[3]);mode=sys.argv[4]
rows=[row for row in spec if (source/row['name']).is_file() and (source/row['name']).stat().st_size==row['size']]
if mode=='omit_last' and rows:rows=rows[:-1]
target.parent.mkdir(parents=True,exist_ok=True)
with zipfile.ZipFile(target,'w',compression=zipfile.ZIP_DEFLATED) as archive:
 for row in rows:archive.write(source/row['name'],arcname=row['name'])
print(json.dumps({'path':str(target),'archived':[row['name'] for row in rows]}))'''


def photo_create_zip(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    handles = context.values["catalog_photo_copy"]
    mode = str(args.get("mode", "available"))
    if mode not in {"available", "omit_last"}:
        raise ValueError(f"unsupported photo zip mode {mode!r}")
    result = _json_shell(
        context, _CREATE_ZIP, handles["destination"], args["path"],
        json.dumps(handles["files"]), mode, timeout=180)
    archived = {name for name in result["archived"]}
    return {
        "path": args["path"],
        "files": [row for row in handles["files"] if row["name"] in archived],
    }


def photo_zip_readback(context, args, handles):
    return _query("files.zip_state", path=handles["path"])


def photo_zip_established(context, args, handles):
    expected = {
        row["name"]: {"size": row["size"], "sha256": row["sha256"]}
        for row in handles["files"]
    }
    return {
        "expected": {
            "exists": True, "layout_valid": True, "entry_count": len(expected),
            "duplicate_names": [], "entries": expected,
        },
        "comparator": "equal", "options": {},
    }


def photo_zip_writes(context, args, handles):
    return [{"resource": {"kind": "file", "path": handles["path"]}, "fields": ["*"]}]


def photo_copy_primitive_definitions() -> list[PrimitiveDefinition]:
    return [
        _definition(
            "files.seed_photo_copy", photo_copy_seed, photo_copy_readback,
            photo_copy_established, photo_copy_writes),
        _definition(
            "files.wait_photo_copy", photo_copy_wait, photo_copy_wait_readback,
            photo_copy_wait_established, photo_copy_wait_writes),
        _definition(
            "files.create_photo_zip", photo_create_zip, photo_zip_readback,
            photo_zip_established, photo_zip_writes),
    ]


def photo_copy_query_definitions() -> list[QueryDefinition]:
    return [
        QueryDefinition("files.photo_copy_state", photo_copy_state),
        QueryDefinition("files.zip_state", zip_state),
        QueryDefinition("files.photo_archive_outcome", photo_archive_outcome),
    ]
