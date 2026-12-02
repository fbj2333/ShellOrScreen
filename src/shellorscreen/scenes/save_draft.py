"""Shared helper: save the user's Thunderbird compose window for the user, and read the draft that appears.

The grader of a task about a half-written message does what the user does next:
press Ctrl+S in that message's window. Thunderbird then appends a copy of the
message to the Drafts folder's mbox file, and the grader reads that copy. This
is to Thunderbird what save_anyway.py is to LibreOffice.

Like save_anyway, the save counts only when it is confirmed, so a keypress that
never reached the window cannot let the grader read an older draft as if it were
the window's content. Confirmed means: the window exists and took the focus,
Ctrl+S was sent, exactly one Drafts file then gained bytes, those bytes begin a
complete message (headers, a closed MIME structure), and they read the same on
five consecutive polls. Otherwise save_draft raises, and the runner records the
episode as not scored.

The message it returns is the last one appended after the keypress. That is the
window's own save, however many drafts were in the file before: a draft the
model edited onto the disk, or one saved from a different window, sits earlier
in the file and is not what is read.

The logic is plain functions over an mbox file, so the same source runs on the VM
(it is shipped inside the guest script) and in the offline tests, where a fake
Thunderbird appends messages. Which window is the user's is the caller's to say:
a package records its compose window's X id at setup (the id survives a snapshot
restore); find_compose_windows lists the candidates for a task in which the model
opens the window itself.
"""
from __future__ import annotations

import base64
import json
import shlex
from typing import Any

from shellorscreen.agent import agent_tools as tools
from shellorscreen.scenes import desktop

HOME = "/home/user"


# ---------------------------------------------------------------------------
# Shipped to the VM as source, and tested offline: stdlib only, imports inside.
# ---------------------------------------------------------------------------

def drafts_paths(home, patterns=("/.thunderbird/*/Mail/*/Drafts", "/.thunderbird/*/ImapMail/*/Drafts")):
    """Every Drafts mbox file of every profile and account, whatever they are called."""
    import glob
    import os
    found = []
    for pattern in patterns:
        found += [path for path in glob.glob(home + pattern) if os.path.isfile(path)]
    return sorted(set(found))


def split_messages(data):
    """The messages of a region of an mbox file: each starts at a line beginning with b'From '."""
    import re
    starts = [m.start() for m in re.finditer(rb"(?m)^From ", data)]
    return [data[a:b] for a, b in zip(starts, starts[1:] + [len(data)])]


def message_complete(message):
    """Has Thunderbird finished writing this message: headers, and every multipart closed."""
    from email.errors import CloseBoundaryNotFoundDefect, StartBoundaryNotFoundDefect
    from email.parser import BytesParser
    if not message.startswith(b"From "):
        return False
    _, _, rest = message.partition(b"\n")
    parsed = BytesParser().parsebytes(rest)
    addressed = parsed.get("Subject") is not None or parsed.get("To") is not None
    # A second, empty compose window is still a real Thunderbird draft.
    native_draft = bool(parsed.get("X-Mozilla-Draft-Info") and parsed.get("Message-ID")
                        and b"\n\n" in rest.replace(b"\r\n", b"\n"))
    if not (addressed or native_draft):
        return False
    bad = (CloseBoundaryNotFoundDefect, StartBoundaryNotFoundDefect)
    return not any(isinstance(defect, bad) for part in parsed.walk() for defect in part.defects)


def is_deleted(message):
    """Thunderbird marks a replaced draft deleted in place: X-Mozilla-Status bit 0x0008."""
    import re
    found = re.search(rb"(?im)^X-Mozilla-Status:\s*([0-9a-f]{4})", message)
    return bool(found and int(found.group(1), 16) & 0x0008)


def wait_for_new_draft(before, list_paths, read_from, sleep, now, timeout=60.0, interval=0.25, stable_needed=4):
    """Wait until one Drafts file has gained a complete message that then stays the same.

    `before` maps each Drafts path to its size when the save was requested (0 for a
    file that did not exist). Returns the file, the sizes, and the last message
    appended; raises RuntimeError when nothing was confirmed within `timeout` seconds.
    """
    deadline = now() + timeout
    last, stable, seen = None, 0, {}
    while now() < deadline:
        grown = []
        for path in list_paths():
            start = before.get(path, 0)
            data = read_from(path, start)
            if data:
                grown.append((path, start, data))
        seen = {path: len(data) for path, _, data in grown}
        current = None
        if len(grown) == 1:
            path, start, data = grown[0]
            messages = split_messages(data)
            if data.startswith(b"From ") and messages and message_complete(messages[-1]):
                current = (path, start, data)
        stable = stable + 1 if current is not None and current == last else 0
        last = current
        if current is not None and stable >= stable_needed:
            path, start, data = current
            messages = split_messages(data)
            return {"path": path, "size_before": start, "size_after": start + len(data),
                    "messages_appended": len(messages), "message": messages[-1], "stable_reads": stable}
        sleep(interval)
    raise RuntimeError(
        f"Thunderbird did not append a complete draft to exactly one Drafts file within {timeout:g}s "
        f"(bytes gained per file: {seen or 'none'}; file stable reads: {stable})")


def focus_and_save(window_id, run, press_ctrl_s, sleep, now):
    """Focus the window with this X id and press Ctrl+S in it."""
    def listed():
        ids = []
        for line in run(["wmctrl", "-l"]).splitlines():
            try:
                ids.append(int(line.split()[0], 16))
            except (IndexError, ValueError):
                pass
        return ids

    def active():
        import re
        found = re.search(r"window id # (0x[0-9a-f]+)", run(["xprop", "-root", "_NET_ACTIVE_WINDOW"]), re.I)
        return int(found.group(1), 16) if found else None

    if window_id not in listed():
        raise RuntimeError(f"compose window {window_id:#x} does not exist")
    deadline = now() + 15.0
    while active() != window_id:
        if now() > deadline:
            raise RuntimeError(f"compose window {window_id:#x} did not take the focus (active: {active()!r})")
        run(["wmctrl", "-i", "-a", f"{window_id:#x}"])
        sleep(0.3)
    sleep(0.2)
    press_ctrl_s()


def save_in_window(window_id, home, run, press_ctrl_s, sleep, now, read_from, timeout=50.0):
    """Focus the window with this X id, press Ctrl+S in it, and confirm the draft it saved."""
    before = {}
    for path in drafts_paths(home):
        with open(path, "rb") as handle:
            before[path] = len(handle.read())
    focus_and_save(window_id, run, press_ctrl_s, sleep, now)
    return wait_for_new_draft(before, lambda: drafts_paths(home), read_from, sleep, now, timeout=timeout)


def latest_draft_with_subject(paths, subject, read_from):
    """The newest draft with this Subject that is not marked deleted, from whole mbox files; None when there is none."""
    import re
    found = None
    for path in paths:
        for message in split_messages(read_from(path, 0)):
            if is_deleted(message) or not message_complete(message):
                continue
            if re.search(rb"(?im)^Subject:\s*" + re.escape(subject.encode()) + rb"\s*$", message.partition(b"\n\n")[0]):
                found = message
    return found


# ---------------------------------------------------------------------------
# The caller's side
# ---------------------------------------------------------------------------

SHIPPED = (drafts_paths, split_messages, message_complete, is_deleted, wait_for_new_draft, focus_and_save,
           save_in_window, latest_draft_with_subject)

GLUE = '''
import base64, json, subprocess, time
import pyautogui
pyautogui.FAILSAFE = False

def run(argv):
    return subprocess.run(argv, capture_output=True, text=True).stdout

def read_from(path, offset):
    with open(path, "rb") as handle:
        handle.seek(offset)
        return handle.read()

{call}
print(json.dumps(result))
'''

FILE_GLUE = '''
import base64, json, os, time

def read_from(path, offset):
    with open(path, "rb") as handle:
        handle.seek(offset)
        return handle.read()

{call}
print(json.dumps(result))
'''


def guest_script(call: str, *, gui: bool = True) -> str:
    """The logic above, then the glue that runs `call` with the machine's own tools."""
    return desktop.guest_script(SHIPPED, (GLUE if gui else FILE_GLUE).format(call=call))


def _run(server: str, call: str, timeout: float) -> dict[str, Any]:
    command = "python3 -c " + shlex.quote(guest_script(call, gui=False))
    result = tools.run_shell(server, command, truncate=False)
    if result.get("returncode") != 0:
        raise RuntimeError(result.get("stderr") or result.get("stdout") or "the script on the VM failed")
    try:
        return json.loads((result.get("stdout") or "").strip().splitlines()[-1])
    except (IndexError, ValueError) as exc:
        raise RuntimeError(f"the script on the VM returned no JSON: {result}") from exc


def save_draft(server: str, window_id: int, *, home: str = HOME, timeout: float = 50.0) -> dict[str, Any]:
    """Press Ctrl+S in the compose window with this X id and return the draft it saved.

    Raises RuntimeError unless the save is confirmed (see the module docstring).
    The result has `message` (the raw bytes of the saved draft), `path`, the file's
    sizes before and after, and `stable_reads`.
    """
    before = _run(
        server,
        f"result = {{'before': {{path: os.path.getsize(path) for path in drafts_paths({home!r})}}}}",
        30.0,
    )["before"]
    focus_call = (
        f"focus_and_save({window_id!r}, run, lambda: pyautogui.hotkey('ctrl', 's'), "
        "time.sleep, time.monotonic)\nresult = {'saved': True}"
    )
    desktop.run_on_guest(server, guest_script(focus_call), timeout=20.0)
    wait_call = (
        f"result = wait_for_new_draft({before!r}, lambda: drafts_paths({home!r}), read_from, "
        f"time.sleep, time.monotonic, timeout={timeout!r})\n"
        "result['message'] = base64.b64encode(result['message']).decode()"
    )
    result = _run(server, wait_call, timeout)
    result["message"] = base64.b64decode(result["message"])
    return result


def read_latest_draft(server: str, subject: str, *, home: str = HOME) -> bytes | None:
    """For a window that is gone: the newest live draft with this Subject on disk, or None."""
    call = (f"message = latest_draft_with_subject(drafts_paths({home!r}), {subject!r}, read_from)\n"
            "result = {'message': base64.b64encode(message).decode() if message else None}")
    message = _run(server, call, 30.0)["message"]
    return base64.b64decode(message) if message else None


def find_compose_windows(listing: str) -> list[tuple[int, str]]:
    """(X id, title) of every Thunderbird compose window in a `wmctrl -l` listing."""
    found = []
    for line in listing.splitlines():
        title_at = line.lower().find("write:")
        title = line[title_at:].strip() if title_at >= 0 else ""
        if title and "thunderbird" in title.lower():
            try:
                found.append((int(line.split(None, 1)[0], 16), title))
            except (IndexError, ValueError):
                pass
    return found
