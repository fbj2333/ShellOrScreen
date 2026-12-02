"""Read VS Code workspace state without sending input to the live workbench.

The state database is application-owned and readable by the desktop-side
grader.  The helpers keep the version-specific key discovery separate from a
task's pure checks; r20 validation records the exact keys used by each task.
"""
from __future__ import annotations

import json
from typing import Any, Iterable


def scan_state(home: str, workspace_fragment: str) -> dict:
    """Return text rows from the workspace state database that names a workspace.

    Plain imports live inside the function so its source can run unchanged in
    the guest through ``desktop.guest_script``.
    """
    import glob
    import os
    import sqlite3

    candidates = []
    pattern = os.path.join(home, ".config", "Code", "User", "workspaceStorage", "*", "state.vscdb")
    for path in glob.glob(pattern):
        try:
            uri = "file:" + path + "?mode=ro"
            with sqlite3.connect(uri, uri=True, timeout=5) as connection:
                rows = [(str(key), value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value))
                        for key, value in connection.execute("select key,value from ItemTable")]
        except (OSError, sqlite3.Error):
            continue
        score = sum(workspace_fragment in key or workspace_fragment in value for key, value in rows)
        candidates.append((score, path, rows))
    if not candidates:
        return {"path": None, "rows": [], "error": "no workspace state database"}
    score, path, rows = max(candidates, key=lambda item: (item[0], item[1]))
    return {"path": path, "rows": rows, "workspace_matches": score}


def parsed_rows(rows: Iterable[Iterable[str]]) -> list[tuple[str, Any]]:
    parsed = []
    for key, value in rows:
        try:
            decoded = json.loads(value)
        except (TypeError, ValueError):
            decoded = value
        parsed.append((str(key), decoded))
    return parsed


def walk(value: Any, path: tuple[str, ...] = ()) -> Iterable[tuple[tuple[str, ...], Any]]:
    yield path, value
    if isinstance(value, dict):
        for key, child in value.items():
            yield from walk(child, (*path, str(key)))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from walk(child, (*path, str(index)))


def matching_nodes(rows: Iterable[Iterable[str]], needles: Iterable[str]) -> list[dict[str, Any]]:
    wanted = tuple(needles)
    found = []
    for row_key, value in parsed_rows(rows):
        for path, node in walk(value):
            text = json.dumps(node, sort_keys=True) if isinstance(node, (dict, list)) else str(node)
            if all(needle in text for needle in wanted):
                found.append({"row": row_key, "path": list(path), "value": node})
    return found


def named_flags(rows: Iterable[Iterable[str]], terms: Iterable[str]) -> list[dict[str, Any]]:
    wanted = tuple(term.lower() for term in terms)
    found = []
    for row_key, value in parsed_rows(rows):
        for path, node in walk(value):
            label = ".".join(path).lower()
            if any(term in label for term in wanted) and isinstance(node, (str, int, float, bool, type(None))):
                found.append({"row": row_key, "path": list(path), "value": node})
    return found


def read(server: str, workspace_fragment: str) -> dict[str, Any]:
    from shellorscreen.scenes import desktop

    return desktop.run_on_guest(server, desktop.guest_script(
        [scan_state],
        f"import json, os\nprint(json.dumps(scan_state(os.path.expanduser('~'), {workspace_fragment!r})))",
    ), timeout=30)
