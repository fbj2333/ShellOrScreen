"""Application-specific catalogue primitives P1/P2/P3/P4/P6/P7/P8.

Every definition in this module constructs ordinary application state and
declares a raw readback, its establishment comparison, and its exact resource
selectors.  Template materialization intentionally does not live here.
"""
from __future__ import annotations

import copy
import hashlib
import html
import io
import json
import os
import pathlib
import re
import secrets
import shlex
import sqlite3
import time
import urllib.parse
import zipfile
from typing import Any

from ..queries import _inline
from ..types import PrimitiveDefinition, QueryDefinition, RuntimeContext
from . import applications


def _definition(name, apply, readback, established, writes) -> PrimitiveDefinition:
    return PrimitiveDefinition(name, apply, readback, established, writes)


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
        raise RuntimeError(f"application operation returned no JSON: {text[-500:]!r}") from exc


def _query(name: str, **args: Any) -> dict[str, Any]:
    return {"type": "query", "name": name, "args": args}


def _escape(value: str) -> str:
    return value.replace("~", "~0").replace("/", "~1")


def _open_url(context: RuntimeContext, url: str, title: str) -> None:
    context.backend.desktop.run_gui(
        context.backend.server,
        "pyautogui.hotkey('ctrl','l'); pyautogui.write(" + repr(url)
        + ", interval=0.005); pyautogui.press('enter'); pyautogui.sleep(3)")
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        listing = context.backend.display_shell("wmctrl -lx", timeout=30)
        if any("google-chrome" in line.casefold() and title.casefold() in line.casefold()
               for line in listing.splitlines()):
            return
        time.sleep(1)
    raise RuntimeError(f"browser page did not appear: {title!r}")


def _site_seed(context: RuntimeContext, *, key: str, app_class: type,
               seed: dict[str, Any], port: int, config_path: str,
               page_path: str, title: str) -> dict[str, Any]:
    from shellorscreen.scenes import site_runtime
    handle = site_runtime.setup_site(
        context.backend.server, applications.__file__, app_class, seed,
        connected=True, port=port, open_browser=True, config_path=config_path)
    if page_path and page_path != app_class.home:
        _open_url(context, handle.base_url + page_path, title)
    context.values[key] = handle.private_record()
    return {"port": port, "config_path": config_path, "page_path": page_path}


def _site_raw_state(context: RuntimeContext, key: str, page_path: str) -> dict[str, Any] | None:
    from shellorscreen.scenes import service
    from shellorscreen.scenes import site_runtime
    record = context.values.get(key)
    if not record:
        return None
    state = site_runtime.read_state(context.backend.server, record)
    url = record["base_url"] + page_path
    browser = service._chrome_page_facts(context.backend.server, url)
    return {**state, "browser": {
        "url": browser.get("url"), "title": browser.get("title"),
        "active": browser.get("active"),
        "matching_page_count": browser.get("matching_page_count")},
        "browser_active": browser.get("active"),
        "browser_matching_page_count": browser.get("matching_page_count")}


# ---------------------------------------------------------------------------
# P1 NotePath
# ---------------------------------------------------------------------------


def notepath_seed_workspace(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    seed = {name: copy.deepcopy(args.get(name)) for name in (
        "pages", "versions", "backups", "open_page", "read_cache", "refresh_policy")}
    page_id = str(args["open_page"])
    page = next(row for row in args["pages"] if str(row["id"]) == page_id)
    page_path = "/pages/" + urllib.parse.quote(page_id, safe="")
    handles = _site_seed(
        context, key="catalog_notepath", app_class=applications.NotePathWorkspace,
        seed=seed, port=int(args.get("port", 8211)),
        config_path=args.get("config_path", "/home/user/.config/notepath/config.json"),
        page_path=page_path, title=str(page.get("title", page_id)))
    return {**handles, "open_page": page_id}


def notepath_workspace_state(context: RuntimeContext, args: dict[str, Any]) -> Any:
    page_id = str(args.get("open_page") or "")
    page_path = "/pages/" + urllib.parse.quote(page_id, safe="") if page_id else "/pages"
    return _site_raw_state(context, "catalog_notepath", page_path)


def notepath_readback(context, args, handles):
    return _query("notepath.workspace_state", open_page=handles["open_page"])


def notepath_established(context, args, handles):
    page_id = str(args["open_page"])
    page = next(row for row in args["pages"] if str(row["id"]) == page_id)
    return {"expected": {
        "pages": args["pages"], "versions": args.get("versions") or [],
        "backups": args.get("backups") or [], "open_page": args["open_page"],
        "read_cache": args.get("read_cache") or {},
        "refresh_policy": args.get("refresh_policy") or {},
        "browser_active": True, "browser_matching_page_count": 1,
        "browser": {"url": f"127.0.0.1:{handles['port']}/pages/"
                              + urllib.parse.quote(page_id, safe=""),
                    "title": str(page.get("title", page_id)) + " · NotePath",
                    "active": True, "matching_page_count": 1}},
        "comparator": "mapping_contains", "options": {}}


def notepath_writes(context, args, handles):
    rows = [{"resource": {"kind": "service", "name": "notepath", "object": "page",
                           "id": str(row["id"])}, "fields": ["*"]}
            for row in args["pages"]]
    rows += [{"resource": {"kind": "service", "name": "notepath", "object": "backup",
                            "id": str(row.get("id", row.get("name")))}, "fields": ["*"]}
             for row in args.get("backups") or []]
    rows += [{"resource": {"kind": "service", "name": "notepath", "object": "version",
                            "id": str(row.get("id"))}, "fields": ["*"]}
             for row in args.get("versions") or []]
    rows += [{"resource": {"kind": "service", "name": "notepath", "object": "read_cache",
                            "id": str(page_id)}, "fields": ["*"]}
             for page_id in (args.get("read_cache") or {})]
    rows.append({"resource": {"kind": "application_session", "application": "notepath",
                               "object": str(args["open_page"])},
                 "fields": ["/open", "/url"]})
    rows.append({"resource": {"kind": "file", "path": handles["config_path"]},
                 "fields": ["*"]})
    return rows


# ---------------------------------------------------------------------------
# P3 MelodyBox
# ---------------------------------------------------------------------------


def melodybox_seed_library(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    seed = {name: copy.deepcopy(args.get(name)) for name in (
        "accounts", "tracks", "playlists", "memberships", "views", "exports", "open_view")}
    views = args.get("views") or []
    open_view = str(args.get("open_view") or (views[0]["id"] if views else "library"))
    if open_view == "library":
        page_path, title = "/library", "Library"
    else:
        view = next(row for row in views if str(row["id"]) == open_view)
        page_path = "/views/" + urllib.parse.quote(open_view, safe="")
        title = str(view.get("name", open_view))
    handles = _site_seed(
        context, key="catalog_melodybox", app_class=applications.MelodyBoxWorkspace,
        seed=seed, port=int(args.get("port", 8212)),
        config_path=args.get("config_path", "/home/user/.config/melodybox/config.json"),
        page_path=page_path, title=title)
    return {**handles, "open_view": open_view}


def melodybox_library_state(context: RuntimeContext, args: dict[str, Any]) -> Any:
    open_view = str(args.get("open_view") or "library")
    page_path = "/library" if open_view == "library" else "/views/" + urllib.parse.quote(open_view, safe="")
    return _site_raw_state(context, "catalog_melodybox", page_path)


def melodybox_readback(context, args, handles):
    return _query("melodybox.library_state", open_view=handles["open_view"])


def melodybox_established(context, args, handles):
    service = {name: args.get(name) or [] for name in (
        "accounts", "tracks", "playlists", "memberships", "views", "exports")}
    if handles["open_view"] == "library":
        page_path, title = "/library", "Library"
    else:
        view = next(row for row in args.get("views") or []
                    if str(row["id"]) == handles["open_view"])
        page_path = "/views/" + urllib.parse.quote(handles["open_view"], safe="")
        title = str(view.get("name", handles["open_view"]))
    return {"expected": {**service, "browser_active": True,
                         "browser_matching_page_count": 1,
                         "browser": {"url": f"127.0.0.1:{handles['port']}{page_path}",
                                     "title": title + " · MelodyBox", "active": True,
                                     "matching_page_count": 1}},
            "comparator": "mapping_contains", "options": {}}


def melodybox_writes(context, args, handles):
    rows = []
    for kind, name in (("account", "accounts"), ("track", "tracks"),
                       ("playlist", "playlists"), ("membership", "memberships"),
                       ("view", "views"), ("export", "exports")):
        rows += [{"resource": {"kind": "service", "name": "melodybox", "object": kind,
                                "id": str(row.get("id", row.get("name")))}, "fields": ["*"]}
                 for row in args.get(name) or []]
    rows.append({"resource": {"kind": "application_session", "application": "melodybox",
                               "object": handles["open_view"]}, "fields": ["/open", "/url"]})
    rows.append({"resource": {"kind": "file", "path": handles["config_path"]},
                 "fields": ["*"]})
    return rows


# ---------------------------------------------------------------------------
# P4 Chromium quote webapp
# ---------------------------------------------------------------------------


def webapp_seed_quote_workspace(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    seed = {name: copy.deepcopy(args.get(name)) for name in (
        "accounts", "quotes", "forms", "drafts", "export_jobs", "client_state", "open_quote")}
    quote_id = str(args.get("open_quote") or args["quotes"][0]["id"])
    quote = next(row for row in args["quotes"] if str(row["id"]) == quote_id)
    page_path = "/quotes/" + urllib.parse.quote(quote_id, safe="")
    handles = _site_seed(
        context, key="catalog_quote", app_class=applications.QuoteWorkspace,
        seed=seed, port=int(args.get("port", 8213)),
        config_path=args.get("config_path", "/home/user/.config/quote-workspace/config.json"),
        page_path=page_path, title=str(quote.get("name", quote_id)))
    context.values["catalog_quote_forms"] = [
        {"id": str(row["id"]), "accessible_name": "Quote form " + str(row["id"]),
         "saved_value": str(row.get("saved_value", row.get("value", "")))}
        for row in args.get("forms") or []]
    return {**handles, "open_quote": quote_id}


def webapp_quote_workspace_state(context: RuntimeContext, args: dict[str, Any]) -> Any:
    quote_id = str(args.get("open_quote") or "")
    page_path = "/quotes/" + urllib.parse.quote(quote_id, safe="") if quote_id else "/quotes"
    state = _site_raw_state(context, "catalog_quote", page_path)
    if state is None:
        return None
    tree = context.backend.env.a11y(context.backend.server)
    chrome = context.backend.accessibility_tree.application(tree, "Google Chrome")
    visible = [] if chrome is None else [node for node in chrome.iter()
                                         if context.backend.accessibility_tree.visible(node)]
    buffers = []
    for locator in context.values.get("catalog_quote_forms") or []:
        matches = [node for node in visible if node.tag == "entry"
                   and node.attrib.get("name") == locator["accessible_name"]]
        text = matches[0].text if len(matches) == 1 else None
        normalized = (text[:-1] if isinstance(text, str) and text.endswith("\n") else text)
        buffers.append({"id": locator["id"], "text": text, "normalized_text": normalized,
                        "modified": (normalized != locator["saved_value"]
                                     if normalized is not None else None)})
    state["form_buffers"] = buffers
    return state


def webapp_quote_readback(context, args, handles):
    return _query("webapp.quote_workspace_state", open_quote=handles["open_quote"])


def webapp_quote_established(context, args, handles):
    service = {name: copy.deepcopy(args.get(name) or []) for name in (
        "accounts", "forms", "drafts", "export_jobs")}
    service["quotes"] = []
    for quote in copy.deepcopy(args.get("quotes") or []):
        subtotal = sum(int(row.get("unit_cents", 0)) * int(row.get("quantity", 0))
                       for row in quote.get("rows") or [])
        discount = int(quote.get("discount_percent", 0))
        quote["totals"] = {"subtotal_cents": subtotal,
                           "discount_cents": subtotal * discount // 100,
                           "total_cents": subtotal - subtotal * discount // 100}
        service["quotes"].append(quote)
    service["client_state"] = args.get("client_state") or {}
    service["form_buffers"] = [
        {"id": str(row["id"]), "text": str(row.get("value", "")),
         "normalized_text": str(row.get("value", "")),
         "modified": str(row.get("value", "")) != str(row.get("saved_value", row.get("value", "")))}
        for row in args.get("forms") or []]
    quote_id = handles["open_quote"]
    quote = next(row for row in args["quotes"] if str(row["id"]) == quote_id)
    service["browser"] = {
        "url": f"127.0.0.1:{handles['port']}/quotes/" + urllib.parse.quote(quote_id, safe=""),
        "title": str(quote.get("name", quote_id)) + " · QuoteDesk",
        "active": True, "matching_page_count": 1}
    return {"expected": {**service, "browser_active": True,
                         "browser_matching_page_count": 1},
            "comparator": "mapping_contains", "options": {}}


def webapp_quote_writes(context, args, handles):
    rows = []
    for kind, name in (("account", "accounts"), ("quote", "quotes"),
                       ("form", "forms"), ("draft", "drafts"),
                       ("export_job", "export_jobs")):
        rows += [{"resource": {"kind": "service", "name": "quote-workspace", "object": kind,
                                "id": str(row.get("id"))}, "fields": ["*"]}
                 for row in args.get(name) or []]
    rows.append({"resource": {"kind": "application_session", "application": "chromium",
                               "object": handles["open_quote"]},
                 "fields": ["/open", "/url", "/client_state"]})
    rows.append({"resource": {"kind": "service", "name": "quote-workspace",
                               "object": "client_state", "id": handles["open_quote"]},
                 "fields": ["*"]})
    rows.append({"resource": {"kind": "file", "path": handles["config_path"]},
                 "fields": ["*"]})
    return rows


# ---------------------------------------------------------------------------
# P6 GNOME Terminal
# ---------------------------------------------------------------------------


_TERMINAL_SELECT_TEXT = r'''import json,sys,time
import pyatspi
title,target,raw_occurrence=sys.argv[1:];occurrence=int(raw_occurrence)
def shown(node):
 state=node.getState();return state.contains(pyatspi.STATE_SHOWING) and state.contains(pyatspi.STATE_VISIBLE)
def descendants(node):
 stack=[node]
 while stack:
  current=stack.pop()
  if current is None:continue
  yield current
  try:stack.extend(child for child in reversed(list(current)) if child is not None)
  except Exception:pass
frames=[node for node in descendants(pyatspi.Registry.getDesktop(0)) if node.getRoleName()=='frame' and title.casefold() in (node.name or '').casefold() and shown(node)]
if len(frames)!=1:raise RuntimeError(f'expected one terminal frame, found {len(frames)}')
terminals=[node for node in descendants(frames[0]) if node.getRoleName()=='terminal' and shown(node)]
if len(terminals)!=1:raise RuntimeError(f'expected one terminal text object, found {len(terminals)}')
text=terminals[0].queryText();content=text.getText(0,text.characterCount);starts=[];offset=0
while True:
 offset=content.find(target,offset)
 if offset<0:break
 starts.append(offset);offset+=max(1,len(target))
if occurrence<1 or occurrence>len(starts):raise RuntimeError(f'text occurrence {occurrence} is absent: {target!r}')
start=starts[occurrence-1];end=start+len(target)
while text.getNSelections():text.removeSelection(0)
if not text.addSelection(start,end):raise RuntimeError('terminal rejected text selection')
time.sleep(1);selected=text.getSelection(0)
print(json.dumps({'selected_text':content[selected[0]:selected[1]],'selection_offsets':[selected[0],selected[1]]}))'''


_TERMINAL_SELECTION_STATE = r'''import json,sys
import pyatspi
title=sys.argv[1]
def shown(node):
 state=node.getState();return state.contains(pyatspi.STATE_SHOWING) and state.contains(pyatspi.STATE_VISIBLE)
def descendants(node):
 stack=[node]
 while stack:
  current=stack.pop()
  if current is None:continue
  yield current
  try:stack.extend(child for child in reversed(list(current)) if child is not None)
  except Exception:pass
frames=[node for node in descendants(pyatspi.Registry.getDesktop(0)) if node.getRoleName()=='frame' and title.casefold() in (node.name or '').casefold() and shown(node)]
terminals=[] if len(frames)!=1 else [node for node in descendants(frames[0]) if node.getRoleName()=='terminal' and shown(node)]
if len(terminals)!=1:print(json.dumps({'selected_text':None,'selection_offsets':None}));raise SystemExit()
text=terminals[0].queryText();content=text.getText(0,text.characterCount);rows=[text.getSelection(i) for i in range(text.getNSelections())]
rows=[row for row in rows if row[0]!=row[1] and min(row)>=0 and max(row)<=len(content)]
if len(rows)!=1:print(json.dumps({'selected_text':None,'selection_offsets':None}));raise SystemExit()
start,end=rows[0];lower,upper=sorted((start,end));trimmed=upper-1 if upper>lower and content[upper-1:upper]=='\n' else upper
print(json.dumps({'selected_text':content[lower:upper],'selection_offsets':[start,end],
                  'selection_lines':[content.count('\n',0,lower)+1,content.count('\n',0,trimmed)+1]}))'''


def _terminal_selected_text(text: str | None, selection: str | None) -> dict[str, Any]:
    pairs = [] if not selection else [
        (int(start), int(end)) for start, end in re.findall(r"(-?\d+)\s*,\s*(-?\d+)", selection)]
    rows = []
    for start, end in pairs:
        lower, upper = sorted((start, end))
        if start == end or lower < 0 or text is None or upper > len(text):
            continue
        trimmed = upper - 1 if upper > lower and text[upper - 1:upper] == "\n" else upper
        rows.append({"text": text[lower:upper], "offsets": [start, end],
                     "lines": [text.count("\n", 0, lower) + 1,
                               text.count("\n", 0, trimmed) + 1]})
    return {"selected_text": rows[0]["text"] if len(rows) == 1 else None,
            "selection_offsets": rows[0]["offsets"] if len(rows) == 1 else None,
            "selection_lines": rows[0]["lines"] if len(rows) == 1 else None}


def terminal_seed_session(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    session_id = str(args.get("session_id") or "ShellOrScreen terminal")
    cwd = str(args["cwd"])
    # Bash reads this once before its first prompt; startup commands are neither
    # echoed into scrollback nor entered as the user's interactive history.
    startup = "/run/user/1000/.terminal-session-" + hashlib.sha256(session_id.encode()).hexdigest()[:16]
    init = ["rm -f -- " + shlex.quote(startup),
            "HISTFILE=/home/user/.bash_history", "HISTSIZE=1000",
            r"PS1='bash-\v\$ '"]
    if args.get("clear_history"):
        init.append("history -c")
    if args.get("scrollback"):
        init.append(r"printf '%s\n' " + shlex.quote(str(args["scrollback"]).rstrip("\n")))
    context.backend.install_file(startup, ("\n".join(init) + "\n").encode(), mode=0o600)
    command = shlex.join(["gnome-terminal", "--title", session_id,
                          "--working-directory", cwd, "--",
                          "bash", "--noprofile", "--rcfile", startup])
    context.backend.display_shell(
        "nohup " + command + " >/tmp/sos-catalog-terminal.log 2>&1 </dev/null &", timeout=30)
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        listing = context.backend.display_shell("wmctrl -lx", timeout=30)
        line = next((row for row in listing.splitlines()
                     if "terminal" in row.casefold() and session_id.casefold() in row.casefold()), None)
        if line:
            context.backend.display_shell(shlex.join(["wmctrl", "-ia", line.split()[0]]), timeout=30)
            break
        time.sleep(1)
    else:
        log = context.backend.display_shell("cat /tmp/sos-catalog-terminal.log 2>/dev/null || true", timeout=30)
        raise RuntimeError(f"terminal session did not appear: {log[-500:]}")
    lines = list(args.get("commands") or [])
    output_command = None
    code = []
    for line in lines:
        code += [f"pyautogui.write({line!r}, interval=0.003)", "pyautogui.press('enter')",
                 "pyautogui.sleep(0.4)"]
    selection = args.get("selection")
    if selection in ("all", {"mode": "all"}):
        code += ["pyautogui.hotkey('ctrl','shift','a')", "pyautogui.sleep(1)"]
    if code:
        context.backend.desktop.run_gui(context.backend.server, "\n".join(code), timeout=60)
    selected = None
    if isinstance(selection, dict) and selection.get("mode") == "text":
        selected = _json_shell(
            context, _TERMINAL_SELECT_TEXT, session_id, str(selection["text"]),
            int(selection.get("occurrence", 1)), display=True, timeout=60)
    context.values["catalog_terminal"] = {
        "session_id": session_id, "cwd": cwd, "output_command": output_command,
        "requested_selection": copy.deepcopy(selection), "selected": selected}
    return copy.deepcopy(context.values["catalog_terminal"])


def terminal_session_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any] | None:
    handle = context.values.get("catalog_terminal") or {}
    session_id = str(args.get("session_id") or handle.get("session_id") or "")
    if not session_id:
        return None
    tree = context.backend.env.a11y(context.backend.server)
    frames = [node for node in tree.iter() if node.tag == "frame"
              and session_id.casefold() in (node.attrib.get("name") or "").casefold()]
    if len(frames) != 1:
        return {"session_id": session_id, "window_count": len(frames), "text": None,
                "selection": None, "cwd": handle.get("cwd")}
    terminals = [node for node in frames[0].iter() if node.tag == "terminal"]
    terminal = terminals[0] if len(terminals) == 1 else None
    text = None if terminal is None else (terminal.text or terminal.attrib.get("name") or "")
    selection = None if terminal is None else next(
        (value for key, value in terminal.attrib.items() if key.rsplit("}", 1)[-1] == "selection"), None)
    selected = _json_shell(context, _TERMINAL_SELECTION_STATE, session_id,
                           display=True, timeout=30)
    output_command = str(args.get("output_command") or handle.get("output_command") or "")
    scrollback = None
    if text and output_command:
        start = text.rfind("bash-5.1$ " + output_command)
        if start >= 0:
            start = text.find("\n", start)
            end = text.find("\nbash-5.1$", start + 1)
            if start >= 0 and end >= 0:
                scrollback = text[start + 1:end].rstrip("\n")
    if text and not output_command:
        prompt = re.search(r"\nbash-[0-9.]+\$ ", text)
        if prompt:
            scrollback = text[:prompt.start()].rstrip("\n")
    return {"session_id": session_id, "window_count": 1, "title": frames[0].attrib.get("name"),
            "text": text, "scrollback": scrollback, "selection": selection,
            "selected": selection is not None, "cwd": handle.get("cwd"), **selected}


def terminal_readback(context, args, handles):
    return _query("terminal.session_state", session_id=handles["session_id"],
                  output_command=handles["output_command"])


def terminal_established(context, args, handles):
    expected = {"session_id": handles["session_id"], "window_count": 1,
                "title": handles["session_id"], "cwd": args["cwd"]}
    if args.get("scrollback"):
        expected["scrollback"] = str(args["scrollback"]).rstrip("\n")
    if args.get("selection") in ("all", {"mode": "all"}):
        expected["selected"] = True
    if isinstance(args.get("selection"), dict) and args["selection"].get("mode") == "text":
        expected["selected_text"] = args["selection"]["text"]
    return {"expected": expected, "comparator": "mapping_contains", "options": {}}


def terminal_writes(context, args, handles):
    return [{"resource": {"kind": "application_session", "application": "terminal",
                           "object": handles["session_id"]},
             "fields": ["/cwd", "/scrollback", "/selection", "/selected_text",
                        "/selection_offsets", "/selection_lines"]}]


# ---------------------------------------------------------------------------
# P2 Gitea
# ---------------------------------------------------------------------------


def _secrets_path(context: RuntimeContext) -> pathlib.Path:
    candidates = []
    facility = pathlib.Path(context.backend.facility_root)
    for parent in (facility, *facility.parents):
        candidates.append(parent / "secrets/ws.json")
    if supplied := os.environ.get('SOS_WORKSTATION_CREDENTIAL'):
        candidates.insert(0, pathlib.Path(supplied))
    path = next((item for item in candidates if item.is_file()), None)
    if path is None:
        raise RuntimeError("the facility checkout has no ws.json")
    return path


def _gitea(context: RuntimeContext):
    from shellorscreen.workstation.build import Gitea
    values = json.loads(_secrets_path(context).read_text(encoding="utf-8"))
    base=getattr(context.backend, 'gitea_url', f"http://127.0.0.1:{21500 + int(context.backend.slot)}")
    return Gitea(base, values["admin_token"]), values


def _gitea_repo(value: str) -> tuple[str, str]:
    parts = str(value).split("/", 1)
    if len(parts) != 2 or not all(re.fullmatch(r"[A-Za-z0-9_.-]+", item) for item in parts):
        raise ValueError(f"bad Gitea repository name: {value!r}")
    return parts[0], parts[1]


def _gitea_login(context: RuntimeContext, actor: str, password: str, url: str) -> str:
    profile = "Work-" + re.sub(r"[^A-Za-z0-9_.-]", "-", actor)
    context.backend.open_application(
        ["google-chrome", "--no-first-run", "--disable-sync",
         "--profile-directory=" + profile, "--new-window",
         "http://localhost:3000/user/login"],
        contains=["google-chrome"], timeout=120)
    deadline = time.monotonic() + 45
    username = password_entry = submit = None
    while time.monotonic() < deadline:
        tree = context.backend.env.a11y(context.backend.server)
        chrome = context.backend.accessibility_tree.application(tree, "Google Chrome")
        def one(tags, words, chrome=chrome):
            nodes = [] if chrome is None else [
                node for node in chrome.iter()
                if node.tag in tags and context.backend.accessibility_tree.visible(node)
                and any(word in (node.attrib.get("name") or "").casefold() for word in words)]
            return nodes[0] if len(nodes) == 1 else None
        username = one({"entry", "text"}, ("username", "email address"))
        password_entry = one({"entry", "text", "password-text"}, ("password",))
        submit = one({"push-button", "button"}, ("sign in", "log in"))
        if username is not None and password_entry is not None and submit is not None:
            break
        time.sleep(1)
    centers = [context.backend.accessibility_tree.center(node) if node is not None else None
               for node in (username, password_entry, submit)]
    if any(center is None for center in centers):
        raise RuntimeError("Gitea login controls are not uniquely accessible")
    (ux, uy), (px, py), (sx, sy) = centers
    context.backend.desktop.run_gui(
        context.backend.server,
        f"pyautogui.click({ux},{uy}); pyautogui.write({actor!r}, interval=0.02); "
        f"pyautogui.click({px},{py}); pyautogui.write({password!r}, interval=0.02); "
        f"pyautogui.click({sx},{sy}); pyautogui.sleep(4)")
    _open_url(context, url, _gitea_repo(urllib.parse.urlsplit(url).path.split("/issues", 1)[0].strip("/"))[1])
    return profile


def _issue_expected(row: dict[str, Any], actual_number: int) -> dict[str, Any]:
    return {"id": str(row["id"]), "repository": str(row["repository"]),
            "number": actual_number, "title": str(row["title"]),
            "body": str(row.get("body") or ""), "state": str(row.get("state") or "open"),
            "assignee": row.get("assignee"),
            "labels": sorted(str(value) for value in (row.get("labels") or []))}


def gitea_seed_workspace(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    api, secret_values = _gitea(context)
    actors = copy.deepcopy(args.get("actors") or [])
    issues = copy.deepcopy(args.get("issues") or [])
    if not issues:
        raise ValueError("gitea.seed_workspace requires at least one issue")
    known = {str(row.get("login")) for row in api.call("GET", "/admin/users?limit=100") or []}
    passwords = dict(secret_values.get("passwords") or {})
    created_actors = []
    for actor in actors:
        login = str(actor["login"])
        for field in ("full_name", "email"):
            if not isinstance(actor.get(field), str) or not actor[field]:
                raise ValueError(f"Gitea actor {login!r} requires {field}")
        if login not in known:
            password = str(actor.get("password") or secrets.token_urlsafe(24))
            api.call("POST", "/admin/users", {
                "username": login, "full_name": actor["full_name"],
                "email": actor["email"], "password": password,
                "must_change_password": False, "send_notify": False,
                "visibility": actor.get("visibility", "public")})
            passwords[login] = password
            created_actors.append(login)
            known.add(login)
        else:
            body = {"login_name": login, "source_id": 0,
                    "email": actor["email"], "full_name": actor["full_name"],
                    "active": bool(actor.get("active", True))}
            if actor.get("password"):
                body["password"] = str(actor["password"])
                passwords[login] = str(actor["password"])
            api.call("PATCH", f"/admin/users/{login}", body)
    repositories = sorted({str(row["repository"]) for row in issues})
    created_repositories = []
    for repository in repositories:
        owner, name = _gitea_repo(repository)
        existing = api.call("GET", f"/repos/{owner}/{name}", ok=(200, 404))
        if isinstance(existing, dict) and existing.get("id"):
            api.call("DELETE", f"/repos/{owner}/{name}")
        payload = {"name": name, "private": bool(args.get("private", True)),
                   "auto_init": True, "description": str(args.get("description") or "Catalogue workspace")}
        if owner == "acme":
            api.call("POST", f"/orgs/{owner}/repos", payload)
        else:
            api.call("POST", f"/admin/users/{owner}/repos", payload)
        created_repositories.append(repository)
    issue_handles = {}
    for row in issues:
        repository = str(row["repository"])
        owner, name = _gitea_repo(repository)
        labels = row.get("labels") or []
        created = api.call("POST", f"/repos/{owner}/{name}/issues", {
            "title": row["title"], "body": row.get("body", ""),
            "assignee": row.get("assignee"), "labels": labels},
            sudo=str(row.get("author") or args.get("browser_actor") or "jlee"))
        number = int(created["number"])
        if row.get("state") == "closed":
            api.call("PATCH", f"/repos/{owner}/{name}/issues/{number}", {"state": "closed"})
        issue_handles[str(row["id"])] = {"repository": repository, "number": number}
    comment_handles = []
    for row in args.get("comments") or []:
        issue = issue_handles[str(row["issue_id"])]
        owner, name = _gitea_repo(issue["repository"])
        created = api.call("POST", f"/repos/{owner}/{name}/issues/{issue['number']}/comments",
                           {"body": row["body"]}, sudo=str(row.get("actor") or "jlee"))
        comment_handles.append({"issue_id": str(row["issue_id"]), "id": int(created["id"])})
    worklog_handles = []
    for row in args.get("worklogs") or []:
        issue = issue_handles[str(row["issue_id"])]
        owner, name = _gitea_repo(issue["repository"])
        seconds = int(row.get("seconds") or int(row.get("minutes", 0)) * 60)
        created = api.call("POST", f"/repos/{owner}/{name}/issues/{issue['number']}/times",
                           {"time": seconds, "user_name": row.get("actor")}, sudo="jlee")
        worklog_handles.append({"issue_id": str(row["issue_id"]), "id": int(created["id"])})

    program_actors = [str(row["login"]) for row in actors if row.get("program")]
    tea_rows = []
    for index, login in enumerate(program_actors):
        password = passwords.get(login)
        if not password:
            raise ValueError(f"no known Gitea password for program actor {login!r}")
        tokens = api.call("GET", f"/users/{login}/tokens", basic=(login, password)) or []
        name = "catalog-workspace"
        for token in tokens:
            if token.get("name") == name:
                api.call("DELETE", f"/users/{login}/tokens/{token['id']}", basic=(login, password))
        token = api.call("POST", f"/users/{login}/tokens",
                         {"name": name, "scopes": ["all"]}, basic=(login, password))["sha1"]
        tea_rows.append({"name": login, "url": "http://localhost:3000", "token": token,
                         "default": index == 0, "ssh_host": "localhost", "ssh_key": "",
                         "insecure": False})
    if tea_rows:
        context.backend.install_file(
            args.get("tea_config", "/home/user/.config/tea/config.yml"),
            (json.dumps({"logins": tea_rows}, indent=2, sort_keys=True) + "\n").encode(), mode=0o600)

    views = copy.deepcopy(args.get("views") or [])
    view_urls = []
    for view in views:
        owner, name = _gitea_repo(view["repository"])
        query = {key: value for key, value in view.items()
                 if key in {"state", "assignee", "labels", "sort", "q"} and value not in (None, "", [])}
        view_urls.append({"id": str(view["id"]), "url":
                          f"http://localhost:3000/{owner}/{name}/issues?" + urllib.parse.urlencode(query, doseq=True)})
    browser_actor = str(args.get("browser_actor") or "jlee")
    browser_password = passwords.get(browser_actor)
    if not browser_password:
        raise ValueError(f"no known password for browser actor {browser_actor!r}")
    target = view_urls[0]["url"] if view_urls else (
        "http://localhost:3000/" + repositories[0] + "/issues")
    browser_profile = _gitea_login(context, browser_actor, browser_password, target)
    for view in view_urls[1:]:
        context.backend.desktop.run_gui(
            context.backend.server, "pyautogui.hotkey('ctrl','t'); pyautogui.sleep(1)")
        _open_url(context, view["url"], _gitea_repo(
            urllib.parse.urlsplit(view["url"]).path.split("/issues", 1)[0].strip("/"))[1])
    context.values["catalog_gitea"] = {
        "issues": issue_handles, "actors": [str(row["login"]) for row in actors],
        "views": view_urls, "browser_actor": browser_actor,
        "tea_config": args.get("tea_config", "/home/user/.config/tea/config.yml"),
        "created_actors": created_actors, "created_repositories": created_repositories,
        "program_actors": program_actors, "browser_profile": browser_profile,
        "comment_handles": comment_handles, "worklog_handles": worklog_handles}
    return copy.deepcopy(context.values["catalog_gitea"])


_TEA_PUBLIC = r'''import json,pathlib,sys
p=pathlib.Path(sys.argv[1])
if not p.is_file():print('[]');raise SystemExit()
value=json.loads(p.read_text())
print(json.dumps([{'name':row.get('name'),'url':row.get('url'),'default':row.get('default')} for row in value.get('logins',[])]))'''


def gitea_workspace_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any] | None:
    handles = context.values.get("catalog_gitea")
    if not handles:
        return None
    from shellorscreen.scenes import service
    api, _secret = _gitea(context)
    issues = []
    comments = []
    worklogs = []
    for business_id, handle in sorted(handles["issues"].items()):
        owner, name = _gitea_repo(handle["repository"])
        issue = api.call("GET", f"/repos/{owner}/{name}/issues/{handle['number']}")
        issues.append({"id": business_id, "repository": handle["repository"],
                       "number": int(issue["number"]), "title": issue.get("title"),
                       "body": issue.get("body") or "", "state": issue.get("state"),
                       "assignee": (issue.get("assignee") or {}).get("login"),
                       "labels": sorted(str(row.get("name")) for row in issue.get("labels") or [])})
        for row in api.call("GET", f"/repos/{owner}/{name}/issues/{handle['number']}/comments") or []:
            comments.append({"issue_id": business_id, "id": int(row["id"]),
                             "actor": (row.get("user") or {}).get("login"), "body": row.get("body")})
        for row in api.call("GET", f"/repos/{owner}/{name}/issues/{handle['number']}/times") or []:
            worklogs.append({"issue_id": business_id, "id": int(row["id"]),
                             "actor": (row.get("user_name") or (row.get("user") or {}).get("login")),
                             "seconds": int(row.get("time") or 0)})
    actors = []
    for login in handles["actors"]:
        row = api.call("GET", f"/users/{login}")
        actors.append({"login": row.get("login"), "full_name": row.get("full_name"),
                       "email": row.get("email"), "active": row.get("active")})
    views = []
    for view in handles["views"]:
        state = service._chrome_page_facts(context.backend.server, view["url"])
        views.append({"id": view["id"], "url": state.get("url"), "title": state.get("title"),
                      "active": state.get("active"), "matching_page_count": state.get("matching_page_count")})
    tea = _json_shell(context, _TEA_PUBLIC, handles["tea_config"])
    return {"issues": issues, "actors": actors, "comments": comments,
            "worklogs": worklogs, "views": views, "program_logins": tea,
            "browser_actor": handles["browser_actor"],
            "comment_contents": [{key: row[key] for key in ("issue_id", "actor", "body")}
                                 for row in comments],
            "worklog_contents": [{key: row[key] for key in ("issue_id", "actor", "seconds")}
                                 for row in worklogs],
            "view_bindings": [{"id": row["id"], "url": row["url"],
                               "matching_page_count": row["matching_page_count"]}
                              for row in views]}


def gitea_readback(context, args, handles):
    return _query("gitea.workspace_state")


def gitea_established(context, args, handles):
    expected_issues = [_issue_expected(row, handles["issues"][str(row["id"])]["number"])
                       for row in args["issues"]]
    expected_actors = [{"login": str(row["login"]), "full_name": str(row["full_name"]),
                        "email": str(row["email"]), "active": bool(row.get("active", True))}
                       for row in args.get("actors") or []]
    expected_comments = [{"issue_id": str(row["issue_id"]),
                          "actor": str(row.get("actor") or "jlee"), "body": str(row["body"])}
                         for row in args.get("comments") or []]
    expected_worklogs = [{"issue_id": str(row["issue_id"]), "actor": str(row.get("actor")),
                          "seconds": int(row.get("seconds") or int(row.get("minutes", 0)) * 60)}
                         for row in args.get("worklogs") or []]
    expected_views = [{"id": row["id"], "url": row["url"].removeprefix("http://"),
                       "matching_page_count": 1} for row in handles["views"]]
    expected_logins = [{"name": login, "url": "http://localhost:3000", "default": index == 0}
                       for index, login in enumerate(handles["program_actors"])]
    expected = {"issues": expected_issues, "actors": expected_actors,
                "comment_contents": expected_comments, "worklog_contents": expected_worklogs,
                "view_bindings": expected_views, "program_logins": expected_logins,
                "browser_actor": handles["browser_actor"]}
    return {"expected": expected, "comparator": "mapping_contains", "options": {}}


def gitea_writes(context, args, handles):
    rows = []
    for issue in handles["issues"].values():
        rows.append({"resource": {"kind": "service", "name": "gitea", "object": "issue",
                                   "repository": issue["repository"], "number": issue["number"]},
                     "fields": ["*"]})
    for row in args.get("comments") or []:
        issue = handles["issues"][str(row["issue_id"])]
        rows.append({"resource": {"kind": "service", "name": "gitea", "object": "comment",
                                   "repository": issue["repository"], "issue": issue["number"]},
                     "fields": ["/body", "/user"]})
    for row in args.get("worklogs") or []:
        issue = handles["issues"][str(row["issue_id"])]
        rows.append({"resource": {"kind": "service", "name": "gitea", "object": "worklog",
                                   "repository": issue["repository"], "issue": issue["number"],
                                   "actor": row.get("actor")}, "fields": ["/time", "/user_name"]})
    created_actors = set(handles["created_actors"])
    rows += [{"resource": {"kind": "service", "name": "gitea", "object": "user", "id": login},
              "fields": (["*"] if login in created_actors
                         else ["/full_name", "/email", "/active"])}
             for login in handles["actors"]]
    rows += [{"resource": {"kind": "service", "name": "gitea", "object": "repository",
                            "id": repository}, "fields": ["*"]}
             for repository in handles["created_repositories"]]
    rows += [{"resource": {"kind": "service", "name": "gitea", "object": "token",
                            "id": login + "/catalog-workspace"}, "fields": ["*"]}
             for login in handles["program_actors"]]
    if handles["program_actors"]:
        rows.append({"resource": {"kind": "file", "path": handles["tea_config"]},
                     "fields": ["*"]})
    rows += [{"resource": {"kind": "application_session", "application": "gitea",
                            "object": view["id"]}, "fields": ["/url", "/open"]}
             for view in handles["views"]]
    rows.append({"resource": {"kind": "application_session", "application": "gitea",
                               "object": "browser"}, "fields": ["/url", "/open", "/actor"]})
    rows.append({"resource": {"kind": "directory",
                               "path": "/home/user/.config/google-chrome/" + handles["browser_profile"]},
                 "fields": ["*"]})
    return rows


# ---------------------------------------------------------------------------
# P7 LibreOffice Calc
# ---------------------------------------------------------------------------


_OFFICE = "urn:oasis:names:tc:opendocument:xmlns:office:1.0"
_TABLE = "urn:oasis:names:tc:opendocument:xmlns:table:1.0"
_TEXT = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"
_STYLE = "urn:oasis:names:tc:opendocument:xmlns:style:1.0"
_FO = "urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0"
_MANIFEST = "urn:oasis:names:tc:opendocument:xmlns:manifest:1.0"
_META = "urn:oasis:names:tc:opendocument:xmlns:meta:1.0"
_CONFIG = "urn:oasis:names:tc:opendocument:xmlns:config:1.0"
_ODS_MIMETYPE = b"application/vnd.oasis.opendocument.spreadsheet"


def _a1(column: int, row: int) -> str:
    letters = ""
    column += 1
    while column:
        column, remainder = divmod(column - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters + str(row + 1)


def _split_cell(reference: str) -> tuple[str, int, int]:
    match = re.fullmatch(r"(.+)\.([A-Z]+)([1-9][0-9]*)", str(reference))
    if not match:
        raise ValueError(f"bad workbook cell reference: {reference!r}")
    sheet, letters, row = match.groups()
    column = 0
    for letter in letters:
        column = column * 26 + ord(letter) - 64
    return sheet, column - 1, int(row) - 1


def _cell_value(value: Any, formula: Any = None) -> dict[str, Any]:
    if isinstance(formula, dict):
        cached, expression = formula.get("value"), formula.get("formula")
    else:
        cached, expression = value, formula
    if expression is not None:
        expression = str(expression)
        if not expression.startswith("="):
            expression = "=" + expression
    if isinstance(cached, bool):
        return {"text": "TRUE" if cached else "FALSE", "value": bool(cached),
                "formula": expression or ""}
    if isinstance(cached, (int, float)):
        return {"text": str(cached), "value": cached, "formula": expression or ""}
    return {"text": "" if cached is None else str(cached), "value": None,
            "formula": expression or ""}


def _workbook_model(sheets: Any, cells: dict[str, Any] | None,
                    formulas: dict[str, Any] | None) -> dict[str, Any]:
    if isinstance(sheets, dict):
        rows = [{"name": name, "rows": value} for name, value in sheets.items()]
    else:
        rows = [{"name": value} if isinstance(value, str) else copy.deepcopy(value)
                for value in (sheets or [])]
    names = [str(row["name"]) for row in rows]
    if not names or len(names) != len(set(names)):
        raise ValueError("Calc sheets must have unique non-empty names")
    result: dict[str, dict[str, Any]] = {}
    for sheet in rows:
        name = str(sheet["name"])
        for row_index, values in enumerate(sheet.get("rows") or []):
            for column_index, value in enumerate(values):
                result[f"{name}.{_a1(column_index, row_index)}"] = _cell_value(value)
        for reference, value in (sheet.get("cells") or {}).items():
            result[f"{name}.{reference}"] = _cell_value(value)
        for reference, value in (sheet.get("formulas") or {}).items():
            result[f"{name}.{reference}"] = _cell_value(None, value)
    for reference, value in (cells or {}).items():
        sheet, _column, _row = _split_cell(reference)
        if sheet not in names:
            raise ValueError(f"cell refers to unknown Calc sheet {sheet!r}")
        result[reference] = _cell_value(value)
    for reference, value in (formulas or {}).items():
        sheet, _column, _row = _split_cell(reference)
        if sheet not in names:
            raise ValueError(f"formula refers to unknown Calc sheet {sheet!r}")
        result[reference] = _cell_value(None, value)
    return {"sheet_names": names, "cells": result}


def _summary_ranges(configs: Any) -> dict[str, str]:
    if isinstance(configs, dict):
        configs = [{"name": name, "range": value} for name, value in configs.items()]
    result = {}
    for row in configs or []:
        name, address = str(row["name"]), str(row["range"])
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", name):
            raise ValueError(f"bad Calc summary config name: {name!r}")
        match = re.fullmatch(r"([^.!]+)[.!]([A-Z]+[1-9][0-9]*)(?::(?:[^.!]+[.!])?([A-Z]+[1-9][0-9]*))?", address)
        if match and not address.startswith("$"):
            sheet, first, last = match.groups()
            first = re.sub(r"([A-Z]+)([0-9]+)", r"$\1$\2", first)
            address = "$" + sheet + "." + first
            if last:
                last = re.sub(r"([A-Z]+)([0-9]+)", r"$\1$\2", last)
                address += ":" + last
        result[name] = address
    return result


def _ods_cell(state: dict[str, Any]) -> str:
    text, value, formula = state["text"], state["value"], state["formula"]
    formula_attr = "" if not formula else f' table:formula="of:{html.escape(formula, quote=True)}"'
    if isinstance(value, bool):
        raw = "true" if value else "false"
        return (f'<table:table-cell office:value-type="boolean" office:boolean-value="{raw}"'
                f'{formula_attr}><text:p>{raw.upper()}</text:p></table:table-cell>')
    if isinstance(value, (int, float)):
        return (f'<table:table-cell office:value-type="float" office:value="{value}"{formula_attr}>'
                f'<text:p>{html.escape(text)}</text:p></table:table-cell>')
    return (f'<table:table-cell office:value-type="string"{formula_attr}>'
            f'<text:p>{html.escape(text)}</text:p></table:table-cell>')


def _ods_bytes(model: dict[str, Any], summary_ranges: dict[str, str]) -> bytes:
    tables = []
    for name in model["sheet_names"]:
        points = {}
        for reference, state in model["cells"].items():
            sheet, column, row = _split_cell(reference)
            if sheet == name:
                points[(row, column)] = state
        max_row = max((row for row, _column in points), default=0)
        max_column = max((column for _row, column in points), default=0)
        xml_rows = []
        for row in range(max_row + 1):
            xml_rows.append("<table:table-row>" + "".join(
                _ods_cell(points[(row, column)]) if (row, column) in points
                else "<table:table-cell/>" for column in range(max_column + 1))
                + "</table:table-row>")
        tables.append(f'<table:table table:name="{html.escape(name, quote=True)}">'
                      + "".join(xml_rows) + "</table:table>")
    named = "".join(
        f'<table:named-range table:name="{html.escape(name, quote=True)}" '
        f'table:base-cell-address="{html.escape(address.split(":", 1)[0], quote=True)}" '
        f'table:cell-range-address="{html.escape(address, quote=True)}"/>'
        for name, address in summary_ranges.items())
    content = f'''<?xml version="1.0" encoding="UTF-8"?>
<office:document-content xmlns:office="{_OFFICE}" xmlns:text="{_TEXT}" xmlns:table="{_TABLE}"
 xmlns:style="{_STYLE}" xmlns:fo="{_FO}" office:version="1.2">
 <office:automatic-styles/><office:body><office:spreadsheet>{''.join(tables)}
 <table:named-expressions>{named}</table:named-expressions>
 </office:spreadsheet></office:body></office:document-content>'''.encode()
    styles = (f'<?xml version="1.0" encoding="UTF-8"?><office:document-styles '
              f'xmlns:office="{_OFFICE}" xmlns:style="{_STYLE}" office:version="1.2">'
              '<office:styles/></office:document-styles>').encode()
    meta = (f'<?xml version="1.0" encoding="UTF-8"?><office:document-meta '
            f'xmlns:office="{_OFFICE}" xmlns:meta="{_META}" office:version="1.2">'
            '<office:meta><meta:generator>LibreOffice</meta:generator></office:meta>'
            '</office:document-meta>').encode()
    settings = (f'<?xml version="1.0" encoding="UTF-8"?><office:document-settings '
                f'xmlns:office="{_OFFICE}" xmlns:config="{_CONFIG}" office:version="1.2">'
                '<office:settings/></office:document-settings>').encode()
    manifest = (f'<?xml version="1.0" encoding="UTF-8"?><manifest:manifest '
                f'xmlns:manifest="{_MANIFEST}" manifest:version="1.2">'
                f'<manifest:file-entry manifest:full-path="/" manifest:media-type="{_ODS_MIMETYPE.decode()}"/>'
                '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
                '<manifest:file-entry manifest:full-path="styles.xml" manifest:media-type="text/xml"/>'
                '<manifest:file-entry manifest:full-path="meta.xml" manifest:media-type="text/xml"/>'
                '<manifest:file-entry manifest:full-path="settings.xml" manifest:media-type="text/xml"/>'
                '</manifest:manifest>').encode()
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("mimetype", _ODS_MIMETYPE, compress_type=zipfile.ZIP_STORED)
        for name, data in (("content.xml", content), ("styles.xml", styles), ("meta.xml", meta),
                           ("settings.xml", settings), ("META-INF/manifest.xml", manifest)):
            archive.writestr(name, data, compress_type=zipfile.ZIP_DEFLATED)
    return stream.getvalue()


_CALC_APPLY = r'''import json,pathlib,sys,time,urllib.parse
import uno
path=pathlib.Path(sys.argv[1]).resolve();port=int(sys.argv[2]);cells=json.loads(sys.argv[3]);selection=sys.argv[4]
local=uno.getComponentContext();resolver=local.ServiceManager.createInstanceWithContext('com.sun.star.bridge.UnoUrlResolver',local)
last=None
for _ in range(120):
 try:ctx=resolver.resolve(f'uno:socket,host=127.0.0.1,port={port};urp;StarOffice.ComponentContext');break
 except Exception as exc:last=exc;time.sleep(.1)
else:raise RuntimeError(f'Calc listener unavailable: {last}')
desktop=ctx.ServiceManager.createInstanceWithContext('com.sun.star.frame.Desktop',ctx);items=desktop.getComponents().createEnumeration();matches=[]
while items.hasMoreElements():
 doc=items.nextElement()
 if doc.supportsService('com.sun.star.sheet.SpreadsheetDocument'):
  opened=pathlib.Path(urllib.parse.unquote(urllib.parse.urlparse(doc.getURL()).path)).resolve()
  if opened==path:matches.append(doc)
if len(matches)!=1:raise RuntimeError(f'expected one Calc document, found {len(matches)}')
doc=matches[0];sheets=doc.getSheets()
for reference,state in cells.items():
 sheet_name,cell_name=reference.rsplit('.',1);cell=sheets.getByName(sheet_name).getCellRangeByName(cell_name)
 if state.get('formula'):cell.setFormula(state['formula'])
 elif state.get('value') is not None and not isinstance(state.get('value'),bool):cell.setValue(float(state['value']))
 else:cell.setString(state.get('text') or '')
if cells:doc.calculateAll()
if selection:
 sheet_name,cell_name=selection.rsplit('.',1);doc.getCurrentController().select(sheets.getByName(sheet_name).getCellRangeByName(cell_name))
doc.setModified(bool(cells))
print(json.dumps({'modified':bool(doc.isModified())}))'''


_CALC_SELECTION = r'''
def calc_selection_state(doc,names,a1):
 selection=doc.getCurrentSelection()
 if hasattr(selection,'getRangeAddress'):
  address=selection.getRangeAddress()
  return names[address.Sheet]+'.'+a1(address.StartColumn,address.StartRow)
 return {'implementation':selection.getImplementationName(),
         'services':list(selection.getSupportedServiceNames())}
'''


_CALC_STATE = _CALC_SELECTION + r'''import hashlib,json,pathlib,sys,time,urllib.parse
import uno
path=pathlib.Path(sys.argv[1]).resolve();port=int(sys.argv[2])
local=uno.getComponentContext();resolver=local.ServiceManager.createInstanceWithContext('com.sun.star.bridge.UnoUrlResolver',local)
last=None
for _ in range(120):
 try:ctx=resolver.resolve(f'uno:socket,host=127.0.0.1,port={port};urp;StarOffice.ComponentContext');break
 except Exception as exc:last=exc;time.sleep(.1)
else:raise RuntimeError(f'Calc listener unavailable: {last}')
desktop=ctx.ServiceManager.createInstanceWithContext('com.sun.star.frame.Desktop',ctx);items=desktop.getComponents().createEnumeration();matches=[]
while items.hasMoreElements():
 doc=items.nextElement()
 if doc.supportsService('com.sun.star.sheet.SpreadsheetDocument'):
  opened=pathlib.Path(urllib.parse.unquote(urllib.parse.urlparse(doc.getURL()).path)).resolve()
  if opened==path:matches.append(doc)
if len(matches)!=1:raise RuntimeError(f'expected one Calc document, found {len(matches)}')
doc=matches[0];sheets=doc.getSheets();names=list(sheets.getElementNames());cells={}
def a1(column,row):
 out='';column+=1
 while column:column,rem=divmod(column-1,26);out=chr(65+rem)+out
 return out+str(row+1)
inputs={}
for name in names:
 sheet=sheets.getByName(name);cursor=sheet.createCursor();cursor.gotoEndOfUsedArea(True);address=cursor.getRangeAddress()
 for row in range(address.EndRow+1):
  for column in range(address.EndColumn+1):
   cell=sheet.getCellByPosition(column,row);formula=cell.getFormula();text=cell.getString();value=cell.getValue();kind=str(cell.getType().value)
   if kind!='EMPTY' or formula or text or value:
    reference=name+'.'+a1(column,row);expression=formula if formula.startswith('=') else ''
    cells[reference]={'text':text,'value':value if kind in ('VALUE','FORMULA') else None,'formula':expression}
    inputs[reference]=expression if expression else value if kind=='VALUE' else text
named=doc.NamedRanges;ranges={name:named.getByName(name).getContent() for name in named.getElementNames()}
selection_text=calc_selection_state(doc,names,a1)
raw=path.read_bytes()
print(json.dumps({'path':str(path),'disk_sha256':hashlib.sha256(raw).hexdigest(),'disk_bytes':len(raw),'sheet_names':names,'current_cells':cells,'cell_inputs':inputs,'selection':selection_text,'summary_configs':ranges,'modified':bool(doc.isModified())},sort_keys=True))'''


def calc_seed_workbook(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    current = _workbook_model(args["sheets"], args.get("cells"), args.get("formulas"))
    saved_args = args.get("saved_state") or {}
    saved = _workbook_model(saved_args.get("sheets", args["sheets"]),
                            saved_args.get("cells", args.get("cells")),
                            saved_args.get("formulas", args.get("formulas")))
    ranges = _summary_ranges(args.get("summary_configs"))
    raw = _ods_bytes(saved, ranges)
    path, port = str(args["path"]), int(args.get("port", 22841))
    context.backend.install_file(path, raw, mode=int(args.get("mode", 0o640)))
    context.backend.open_application(["libreoffice", "--norestore", "--calc", path],
                                     contains=["libreoffice", pathlib.PurePosixPath(path).name], timeout=300)
    _shell(context, "nohup libreoffice --headless --nodefault " + shlex.quote(
        f"--accept=socket,host=127.0.0.1,port={port};urp;StarOffice.ServiceManager")
        + " </dev/null >/dev/null 2>&1 &")
    changes = {key: value for key, value in current["cells"].items()
               if saved["cells"].get(key) != value}
    from .preparation_readiness import uno
    uno(lambda: _json_shell(context, _CALC_APPLY, path, port, json.dumps(changes),
                           str(args.get("selection") or ""), timeout=60),
        ('Calc listener unavailable:', 'expected one Calc document, found 0'))
    handles = {"path": path, "port": port, "disk_sha256": hashlib.sha256(raw).hexdigest(),
               "sheet_names": current["sheet_names"], "current_cells": current["cells"],
               "cell_inputs": {reference: (state["formula"] if state["formula"]
                                             else state["value"] if state["value"] is not None
                                             else state["text"])
                               for reference, state in current["cells"].items()},
               "selection": str(args.get("selection") or f"{current['sheet_names'][0]}.A1"),
               "summary_configs": ranges, "modified": bool(changes)}
    context.values["catalog_calc"] = copy.deepcopy(handles)
    return handles


def calc_workbook_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any] | None:
    handles = context.values.get("catalog_calc") or {}
    path = args.get("path") or handles.get("path")
    port = int(args.get("port") or handles.get("port") or 0)
    return _json_shell(context, _CALC_STATE, path, port, timeout=60) if path and port else None


def calc_readback(context, args, handles):
    return _query("calc.workbook_state", path=handles["path"], port=handles["port"])


def calc_established(context, args, handles):
    expected = {key: handles[key] for key in (
        "path", "disk_sha256", "sheet_names", "current_cells", "cell_inputs", "selection",
        "summary_configs", "modified")}
    return {"expected": expected, "comparator": "mapping_contains", "options": {}}


def calc_writes(context, args, handles):
    return [
        {"resource": {"kind": "file", "path": handles["path"]}, "fields": ["*"]},
        {"resource": {"kind": "application_document", "application": "calc",
                      "object": handles["path"]},
         "fields": ["/sheet_names", "/cells", "/formulas", "/selection", "/summary_configs",
                    "/modified", "/undo_history"]},
    ]


# ---------------------------------------------------------------------------
# P8 SQLite / DB Browser
# ---------------------------------------------------------------------------


_SQLITE_SEED = r'''import json,pathlib,sqlite3,sys
path=pathlib.Path(sys.argv[1]);schema=json.loads(sys.argv[2]);rows=json.loads(sys.argv[3]);path.parent.mkdir(parents=True,exist_ok=True)
for suffix in ('','-wal','-shm'):
 try:pathlib.Path(str(path)+suffix).unlink()
 except FileNotFoundError:pass
con=sqlite3.connect(path)
if isinstance(schema,list):
 for statement in schema:con.execute(statement)
else:
 for table,columns in schema.items():
  declaration=', '.join('"'+str(row[0]).replace('"','""')+'" '+str(row[1]) for row in columns)
  con.execute('CREATE TABLE "'+table.replace('"','""')+'" ('+declaration+')')
for table,values in rows.items():
 if not values:continue
 if isinstance(values[0],dict):
  columns=list(values[0]);payload=[[row.get(column) for column in columns] for row in values]
  names='('+','.join('"'+column.replace('"','""')+'"' for column in columns)+')'
 else:columns=[];payload=values;names=''
 placeholders=','.join('?' for _ in payload[0])
 con.executemany('INSERT INTO "'+table.replace('"','""')+'" '+names+' VALUES ('+placeholders+')',payload)
con.commit();con.close();print(json.dumps({'path':str(path)}))'''


def _sqbpro(path: str, open_table: Any, saved_queries: Any) -> bytes:
    if isinstance(open_table, str):
        table, schema, filters = open_table, "main", {}
    else:
        table = str((open_table or {}).get("table") or "")
        schema = str((open_table or {}).get("schema") or "main")
        filters = dict((open_table or {}).get("filters") or {})
    filter_xml = "".join(f'<column index="{int(index)}" value="{html.escape(str(value), quote=True)}"/>'
                         for index, value in filters.items())
    if isinstance(saved_queries, dict):
        queries = [{"name": name, "sql": sql} for name, sql in saved_queries.items()]
    else:
        queries = list(saved_queries or [])
    sql_xml = "".join(f'<sql name="{html.escape(str(row.get("name", "SQL")), quote=True)}">'
                      f'{html.escape(str(row.get("sql", "")))}</sql>' for row in queries)
    current = 3 if queries else 1
    value = f'''<?xml version="1.0" encoding="UTF-8"?>
<sqlb_project><db path="{html.escape(path, quote=True)}" readonly="0" foreign_keys="1"
 case_sensitive_like="0" temp_store="0" wal_autocheckpoint="1000" synchronous="2"/>
<attached/><window><main_tabs open="structure browser pragmas query" current="{current}"/><current_tab id="{current}"/></window>
<tab_structure/><tab_browse><current_table name="{html.escape(table, quote=True)}"/><default_encoding codec=""/>
<browse_table_settings><table schema="{html.escape(schema, quote=True)}" name="{html.escape(table, quote=True)}" show_row_id="0" encoding="" plot_x_axis="" unlock_view_pk="">
<sort/><column_widths/><filter_values>{filter_xml}</filter_values><display_formats/><hidden_columns/><plot_y_axes/>
</table></browse_table_settings></tab_browse><tab_sql>{sql_xml}<current_tab id="0"/></tab_sql></sqlb_project>'''
    return value.encode()


_SQBPRO_STATE = r'''import json,pathlib,sys,xml.etree.ElementTree as ET
path=pathlib.Path(sys.argv[1]);root=ET.fromstring(path.read_bytes());table=root.find('./tab_browse/current_table');queries=[]
for row in root.findall('./tab_sql/sql'):queries.append({'name':row.get('name'),'sql':row.text or ''})
filters={}
for row in root.findall('./tab_browse/browse_table_settings/table/filter_values/column'):filters[row.get('index')]=row.get('value')
current=root.find('./window/main_tabs')
print(json.dumps({'project_path':str(path),'database_path':root.find('./db').get('path'),'open_table':{'table':table.get('name') if table is not None else None,'filters':filters},'saved_queries':queries,'current_tab':current.get('current') if current is not None else None},sort_keys=True))'''


def sqlite_seed_database(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    path = str(args["path"])
    _json_shell(context, _SQLITE_SEED, path, json.dumps(args["schema"]), json.dumps(args["rows"]))
    project = str(args.get("project_path") or pathlib.PurePosixPath(path).with_suffix(".sqbpro"))
    project_data = _sqbpro(path, args.get("open_table"), args.get("saved_queries"))
    context.backend.install_file(project, project_data, mode=int(args.get("mode", 0o640)))
    context.backend.open_application(["sqlitebrowser", project],
                                     contains=["sqlitebrowser", pathlib.PurePosixPath(path).name], timeout=120)
    workspace = args.get("connection_workspace") or {}
    if workspace.get("setup_sql"):
        context.backend.desktop.replay_actions(context.backend.server, [{
            "action": "gui", "arguments": {"actions": [
                {"type": "key", "keys": ["alt", "f10"]},
                {"type": "wait", "seconds": 1},
                {"type": "click", "x": 470, "y": 140},
                {"type": "wait", "seconds": 1},
                {"type": "click", "x": 620, "y": 260},
                {"type": "key", "keys": ["ctrl", "a"]},
                {"type": "type", "text": workspace["setup_sql"]},
                {"type": "key", "key": "f5"},
                {"type": "wait", "seconds": 3},
            ]}}])
    handles = {"path": path, "project_path": project,
               "open_table": args.get("open_table"), "saved_queries": args.get("saved_queries") or [],
               "connection_workspace": copy.deepcopy(workspace)}
    context.values["catalog_sqlite"] = copy.deepcopy(handles)
    if workspace.get("expected_probe"):
        visible = sqlite_connection_visible_text(context, {})
        if workspace["expected_probe"] not in visible:
            raise RuntimeError(f"DB Browser did not expose the current connection workspace: {visible[-1000:]}")
    return handles


def sqlite_database_workspace_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any] | None:
    from ..queries import sqlite_storage
    handles = context.values.get("catalog_sqlite") or {}
    path = args.get("path") or handles.get("path")
    project = args.get("project_path") or handles.get("project_path")
    if not path or not project:
        return None
    project_state = _json_shell(context, _SQBPRO_STATE, project)
    listing = context.backend.display_shell("wmctrl -lx", timeout=30)
    windows = [line for line in listing.splitlines()
               if "sqlitebrowser" in line.casefold() and pathlib.PurePosixPath(path).name.casefold() in line.casefold()]
    return {"database": sqlite_storage(context, {"path": path}),
            "project": project_state, "window_count": len(windows),
            "window_titles": [" ".join(line.split()[4:]) for line in windows],
            "connection_visible_text": sqlite_connection_visible_text(context, {})}


def sqlite_connection_workspace_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    handles = context.values.get("catalog_sqlite") or {}
    path = args.get("path") or handles.get("path")
    if not path:
        return {"visible_text": "", "table_cells": [], "temporary_objects": []}
    tree = context.backend.env.a11y(context.backend.server)
    filename = pathlib.PurePosixPath(path).name.casefold()
    frames = [node for node in tree.iter() if node.tag == "frame"
              and "db browser for sqlite" in (node.attrib.get("name") or "").casefold()
              and filename in (node.attrib.get("name") or "").casefold()]
    if len(frames) != 1:
        return {"visible_text": "", "table_cells": [], "temporary_objects": []}
    values = []
    for node in frames[0].iter():
        if not context.backend.accessibility_tree.visible(node):
            continue
        for value in (node.attrib.get("name"), node.text):
            text = str(value or "").strip()
            if text and text not in values:
                values.append(text)
    table_cells = [str(node.attrib.get("name") or "").strip()
                   for node in frames[0].iter()
                   if node.tag == "table-cell"
                   and context.backend.accessibility_tree.visible(node)
                   and str(node.attrib.get("name") or "").strip()]
    temporary = [str(node.attrib.get("name") or "").strip()
                 for node in frames[0].iter()
                 if node.tag == "list-item"
                 and context.backend.accessibility_tree.visible(node)
                 and str(node.attrib.get("name") or "").strip().startswith("temp.")]
    result={"visible_text": "\n".join(values), "table_cells": table_cells,
            "temporary_objects": temporary}
    if context.values.get('collect_terminal_sqlite_rows') and not context.values.get('reading_terminal_sqlite_rows'):
        # The terminal screen/storage has already been captured. This SELECT
        # uses the existing connection so it sees its in-memory TEMP table.
        context.values['reading_terminal_sqlite_rows']=True
        try:
            schema='temp' if context.parameters['values'].get('temp_shadow') else 'main'
            sql="SELECT 'SOS_TERMINAL_ROWS:' || json_group_array(json_array(row_id,project_number,name,notes)) FROM "+schema+".projects;"
            sqlite_execute_current_sql(context,{'sql':sql,'expected_probe':''})
            observed=sqlite_connection_workspace_state(context,args)
            rows=[]
            for cell in observed['table_cells']:
                if cell.startswith('SOS_TERMINAL_ROWS:'):
                    rows=json.loads(cell.split(':',1)[1]);break
            if not rows:raise RuntimeError('Terminal TEMP-table SELECT did not return its row inventory')
            number=context.parameters['values']['project_number']
            result['live_rows']=rows
            result['live_other_rows']=[row for row in rows if row[1]!=number]
        finally:context.values.pop('reading_terminal_sqlite_rows',None)
    return result


def sqlite_connection_visible_text(context: RuntimeContext, args: dict[str, Any]) -> str:
    return sqlite_connection_workspace_state(context, args)["visible_text"]


def sqlite_execute_current_sql(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    context.backend.desktop.replay_actions(context.backend.server, [{
        "action": "gui", "arguments": {"actions": [
            {"type": "click", "x": 470, "y": 140},
            {"type": "wait", "seconds": 1},
            {"type": "click", "x": 620, "y": 360},
            {"type": "wait", "seconds": 0.5},
            {"type": "key", "keys": ["ctrl", "a"]},
            {"type": "wait", "seconds": 0.2},
            {"type": "type", "text": args["sql"]},
            {"type": "wait", "seconds": 1},
            {"type": "key", "key": "f5"},
            {"type": "wait", "seconds": 3},
        ]}}])
    return {"expected_probe": args["expected_probe"]}


def sqlite_execute_readback(context, args, handles):
    return _query("sqlite.connection_visible_text")


def sqlite_execute_established(context, args, handles):
    return {"expected": handles["expected_probe"], "comparator": "text_contains", "options": {}}


def sqlite_execute_writes(context, args, handles):
    path = context.values["catalog_sqlite"]["path"]
    return [{"resource": {"kind": "application_session", "application": "sqlitebrowser",
                           "object": path}, "fields": ["/connection_visible_text"]}]


_SQLITE_UPDATE_ROWS = r'''import json,sqlite3,sys
path,table,key_column,key_value,updates=sys.argv[1:];updates=json.loads(updates);con=sqlite3.connect(path)
assignments=', '.join('"'+name.replace('"','""')+'"=?' for name in updates)
values=[updates[name] for name in updates]
con.execute('UPDATE "'+table.replace('"','""')+'" SET '+assignments+' WHERE "'+key_column.replace('"','""')+'"=?',values+[key_value]);con.commit();con.close();print(json.dumps({'updated':True}))'''


def sqlite_update_rows(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    _json_shell(context, _SQLITE_UPDATE_ROWS, args["path"], args["table"], args["key_column"],
                args["key_value"], json.dumps(args["updates"]))
    return {"path": args["path"]}


def sqlite_update_readback(context, args, handles):
    return _query("sqlite.rows", path=args["path"], table=args["table"],
                  columns=args["columns"])


def sqlite_update_established(context, args, handles):
    return {"expected": args["expected_rows"], "comparator": "equal", "options": {}}


def sqlite_update_writes(context, args, handles):
    row_id = str(args["row_id"]).replace("~", "~0").replace("/", "~1")
    return [{"resource": {"kind": "sqlite", "path": args["path"]},
             "fields": [f"/tables/{args['table']}/rows/{row_id}"]}]


def sqlite_database_readback(context, args, handles):
    return _query("sqlite.database_workspace_state", path=handles["path"],
                  project_path=handles["project_path"])


def sqlite_database_established(context, args, handles):
    if isinstance(args.get("open_table"), str):
        open_table = {"table": args["open_table"], "filters": {}}
    else:
        open_table = {"table": (args.get("open_table") or {}).get("table") or "",
                      "filters": {str(key): str(value) for key, value in
                                  ((args.get("open_table") or {}).get("filters") or {}).items()}}
    if isinstance(args.get("saved_queries"), dict):
        queries = [{"name": name, "sql": sql} for name, sql in args["saved_queries"].items()]
    else:
        queries = [{"name": str(row.get("name", "SQL")), "sql": str(row.get("sql", ""))}
                   for row in args.get("saved_queries") or []]
    expected_project = {"project_path": handles["project_path"],
                        "database_path": handles["path"], "open_table": open_table,
                        "saved_queries": queries, "current_tab": "3" if queries else "1"}
    connection = sqlite3.connect(":memory:")
    try:
        schema = args["schema"]
        if isinstance(schema, list):
            for statement in schema:
                connection.execute(statement)
        else:
            for table, columns in schema.items():
                declaration = ", ".join(
                    '"' + str(row[0]).replace('"', '""') + '" ' + str(row[1])
                    for row in columns)
                connection.execute('CREATE TABLE "' + table.replace('"', '""')
                                   + '" (' + declaration + ')')
        for table, values in args["rows"].items():
            if not values:
                continue
            if isinstance(values[0], dict):
                columns = list(values[0])
                payload = [[row.get(column) for column in columns] for row in values]
                names = '(' + ','.join('"' + column.replace('"', '""') + '"'
                                       for column in columns) + ')'
            else:
                payload, names = values, ''
            connection.executemany(
                'INSERT INTO "' + table.replace('"', '""') + '" ' + names
                + ' VALUES (' + ','.join('?' for _ in payload[0]) + ')', payload)
        tables = {}
        for name, sql in connection.execute(
                "SELECT name,sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"):
            columns = [row[1] for row in connection.execute(
                'PRAGMA table_info("' + name.replace('"', '""') + '")')]
            values = [list(row) for row in connection.execute(
                'SELECT * FROM "' + name.replace('"', '""') + '" ORDER BY 1')]
            tables[name] = {"schema": sql, "columns": columns,
                            "rows": {str(row[0]): row for row in values}}
    finally:
        connection.close()
    return {"expected": {"database": {"tables": tables},
                         "project": expected_project, "window_count": 1},
            "comparator": "mapping_contains", "options": {}}


def sqlite_database_writes(context, args, handles):
    return [
        {"resource": {"kind": "sqlite", "path": handles["path"]}, "fields": ["*"]},
        {"resource": {"kind": "file", "path": handles["project_path"]}, "fields": ["*"]},
        {"resource": {"kind": "application_session", "application": "sqlitebrowser",
                      "object": handles["path"]},
         "fields": ["/open_table", "/saved_queries", "/current_record", "/window"]},
    ]


def application_primitive_definitions() -> list[PrimitiveDefinition]:
    return [
        _definition("notepath.seed_workspace", notepath_seed_workspace, notepath_readback,
                    notepath_established, notepath_writes),
        _definition("gitea.seed_workspace", gitea_seed_workspace, gitea_readback,
                    gitea_established, gitea_writes),
        _definition("melodybox.seed_library", melodybox_seed_library, melodybox_readback,
                    melodybox_established, melodybox_writes),
        _definition("webapp.seed_quote_workspace", webapp_seed_quote_workspace,
                    webapp_quote_readback, webapp_quote_established, webapp_quote_writes),
        _definition("terminal.seed_session", terminal_seed_session, terminal_readback,
                    terminal_established, terminal_writes),
        _definition("calc.seed_workbook", calc_seed_workbook, calc_readback,
                    calc_established, calc_writes),
        _definition("sqlite.seed_database", sqlite_seed_database, sqlite_database_readback,
                    sqlite_database_established, sqlite_database_writes),
        _definition("sqlite.execute_current_sql", sqlite_execute_current_sql,
                    sqlite_execute_readback, sqlite_execute_established,
                    sqlite_execute_writes),
        _definition("sqlite.update_rows", sqlite_update_rows, sqlite_update_readback,
                    sqlite_update_established, sqlite_update_writes),
    ]


def application_query_definitions() -> list[QueryDefinition]:
    return [
        QueryDefinition("notepath.workspace_state", notepath_workspace_state),
        QueryDefinition("gitea.workspace_state", gitea_workspace_state),
        QueryDefinition("melodybox.library_state", melodybox_library_state),
        QueryDefinition("webapp.quote_workspace_state", webapp_quote_workspace_state),
        QueryDefinition("terminal.session_state", terminal_session_state),
        QueryDefinition("calc.workbook_state", calc_workbook_state),
        QueryDefinition("sqlite.database_workspace_state", sqlite_database_workspace_state),
        QueryDefinition("sqlite.connection_visible_text", sqlite_connection_visible_text),
        QueryDefinition("sqlite.connection_workspace_state", sqlite_connection_workspace_state),
    ]
