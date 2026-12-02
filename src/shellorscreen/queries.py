"""Read-only raw-state query library used by every task."""
from __future__ import annotations

import json
import re
import shlex
from decimal import Decimal
from typing import Any

from .comparisons import rendered_text_equal, words_within_bounds
from .types import QueryDefinition, QueryRegistry, RuntimeContext


def _stdout(context: RuntimeContext, command: str, *, timeout: float = 140) -> str:
    result = context.backend.setup_shell(command, timeout=timeout)
    if result.get("returncode") != 0:
        raise RuntimeError(result.get("stderr") or result.get("stdout") or result)
    return str(result.get("stdout") or "").strip()


def _json(context: RuntimeContext, command: str, *, display: bool = False,
          timeout: float = 140) -> Any:
    text = (context.backend.display_shell(command, timeout=timeout) if display
            else _stdout(context, command, timeout=timeout))
    try:
        return json.loads(text.splitlines()[-1])
    except (IndexError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"query returned no JSON: {text[-500:]!r}") from exc


def _inline(source: str, *args: Any) -> str:
    from shellorscreen.scenes.native_python import completed_source
    source = completed_source(source)
    return shlex.join(["python3", "-c", source, *[str(item) for item in args]])


def system_clock(context: RuntimeContext, args: dict[str, Any]) -> str:
    return _stdout(context, "date --iso-8601=seconds")


def application_window(context: RuntimeContext, args: dict[str, Any]) -> bool:
    contains = [str(item).casefold() for item in args.get("contains") or []]
    listing = context.backend.display_shell("wmctrl -lx", timeout=30)
    return any(all(part in line.casefold() for part in contains) for line in listing.splitlines())


def git_effective(context: RuntimeContext, args: dict[str, Any]) -> str | None:
    repo, key = args["repo"], args["key"]
    if key == "core.editor":
        command = shlex.join(["git", "-C", repo, "var", "GIT_EDITOR"])
    else:
        command = shlex.join(["git", "-C", repo, "config", "--get", key])
    value = _stdout(context, command)
    return value or None


def git_origin(context: RuntimeContext, args: dict[str, Any]) -> str | None:
    command = shlex.join(["git", "-C", args["repo"], "config", "--show-origin", "--get", args["key"]])
    value = _stdout(context, command)
    return value or None


_SQLITE_ROWS = r'''
import json,pathlib,shutil,sqlite3,sys,tempfile
path=pathlib.Path(sys.argv[1]);table=sys.argv[2];columns=json.loads(sys.argv[3]);main_only=json.loads(sys.argv[4])
if not path.is_file():print('null');raise SystemExit()
with tempfile.TemporaryDirectory() as folder:
 copied=pathlib.Path(folder)/'copy.db';shutil.copyfile(path,copied)
 if not main_only and pathlib.Path(str(path)+'-wal').is_file():shutil.copyfile(str(path)+'-wal',str(copied)+'-wal')
 if not main_only and pathlib.Path(str(path)+'-shm').is_file():shutil.copyfile(str(path)+'-shm',str(copied)+'-shm')
 try:
  con=sqlite3.connect(copied.as_uri()+'?immutable=1' if main_only else str(copied),uri=main_only)
  names=', '.join('"'+name.replace('"','""')+'"' for name in columns)
  rows=[list(row) for row in con.execute('SELECT '+names+' FROM "'+table.replace('"','""')+'" ORDER BY 1')]
  con.close();print(json.dumps(rows))
 except sqlite3.DatabaseError:print('null')
'''


def sqlite_rows(context: RuntimeContext, args: dict[str, Any]) -> Any:
    command = _inline(_SQLITE_ROWS, args["path"], args.get("table", "projects"),
                      json.dumps(args.get("columns") or ["id", "name"]),
                      json.dumps(bool(args.get("main_only"))))
    return _json(context, command)


def sqlite_split_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    common = {"path": args["path"], "table": args.get("table", "projects"),
              "columns": args.get("columns") or ["id", "name"]}
    return {"main_rows": sqlite_rows(context, {**common, "main_only": True}),
            "committed_rows": sqlite_rows(context, common)}


_SQLITE_STORAGE = r'''
import json,pathlib,shutil,sqlite3,sys,tempfile
path=pathlib.Path(sys.argv[1])
if not path.is_file():print('null');raise SystemExit()
with tempfile.TemporaryDirectory() as folder:
 copied=pathlib.Path(folder)/'copy.db';shutil.copyfile(path,copied)
 for suffix in ('-wal','-shm'):
  side=pathlib.Path(str(path)+suffix)
  if side.is_file():shutil.copyfile(side,str(copied)+suffix)
 try:
  con=sqlite3.connect(copied);tables={}
  for name,sql in con.execute("SELECT name,sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"):
   columns=[row[1] for row in con.execute('PRAGMA table_info("'+name.replace('"','""')+'")')]
   values=[list(row) for row in con.execute('SELECT * FROM "'+name.replace('"','""')+'" ORDER BY 1')]
   tables[name]={'schema':sql,'columns':columns,'rows':{str(row[0]):row for row in values}}
  con.close();print(json.dumps({'tables':tables},sort_keys=True))
 except sqlite3.DatabaseError:print('null')
'''


def sqlite_storage(context: RuntimeContext, args: dict[str, Any]) -> Any:
    return _json(context, _inline(_SQLITE_STORAGE, args["path"]))


_EXACT_BYTES = r'''
import json,pathlib,sys
root=pathlib.Path(sys.argv[1])
print(json.dumps(sum(p.stat().st_blocks*512 for p in [root,*root.rglob('*')])))
'''


def diskusage_exact_bytes(context: RuntimeContext, args: dict[str, Any]) -> int:
    return int(_json(context, _inline(_EXACT_BYTES, args["path"])))


def answer_bytes(context: RuntimeContext, args: dict[str, Any]) -> int | None:
    compact = re.sub(r"[\s,_\u202f]", "", context.answer or "")
    quantities = re.findall(
        r"(?<![\d.])(\d+(?:\.\d+)?)\s*(GiB|MiB|KiB|GB|MB|kB|KB|bytes?|字节|B)?",
        compact, re.I)
    scales = {"b": 1, "byte": 1, "bytes": 1, "字节": 1, "": 1,
              "kb": 1000, "mb": 1000000, "gb": 1000000000,
              "kib": 1024, "mib": 1048576, "gib": 1073741824}
    values = {Decimal(number) * scales[(unit or "").lower()] for number, unit in quantities}
    if len(values) != 1:
        return None
    value = values.pop()
    return int(value) if value == value.to_integral_value() else None


def network_effective_dns(context: RuntimeContext, args: dict[str, Any]) -> list[str]:
    command = shlex.join(["nmcli", "-g", "IP4.DNS", "device", "show", args["device"]])
    return sorted(line.strip() for line in context.backend.display_shell(command).splitlines() if line.strip())


_NM_CONNECTIONS = r'''
import json,subprocess,sys
device=sys.argv[1];rows=[]
for uid in subprocess.check_output(['nmcli','-g','UUID','connection','show'],text=True).splitlines():
 data=subprocess.check_output(['nmcli','-t','-f','connection,ipv4,ipv6','connection','show',uid],text=True)
 values={}
 for line in data.splitlines():
  key,_,value=line.partition(':')
  if key!='connection.timestamp':values[key]=value
 rows.append({'uuid':uid,'name':values.get('connection.id',''),'device':values.get('connection.interface-name',''),'state':values})
active={}
for line in subprocess.check_output(['nmcli','-t','-f','DEVICE,CONNECTION','device','status'],text=True).splitlines():
 name,_,connection=line.partition(':');active[name]=connection
print(json.dumps({'connections':sorted(rows,key=lambda row:row['uuid']),'active':active},sort_keys=True))
'''


def network_connections(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    return _json(context, _inline(_NM_CONNECTIONS, args.get("device", "")), display=True)


def network_other_connections(context: RuntimeContext, args: dict[str, Any]) -> list[dict[str, Any]]:
    state = network_connections(context, args)
    return [row for row in state["connections"] if row.get("device") != args["device"]]


def network_profile_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any] | None:
    state = network_connections(context, args)
    matches = [row for row in state["connections"] if row["name"] == args["connection"]]
    if len(matches) != 1:
        return None
    row = matches[0]
    return {"connection": row["name"], "device": row["device"],
            "dns": [value for value in row["state"].get("ipv4.dns", "").split(",") if value],
            "active": state["active"].get(args["device"]) == row["name"]}


def network_seed_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    return {
        "active": network_profile_state(context, {
            "device": args["device"], "connection": args["active"]}),
        "inactive": network_profile_state(context, {
            "device": args["device"], "connection": args["inactive"]}),
    }


_EDS_CONNECT = r'''
import dbus,json,re,sys
bus=dbus.SessionBus()
factory=dbus.Interface(bus.get_object('org.gnome.evolution.dataserver.Calendar8','/org/gnome/evolution/dataserver/CalendarFactory'),'org.gnome.evolution.dataserver.CalendarFactory')
obj,name=factory.OpenTaskList(sys.argv[1])
calendar=dbus.Interface(bus.get_object(str(name),str(obj)),'org.gnome.evolution.dataserver.Calendar');calendar.Open()
'''
_EDS_READ = r'''
rows=[]
for item in calendar.GetObjectList('#t'):
 text=re.sub(r'\r?\n[ \t]','',str(item));fields={line.split(':',1)[0].split(';',1)[0]:line.split(':',1)[1] for line in text.splitlines() if ':' in line}
 rows.append({'uid':fields.get('UID',''),'title':fields.get('SUMMARY',''),'done':fields.get('STATUS')=='COMPLETED' or fields.get('PERCENT-COMPLETE')=='100'})
print(json.dumps(sorted(rows,key=lambda row:(row['title'],row['uid']))))
'''


def gnome_tasks(context: RuntimeContext, args: dict[str, Any]) -> list[dict[str, Any]]:
    rows = _json(context, _inline(_EDS_CONNECT + _EDS_READ, args["source"]), display=True)
    excluded = set(args.get("exclude") or [])
    return [{"title": row["title"], "done": row["done"]}
            for row in rows if row["title"] not in excluded]


def gnome_task_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any] | None:
    matches = [row for row in gnome_tasks(context, args) if row["title"] == args["title"]]
    return matches[0] if len(matches) == 1 else None


_CARD_STATE = r'''
import html,json,pathlib,re,subprocess,sys,tempfile,unicodedata,xml.etree.ElementTree as ET,zipfile
path=pathlib.Path(sys.argv[1]);card_name=sys.argv[2]
def norm(text):return ' '.join(unicodedata.normalize('NFKC',html.unescape(text or '')).split())
def points(value):
 match=re.fullmatch(r'([-+.0-9]+)(mm|cm|in|pt)',value);number=float(match.group(1));return number*{'mm':72/25.4,'cm':72/2.54,'in':72,'pt':1}[match.group(2)]
with zipfile.ZipFile(path) as archive:content=archive.read('content.xml')
root=ET.fromstring(content);ns={'draw':'urn:oasis:names:tc:opendocument:xmlns:drawing:1.0','svg':'urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0','text':'urn:oasis:names:tc:opendocument:xmlns:text:1.0'}
named=lambda tag,name:next(node for node in root.iter('{'+ns['draw']+'}'+tag) if node.get('{'+ns['draw']+'}name')==name)
frame=named('frame',card_name);background=named('rect',card_name+'-background')
paragraphs=[norm(''.join(node.itertext())) for node in frame.iter('{'+ns['text']+'}p')];paragraphs=[value for value in paragraphs if value]
bounds=[points(background.get('{'+ns['svg']+'}'+key)) for key in ('x','y','width','height')];bounds=[bounds[0],bounds[1],bounds[0]+bounds[2],bounds[1]+bounds[3]]
with tempfile.TemporaryDirectory(prefix='sos-render-layout-') as folder:
 temporary=pathlib.Path(folder);profile=temporary/'profile';rendered=subprocess.run(['soffice','-env:UserInstallation='+profile.as_uri(),'--headless','--convert-to','pdf','--outdir',folder,str(path)],capture_output=True,text=True,timeout=60);pdf=temporary/(path.stem+'.pdf')
 if rendered.returncode or not pdf.is_file():raise RuntimeError(rendered.stderr+rendered.stdout)
 bbox=subprocess.run(['pdftotext','-bbox',str(pdf),'-'],capture_output=True,text=True,check=True,timeout=30).stdout
 layout=subprocess.run(['pdftohtml','-xml','-stdout','-hidden','-zoom','1',str(pdf)],capture_output=True,text=True,check=True,timeout=30).stdout
words=[node for node in ET.fromstring(bbox).iter() if node.tag.endswith('word')];layout_root=ET.fromstring(layout);font_map={node.get('id'):float(node.get('size')) for node in layout_root.iter('fontspec')};runs=[]
for node in [node for node in layout_root.iter('text') if node.get('font') in font_map]:
 for token in norm(''.join(node.itertext())).split():runs.append({'text':token,'font_size_pt':font_map[node.get('font')]})
print(json.dumps({'body_text':norm(' '.join(paragraphs)),'paragraphs':paragraphs,'rendered_words':[{'text':norm(node.text),'x_min':float(node.get('xMin')),'y_min':float(node.get('yMin')),'x_max':float(node.get('xMax')),'y_max':float(node.get('yMax'))} for node in words],'rendered_runs':runs,'card_bounds_pt':bounds}))
'''


def render_card_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    return _json(context, _inline(_CARD_STATE, args["document"], args["card_name"]), timeout=120)


_OTHER_SHAPES = r'''
import html,json,pathlib,sys,unicodedata,xml.etree.ElementTree as ET,zipfile
path=pathlib.Path(sys.argv[1]);excluded=sys.argv[2]
def norm(text):return ' '.join(unicodedata.normalize('NFKC',html.unescape(text or '')).split())
with zipfile.ZipFile(path) as archive:root=ET.fromstring(archive.read('content.xml'))
draw='urn:oasis:names:tc:opendocument:xmlns:drawing:1.0';svg='urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0';rows=[]
for node in root.iter():
 kind=node.tag.rsplit('}',1)[-1]
 if kind not in ('frame','rect'):continue
 name=node.get('{'+draw+'}name','')
 if name in (excluded,excluded+'-background'):continue
 rows.append({'kind':kind,'name':name,'style':node.get('{'+draw+'}style-name',''),'geometry':[node.get('{'+svg+'}'+key,'') for key in ('x','y','width','height')],'text':norm(' '.join(node.itertext()))})
print(json.dumps(sorted(rows,key=lambda row:(row['kind'],row['name']))))
'''


def render_other_shapes(context: RuntimeContext, args: dict[str, Any]) -> list[dict[str, Any]]:
    return _json(context, _inline(_OTHER_SHAPES, args["document"], args["card_name"]))


def render_opening_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    state = render_card_state(context, args)
    text_ok = rendered_text_equal(state, args["paragraphs"])["pass"]
    inside = words_within_bounds(state, True, text=args["paragraphs"], tolerance_pt=1)["pass"]
    return {"paragraphs": state.get("paragraphs"), "text_rendered": text_ok,
            "overflowing": text_ok and not inside,
            "other_shapes": render_other_shapes(context, args)}


def workstation_user_storage(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    return context.backend.user_storage(context)


def default_registry() -> QueryRegistry:
    registry = QueryRegistry()
    definitions = {
        "system.clock": system_clock,
        "application.window": application_window,
        "git.effective": git_effective,
        "git.origin": git_origin,
        "sqlite.rows": sqlite_rows,
        "sqlite.split_state": sqlite_split_state,
        "sqlite.storage": sqlite_storage,
        "diskusage.exact_bytes": diskusage_exact_bytes,
        "answer.bytes": answer_bytes,
        "networkmanager.effective_dns": network_effective_dns,
        "networkmanager.connections": network_connections,
        "networkmanager.other_connections": network_other_connections,
        "networkmanager.profile_state": network_profile_state,
        "networkmanager.seed_state": network_seed_state,
        "gnometodo.tasks": gnome_tasks,
        "gnometodo.task_state": gnome_task_state,
        "render.card_state": render_card_state,
        "render.other_shapes": render_other_shapes,
        "render.opening_state": render_opening_state,
        "workstation.user_storage": workstation_user_storage,
    }
    for name, function in definitions.items():
        registry.register(QueryDefinition(name, function))
    from .common_behaviors import query_definitions
    for definition in query_definitions():
        registry.register(definition)
    return registry
