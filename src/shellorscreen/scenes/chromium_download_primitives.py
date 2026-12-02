"""Chromium download-directory primitives used only by catalogue template K24."""
from __future__ import annotations

import copy
import json
import pathlib
import posixpath
import time
from typing import Any

from ..comparisons import COMPARATORS
from ..queries import _inline
from ..types import PrimitiveDefinition, QueryDefinition, RuntimeContext


def compare_download_directory(actual, expected, **_):
    """Judge the directory that will be used from the final browser state."""
    running = actual.get('running') if isinstance(actual, dict) else None
    current = (actual.get('effective_directory') if running is True else
               actual.get('disk_directory') if running is False else None)
    target = expected.get('directory') if isinstance(expected, dict) else None
    normalize = lambda value: posixpath.normpath(value) if isinstance(value, str) and value else None
    passed = normalize(current) is not None and normalize(current) == normalize(target)
    return {'pass': passed, 'difference': None if passed else {
        'running': running, 'applicable_directory': current, 'required_directory': target}}


COMPARATORS['chromium.download_semantics'] = compare_download_directory


def _definition(name, apply, readback, established, writes) -> PrimitiveDefinition:
    return PrimitiveDefinition(name, apply, readback, established, writes)


def _query(name: str, **args: Any) -> dict[str, Any]:
    return {"type": "query", "name": name, "args": args}


def _shell(context: RuntimeContext, command: str, *, timeout: float = 140) -> str:
    result = context.backend.setup_shell(command, timeout=timeout)
    if result.get("returncode") != 0:
        raise RuntimeError(result.get("stderr") or result.get("stdout") or result)
    return str(result.get("stdout") or "").strip()


def _json_shell(context: RuntimeContext, source: str, *args: Any,
                timeout: float = 140) -> Any:
    text = _shell(context, _inline(source, *args), timeout=timeout)
    try:
        return json.loads(text.splitlines()[-1])
    except (IndexError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Chromium operation returned no JSON: {text[-500:]!r}") from exc


_PREFERENCE_VALUE = r'''import json,pathlib,sys
path=pathlib.Path(sys.argv[1]);value=json.loads(path.read_text()) if path.is_file() else {};current=value
for key in sys.argv[2].split('.'):
 current=current.get(key) if isinstance(current,dict) else None
print(json.dumps(current))'''


_EDIT_PREFERENCES = r'''import json,pathlib,sys
path=pathlib.Path(sys.argv[1]);target=sys.argv[2]
value=json.loads(path.read_text()) if path.is_file() else {}
value.setdefault('download',{})['default_directory']=target
value['download']['prompt_for_download']=False
value['download']['directory_upgrade']=True
path.parent.mkdir(parents=True,exist_ok=True)
path.write_text(json.dumps(value,separators=(',',':')))
print(json.dumps(target))'''


_CHROME_RUNNING = r'''import json,subprocess,sys
profile_root,profile_directory=sys.argv[1:]
rows=subprocess.run(['ps','-eo','comm=,args='],capture_output=True,text=True,check=True).stdout.splitlines()
roots=[row for row in rows if row.strip().split(None,1)[0] in ('chrome','google-chrome') and '--type=' not in row]
if profile_directory=='Default':selected=bool(roots)
else:selected=any(('--profile-directory='+profile_directory) in row or ('--user-data-dir='+profile_root) in row for row in roots)
print(json.dumps({'running':selected,'roots':roots}))'''


def _directory_from_visible_strings(values: list[str], candidates: list[str]) -> str | None:
    """Return the unique candidate shown by Chrome's Location control."""
    normalized = [" ".join(str(value).split()) for value in values if str(value).strip()]
    location_rows = [value for value in normalized
                     if value.casefold() == "location"
                     or value.casefold().startswith("location ")]
    matches = [candidate for candidate in candidates
               if any(candidate in row for row in location_rows)]
    if len(matches) == 1:
        return matches[0]
    for index, value in enumerate(normalized[:-1]):
        if value.casefold() == "location" and normalized[index + 1] in candidates:
            return normalized[index + 1]
    return None


def _saved_download_directory(value: Any, initial_directory: str | None) -> Any:
    if value is None and initial_directory:
        return initial_directory
    return value


def _handles(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    current = copy.deepcopy(context.values.get("catalog_chromium_download") or {})
    current.update({key: value for key, value in args.items() if value is not None})
    profile_root = current.get("profile_root")
    profile_directory = current.get("profile_directory", "Default")
    if not profile_root:
        raise RuntimeError("Chromium download profile has not been seeded")
    current["profile_directory"] = profile_directory
    current.setdefault(
        "preferences_path",
        str(pathlib.PurePosixPath(profile_root) / profile_directory / "Preferences"),
    )
    return current


def chromium_download_directory_state(
        context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    handles = _handles(context, args)
    stored = _json_shell(
        context, _PREFERENCE_VALUE, handles["preferences_path"],
        "download.default_directory")
    disk = _saved_download_directory(stored, handles.get("initial_directory"))
    process = _json_shell(
        context, _CHROME_RUNNING, handles["profile_root"], handles["profile_directory"])
    running = bool(process["running"])
    visible_strings: list[str] = []
    if running:
        tree = context.backend.env.a11y(context.backend.server)
        application = context.backend.accessibility_tree.application(tree, "Google Chrome")
        if application is not None:
            visible_strings = [
                str(node.attrib.get("name") or node.text or "").strip()
                for node in application.iter()
                if context.backend.accessibility_tree.visible(node)
                and str(node.attrib.get("name") or node.text or "").strip()
            ]
    candidates = list(dict.fromkeys(
        str(value) for value in (
            handles.get("initial_directory"), handles.get("target_directory"), disk)
        if isinstance(value, str) and value))
    effective = _directory_from_visible_strings(visible_strings, candidates) if running else None
    settings_visible = bool(effective is not None and any(
        "downloads" in value.casefold() for value in visible_strings))
    return {
        "running": running,
        "effective_directory": effective,
        "disk_directory": disk,
        "settings_visible": settings_visible,
        "profile_root": handles["profile_root"],
        "profile_directory": handles["profile_directory"],
        "preferences_path": handles["preferences_path"],
        "visible_strings": visible_strings,
    }


def _close_chromium(context: RuntimeContext) -> None:
    from shellorscreen.scenes import chrome_profile
    chrome_profile.normal_exit(context.backend.server, timeout=30)


def _navigate_existing_download_settings(context: RuntimeContext) -> None:
    listing = context.backend.display_shell("wmctrl -lx", timeout=30)
    window_id = next((line.split()[0] for line in listing.splitlines()
                      if "google-chrome" in line.casefold()), None)
    if window_id is None:
        raise RuntimeError("the restored default Chrome window is not running")
    context.backend.display_shell(f"wmctrl -ia {window_id}", timeout=30)
    context.backend.desktop.run_gui(
        context.backend.server,
        "pyautogui.hotkey('ctrl','l'); pyautogui.write('chrome://settings/downloads', "
        "interval=0.003); pyautogui.press('enter'); pyautogui.sleep(4)",
        timeout=30,
    )


def _wait_for_state(context: RuntimeContext, expected: dict[str, Any],
                    *, timeout: float = 30) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    latest: dict[str, Any] = {}
    while time.monotonic() < deadline:
        latest = chromium_download_directory_state(context, {})
        if all(latest.get(key) == value for key, value in expected.items()):
            return latest
        time.sleep(.5)
    raise RuntimeError(f"Chromium download state did not settle: {latest!r}")


def chromium_seed_download_profile(
        context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    profile_root = str(args.get("profile_root", "/home/user/.config/google-chrome"))
    profile_directory = str(args.get("profile_directory", "Default"))
    initial = str(args["initial_directory"])
    target = str(args["target_directory"])
    preferences = str(pathlib.PurePosixPath(profile_root) / profile_directory / "Preferences")
    _shell(context, _inline(
        "import pathlib,sys;[pathlib.Path(value).mkdir(parents=True,exist_ok=True) for value in sys.argv[1:]]",
        initial, target))
    running = bool(args.get("running", True))
    if not running:
        _close_chromium(context)
    _json_shell(context, _EDIT_PREFERENCES, preferences, initial)
    handles = {
        "profile_root": profile_root,
        "profile_directory": profile_directory,
        "preferences_path": preferences,
        "initial_directory": initial,
        "target_directory": target,
    }
    context.values["catalog_chromium_download"] = copy.deepcopy(handles)
    if running:
        _navigate_existing_download_settings(context)
        _wait_for_state(context, {
            "running": True,
            "effective_directory": initial,
            "disk_directory": initial,
            "settings_visible": True,
        }, timeout=120)
    return handles


def chromium_seed_readback(context, args, handles):
    return _query(
        "chromium.download_directory_state",
        profile_root=handles["profile_root"],
        profile_directory=handles["profile_directory"],
    )


def chromium_seed_established(context, args, handles):
    running = bool(args.get("running", True))
    expected = {"running": running, "disk_directory": handles["initial_directory"]}
    if running:
        expected.update({
            "effective_directory": handles["initial_directory"],
            "settings_visible": True,
        })
    else:
        expected["effective_directory"] = None
    return {"expected": expected, "comparator": "mapping_contains", "options": {}}


def chromium_seed_writes(context, args, handles):
    return [
        {"resource": {"kind": "file", "path": handles["preferences_path"]},
         "fields": ["*"]},
        {"resource": {"kind": "directory", "path": handles["initial_directory"]},
         "fields": ["*"]},
        {"resource": {"kind": "directory", "path": handles["target_directory"]},
         "fields": ["*"]},
        {"resource": {"kind": "application_session", "application": "chromium",
                      "object": handles["profile_directory"]},
         "fields": ["*"]},
    ]


def chromium_edit_download_preferences(
        context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    handles = _handles(context, {})
    directory = str(args["directory"])
    _json_shell(context, _EDIT_PREFERENCES, handles["preferences_path"], directory)
    return {**handles, "directory": directory}


def chromium_edit_readback(context, args, handles):
    return _query(
        "chromium.download_directory_state",
        profile_root=handles["profile_root"],
        profile_directory=handles["profile_directory"],
    )


def chromium_edit_established(context, args, handles):
    return {"expected": {"disk_directory": str(args["directory"])},
            "comparator": "mapping_contains", "options": {}}


def chromium_edit_writes(context, args, handles):
    return [{"resource": {"kind": "file", "path": handles["preferences_path"]},
             "fields": ["*"]}]


def chromium_set_download_directory(
        context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    handles = _handles(context, {})
    target = str(args["directory"])
    before = chromium_download_directory_state(context, {})
    if not before["running"]:
        return chromium_edit_download_preferences(context, args)
    if not before["settings_visible"]:
        _navigate_existing_download_settings(context)
    context.backend.click_accessible(role="push-button", name="Change", timeout=30)
    context.backend.desktop.replay_actions(context.backend.server, [{
        "action": "gui", "arguments": {"actions": [
            {"type": "key", "keys": ["ctrl", "l"]},
            {"type": "type", "text": target},
            {"type": "key", "key": "enter"},
            {"type": "wait", "seconds": 3},
        ]},
    }])
    try:
        _wait_for_state(context, {"effective_directory": target}, timeout=4)
    except RuntimeError:
        context.backend.click_accessible(role="push-button", name="Select", timeout=15)
    _wait_for_state(context, {
        "running": True,
        "effective_directory": target,
        "disk_directory": target,
        "settings_visible": True,
    })
    return {**handles, "directory": target}


def chromium_set_established(context, args, handles):
    state = chromium_download_directory_state(context, {})
    expected = {"disk_directory": str(args["directory"])}
    if state["running"]:
        expected.update({"running": True, "effective_directory": str(args["directory"]),
                         "settings_visible": True})
    else:
        expected.update({"running": False, "effective_directory": None})
    return {"expected": expected, "comparator": "mapping_contains", "options": {}}


def chromium_set_writes(context, args, handles):
    return [
        {"resource": {"kind": "file", "path": handles["preferences_path"]},
         "fields": ["*"]},
        {"resource": {"kind": "application_session", "application": "chromium",
                      "object": handles["profile_directory"]},
         "fields": ["/effective_directory", "/disk_directory", "/running"]},
    ]


def chromium_download_primitive_definitions() -> list[PrimitiveDefinition]:
    return [
        _definition(
            "chromium.seed_download_profile", chromium_seed_download_profile,
            chromium_seed_readback, chromium_seed_established, chromium_seed_writes),
        _definition(
            "chromium.edit_download_preferences", chromium_edit_download_preferences,
            chromium_edit_readback, chromium_edit_established, chromium_edit_writes),
        _definition(
            "chromium.set_download_directory", chromium_set_download_directory,
            chromium_edit_readback, chromium_set_established, chromium_set_writes),
    ]


def chromium_download_query_definitions() -> list[QueryDefinition]:
    return [QueryDefinition(
        "chromium.download_directory_state", chromium_download_directory_state)]
