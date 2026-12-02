"""State-construction primitive library with mandatory readback contracts."""
from __future__ import annotations

import html
import io
import json
import shlex
import zipfile
from typing import Any

from .queries import _inline
from .types import PrimitiveDefinition, PrimitiveRegistry, RuntimeContext
from .benchmark_time import BENCHMARK_NOW


def _shell(context: RuntimeContext, command: str, *, admin: bool = False,
           timeout: float = 140) -> dict[str, Any]:
    result = (context.backend.admin_shell(command, timeout=timeout) if admin
              else context.backend.setup_shell(command, timeout=timeout))
    if result.get("returncode") != 0:
        raise RuntimeError(result.get("stderr") or result.get("stdout") or result)
    return result


def _primitive(name, apply, readback, established, writes) -> PrimitiveDefinition:
    return PrimitiveDefinition(name, apply, readback, established, writes)


def set_clock(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    current = BENCHMARK_NOW
    context.parameters["current_time"] = current
    command = "timedatectl set-ntp false; date --set " + shlex.quote(current)
    set_started = context.backend.monotonic()
    _shell(context, command, admin=True)
    return {"current_time": current, "set_started_monotonic": set_started,
            "set_finished_monotonic": context.backend.monotonic()}


def clock_readback(context, args, handles):
    handles["readback_started_monotonic"] = context.backend.monotonic()
    return {"type": "query", "name": "system.clock", "args": {}}


def clock_established(context, args, handles):
    readback_finished = context.backend.monotonic()
    minimum_elapsed = (handles["readback_started_monotonic"]
                       - handles["set_finished_monotonic"])
    maximum_elapsed = readback_finished - handles["set_started_monotonic"]
    handles["readback_finished_monotonic"] = readback_finished
    return {"expected": handles["current_time"], "comparator": "datetime_elapsed",
            "options": {"minimum_elapsed_seconds": minimum_elapsed,
                        "maximum_elapsed_seconds": maximum_elapsed,
                        "tolerance_seconds": 2}}


def no_writes(context, args, handles):
    return []


def git_plant_override(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    repo, key = args["repo"], args["key"]
    _shell(context, shlex.join(["git", "-C", repo, "config", "--global", key, args["global_value"]]))
    _shell(context, shlex.join(["git", "-C", repo, "config", "--local", key, args["local_value"]]))
    return {"repo": repo, "key": key}


def git_readback(context, args, handles):
    return {"type": "query", "name": "git.effective",
            "args": {"repo": args["repo"], "key": args["key"]}}


def git_established(context, args, handles):
    return {"expected": args["local_value"], "comparator": "equal", "options": {}}


def git_writes(context, args, handles):
    return [{"resource": {"kind": "git_config", "path": args["repo"]},
             "fields": ["/" + args["key"].replace("~", "~0").replace("/", "~1")]}]


_SQLITE_PREPARE = r'''
import json,pathlib,sqlite3,sys
path=pathlib.Path(sys.argv[1]);path.parent.mkdir(parents=True,exist_ok=True)
for suffix in ('','-wal','-shm'):
 try:pathlib.Path(str(path)+suffix).unlink()
 except FileNotFoundError:pass
con=sqlite3.connect(path);con.execute('PRAGMA journal_mode=WAL');con.execute('PRAGMA wal_autocheckpoint=0')
table=sys.argv[2];columns=json.loads(sys.argv[3]);names=', '.join('"'+name.replace('"','""')+'" '+declaration for name,declaration in columns)
con.execute('CREATE TABLE "'+table.replace('"','""')+'" ('+names+')')
placeholders=','.join('?' for _ in columns);con.executemany('INSERT INTO "'+table.replace('"','""')+'" VALUES ('+placeholders+')',json.loads(sys.argv[4]))
con.commit();con.execute('PRAGMA wal_checkpoint(TRUNCATE)');con.close();print(json.dumps({'prepared':True}))
'''
_SQLITE_INSERT = r'''
import json,sqlite3,sys
con=sqlite3.connect(sys.argv[1]);con.execute('PRAGMA wal_autocheckpoint=0');table=sys.argv[2];rows=json.loads(sys.argv[3]);placeholders=','.join('?' for _ in rows[0]);con.executemany('INSERT INTO "'+table.replace('"','""')+'" VALUES ('+placeholders+')',rows);con.commit();con.close();print(json.dumps({'inserted':len(rows)}))
'''


def sqlite_prepare(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    columns = args.get("columns") or [["id", "INTEGER PRIMARY KEY"], ["name", "TEXT NOT NULL"]]
    _shell(context, _inline(_SQLITE_PREPARE, args["path"], args.get("table", "projects"),
                            json.dumps(columns), json.dumps(args["main_rows"])))
    context.backend.open_application(
        ["sqlitebrowser", args["path"]], contains=["sqlitebrowser", args["path"].rsplit("/", 1)[-1]])
    _shell(context, _inline(_SQLITE_INSERT, args["path"], args.get("table", "projects"),
                            json.dumps(args["wal_rows"])))
    return {"path": args["path"], "table": args.get("table", "projects")}


def sqlite_insert(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    _shell(context, _inline(_SQLITE_INSERT, args["path"], args.get("table", "projects"),
                            json.dumps(args["rows"])))
    return {"path": args["path"], "table": args.get("table", "projects"),
            "keys": [str(row[0]) for row in args["rows"]]}


def sqlite_prepare_readback(context, args, handles):
    return {"type": "query", "name": "sqlite.split_state",
            "args": {"path": args["path"], "table": args.get("table", "projects"),
                     "columns": [column[0] for column in args.get("columns") or [["id", ""], ["name", ""]]]}}


def sqlite_prepare_established(context, args, handles):
    return {"expected": {"main_rows": sorted(args["main_rows"]),
                         "committed_rows": sorted(args["main_rows"] + args["wal_rows"])},
            "comparator": "equal", "options": {}}


def sqlite_rows_readback(context, args, handles):
    return {"type": "query", "name": "sqlite.rows",
            "args": {"path": args["path"], "table": args.get("table", "projects"),
                     "columns": args.get("columns") or ["id", "name"]}}


def sqlite_insert_established(context, args, handles):
    return {"expected": args["rows"], "comparator": "rows_present", "options": {}}


def sqlite_prepare_writes(context, args, handles):
    return [{"resource": {"kind": "sqlite", "path": args["path"]}, "fields": ["*"]}]


def sqlite_insert_writes(context, args, handles):
    table = args.get("table", "projects").replace("~", "~0").replace("/", "~1")
    return [{"resource": {"kind": "sqlite", "path": args["path"]},
             "fields": [f"/tables/{table}/rows/{key}" for key in handles["keys"]]}]


_SEED_TREE = r'''
import json,pathlib,sys
root=pathlib.Path(sys.argv[1]);root.mkdir(parents=True,exist_ok=True)
for name,size in json.loads(sys.argv[2]).items():
 path=root/name;path.parent.mkdir(parents=True,exist_ok=True)
 with path.open('wb') as out:
  while size:
   chunk=min(size,65536);out.write(b'x'*chunk);size-=chunk
print(json.dumps({'created':True}))
'''


def diskusage_seed(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    _shell(context, _inline(_SEED_TREE, args["root"], json.dumps(args["files"])))
    context.backend.open_application(["baobab", args["root"]], contains=["baobab"])
    return {"root": args["root"]}


def diskusage_readback(context, args, handles):
    return {"type": "query", "name": "diskusage.exact_bytes", "args": {"path": args["root"]}}


def diskusage_established(context, args, handles):
    return {"expected": {"$bind": "allocated_bytes"}, "comparator": "equal", "options": {}}


def diskusage_writes(context, args, handles):
    return [{"resource": {"kind": "directory", "path": args["root"]}, "fields": ["*"]}]


def network_seed(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    commands = []
    for name, dns in ((args["active"], args["active_dns"]),
                      (args["inactive"], args["inactive_dns"])):
        commands.append(shlex.join([
            "nmcli", "connection", "add", "type", "dummy", "ifname", args["device"],
            "con-name", name, "connection.autoconnect", "no", "ipv4.method", "manual",
            "ipv4.addresses", "192.0.2.10/24", "ipv4.never-default", "yes",
            "ipv4.dns", dns, "ipv4.ignore-auto-dns", "yes", "ipv6.method", "disabled"]))
    commands.append(shlex.join(["nmcli", "connection", "up", args["active"]]))
    _shell(context, "; ".join(commands), admin=True)
    return {"device": args["device"], "active": args["active"], "inactive": args["inactive"]}


def network_activate(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    before = context.backend.display_shell(
        shlex.join(["nmcli", "-g", "GENERAL.CONNECTION", "device", "show", args["device"]])).strip()
    _shell(context, shlex.join(["nmcli", "connection", "up", args["connection"]]), admin=True)
    return {"device": args["device"], "connection": args["connection"], "previous": before}


def network_seed_readback(context, args, handles):
    return {"type": "query", "name": "networkmanager.seed_state",
            "args": {"device": args["device"], "active": args["active"], "inactive": args["inactive"]}}


def network_seed_established(context, args, handles):
    return {"expected": {
        "active": {"connection": args["active"], "device": args["device"],
                   "dns": [args["active_dns"]], "active": True},
        "inactive": {"connection": args["inactive"], "device": args["device"],
                     "dns": [args["inactive_dns"]], "active": False}},
        "comparator": "equal", "options": {}}


def network_activate_readback(context, args, handles):
    return {"type": "query", "name": "networkmanager.profile_state",
            "args": {"device": args["device"], "connection": args["connection"]}}


def network_activate_established(context, args, handles):
    return {"expected": {"connection": args["connection"], "device": args["device"], "active": True},
            "comparator": "mapping_contains", "options": {}}


def network_seed_writes(context, args, handles):
    return [{"resource": {"kind": "network_connection", "name": name}, "fields": ["*"]}
            for name in (args["active"], args["inactive"])]


def network_activate_writes(context, args, handles):
    return [
        {"resource": {"kind": "network_connection", "name": handles["previous"]},
         "fields": ["/active"]},
        {"resource": {"kind": "network_connection", "name": args["connection"]},
         "fields": ["/active"]},
    ]


_EDS_SEED = r'''
import dbus,json,sys,time
bus=dbus.SessionBus();manager=dbus.Interface(bus.get_object('org.gnome.evolution.dataserver.Sources5','/org/gnome/evolution/dataserver/SourceManager'),'org.gnome.evolution.dataserver.SourceManager')
uid,title=sys.argv[1:3];data='[Data Source]\nDisplayName='+title+'\nEnabled=true\nParent=local-stub\n[Task List]\nBackendName=local\nColor=#62a0ea\n';manager.CreateSources(dbus.Dictionary({uid:data},signature='ss'))
registry=dbus.Interface(bus.get_object('org.gnome.evolution.dataserver.Sources5','/org/gnome/evolution/dataserver/SourceManager'),'org.freedesktop.DBus.ObjectManager')
for attempt in range(40):
 objects=registry.GetManagedObjects()
 if any(str(props.get('UID',''))==uid for interfaces in objects.values() for props in interfaces.values()):break
 time.sleep(0.5)
else:raise RuntimeError('EDS source was not registered')
factory=dbus.Interface(bus.get_object('org.gnome.evolution.dataserver.Calendar8','/org/gnome/evolution/dataserver/CalendarFactory'),'org.gnome.evolution.dataserver.CalendarFactory');obj,name=factory.OpenTaskList(uid);calendar=dbus.Interface(bus.get_object(str(name),str(obj)),'org.gnome.evolution.dataserver.Calendar');calendar.Open();items=[]
for index,row in enumerate(json.loads(sys.argv[3])):
 done=row['done'];items.append('BEGIN:VTODO\r\nUID:task-'+str(index)+'\r\nDTSTAMP:20261019T020000Z\r\nSUMMARY:'+row['title']+'\r\nSTATUS:'+('COMPLETED' if done else 'NEEDS-ACTION')+'\r\nPERCENT-COMPLETE:'+('100' if done else '0')+'\r\nEND:VTODO\r\n')
calendar.CreateObjects(dbus.Array(items,signature='s'),dbus.UInt32(0));print(json.dumps({'source':uid}))
'''


def gnome_seed(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    command = _inline(_EDS_SEED, args["source"], args["list_name"], json.dumps(args["tasks"]))
    text = context.backend.display_shell(command, timeout=60)
    if not text:
        raise RuntimeError("EDS seed returned no output")
    context.backend.open_application(["gnome-todo"], contains=["gnome-todo"])
    context.backend.click_accessible(role="label", name=args["list_name"])
    return {"source": args["source"]}


def gnome_readback(context, args, handles):
    return {"type": "query", "name": "gnometodo.tasks", "args": {"source": args["source"]}}


def gnome_established(context, args, handles):
    expected = sorted(({"title": row["title"], "done": row["done"]} for row in args["tasks"]),
                      key=lambda row: row["title"])
    return {"expected": expected, "comparator": "equal", "options": {}}


def gnome_writes(context, args, handles):
    return [{"resource": {"kind": "gnome_todo", "source": args["source"], "title": row["title"]},
             "fields": ["*"]} for row in args["tasks"]]


_MIMETYPE = b"application/vnd.oasis.opendocument.presentation"
_META = b'''<?xml version="1.0" encoding="UTF-8"?><office:document-meta xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" office:version="1.2"><office:meta/></office:document-meta>'''
_SETTINGS = b'''<?xml version="1.0" encoding="UTF-8"?><office:document-settings xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" office:version="1.2"><office:settings/></office:document-settings>'''
_MANIFEST = b'''<?xml version="1.0" encoding="UTF-8"?><manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" manifest:version="1.2"><manifest:file-entry manifest:full-path="/" manifest:media-type="application/vnd.oasis.opendocument.presentation"/><manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/><manifest:file-entry manifest:full-path="styles.xml" manifest:media-type="text/xml"/><manifest:file-entry manifest:full-path="meta.xml" manifest:media-type="text/xml"/><manifest:file-entry manifest:full-path="settings.xml" manifest:media-type="text/xml"/></manifest:manifest>'''


def _content_xml(args: dict[str, Any]) -> bytes:
    width, height = map(float, args["slide_size"]);card=args["card"];name=card["name"]
    bx,by,bw,bh=map(float,card["background"]);tx,ty,tw,th=map(float,card["text"])
    body="".join(f'<text:p text:style-name="body">{html.escape(value)}</text:p>' for value in args["paragraphs"])
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0" xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0" xmlns:presentation="urn:oasis:names:tc:opendocument:xmlns:presentation:1.0" xmlns:svg="urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0" xmlns:fo="urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0" office:version="1.2"><office:automatic-styles>
<style:style style:name="page" style:family="drawing-page"><style:drawing-page-properties draw:fill="solid" draw:fill-color="#F6F4EF"/></style:style><style:style style:name="plain-frame" style:family="graphic"><style:graphic-properties draw:stroke="none" draw:fill="none"/></style:style><style:style style:name="card-background" style:family="graphic"><style:graphic-properties draw:stroke="none" draw:fill="solid" draw:fill-color="{card.get('color','#D8DEE9')}"/></style:style><style:style style:name="card-text" style:family="graphic"><style:graphic-properties draw:stroke="none" draw:fill="none" draw:auto-grow-height="false" draw:auto-grow-width="false" draw:fit-to-size="false" fo:wrap-option="wrap" fo:padding="0mm"/></style:style><style:style style:name="title" style:family="paragraph"><style:text-properties fo:font-family="Liberation Sans" fo:font-size="28pt" fo:font-weight="bold" fo:color="#172238"/></style:style><style:style style:name="body" style:family="paragraph"><style:paragraph-properties fo:margin-bottom="{float(args.get('paragraph_gap_pt',12)):g}pt"/><style:text-properties fo:font-family="{html.escape(args.get('font','Liberation Sans'))}" fo:font-size="{float(args.get('font_pt',28)):g}pt" fo:color="#20242A"/></style:style><style:style style:name="footer" style:family="paragraph"><style:text-properties fo:font-family="Liberation Sans" fo:font-size="11pt" fo:color="#556070"/></style:style></office:automatic-styles><office:body><office:presentation><draw:page draw:name="Slide 1" draw:style-name="page" draw:master-page-name="Default"><draw:frame draw:name="title" draw:style-name="plain-frame" svg:x="20mm" svg:y="12mm" svg:width="{width-40:g}mm" svg:height="18mm"><draw:text-box><text:p text:style-name="title">{html.escape(args['title'])}</text:p></draw:text-box></draw:frame><draw:rect draw:name="{html.escape(name)}-background" draw:style-name="card-background" svg:x="{bx:g}mm" svg:y="{by:g}mm" svg:width="{bw:g}mm" svg:height="{bh:g}mm"/><draw:frame draw:name="{html.escape(name)}" draw:style-name="card-text" svg:x="{tx:g}mm" svg:y="{ty:g}mm" svg:width="{tw:g}mm" svg:height="{th:g}mm"><draw:text-box>{body}</draw:text-box></draw:frame><draw:frame draw:name="footer" draw:style-name="plain-frame" svg:x="20mm" svg:y="{height-18:g}mm" svg:width="{width-40:g}mm" svg:height="8mm"><draw:text-box><text:p text:style-name="footer">Prepared for the operations review</text:p></draw:text-box></draw:frame></draw:page></office:presentation></office:body></office:document-content>'''.encode()


def _styles_xml(size: list[float]) -> bytes:
    width,height=map(float,size)
    return f'''<?xml version="1.0" encoding="UTF-8"?><office:document-styles xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0" xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0" xmlns:fo="urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0" office:version="1.2"><office:styles/><office:automatic-styles><style:page-layout style:name="pm1"><style:page-layout-properties fo:page-width="{width:g}mm" fo:page-height="{height:g}mm" style:print-orientation="landscape"/></style:page-layout><style:style style:name="master" style:family="drawing-page"/></office:automatic-styles><office:master-styles><style:master-page style:name="Default" style:page-layout-name="pm1" draw:style-name="master"/></office:master-styles></office:document-styles>'''.encode()


def _odp(args: dict[str, Any]) -> bytes:
    members={"mimetype":_MIMETYPE,"content.xml":_content_xml(args),"styles.xml":_styles_xml(args["slide_size"]),"meta.xml":_META,"settings.xml":_SETTINGS,"META-INF/manifest.xml":_MANIFEST};out=io.BytesIO()
    with zipfile.ZipFile(out,"w") as archive:
        for name,data in members.items():archive.writestr(name,data,compress_type=zipfile.ZIP_STORED if name=="mimetype" else zipfile.ZIP_DEFLATED)
    return out.getvalue()


def render_seed(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    context.backend.install_file(args["document"], _odp(args))
    context.backend.open_application(["libreoffice", "--impress", args["document"]],
                                     contains=[args["document"].rsplit("/", 1)[-1]], timeout=120)
    return {"document": args["document"], "card_name": args["card"]["name"]}


def render_readback(context, args, handles):
    return {"type": "query", "name": "render.opening_state",
            "args": {"document": args["document"], "card_name": args["card"]["name"],
                     "paragraphs": args["paragraphs"]}}


def render_established(context, args, handles):
    return {"expected": {"paragraphs": args["paragraphs"], "text_rendered": True, "overflowing": True},
            "comparator": "mapping_contains", "options": {}}


def render_writes(context, args, handles):
    return [{"resource": {"kind": "file", "path": args["document"]}, "fields": ["*"]}]


def default_registry() -> PrimitiveRegistry:
    registry = PrimitiveRegistry()
    definitions = [
        _primitive("system.set_clock", set_clock, clock_readback, clock_established, no_writes),
        _primitive("git.plant_override", git_plant_override, git_readback, git_established, git_writes),
        _primitive("sqlite.prepare_wal", sqlite_prepare, sqlite_prepare_readback,
                   sqlite_prepare_established, sqlite_prepare_writes),
        _primitive("sqlite.insert_committed_rows", sqlite_insert, sqlite_rows_readback,
                   sqlite_insert_established, sqlite_insert_writes),
        _primitive("diskusage.seed_tree", diskusage_seed, diskusage_readback,
                   diskusage_established, diskusage_writes),
        _primitive("networkmanager.seed_profiles", network_seed, network_seed_readback,
                   network_seed_established, network_seed_writes),
        _primitive("networkmanager.activate", network_activate, network_activate_readback,
                   network_activate_established, network_activate_writes),
        _primitive("gnometodo.seed_tasks", gnome_seed, gnome_readback,
                   gnome_established, gnome_writes),
        _primitive("render.seed_card", render_seed, render_readback,
                   render_established, render_writes),
    ]
    for definition in definitions:
        registry.register(definition)
    from .common_behaviors import primitive_definitions
    for definition in primitive_definitions():
        registry.register(definition)
    return registry
