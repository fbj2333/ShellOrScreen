"""Read Chrome profile state after a normal browser exit.

Task graders use the same boundary as a user's terminal: ask Chrome to exit,
wait until its main processes are gone, then read only the files Chrome wrote.
Plain data readers keep their imports inside so they can be shipped unchanged
to the guest by :mod:`desktop`.
"""
from __future__ import annotations

import base64
import json
from typing import Any

from shellorscreen.agent import agent_tools as tools
from shellorscreen.scenes import desktop

HOME = "/home/user"
PROFILE = HOME + "/.config/google-chrome/Default"
LOCAL_STATE = HOME + "/.config/google-chrome/Local State"
BUBBLE_CLOSE = (1890, 139)
POINTER_REST = (1400, 700)


def read_json(path: str) -> Any:
    import json
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def query_sqlite(path: str, query: str, params: list[Any] | tuple[Any, ...] = ()) -> list[list[Any]]:
    import sqlite3
    uri = "file:" + path + "?mode=ro"
    with sqlite3.connect(uri, uri=True, timeout=10) as connection:
        return [list(row) for row in connection.execute(query, tuple(params))]


def read_binary(path: str) -> bytes:
    with open(path, "rb") as handle:
        return handle.read()


def printable_strings(data: bytes, minimum: int = 4) -> list[str]:
    import re
    ascii_values = [match.decode("utf-8", "replace") for match in re.findall(rb"[ -~]{%d,}" % minimum, data)]
    utf16_values = []
    pattern = rb"(?:[ -~]\x00){%d,}" % minimum
    for match in re.findall(pattern, data):
        utf16_values.append(match.decode("utf-16-le", "replace"))
    return ascii_values + utf16_values


def normal_exit(server: str, *, timeout: int = 60) -> dict[str, Any]:
    command = ("pkill -TERM -x chrome 2>/dev/null || true; "
               f"for i in $(seq 1 {max(1, timeout // 2)}); do pgrep -x chrome >/dev/null || exit 0; sleep 2; done; "
               "echo 'Chrome did not exit' >&2; exit 1")
    result = tools.run_shell(server, command, truncate=False)
    if result.get("returncode") != 0:
        raise RuntimeError(result.get("stderr") or "Chrome did not exit normally")
    return result


def dismiss_cold_start_bubbles(server: str) -> None:
    """Close Chrome 130's two cold-start bubbles and park the pointer.

    The order and screen coordinates are the r20/r21 pool_prepare contract:
    "Can't update Chrome", then "Restore pages?".
    """
    code = (f"pyautogui.click{BUBBLE_CLOSE}; pyautogui.sleep(1.5); "
            f"pyautogui.click{BUBBLE_CLOSE}; pyautogui.sleep(1.5); "
            f"pyautogui.moveTo{POINTER_REST}; pyautogui.sleep(2)")
    desktop.run_gui(server, code, timeout=30)


def _agent_json(server: str, script: str) -> Any:
    """Run one self-contained read-only profile script through the model shell boundary."""
    result = tools.run_shell(server, desktop.inline_python(script), truncate=False)
    if result.get("returncode") != 0:
        raise RuntimeError(result.get("stderr") or result.get("guest_error")
                           or result.get("stdout") or "Chrome profile reader failed")
    try:
        return json.loads((result.get("stdout") or "").strip().splitlines()[-1])
    except (ValueError, IndexError) as exc:
        raise RuntimeError("Chrome profile reader did not return JSON") from exc


def json_file(server: str, path: str) -> Any:
    script = "from typing import Any\n" + desktop.guest_script(
        [read_json], f"import json\nprint(json.dumps(read_json({path!r})))")
    return _agent_json(server, script)


def sqlite_rows(server: str, path: str, query: str, params: tuple[Any, ...] = ()) -> list[list[Any]]:
    script = "from typing import Any\n" + desktop.guest_script(
        [query_sqlite],
        f"import json\nprint(json.dumps(query_sqlite({path!r}, {query!r}, {list(params)!r})))",
    )
    return _agent_json(server, script)


def binary_file(server: str, path: str) -> bytes:
    script = desktop.guest_script(
        [read_binary],
        f"import base64, json\nprint(json.dumps({{'data': base64.b64encode(read_binary({path!r})).decode()}}))",
    )
    return base64.b64decode(_agent_json(server, script)["data"])


def session_strings(server: str, path: str, minimum: int = 4) -> list[str]:
    script = desktop.guest_script(
        [read_binary, printable_strings],
        f"import json\nprint(json.dumps(printable_strings(read_binary({path!r}), {minimum!r})))",
    )
    return _agent_json(server, script)
