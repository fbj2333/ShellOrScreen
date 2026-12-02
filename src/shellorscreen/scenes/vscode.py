"""VS Code buffer readers and action helpers.

Graders read hot-exit backups and saved files without sending input to the
editor. Save helpers remain available to task setup and reference actions.
"""
from __future__ import annotations

import base64
import time
from typing import Any

from shellorscreen.agent import agent_tools as tools
from shellorscreen.scenes import accessibility_tree
from shellorscreen.scenes import desktop

HOME = "/home/user"

# Where the Overwrite button of the "content of the file is newer" notification is on the 1920x1080 screen with VS
# Code maximized. Provisional: the position is read from a screenshot of that notification at the VM step.
OVERWRITE_AT = (1700, 1030)


# ---------------------------------------------------------------------------
# Shipped to the VM as source, and tested offline: stdlib only, imports inside.
# ---------------------------------------------------------------------------

def unsaved_buffers(home, under=None):
    """{path: text} of the unsaved buffers, from the hot-exit backups of every VS Code build and workspace.

    A backup file is the buffer's URI, a space, a JSON object, a newline, then the buffer's text. Only file
    buffers count (untitled ones live under another scheme), and with `under` only those below that directory.
    """
    import glob
    from urllib.parse import unquote, urlparse
    found = {}
    for backup in sorted(glob.glob(home + "/.config/Code*/Backups/*/file/*")):
        try:
            with open(backup, "rb") as handle:
                data = handle.read()
        except OSError:
            continue                                   # discarded between the listing and the read
        head, _, text = data.decode("utf-8", "replace").partition("\n")
        uri = head.split(" ", 1)[0]
        if not uri.startswith("file://"):
            continue
        path = unquote(urlparse(uri).path)
        if under is None or path == under or path.startswith(under.rstrip("/") + "/"):
            found[path] = text
    return found


def focus_window(window_id, run, sleep, now, timeout=15.0):
    """Give the window with this X id the focus; raises RuntimeError when it is not there or will not take it."""
    import re

    def listed():
        ids = []
        for line in run(["wmctrl", "-l"]).splitlines():
            try:
                ids.append(int(line.split()[0], 16))
            except (IndexError, ValueError):
                pass
        return ids

    def active():
        found = re.search(r"window id # (0x[0-9a-f]+)", run(["xprop", "-root", "_NET_ACTIVE_WINDOW"]), re.I)
        return int(found.group(1), 16) if found else None

    if window_id not in listed():
        raise RuntimeError(f"the VS Code window {window_id:#x} does not exist")
    deadline = now() + timeout
    while active() != window_id:
        if now() > deadline:
            raise RuntimeError(f"the VS Code window {window_id:#x} did not take the focus (active: {active()!r})")
        run(["wmctrl", "-i", "-a", f"{window_id:#x}"])
        sleep(0.3)
    sleep(0.2)


def save_all_in_window(window_id, home, under, run, chord, click, sleep, now, read_file, overwrite_at,
                       timeout=60.0, patience=2.0, max_clicks=3, interval=0.25, stable_needed=4,
                       read_unsaved=unsaved_buffers):
    """Focus the window, press Save All, press Overwrite while a buffer stays unsaved, and confirm what reached the disk.

    `chord()` sends Ctrl+K S; `click(x, y)` clicks the screen; `read_file(path)` gives a file's bytes. Returns
    the files that were unsaved, how many Overwrite clicks it took and how long the save lasted; raises
    RuntimeError when the save is not confirmed.

    Save All is pressed even when the backups show nothing unsaved: the backups are what shows it, and a buffer
    whose backup was deleted would otherwise stay unsaved and unseen. Then nothing can be confirmed, so the
    press is followed, after the patience, by one Overwrite click in case VS Code refused (`blind` is true in the
    result); with no refusal the click lands on the editor and changes nothing on disk.
    """
    focus_window(window_id, run, sleep, now)
    before = read_unsaved(home, under)
    started = acted = now()
    chord()
    if not before:
        sleep(patience)
        click(*overwrite_at)
        sleep(1.0)
        return {"unsaved_before": [], "overwrite_clicks": 1, "stable_reads": 0, "blind": True,
                "seconds": round(now() - started, 2)}
    clicks, stable, left = 0, 0, before
    while now() < started + timeout:
        left = read_unsaved(home, under)
        still = {path: left[path] for path in before if path in left}
        stable = stable + 1 if not still else 0
        if stable >= stable_needed:
            break
        if still and clicks < max_clicks and now() - acted >= patience:
            click(*overwrite_at)
            clicks += 1
            acted = now()
        sleep(interval)
    else:
        raise RuntimeError(
            f"VS Code still holds unsaved buffers {timeout:g}s after Save All ({sorted(left)}); "
            f"Overwrite was clicked {clicks} times at {tuple(overwrite_at)}")
    for path, text in before.items():
        try:
            disk = read_file(path).decode("utf-8", "replace")
        except OSError as error:
            raise RuntimeError(f"{path} cannot be read after the save: {error}") from error
        if disk.replace("\r\n", "\n").lstrip("\ufeff") != text.replace("\r\n", "\n"):
            raise RuntimeError(f"{path} on disk does not hold the text VS Code's buffer held: "
                               f"the buffer left the backups without being saved")
    return {"unsaved_before": sorted(before), "overwrite_clicks": clicks, "stable_reads": stable, "blind": False,
            "seconds": round(now() - started, 2)}


# ---------------------------------------------------------------------------
# The caller's side
# ---------------------------------------------------------------------------

SHIPPED = (unsaved_buffers, focus_window, save_all_in_window)


def unsaved_report(home, under):
    import os
    return {"actor_uid": os.getuid(), "buffers": unsaved_buffers(home, under)}


def text_file_report(path):
    import base64
    import os
    with open(path, "rb") as handle:
        data = handle.read()
    return {"actor_uid": os.getuid(), "data": base64.b64encode(data).decode("ascii")}


PERSONA_SHIPPED = (unsaved_buffers, unsaved_report, text_file_report)

GLUE = '''
import json, subprocess, time
import pyautogui
pyautogui.FAILSAFE = False

def run(argv):
    return subprocess.run(argv, capture_output=True, text=True).stdout

def chord():
    pyautogui.hotkey('ctrl', 'k')
    time.sleep(0.4)
    pyautogui.press('s')

def click(x, y):
    pyautogui.click(x, y)

def read_file(path):
    with open(path, "rb") as handle:
        return handle.read()

{call}
print(json.dumps(result))
'''


def guest_script(call: str) -> str:
    """The logic above, then the glue that runs `call` with the machine's own tools."""
    return desktop.guest_script(SHIPPED, GLUE.format(call=call))


def _run(server: str, call: str, timeout: float) -> dict[str, Any]:
    return desktop.run_on_guest(server, guest_script(call), timeout=timeout)


def unsaved(server: str, *, under: str | None = None, home: str = HOME) -> dict[str, str]:
    """The unsaved buffers of VS Code, {path: text}: what the start state's `ready` and a grader look at."""
    glue = "import json,sys\nprint(json.dumps(unsaved_report(sys.argv[1],sys.argv[2] or None),sort_keys=True))"
    command = desktop.shipped_command(PERSONA_SHIPPED[:2], glue, home, under or "")
    report = tools.run_shell_json(server, command, action="read VS Code unsaved buffers")
    if report.get("actor_uid") != 1000 or not isinstance(report.get("buffers"), dict):
        raise RuntimeError(f"VS Code unsaved reader crossed UID boundary or returned bad data: {report!r}")
    return report["buffers"]


def overlay_buffers(files, buffers, root, *, binary=False):
    """Project contents as currently edited; neither source is written back."""
    result = dict(files)
    prefix = root.rstrip('/') + '/'
    for path, text in buffers.items():
        if path.startswith(prefix):
            result[path[len(prefix):]] = text.encode('utf-8') if binary else text
    return result


def workspace_bytes(root):
    import base64
    import os
    import subprocess
    names = subprocess.run(['git', '--no-optional-locks', '-C', root, 'ls-files',
                            '-z', '--cached', '--others', '--exclude-standard'],
                           check=True, capture_output=True).stdout.split(b'\0')
    files = {}
    for raw in sorted(set(names) - {b''}):
        name = os.fsdecode(raw)
        path = os.path.join(root, name)
        if os.path.isfile(path):
            with open(path, 'rb') as handle:
                files[name] = base64.b64encode(handle.read()).decode('ascii')
    return files


def current_files(server, root):
    command = desktop.shipped_command([workspace_bytes],
        'import json,sys\nprint(json.dumps(workspace_bytes(sys.argv[1])))', root)
    files = tools.run_shell_json(server, command, action='read VS Code project bytes')
    return overlay_buffers({name: base64.b64decode(value) for name, value in files.items()},
                           unsaved(server, under=root), root, binary=True)


def _display_run(server: str, argv: list[str]) -> str:
    result = tools.guest_execute(server, argv, shell=False, timeout=30)
    if result.get("returncode") != 0:
        raise RuntimeError(result.get("error") or result.get("message")
                           or f"VS Code display command failed: {argv!r}")
    return result.get("output") or ""


def _read_user_file(server: str, path: str) -> bytes:
    glue = "import json,sys\nprint(json.dumps(text_file_report(sys.argv[1]),sort_keys=True))"
    command = desktop.shipped_command((text_file_report,), glue, path)
    report = tools.run_shell_json(server, command, action=f"read saved VS Code file {path}")
    if report.get("actor_uid") != 1000 or not isinstance(report.get("data"), str):
        raise RuntimeError(f"VS Code file reader crossed UID boundary or returned bad data: {report!r}")
    try:
        return base64.b64decode(report["data"], validate=True)
    except (ValueError, TypeError) as exc:
        raise RuntimeError(f"VS Code file reader returned invalid base64 for {path}") from exc


def _overwrite_point(server: str, fallback: tuple[int, int]) -> tuple[int, int]:
    """Prefer the unique visible Overwrite button; keep the calibrated point as a last resort."""
    try:
        root = accessibility_tree.read(server)
        control = accessibility_tree.unique_visible(root, tags={"push-button"}, name="Overwrite")
        point = accessibility_tree.center(control)
    except (OSError, RuntimeError, TimeoutError, ValueError):
        point = None
    return point if point is not None else tuple(fallback)


def save_all(server: str, window_id: int, *, under: str | None = None, home: str = HOME,
             overwrite_at: tuple[int, int] = OVERWRITE_AT, timeout: float = 60.0, patience: float = 2.0) -> dict[str, Any]:
    """Press Save All in the VS Code window with this X id, clicking Overwrite when VS Code refuses.

    Raises RuntimeError unless the save is confirmed (see the module docstring).
    """
    def run(argv):
        return _display_run(server, argv)

    def chord():
        desktop.run_gui(server, "pyautogui.hotkey('ctrl','k');time.sleep(0.4);pyautogui.press('s')")

    def click(x, y):
        target = _overwrite_point(server, (int(x), int(y)))
        desktop.run_gui(server, f"pyautogui.click({target[0]},{target[1]})")

    return save_all_in_window(
        window_id, home, under, run, chord, click, time.sleep, time.monotonic,
        lambda path: _read_user_file(server, path), tuple(overwrite_at),
        timeout=timeout, patience=patience,
        read_unsaved=lambda selected_home, selected_under:
        unsaved(server, home=selected_home, under=selected_under))


def find_windows(listing: str) -> list[tuple[int, str]]:
    """(X id, title) of every VS Code window in a `wmctrl -lx` listing (window class code.Code)."""
    found = []
    for line in listing.splitlines():
        parts = line.split(None, 4)
        if len(parts) == 5 and parts[2] == "code.Code":
            try:
                found.append((int(parts[0], 16), parts[4]))
            except ValueError:
                pass
    return found
