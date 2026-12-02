"""Shared pieces of a task package whose start state is an open application on the desktop.

Every such package needs the same handful of things around its own setup and
grader: find and wait for the application's window, compare the screen with the
reference screenshot taken at setup, look at the clipboard the agent sees, count
a reference route's steps, and replay a route to check the grader. They live
here so a package's task.py holds only what is particular to its task.
(q3-report-open and fixture-open-doc predate this module and keep private
copies of the same functions.)

Everything that takes `server` talks to the VM's OSWorld server and is only
exercised on a machine; route_counts, load_route and the window-line parsing
are pure and tested offline.
"""
from __future__ import annotations

import ast
import inspect
import io
import json
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

from shellorscreen.agent import agent_tools as tools


# The screen check. The top 50 rows hold the panel and clock. A pixel counts as
# changed when any RGB channel moves by more than PIXEL_DELTA; the tolerance
# covers a blinking caret and compositor noise, while a selection, another
# window or a dialog changes far more.
TOP_BAR_ROWS = 50
PIXEL_DELTA = 16
MAX_CHANGED_PIXELS = 10000
MAX_MEAN_ABS = 2.0


def server_for(slot: int, server_base: int = 15500) -> str:
    return f"http://127.0.0.1:{server_base + slot}"


# ---------------------------------------------------------------------------
# Windows (wmctrl -lx lines)
# ---------------------------------------------------------------------------

def windows(server: str) -> str:
    return (tools.guest_execute(server, "wmctrl -lx", shell=True).get("output") or "").strip()


def line_matches(line: str, fragments: tuple[str, ...]) -> bool:
    """Does a wmctrl -lx line hold every fragment (case-insensitively)?"""
    low = line.lower()
    return all(fragment.lower() in low for fragment in fragments)


def find_line(listing: str, *fragments: str) -> str:
    """The first window line of a wmctrl -lx listing that holds every fragment, or ''."""
    return next((line for line in listing.splitlines() if line_matches(line, fragments)), "")


def line_id(line: str) -> int | None:
    """The X window id at the start of a wmctrl line."""
    try:
        return int(line.split()[0], 16)
    except (IndexError, ValueError):
        return None


def window_ids(listing: str) -> list[int]:
    return [wid for wid in (line_id(line) for line in listing.splitlines()) if wid is not None]


def active_id(xprop_output: str) -> int | None:
    match = re.search(r"window id # (0x[0-9a-f]+)", xprop_output, re.I)
    return int(match.group(1), 16) if match else None


def active_window(server: str) -> str:
    """The wmctrl line of the window that has the focus, or '' when there is none."""
    listing = windows(server)
    wanted = active_id(tools.guest_execute(server, "xprop -root _NET_ACTIVE_WINDOW", shell=True).get("output") or "")
    if wanted is None:
        return ""
    return next((line for line in listing.splitlines() if line_id(line) == wanted), "")


def window_present(server: str, *fragments: str) -> str:
    """The window line of an open window holding every fragment, focused or not."""
    return find_line(windows(server), *fragments)


def window_active(server: str, *fragments: str) -> str:
    """The focused window's line when it holds every fragment, else ''."""
    line = active_window(server)
    return line if line and line_matches(line, fragments) else ""


def wait_window_active(server: str, *fragments: str, timeout: float = 120.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        line = window_active(server, *fragments)
        if line:
            return line
        time.sleep(2)
    return ""


# ---------------------------------------------------------------------------
# The screen, the clipboard, the reference screenshot
# ---------------------------------------------------------------------------

def screenshot(server: str) -> bytes:
    with urllib.request.urlopen(server + "/screenshot", timeout=60) as response:
        return response.read()


def clear_clipboard(server: str) -> None:
    # Neither focuses a window nor moves the application's cursor.
    tools.guest_execute(server, "xclip -selection clipboard -i /dev/null 2>/dev/null || true",
                        shell=True, timeout=60)


def agent_clipboard(server: str) -> str:
    """The clipboard as the agent's command line reads it."""
    return tools.run_shell(server, "xclip -selection clipboard -o")["stdout"]


def record_path(task_id: str, slot: int, name: str) -> str:
    """Where setup keeps a fact for the grader: on the host, beside the reference screenshot, never on the guest."""
    root = os.environ.get("SOS_POOL_STORAGE", "/srv/shellorscreen/pool/storage")
    return f"{root}/vm{slot}/{task_id}-{name}"


def save_record_on_host(task_id: str, slot: int, name: str, data: bytes) -> dict[str, Any]:
    path = record_path(task_id, slot, name)
    if os.environ.get('SOS_ENVIRONMENT_HOST_LOCAL') == '1':
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_bytes(data)
    else:
        subprocess.run(["ssh", os.environ["SOS_ENVIRONMENT_SSH_HOST"], f"cat > {shlex.quote(path)}"],
                       input=data, check=True, timeout=120)
    return {"path": path, "bytes": len(data)}


def load_record_from_host(task_id: str, slot: int, name: str) -> bytes:
    """A record setup saved: read from the file itself when this code runs on the host (the grader does), else over ssh."""
    path = Path(record_path(task_id, slot, name))
    if path.is_file():
        return path.read_bytes()
    if os.environ.get('SOS_ENVIRONMENT_HOST_LOCAL') == '1':
        raise FileNotFoundError(path)
    return subprocess.run(["ssh", os.environ["SOS_ENVIRONMENT_SSH_HOST"], f"cat {shlex.quote(str(path))}"],
                          capture_output=True, check=True, timeout=120).stdout


def reference_path(task_id: str, slot: int) -> str:
    return record_path(task_id, slot, "start.png")


def save_reference_on_host(task_id: str, slot: int, data: bytes) -> dict[str, Any]:
    return save_record_on_host(task_id, slot, "start.png", data)


def load_reference_from_host(task_id: str, slot: int) -> bytes:
    return load_record_from_host(task_id, slot, "start.png")


GUEST_SCAN_ROOTS = ("/tmp", "/home/user")
GUEST_SCAN_DEPTH = 6                       # deep enough for ~/code/<project>/<folder>/<file> and what sits beside it


def task_files_on_guest(server: str, task_id: str) -> list[str]:
    """Paths the model's shell can find whose name holds the task id. A start state has none.

    The start state holds what the persona's machine would hold at that moment: the files the card lists and
    the open windows. A directory, file or log named after the task is ours, and the model's command line can
    read /tmp and the home directory. `ready` fails when this list is not empty.
    """
    roots = " ".join(GUEST_SCAN_ROOTS)
    out = tools.run_shell(server, f"find {roots} -maxdepth {GUEST_SCAN_DEPTH} -name {shlex.quote(f'*{task_id}*')} -print 2>/dev/null")
    if out.get("returncode") is None:
        raise RuntimeError(f"could not look for the task's files on the guest: {out.get('stderr')}")
    return [line for line in out["stdout"].splitlines() if line.strip()]


LIBREOFFICE_BACKUP_ROOT = "/home/user/.config/libreoffice/4/user/backup"
DESKTOP_USER_UID = 1000


def _libreoffice_recovery_name_matches(candidate: str, document: str) -> bool:
    """Whether a LibreOffice backup filename belongs to one task document."""
    from pathlib import Path

    name = Path(candidate).name.casefold()
    base = Path(document).name.casefold()
    return bool(base) and (name == base or name.startswith(base + "_"))


def _libreoffice_recovery_scan(root_text: str, document_names: list[str],
                                expected_uid: int, cleanup: bool) -> dict:
    """Inspect or safely remove only the named documents' AutoRecovery files.

    This function is shipped verbatim to ``tools.run_shell``, so imports stay local.
    A missing backup directory is the normal clean state.  Symlinks, directories,
    wrong owners and filesystem errors fail closed; cleanup never follows or removes
    an unsafe candidate.
    """
    import os
    import stat
    from pathlib import Path

    root = Path(root_text)
    problems: list[str] = []
    before: list[str] = []
    removed: list[str] = []
    actor_uid = os.getuid()
    backup_exists = False

    if actor_uid != expected_uid:
        problems.append(f"actor uid is {actor_uid}, expected {expected_uid}")
    try:
        root_stat = root.lstat()
    except FileNotFoundError:
        root_stat = None
    except OSError as exc:
        root_stat = None
        problems.append(f"cannot inspect backup root: {type(exc).__name__}: {exc}")

    if root_stat is not None:
        backup_exists = True
        if stat.S_ISLNK(root_stat.st_mode):
            problems.append("backup root is a symlink")
        elif not stat.S_ISDIR(root_stat.st_mode):
            problems.append("backup root is not a directory")
        elif root_stat.st_uid != expected_uid:
            problems.append(f"backup root uid is {root_stat.st_uid}, expected {expected_uid}")
        else:
            try:
                entries = sorted(root.iterdir(), key=lambda item: item.name)
            except OSError as exc:
                entries = []
                problems.append(f"cannot list backup root: {type(exc).__name__}: {exc}")
            for entry in entries:
                if not any(_libreoffice_recovery_name_matches(entry.name, document)
                           for document in document_names):
                    continue
                before.append(entry.name)
                try:
                    entry_stat = entry.lstat()
                except OSError as exc:
                    problems.append(f"cannot inspect matching recovery {entry.name!r}: "
                                    f"{type(exc).__name__}: {exc}")
                    continue
                if stat.S_ISLNK(entry_stat.st_mode):
                    problems.append(f"matching recovery is a symlink: {entry.name!r}")
                    continue
                if not stat.S_ISREG(entry_stat.st_mode):
                    problems.append(f"matching recovery is not a regular file: {entry.name!r}")
                    continue
                if entry_stat.st_uid != expected_uid:
                    problems.append(f"matching recovery {entry.name!r} has uid {entry_stat.st_uid}")
                    continue
                try:
                    with entry.open("rb") as handle:
                        handle.read(1)
                except OSError as exc:
                    problems.append(f"cannot read matching recovery {entry.name!r}: "
                                    f"{type(exc).__name__}: {exc}")
                    continue
                if cleanup:
                    try:
                        entry.unlink()
                        removed.append(entry.name)
                    except OSError as exc:
                        problems.append(f"cannot remove matching recovery {entry.name!r}: "
                                        f"{type(exc).__name__}: {exc}")

    after: list[str] = []
    if backup_exists and not any(problem.startswith("backup root ") or
                                 problem.startswith("cannot list backup root")
                                 for problem in problems):
        try:
            after = sorted(entry.name for entry in root.iterdir()
                           if any(_libreoffice_recovery_name_matches(entry.name, document)
                                  for document in document_names))
        except OSError as exc:
            problems.append(f"cannot recheck backup root: {type(exc).__name__}: {exc}")
    return {"actor_uid": actor_uid, "backup_root": str(root),
            "backup_exists": backup_exists, "cleanup": cleanup,
            "matches_before": before, "removed": removed,
            "matches_after": after, "problems": problems,
            "ok": actor_uid == expected_uid and not problems and not after}


def libreoffice_recovery_state(server: str, *documents: str, cleanup: bool = False,
                               backup_root: str = LIBREOFFICE_BACKUP_ROOT,
                               expected_uid: int = DESKTOP_USER_UID) -> dict[str, Any]:
    """Read or clean named task documents' AutoRecovery files as desktop uid 1000.

    ``documents`` may be paths or basenames.  The returned ``ok`` is true only
    when the scan itself was safe and no matching recovery file remains.
    """
    if not documents or any(not Path(document).name for document in documents):
        raise ValueError("at least one document basename is required")
    glue = ("import json, sys\n"
            "print(json.dumps(_libreoffice_recovery_scan("
            "sys.argv[1], sys.argv[4:], int(sys.argv[2]), sys.argv[3] == '1'), sort_keys=True))")
    command = shipped_command(
        [_libreoffice_recovery_name_matches, _libreoffice_recovery_scan], glue,
        backup_root, str(expected_uid), "1" if cleanup else "0", *documents)
    result = tools.run_shell(server, command, truncate=False)
    if result.get("returncode") != 0:
        raise RuntimeError(result.get("stderr") or "could not inspect LibreOffice AutoRecovery")
    try:
        state = json.loads(result.get("stdout") or "")
    except (TypeError, json.JSONDecodeError) as exc:
        raise RuntimeError("LibreOffice AutoRecovery scan returned no JSON") from exc
    required = {"actor_uid", "backup_root", "backup_exists", "cleanup", "matches_before",
                "removed", "matches_after", "problems", "ok"}
    if (not isinstance(state, dict) or set(state) != required
            or state.get("actor_uid") != expected_uid
            or state.get("backup_root") != backup_root
            or state.get("cleanup") is not cleanup
            or type(state.get("backup_exists")) is not bool
            or type(state.get("ok")) is not bool
            or any(not isinstance(state.get(key), list)
                   for key in ("matches_before", "removed", "matches_after", "problems"))
            or state["ok"] != (not state["problems"] and not state["matches_after"])):
        raise RuntimeError(f"invalid LibreOffice AutoRecovery scan: {state!r}")
    return state


def compare_screen(reference: bytes, current: bytes) -> dict[str, Any]:
    """Does the screen match the reference taken at setup (the top bar masked)?"""
    from PIL import Image, ImageChops, ImageStat

    ref = Image.open(io.BytesIO(reference)).convert("RGB")
    cur = Image.open(io.BytesIO(current)).convert("RGB")
    if ref.size != cur.size:
        return {"ok": False, "reason": "size differs", "reference_size": ref.size, "current_size": cur.size}
    ref = ref.crop((0, TOP_BAR_ROWS, ref.width, ref.height))
    cur = cur.crop((0, TOP_BAR_ROWS, cur.width, cur.height))
    diff = ImageChops.difference(ref, cur)
    pixels = getattr(diff, "get_flattened_data", diff.getdata)()          # getdata goes away in Pillow 14
    changed = sum(1 for pixel in pixels if max(pixel) > PIXEL_DELTA)
    mean_abs = sum(ImageStat.Stat(diff).mean) / 3.0
    return {"ok": changed <= MAX_CHANGED_PIXELS and mean_abs <= MAX_MEAN_ABS,
            "changed_pixels": changed, "mean_abs": round(mean_abs, 4), "pixel_delta": PIXEL_DELTA,
            "max_changed_pixels": MAX_CHANGED_PIXELS, "max_mean_abs": MAX_MEAN_ABS,
            "masked_rows": TOP_BAR_ROWS, "size": ref.size}


# ---------------------------------------------------------------------------
# Running logic on the VM
# ---------------------------------------------------------------------------

def inline_python(source: str, *args: str) -> str:
    """A shell command that runs `source` with python3 and these arguments and leaves nothing on the machine.

    A reference route's shell step carries its logic inside the command, the way a model writes a script on
    the spot: the runner replays a route by sending its actions as a model's replies, and the start state
    holds no script of ours. The arguments are quoted here; a script expands `~` itself (os.path.expanduser).
    """
    from shellorscreen.scenes.native_python import completed_source
    source = completed_source(source)
    delimiter = "PY"
    while f"\n{delimiter}\n" in f"\n{source}\n":
        delimiter += "_"
    words = "".join(f" {shlex.quote(arg)}" for arg in args)
    return f"python3 -{words} <<'{delimiter}'\n{source.rstrip()}\n{delimiter}"


def guest_script(functions, glue: str) -> str:
    """One script for the VM: the source of `functions`, then `glue`.

    The functions are plain module-level functions that import what they use inside themselves, so the
    source that runs on the VM is the source the offline tests exercise. `glue` calls them with the
    machine's own tools and prints one JSON line.
    """
    return "\n\n".join(inspect.getsource(function) for function in functions) + "\n\n" + glue


def shipped_command(functions, glue: str, *args: str) -> str:
    """One shell command that runs plain functions as source (see guest_script) with these arguments: what a grader
    hands to `run_shell` to read the machine as the agent does, and a route hands to the model's shell, with nothing
    of ours left on the machine. The glue prints what the caller reads (one JSON line)."""
    return inline_python(guest_script(functions, glue), *args)


def run_on_guest(server: str, script: str, *, timeout: float) -> dict[str, Any]:
    """Run a script on the VM as the desktop user; its last output line is JSON. Raises RuntimeError on failure."""
    result = tools.guest_execute(server, ["python3", "-c", script], shell=False, timeout=timeout + 40)
    if result.get("returncode") != 0:
        raise RuntimeError(result.get("error") or result.get("message") or "the script on the VM failed")
    return json.loads((result.get("output") or "").strip().splitlines()[-1])


# ---------------------------------------------------------------------------
# Reference routes
# ---------------------------------------------------------------------------

GUI_CALL = re.compile(r"\bpyautogui\.(?!sleep\b)\w+\(")

# The pyautogui calls that take a screen position. A route that uses one lists it under "vm_coordinates" in
# its file: the position is read from the reference screenshot at the VM step (see coordinate_calls).
POSITION_METHODS = frozenset({"click", "rightClick", "middleClick", "doubleClick", "tripleClick", "moveTo", "dragTo",
                              "mouseDown", "mouseUp"})
SCROLL_METHODS = frozenset({"scroll", "hscroll"})


def _number(node: ast.AST) -> bool:
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        node = node.operand                       # -3 is a unary minus applied to 3
    return isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool)


def coordinate_calls(code: str) -> list[str]:
    """The pyautogui calls of a gui action that aim at a screen position, as normalized text, in order.

    `click(830, 512)`, `doubleClick(x=830, y=512)`, `moveTo((830, 512))` and `scroll(-3, 830, 512)` do;
    `press('enter')`, `write('x')`, `click()` and `scroll(-3)` do not.
    """
    found = []
    for statement in ast.parse(code).body:
        call = getattr(statement, "value", None)
        if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
            continue
        method = call.func.attr
        if method not in POSITION_METHODS | SCROLL_METHODS:
            continue
        numbers = sum(_number(arg) for arg in call.args)
        tuple_position = any(isinstance(arg, ast.Tuple) and len(arg.elts) == 2 and all(_number(e) for e in arg.elts)
                             for arg in call.args)
        keywords = {keyword.arg for keyword in call.keywords}
        needed = 3 if method in SCROLL_METHODS else 2
        if numbers >= needed or tuple_position or {"x", "y"} <= keywords:
            found.append(ast.unparse(statement))
    return found


def load_route(path: Path) -> list[dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8"))["actions"]


def route_counts(actions: list[dict[str, Any]]) -> dict[str, int]:
    """A route's cost as the runner counts it: every reply one step, a gui reply one per
    mouse or keyboard call (pyautogui.sleep is free)."""
    gui = [a for a in actions if a["action"] == "gui"]
    calls, steps = 0, len(actions) - len(gui)
    for action in gui:
        arguments = action["arguments"]
        if "actions" in arguments:
            from shellorscreen.agent import hybrid_policy as hp
            compiled = hp.validate_gui_actions(arguments["actions"])
            calls += sum(not re.match(r"\s*pyautogui\.sleep\s*\(", call)
                         for call in hp.gui_actions_calls(compiled))
            steps += hp.gui_actions_cost(compiled)
        else:
            count = len(GUI_CALL.findall(arguments["code"]))
            calls += count
            steps += max(1, count)
    return {"steps": steps, "replies": len(actions), "gui_steps": len(gui), "gui_calls": calls,
            "shell_steps": sum(a["action"] == "run_shell" for a in actions)}


def run_gui(server: str, code: str, *, timeout: float = 90) -> None:
    """Run pyautogui code on the VM in the desktop session, as a stand-in for a person at the keyboard; raises on failure."""
    result = tools.guest_execute(server, ["python3", "-c", "import pyautogui, time; pyautogui.FAILSAFE=False; " + code],
                                 shell=False, timeout=timeout)
    if result.get("returncode") != 0:
        raise RuntimeError(result.get("error") or result.get("message") or f"gui step failed: {code[:200]}")


def replay_actions(server: str, actions: list[dict[str, Any]]) -> None:
    """Perform a route's actions on the machine, as a stand-in for a model's replies.

    The answer a `done` carries is not handled here: the caller passes it to the grader.
    """
    for action in actions:
        name = action["action"]
        args = action.get("arguments") or {}
        if name == "run_shell":
            tools.run_shell(server, args["command"])
        elif name == "gui":
            if "actions" in args:
                from shellorscreen.agent import hybrid_policy as hp
                code = "\n".join(hp.gui_actions_calls(hp.validate_gui_actions(args["actions"])))
            else:
                code = args["code"]
            result = tools.guest_execute(
                server, ["python3", "-c", "import pyautogui, time; pyautogui.FAILSAFE=False; " + code],
                shell=False, timeout=120)
            if result.get("returncode") != 0:
                raise RuntimeError(result.get("error") or result.get("message") or "reference gui action failed")
        elif name == "screenshot":
            screenshot(server)
        elif name == "done":
            break
        else:
            raise ValueError(f"unknown replay action {name}")


def route_answer(actions: list[dict[str, Any]]) -> str | None:
    """The answer a route's final `done` hands in, if it hands one in."""
    last = actions[-1]
    return (last.get("arguments") or {}).get("answer") if last["action"] == "done" else None
