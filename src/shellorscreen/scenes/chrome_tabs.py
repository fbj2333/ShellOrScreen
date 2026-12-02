"""Build and verify Chrome tab/window start states on the r23 workstation.

The ws-base Chrome profile is already authenticated to Gitea.  This module
therefore drives the live browser instead of creating another profile or
putting URLs in process arguments.  Its return values are handles: ``ready``
reads the same accessibility, window, process, History and Sessions facts
again after a snapshot restore.
"""
from __future__ import annotations

import json
import re
import urllib.parse
from typing import Any

from shellorscreen.scenes import accessibility_tree
from shellorscreen.scenes import chrome_profile
from shellorscreen.scenes import desktop
from shellorscreen.scenes import env


CHROME = env.AppSpec(
    name="chrome",
    command="google-chrome",
    window=("google-chrome",),
    binaries=("google-chrome", "google-chrome-stable"),
)
HISTORY = chrome_profile.PROFILE + "/History"
SESSIONS = chrome_profile.PROFILE + "/Sessions"
ADDRESS_NAME = "Address and search bar"
MEMORY_SUFFIX = re.compile(r"\s+-\s+Memory usage\s+-\s+[0-9.]+\s+[KMG]B$", re.I)


def _tab_title(value: str) -> str:
    return MEMORY_SUFFIX.sub("", value).strip()


def _address_value(node: Any) -> str | None:
    values = []
    for value in (node.text, accessibility_tree.attribute(node, "value", "value")):
        if isinstance(value, str) and value.strip() and value.strip() not in values:
            values.append(value.strip())
    return values[0] if len(values) == 1 else None


def _normalized_address(value: str | None) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.startswith('/'):
        text = 'file://' + text
    if text.startswith('file://'):
        parsed = urllib.parse.urlsplit(text)
        return urllib.parse.urlunsplit(('file', parsed.netloc,
            urllib.parse.unquote(parsed.path).rstrip('/'), parsed.query, parsed.fragment))
    if re.match(r"^(?:localhost|127\.0\.0\.1)(?::\d+)?(?:/|$)", text, re.I):
        text = "http://" + text
    if not text.startswith(("http://", "https://", "chrome://")):
        return text.rstrip("/")
    parsed = urllib.parse.urlsplit(text)
    path = parsed.path.rstrip("/") or "/"
    return urllib.parse.urlunsplit(
        (parsed.scheme.casefold(), parsed.netloc.casefold(), path, parsed.query, parsed.fragment)
    )


def _same_address(left: str | None, right: str | None) -> bool:
    return _normalized_address(left) == _normalized_address(right)


def _chrome_window_lines(server: str) -> list[str]:
    return [
        line
        for line in env.window_lines(server)
        if desktop.line_matches(line, CHROME.window)
    ]


def _window_id_for_frame(frame_name: str, lines: list[str]) -> int | None:
    matches = [line for line in lines if frame_name and desktop.line_matches(line, (frame_name,))]
    return env.window_id(matches[0]) if len(matches) == 1 else None


def _line_wid(line: str) -> int:
    wid = env.window_id(line)
    if wid is None:
        raise env.EnvError(f"Chrome window line has no X id: {line!r}")
    return wid


def _identity_fact(server: str) -> dict[str, Any]:
    raw = env.app_identity(server, CHROME.name, binaries=CHROME.binaries)
    instances = sorted(
        ({"pid": item.get("pid"), "uid": item.get("uid")} for item in raw.get("instances", [])),
        key=lambda item: (item["pid"] is None, item["pid"]),
    )
    return {"count": len(instances), "instances": instances}


def tabs_facts(server: str) -> dict[str, Any]:
    """Read Chrome windows, their ordered tabs/current address, and browser identity."""
    identity = _identity_fact(server)
    root = env.a11y(server)
    applications = list(accessibility_tree.nodes(root, tag="application", name="Google Chrome"))
    lines = _chrome_window_lines(server)
    windows = []
    if len(applications) == 1:
        chrome = applications[0]
        frames = [
            node
            for node in list(chrome)
            if accessibility_tree.local_name(node.tag) == "frame"
            and any(True for _ in accessibility_tree.nodes(node, tag="page-tab"))
        ]
        for frame in frames:
            tab_nodes = list(accessibility_tree.nodes(frame, tag="page-tab"))
            titles = [_tab_title(node.attrib.get("name", "")) for node in tab_nodes]
            selected = [index for index, node in enumerate(tab_nodes)
                        if accessibility_tree.state(node, "selected")]
            try:
                address_node = env.find_unique(
                    frame, tags=("entry",), name=ADDRESS_NAME,
                    what="Chrome address bar",
                )
                address = _address_value(address_node)
            except env.EnvError:
                address = None
            frame_name = frame.attrib.get("name", "").strip()
            windows.append({
                "wid": _window_id_for_frame(frame_name, lines),
                "title": frame_name,
                "tabs": titles,
                "selected": selected[0] if len(selected) == 1 else (0 if len(tab_nodes) == 1 else None),
                "address": address,
            })
    windows.sort(key=lambda item: (item["wid"] is None, item["wid"], item["title"]))
    return {
        "application_count": len(applications),
        "window_count": len(lines),
        "windows": windows,
        "identity": identity,
    }


def _window_fact(facts: dict[str, Any], wid: int) -> dict[str, Any] | None:
    matches = [item for item in facts.get("windows", []) if item.get("wid") == wid]
    return matches[0] if len(matches) == 1 else None


def _one_browser(facts: dict[str, Any]) -> bool:
    instances = facts.get("identity", {}).get("instances", [])
    windows = facts.get("windows", [])
    window_ids = [item.get("wid") for item in windows]
    return (
        facts.get("application_count") == 1
        and facts.get("window_count") == len(windows)
        and len(instances) == 1
        and instances[0].get("uid") == env.DESKTOP_UID
        and all(isinstance(wid, int) for wid in window_ids)
        and len(set(window_ids)) == len(window_ids)
        and all(
            isinstance(item.get("selected"), int)
            and 0 <= item["selected"] < len(item.get("tabs", []))
            and isinstance(item.get("address"), str)
            and bool(item["address"])
            for item in windows
        )
    )


def _select_tab(server: str, wid: int, index: int) -> None:
    """Activate one Chrome window and select a tab through its live accessible bounds."""
    env.activate(server, wid)
    facts = tabs_facts(server)
    window = _window_fact(facts, wid)
    if window is None or not 0 <= index < len(window["tabs"]):
        raise env.EnvError(f"Chrome window {wid:#x} has no tab {index}: {facts!r}")
    root = env.a11y(server)
    applications = list(accessibility_tree.nodes(root, tag="application", name="Google Chrome"))
    if len(applications) != 1:
        raise env.EnvError(f"expected one Chrome accessibility application, found {len(applications)}")
    chrome = applications[0]
    frames = [node for node in list(chrome)
              if accessibility_tree.local_name(node.tag) == "frame"
              and node.attrib.get("name", "").strip() == window["title"]]
    if len(frames) != 1:
        raise env.EnvError(
            f"Chrome window {wid:#x} has {len(frames)} matching accessibility frames"
        )
    tab_nodes = list(accessibility_tree.nodes(frames[0], tag="page-tab"))
    if len(tab_nodes) != len(window["tabs"]):
        raise env.EnvError(f"Chrome tab strip changed before selecting tab {index}")
    point = accessibility_tree.center(tab_nodes[index])
    if point is None:
        raise env.EnvError(f"Chrome tab {index} in {wid:#x} has no positive accessible bounds")
    desktop.run_gui(
        server,
        f"pyautogui.click({point[0]}, {point[1]}); pyautogui.sleep(1)",
    )


def _wait_selected(server: str, wid: int, index: int, address: str | None = None) -> dict[str, Any]:
    def selected() -> dict[str, Any] | None:
        facts = tabs_facts(server)
        window = _window_fact(facts, wid)
        if (window is not None and window.get("selected") == index
                and (address is None or _same_address(window.get("address"), address))):
            return facts
        return None

    return env.wait_for(
        selected, timeout=30, interval=0.5,
        what=f"Chrome window {wid:#x} tab {index} to be selected",
    )


def _navigate(server: str, url: str, *, new_tab: bool) -> None:
    calls = []
    if new_tab:
        calls.extend(["pyautogui.hotkey('ctrl', 't')", "pyautogui.sleep(.5)"])
    calls.extend([
        "pyautogui.hotkey('ctrl', 'l')",
        f"pyautogui.write({url!r}, interval=.001)",
        "pyautogui.press('enter')",
        "pyautogui.sleep(1)",
    ])
    desktop.run_gui(server, "\n".join(calls))


def _wait_opened(server: str, wid: int, url: str, count: int) -> dict[str, Any]:
    def opened() -> dict[str, Any] | None:
        facts = tabs_facts(server)
        window = _window_fact(facts, wid)
        if (_one_browser(facts) and window is not None and len(window["tabs"]) == count
                and window.get("selected") == count - 1
                and _same_address(window.get("address"), url)):
            return facts
        return None

    return env.wait_for(
        opened, timeout=60, interval=1,
        what=f"Chrome window {wid:#x} to open {url}",
    )


def _new_window(server: str, existing: list[str]) -> int:
    before = {env.window_id(line) for line in existing}
    before.discard(None)
    env.shell(
        server,
        "nohup google-chrome --new-window </dev/null >/dev/null 2>&1 &",
        "could not open a new Chrome window",
    )

    def created() -> int | None:
        after = _chrome_window_lines(server)
        added = [env.window_id(line) for line in after if env.window_id(line) not in before]
        return added[0] if len(after) == len(existing) + 1 and len(added) == 1 else None

    return env.wait_for(created, timeout=30, interval=1, what="a new Chrome window")


def open_tabs(
    server: str,
    urls: list[str],
    *,
    current: int,
    new_window: bool = False,
) -> dict[str, Any]:
    """Open ``urls`` in order in one Chrome window and select ``current``."""
    if not urls or not all(isinstance(url, str) and url.strip() for url in urls):
        raise ValueError("urls must contain at least one non-empty URL")
    if not 0 <= current < len(urls):
        raise ValueError(f"current index {current} is outside {len(urls)} URLs")

    before_identity = env.app_identity(server, CHROME.name, binaries=CHROME.binaries)
    instances = before_identity.get("instances", [])
    if len(instances) > 1:
        raise env.EnvError(f"expected at most one uid-1000 Chrome instance: {before_identity!r}")
    if instances and instances[0].get("uid") != env.DESKTOP_UID:
        raise env.EnvError(f"Chrome instance is not uid {env.DESKTOP_UID}: {before_identity!r}")

    if not instances:
        handle = env.start_app(server, CHROME, ["--new-window"] if new_window else [])
        wid = handle["wid"]
        if not isinstance(wid, int):
            raise env.EnvError(f"Chrome start returned no X window id: {handle!r}")
        env.maximize(server, wid)
        chrome_profile.dismiss_cold_start_bubbles(server)
    else:
        lines = env.wait_for(
            lambda: _chrome_window_lines(server), timeout=30, interval=1,
            what="the running Chrome window",
        )
        if new_window:
            wid = _new_window(server, lines)
        elif len(lines) == 1:
            wid = _line_wid(lines[0])
        else:
            raise env.EnvError(
                f"new_window=False is ambiguous with {len(lines)} Chrome windows"
            )
        env.activate(server, wid)
        env.maximize(server, wid)

    def one_seed_tab() -> dict[str, Any] | None:
        facts = tabs_facts(server)
        env.note(facts)
        window = _window_fact(facts, wid)
        if (_one_browser(facts) and window is not None and len(window["tabs"]) == 1
                and window.get("selected") == 0):
            return facts
        return None

    env.wait_for(
        one_seed_tab, timeout=30, interval=1,
        what=f"Chrome window {wid:#x} to expose one selected seed tab",
    )
    for index, url in enumerate(urls):
        _navigate(server, url, new_tab=index > 0)
        _wait_opened(server, wid, url, index + 1)

    _select_tab(server, wid, current)

    def complete() -> dict[str, Any] | None:
        facts = tabs_facts(server)
        window = _window_fact(facts, wid)
        if (_one_browser(facts) and window is not None and len(window["tabs"]) == len(urls)
                and all(window["tabs"]) and window.get("selected") == current
                and _same_address(window.get("address"), urls[current])):
            return facts
        return None

    return env.wait_for(
        complete, timeout=60, interval=1,
        what=f"Chrome window {wid:#x} tab start state",
    )


def _history_snapshot(path: str) -> dict[str, int | str]:
    import os
    import shutil
    import sqlite3
    import tempfile

    suffixes = ("", "-wal", "-shm", "-journal")

    def signature() -> dict[str, tuple[int, int, int, int] | None]:
        result = {}
        for suffix in suffixes:
            try:
                state = os.stat(path + suffix)
                result[suffix] = (state.st_dev, state.st_ino, state.st_size, state.st_mtime_ns)
            except FileNotFoundError:
                result[suffix] = None
        return result

    before = signature()
    if before[""] is None:
        raise FileNotFoundError(path)
    with tempfile.TemporaryDirectory(prefix="chrome-tabs-history-") as folder:
        copied = os.path.join(folder, "History")
        for suffix, present in before.items():
            if present is not None:
                shutil.copyfile(path + suffix, copied + suffix)
        if signature() != before:
            raise RuntimeError("Chrome History changed while it was copied")
        with sqlite3.connect(copied, timeout=1) as database:
            database.execute("pragma query_only=on")
            row = database.execute(
                "select url from urls order by last_visit_time desc,id desc limit 1"
            ).fetchone()
    if row is None or len(row) != 1 or not isinstance(row[0], str) or not row[0]:
        raise RuntimeError("Chrome History has no valid latest URL")
    state = os.stat(path)
    return {"actor_uid": os.getuid(), "file_uid": state.st_uid, "url": row[0]}


def _session_url_state(root: str, candidate: str) -> dict[str, int | str | None]:
    import os
    import pathlib
    import re

    folder = pathlib.Path(root)
    files = sorted(folder.glob("Tabs_*"), key=lambda item: (item.stat().st_mtime_ns, item.name))
    if not files:
        return {"actor_uid": os.getuid(), "file_uid": None, "path": None, "url": None}
    path = files[-1]
    data = path.read_bytes()
    values = [match.decode("utf-8", "replace") for match in re.findall(rb"[ -~]{4,}", data)]
    values += [match.decode("utf-16-le", "replace")
               for match in re.findall(rb"(?:[ -~]\x00){4,}", data)]
    hits = [candidate for value in values if candidate in value]
    return {"actor_uid": os.getuid(), "file_uid": path.stat().st_uid,
            "path": str(path), "url": hits[-1] if hits else None}


def _json_result(result: dict[str, Any], action: str) -> dict[str, Any]:
    try:
        value = json.loads((result.get("stdout") or "").strip().splitlines()[-1])
    except (IndexError, TypeError, ValueError) as exc:
        raise env.EnvError(f"{action}: no JSON object") from exc
    if not isinstance(value, dict):
        raise env.EnvError(f"{action}: result is not an object")
    return value


def _history_state(server: str) -> dict[str, Any]:
    glue = "import json,sys\nprint(json.dumps(_history_snapshot(sys.argv[1]),sort_keys=True))"
    result = env.shell(
        server,
        desktop.shipped_command([_history_snapshot], glue, HISTORY),
        "could not inspect Chrome History",
    )
    value = _json_result(result, "could not inspect Chrome History")
    if (value.get("actor_uid") != env.DESKTOP_UID or value.get("file_uid") != env.DESKTOP_UID
            or not isinstance(value.get("url"), str) or not value["url"]):
        raise env.EnvError(f"invalid Chrome History facts: {value!r}")
    return value


def _session_state(server: str, candidate: str) -> dict[str, Any]:
    glue = ("import json,sys\n"
            "print(json.dumps(_session_url_state(sys.argv[1],sys.argv[2]),sort_keys=True))")
    result = env.shell(
        server,
        desktop.shipped_command([_session_url_state], glue, SESSIONS, candidate),
        "could not inspect Chrome recently closed tabs",
    )
    value = _json_result(result, "could not inspect Chrome recently closed tabs")
    if (value.get("actor_uid") != env.DESKTOP_UID
            or (value.get("path") is not None and value.get("file_uid") != env.DESKTOP_UID)
            or (value.get("url") is not None and not isinstance(value["url"], str))):
        raise env.EnvError(f"invalid Chrome recently closed facts: {value!r}")
    return value


def _closed_observation(server: str, title: str, url: str) -> dict[str, Any]:
    history = _history_state(server)
    session = _session_state(server, url)
    return {
        "title": title,
        "url": url,
        "history_url": history["url"],
        "recently_closed_url": session["url"],
    }


def close_tab(server: str, title: str) -> dict[str, Any]:
    """Close the unique tab titled ``title`` through Chrome, preserving restore history."""
    before = tabs_facts(server)
    matches = [
        (window, index)
        for window in before.get("windows", [])
        for index, candidate in enumerate(window.get("tabs", []))
        if candidate == title
    ]
    if len(matches) != 1:
        raise env.EnvError(f"expected one Chrome tab titled {title!r}, found {len(matches)}")
    window, index = matches[0]
    wid = window.get("wid")
    if not isinstance(wid, int):
        raise env.EnvError(f"Chrome tab {title!r} has no unique X window")
    _select_tab(server, wid, index)
    selected = _wait_selected(server, wid, index)
    selected_window = _window_fact(selected, wid)
    url = selected_window.get("address") if selected_window is not None else None
    if not isinstance(url, str) or not url:
        raise env.EnvError(f"Chrome tab {title!r} has no readable address")
    desktop.run_gui(server, "pyautogui.hotkey('ctrl', 'w'); pyautogui.sleep(1)")
    before_count = sum(len(item.get("tabs", [])) for item in before.get("windows", []))
    before_matches = sum(candidate == title for window_item in before.get("windows", [])
                         for candidate in window_item.get("tabs", []))

    def closed() -> dict[str, Any] | None:
        facts = tabs_facts(server)
        count = sum(len(item.get("tabs", [])) for item in facts.get("windows", []))
        remaining = sum(candidate == title for window_item in facts.get("windows", [])
                        for candidate in window_item.get("tabs", []))
        if count != before_count - 1 or remaining != before_matches - 1:
            return None
        try:
            observed = _closed_observation(server, title, url)
        except (env.EnvError, OSError, RuntimeError) as exc:
            env.note(f"{type(exc).__name__}: {exc}")
            return None
        env.note(observed)
        if (_same_address(observed["history_url"], url)
                and _same_address(observed["recently_closed_url"], url)):
            return {**facts, "closed": observed}
        return None

    # Chrome writes History and its session files on its own timers, not at once (probe, 10-06 19:50)
    return env.wait_for(
        closed, timeout=120, interval=2,
        what=f"Chrome tab {title!r} to enter History and recently closed",
    )


def _compare_facts(expected: dict[str, Any], facts: dict[str, Any]) -> list[str]:
    problems = []
    if facts.get("application_count") != 1:
        problems.append(f"Chrome accessibility applications: {facts.get('application_count')!r}")
    identity = facts.get("identity", {})
    instances = identity.get("instances", [])
    if identity.get("count") != 1 or len(instances) != 1 or instances[0].get("uid") != env.DESKTOP_UID:
        problems.append(f"Chrome is not one uid-{env.DESKTOP_UID} instance: {identity!r}")
    if identity != expected.get("identity"):
        problems.append("Chrome instance identity changed")
    expected_windows = expected.get("windows", [])
    actual_windows = facts.get("windows", [])
    if facts.get("window_count") != len(actual_windows):
        problems.append("Chrome wmctrl and accessibility window counts differ")
    if len(actual_windows) != len(expected_windows):
        problems.append(
            f"Chrome window count is {len(actual_windows)}, expected {len(expected_windows)}"
        )
    actual_by_wid = {item.get("wid"): item for item in actual_windows}
    for wanted in expected_windows:
        wid = wanted.get("wid")
        seen = actual_by_wid.get(wid)
        if seen is None:
            problems.append(f"Chrome window {wid!r} is missing")
            continue
        for key, label in (
            ("title", "window title"),
            ("tabs", "tab titles/order"),
            ("selected", "selected tab"),
            ("address", "address bar"),
        ):
            if seen.get(key) != wanted.get(key):
                problems.append(f"Chrome window {wid!r} {label} differs")
    expected_ids = {item.get("wid") for item in expected_windows}
    for extra in actual_by_wid.keys() - expected_ids:
        problems.append(f"unexpected Chrome window {extra!r}")
    return problems


def ready(server: str, expected: dict[str, Any]) -> dict[str, Any]:
    """Read the handle again without changing Chrome and explain every mismatch."""
    try:
        facts = tabs_facts(server)
    except Exception as exc:
        return {"ok": False, "facts": {"error": f"{type(exc).__name__}: {exc}"},
                "problems": ["could not read Chrome tab facts"]}
    problems = _compare_facts(expected, facts)
    wanted_closed = expected.get("closed")
    if isinstance(wanted_closed, dict):
        title, url = wanted_closed.get("title"), wanted_closed.get("url")
        try:
            observed = _closed_observation(server, title, url)
            facts["closed"] = observed
        except Exception as exc:
            problems.append(f"could not read closed-tab history: {type(exc).__name__}: {exc}")
        else:
            if any(title in window.get("tabs", []) for window in facts.get("windows", [])):
                problems.append(f"closed tab {title!r} is still open")
            if not _same_address(observed.get("history_url"), url):
                problems.append("closed tab is not the latest Chrome History URL")
            if not _same_address(observed.get("recently_closed_url"), url):
                problems.append("closed tab is not in Chrome's latest recent-session record")
            if observed != wanted_closed:
                problems.append("closed-tab facts differ")
    return {"ok": not problems, "facts": facts, "problems": problems}
