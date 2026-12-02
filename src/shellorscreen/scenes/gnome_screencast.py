"""GNOME screencast PipeWire and accessibility inspection helpers."""
from __future__ import annotations

import json
from typing import Any

from shellorscreen.agent import agent_tools as tools
from shellorscreen.scenes import desktop

STOP_ACCESSIBLE_NAME = "Stop Screencast"
SHIPPED_HEADER = "from __future__ import annotations\nfrom typing import Any\n"


def pipewire_nodes(payload: Any) -> list[dict[str, Any]]:
    """Normalize the node identity fields from one pw-dump response."""
    if isinstance(payload, str):
        payload = json.loads(payload)
    if not isinstance(payload, list):
        return []
    clients = {}
    for item in payload:
        if not isinstance(item, dict) or item.get("type") != "PipeWire:Interface:Client":
            continue
        props = item.get("info", {}).get("props", {})
        if not isinstance(props, dict) or not isinstance(item.get("id"), int):
            continue
        clients[item["id"]] = {
            "process_pid": int(props["application.process.id"])
            if str(props.get("application.process.id", "")).isdigit() else None,
            "process_uid": int(props["pipewire.sec.uid"])
            if str(props.get("pipewire.sec.uid", "")).isdigit() else None,
        }
    nodes = []
    for item in payload:
        if not isinstance(item, dict) or item.get("type") != "PipeWire:Interface:Node":
            continue
        props = item.get("info", {}).get("props", {})
        if not isinstance(props, dict) or not isinstance(item.get("id"), int):
            continue
        client = clients.get(props.get("client.id"), {})
        nodes.append({
            "id": item["id"],
            "media_class": str(props.get("media.class") or ""),
            "node_name": str(props.get("node.name") or ""),
            "application_name": str(props.get("application.name") or ""),
            "process_pid": client.get("process_pid"),
            "process_uid": client.get("process_uid"),
        })
    return sorted(nodes, key=lambda value: value["id"])


def screencast_node_ids(nodes: list[dict[str, Any]]) -> list[int]:
    """Identify GNOME's video-output stream without choosing an unrelated PipeWire node."""
    found = []
    for node in nodes:
        identity = (node.get("node_name", "") + " " + node.get("application_name", "")).lower()
        if node.get("media_class") == "Stream/Output/Video" and (
                "gnome" in identity or "screencast" in identity):
            found.append(int(node["id"]))
    return sorted(found)


def runtime_inventory() -> dict[str, Any]:
    """Inspect live files/processes/PipeWire objects without changing the recording."""
    import glob
    import json
    import os
    import subprocess
    import time

    dumped = subprocess.run(
        ["pw-dump"], capture_output=True, text=True, timeout=15, check=False)
    if dumped.returncode != 0:
        raise RuntimeError(dumped.stderr or "pw-dump failed")
    shell = subprocess.run(
        ["pgrep", "-x", "gnome-shell"], capture_output=True, text=True, check=False)
    files = []
    for path in sorted(glob.glob(os.path.expanduser("~/Videos/Screencasts/*.webm"))):
        value = os.stat(path)
        files.append({"path": path, "inode": value.st_ino, "size": value.st_size,
                      "mtime_ns": value.st_mtime_ns})
    pw_cat_processes = []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            root = f"/proc/{name}"
            with open(root + "/cmdline", "rb") as handle:
                argv = [part.decode("utf-8", "replace")
                        for part in handle.read().split(b"\0") if part]
            uid = os.stat(root).st_uid
        except (OSError, PermissionError):
            continue
        if argv and os.path.basename(argv[0]) == "pw-cat":
            pw_cat_processes.append({"pid": int(name), "uid": uid, "argv": argv})
    return {"nodes": pipewire_nodes(json.loads(dumped.stdout)),
            "gnome_shell_pids": [int(value) for value in shell.stdout.split() if value.isdigit()],
            "pw_cat_processes": sorted(pw_cat_processes, key=lambda value: value["pid"]),
            "webm_files": files, "epoch": time.time()}


def _agent_json(server: str, source: str) -> dict[str, Any]:
    result = tools.run_shell(server, desktop.inline_python(source), truncate=False)
    if result.get("returncode") != 0:
        raise RuntimeError(result.get("stderr") or result.get("guest_error")
                           or result.get("stdout") or "screencast inspection failed")
    try:
        value = json.loads((result.get("stdout") or "").strip().splitlines()[-1])
    except (ValueError, IndexError) as exc:
        raise RuntimeError("screencast inspection returned no JSON") from exc
    if not isinstance(value, dict):
        raise TypeError("screencast inspection returned a non-object")
    return value


def _inventory(server: str) -> dict[str, Any]:
    source = SHIPPED_HEADER + desktop.guest_script(
        [pipewire_nodes, runtime_inventory], "import json\nprint(json.dumps(runtime_inventory()))")
    return _agent_json(server, source)


def screencast_ui_state(server: str) -> dict[str, Any]:
    """Read GNOME Shell's chooser/stop controls without sending input."""
    source = '''import json,pyatspi
desktop=pyatspi.Registry.getDesktop(0)
shell=next((app for app in desktop if app.name=='gnome-shell'),None)
stack=[shell] if shell is not None else []
modes=set();stops=[]
while stack:
 node=stack.pop();name=node.name;state=node.getState()
 if name in ('Selection','Screen','Window') and state.contains(pyatspi.STATE_VISIBLE):modes.add(name)
 if name==STOP_NAME and node.getRoleName()=='push button' and state.contains(pyatspi.STATE_VISIBLE) and state.contains(pyatspi.STATE_SHOWING):
  x,y,w,h=node.queryComponent().getExtents(pyatspi.DESKTOP_COORDS)
  if w>0 and h>0:stops.append({'name':name,'tag':'push-button','coord':[x,y],'size':[w,h],'center':[x+w//2,y+h//2]})
 stack.extend(child for child in node if child is not None)
center=stops[0]['center'] if len(stops)==1 else None
print(json.dumps({'chooser_visible':sorted(modes)==['Screen','Selection','Window'] and center is None,
 'visible_modes':sorted(modes),'stop_visible':center is not None,'stop_center':center,'stop_nodes':stops}))
'''.replace('STOP_NAME', repr(STOP_ACCESSIBLE_NAME))
    result = tools.guest_execute(server, ['python3', '-c', source], shell=False, timeout=30, attempts=1)
    if result.get('returncode') != 0:
        raise RuntimeError(result.get('error') or result.get('message') or 'GNOME recording controls could not be read')
    return json.loads(result['output'])
