"""Shared workstation start-state helpers for ShellOrScreen tasks.

Two channels reach the VM, and each helper documents which it uses:
- the desktop user's shell (`agent_tools.run_shell`, uid 1000, no X display): files, profiles, processes;
- the display-capable channel (`agent_tools.guest_execute`): windows (`wmctrl`, `xdotool`),
  pyautogui (`desktop.run_gui`), and file transfers through `build.Guest`.
"""
from __future__ import annotations

import dataclasses
import contextvars
import hashlib
import json
import math
import shlex
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable
from shellorscreen.workstation.host_files import HostFile

HERE = Path(__file__).resolve().parent

from shellorscreen.scenes import accessibility_tree  # noqa: E402
from shellorscreen.agent import agent_tools as tools  # noqa: E402
from shellorscreen.scenes import desktop  # noqa: E402
from shellorscreen.workstation.build import Guest  # noqa: E402

DESKTOP_UID = 1000
CARRIER_OWNER = "bench-osworld"
CARRIER_DIR = "/home/user/Documents"    # an upload folder with the user:user ACL: a carrier there is 0o660 (BUILD.md)
CARRIER_MODE = 0o660
SANDBOX_BIN = "/opt/bench-sandbox/bin/"  # r23 starts a desktop program as `python3 /opt/bench-sandbox/bin/<name> ...`
LAUNCHER_NAME = "bench-sandbox-launcher"


class EnvError(RuntimeError):
    """The machine did not reach the state a function was asked for; the message says what it saw instead."""


_DEADLINE = accessibility_tree.DEADLINE
_NOTE = contextvars.ContextVar("env_note", default=None)


def note(value: Any) -> None:
    """Record a predicate's diagnostic facts for wait_for's timeout message."""
    _NOTE.set(value)


def _remaining(maximum: float) -> float:
    deadline = _DEADLINE.get()
    remaining = maximum if deadline is None else min(maximum, deadline - time.monotonic())
    if remaining <= 0:
        raise EnvError("environment operation exceeded its deadline")
    return remaining


# ---------------------------------------------------------------------------
# Channels and waiting
# ---------------------------------------------------------------------------

def shell(server: str, command: str, action: str) -> dict[str, Any]:
    """Run a command as the desktop user (uid 1000); raise with the command's own error when it fails."""
    # A setup read must not inherit guest_execute's twenty transport retries.
    result = tools.run_shell(server, command, truncate=False,
                             execute=lambda argv: tools.guest_execute(
                                 server, argv, shell=False, timeout=_remaining(140), attempts=1))
    if result.get("returncode") != 0:
        raise EnvError(f"{action} (exit {result.get('returncode')}): "
                       f"{result.get('stderr') or result.get('guest_error') or ''}; "
                       f"stdout={result.get('stdout') or ''}")
    return result


def display(server: str, command: str, action: str, *, timeout: float = 60) -> str:
    """Run a command on the display-capable channel (window tools); raise when it fails."""
    result = tools.guest_execute(server, command, shell=True, timeout=_remaining(timeout), attempts=1)
    if result.get("returncode") != 0:
        raise EnvError(f"{action}: {result.get('error') or result.get('message') or result.get('output') or result}")
    return (result.get("output") or "").strip()


def clipboard(server: str) -> str:
    """Read the agent-visible CLIPBOARD selection, never PRIMARY."""
    result = tools.run_shell(
        server, "xclip -selection clipboard -o", truncate=False,
        execute=lambda argv: tools.guest_execute(
            server, argv, shell=False, timeout=_remaining(140), attempts=1),
    )
    if result.get("returncode") == 0:
        return result.get("stdout") or ""
    stderr = result.get("stderr") or ""
    if result.get("returncode") == 1 and stderr.strip() == "Error: target STRING not available":
        return ""
    raise EnvError(f"could not read the agent clipboard: {stderr or result}")


def clipboard_clear(server: str) -> None:
    """Clear CLIPBOARD through the command-line bridge without focusing a window."""
    shell(server, "xclip -selection clipboard -i /dev/null", "could not clear the agent clipboard")


def wait_for(predicate: Callable[[], Any], *, timeout: float, interval: float = 1.0, what: str = "the condition",
             clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> Any:
    """Poll for a truthy value, reporting its last value and note on timeout.

    Predicate exceptions propagate. Each predicate must bound its own blocking
    I/O. A successful in-flight read is accepted; the deadline bounds whether
    to retry, not whether to discard an observed success.
    """
    if not math.isfinite(timeout) or timeout < 0 or not math.isfinite(interval) or interval <= 0:
        raise ValueError("timeout must be finite and nonnegative; interval must be finite and positive")
    outer_deadline = _DEADLINE.get()
    deadline = clock() + timeout
    if outer_deadline is not None:
        deadline = min(deadline, outer_deadline)
    last: Any = None
    token = _NOTE.set(None)
    try:
        while True:
            last = predicate()
            if last:
                return last
            now = clock()
            if now >= deadline:
                break
            sleep(min(interval, deadline - now))
            if clock() >= deadline:
                break
        noted = _NOTE.get()
        detail = f"; last noted: {noted!r}" if noted is not None else ""
        raise EnvError((f"{what} not reached in {timeout:g} s; last seen: {last!r}" + detail)[:4000])
    finally:
        _NOTE.reset(token)


# ---------------------------------------------------------------------------
# Files: install as uid 1000, and the property a start state needs of a file: uid 1000 can read and write it
# ---------------------------------------------------------------------------

FILE_FACT_SOURCE = r"""
import hashlib, json, os, stat, sys
path = os.path.expanduser(sys.argv[1])
try:
    st = os.lstat(path)
except FileNotFoundError:
    print(json.dumps({"exists": False, "actor_uid": os.getuid()}))
    raise SystemExit
regular = stat.S_ISREG(st.st_mode)
digest = None
if regular:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    digest = h.hexdigest()
print(json.dumps({"exists": True, "regular": regular, "symlink": stat.S_ISLNK(st.st_mode), "uid": st.st_uid,
                  "mode": stat.S_IMODE(st.st_mode), "size": st.st_size, "sha256": digest,
                  "mtime": st.st_mtime, "actor_uid": os.getuid(),
                  "readable": os.access(path, os.R_OK), "writable": os.access(path, os.W_OK)}))
"""


def file_fact(server: str, path: str) -> dict[str, Any]:
    """What the desktop user sees of one path: exists, regular, symlink, uid, mode, size, sha256, mtime, and whether
    uid 1000 can read and write it (readable, writable: os.access run as uid 1000)."""
    out = shell(server, desktop.inline_python(FILE_FACT_SOURCE, path), f"could not read {path} as uid 1000")
    try:
        fact = json.loads((out.get("stdout") or "").strip().splitlines()[-1])
    except (IndexError, ValueError) as exc:
        raise EnvError(f"no file facts for {path}: {out.get('stdout')!r}") from exc
    if not isinstance(fact, dict) or fact.get("actor_uid") != DESKTOP_UID:
        raise EnvError(f"invalid uid-1000 file facts for {path}: {fact!r}")
    return fact


def check_owner_mode(fact: dict[str, Any], expected: dict[str, Any]) -> list[str]:
    """The property a start state needs of a file it installed (hub, 10-06 20:35): it is there, uid 1000 can read and
    write it, and it holds the bytes it was given. Its owner and mode bits are not checked (the name stays for the
    callers; install_file still sets a mode when asked). Returns the problems."""
    if not fact.get("exists"):
        return ["missing"]
    problems = []
    if not fact.get("regular") and not fact.get("symlink"):
        problems.append("not a file")
    if fact.get("readable") is False or fact.get("writable") is False:
        problems.append(f"uid 1000 cannot {'read' if fact.get('readable') is False else 'write'} it")
    if fact.get("readable") is None and fact.get("uid") != DESKTOP_UID:
        problems.append(f"owned by uid {fact.get('uid')} and no access facts")   # an old fact reader: owner as proxy
    for key in ("size", "sha256"):
        if expected.get(key) is not None and fact.get(key) != expected[key]:
            problems.append(f"{key} differs")
    return problems


def install_file(server: str, dest: str, data: bytes | HostFile, *, mode: int | None = None,
                 mtime: float | None = None,
                 guest: Any = None) -> dict[str, Any]:
    """Put `data` at `dest` as a uid-1000 file, through BUILD.md's carrier contract.

    The bytes go up as a screen-service carrier in CARRIER_DIR (checked: regular, service owner, 0o660, size, sha256), the
    desktop user copies them into a temporary file beside `dest` and renames it over `dest` (so a ws-base uid-1001
    file there is replaced), sets `mode` when one is given, and the carrier is removed by its owner. Returns the
    installed file's facts; raises when they differ from what was asked."""
    if not isinstance(data, (bytes, HostFile)):
        raise TypeError("data must be bytes or HostFile")
    if mode is not None and (type(mode) is not int or not 0 <= mode <= 0o7777):
        raise ValueError("mode must be integer permission bits")
    if mtime is not None and not math.isfinite(mtime):
        raise ValueError("mtime must be finite")
    if dest.startswith("~/"):
        dest = "/home/user/" + dest[2:]
    if not dest.startswith("/") or dest.endswith("/"):
        raise ValueError("dest must be an absolute file path (or start with ~/)")
    guest = guest or Guest(server)
    source = data.facts() if isinstance(data, HostFile) else {
        'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
    digest, size = source['sha256'], source['size']
    # the carrier is named by its content, as the packages built on the first env.py expect (their offline tests
    # check the upload paths); a stale carrier of the same content is removed before the upload
    stage = f"{CARRIER_DIR}/.env-carrier-{digest[:16]}"
    quoted, parent = shlex.quote(stage), shlex.quote(str(Path(dest).parent))
    try:
        guest.sh(f"rm -f -- {quoted}")
        if isinstance(data, HostFile):
            data.upload(server, stage)
        else:
            guest.upload(data, stage)
        expected = f"{CARRIER_OWNER}:{CARRIER_MODE:o}:{size}"
        guest.sh(f"test -f {quoted} && test ! -L {quoted} && test \"$(stat -c '%U:%a:%s' -- {quoted})\" = "
                 f"{shlex.quote(expected)} && test \"$(sha256sum -- {quoted} | cut -d ' ' -f 1)\" = {digest}")
        chmod = f"chmod {mode:o} \"$tmp\" && " if mode is not None else ""
        touch = f"touch -d '@{mtime:.6f}' \"$tmp\" && " if mtime is not None else ""
        shell(server, f"test \"$(id -u)\" = {DESKTOP_UID} && mkdir -p -- {parent} && "
                      f"tmp=$(mktemp -p {parent} .env-install.XXXXXX) && "
                      "trap 'rm -f -- \"$tmp\"' EXIT; "
                      f"test -n \"$tmp\" && cat -- {quoted} > \"$tmp\" && {chmod}{touch}"
                      f"mv -fT -- \"$tmp\" {shlex.quote(dest)}", f"could not install {dest} as uid 1000")
    finally:
        guest.sh(f"rm -f -- {quoted}; test ! -e {quoted}")
    fact = file_fact(server, dest)
    problems = check_owner_mode(fact, {"size": size, "sha256": digest, "mode": mode})
    if mtime is not None and abs(fact.get("mtime", float("inf")) - mtime) > 0.000001:
        problems.append("mtime differs")
    if problems:
        raise EnvError(f"{dest} after install: {problems}; facts {fact}")
    return {"path": dest, **fact}


# ---------------------------------------------------------------------------
# Accessibility with a bounded retry
# ---------------------------------------------------------------------------

def a11y(server: str, **kwargs: Any) -> Any:
    """Use the shared accessibility reader within the current environment deadline."""
    try:
        return accessibility_tree.read(server, **kwargs)
    except accessibility_tree.ReadError as exc:
        raise EnvError(str(exc)) from exc


def find_unique(tree: Any, *, tags: tuple[str, ...] | None = None, role: str | None = None,
                name: str | None = None, predicate: Callable[[Any], bool] | None = None,
                within: Any | None = None, what: str = "control") -> Any:
    """The one showing, visible node that matches; raises naming how many matched when it is not exactly one."""
    if tags is None and role is not None:
        tags = (role,)
    root = within if within is not None else tree
    matches = [n for n in (() if root is None else root.iter()) if accessibility_tree.visible(n)
               and (tags is None or accessibility_tree.local_name(n.tag) in tags)
               and (name is None or n.attrib.get("name") == name)
               and (predicate is None or predicate(n))]
    if len(matches) == 1:
        return matches[0]
    candidates = [accessibility_tree.normalized(node) for node in matches[:5]]
    raise EnvError(f"{what} {name!r} is not uniquely visible: {len(matches)} match(es); candidates: {candidates}"[:4000])


# ---------------------------------------------------------------------------
# Process identity under r23's sandbox wrappers
# ---------------------------------------------------------------------------

IDENTITY_SOURCE = r"""
import json, os, sys
app = sys.argv[1]
procs = {}
for d in os.listdir("/proc"):
    if not d.isdigit():
        continue
    try:
        argv = [a.decode("utf-8", "replace") for a in open(f"/proc/{d}/cmdline", "rb").read().split(b"\0") if a]
        status = dict(l.split(":", 1) for l in open(f"/proc/{d}/status").read().splitlines() if ":" in l)
        procs[int(d)] = {"pid": int(d), "ppid": int(status["PPid"].strip()), "uid": int(status["Uid"].split()[0]),
                         "argv": argv}
    except (OSError, KeyError, ValueError):
        continue
print(json.dumps(list(procs.values())))
"""


def program_of(argv: list[str], sandbox_bin: str = SANDBOX_BIN) -> tuple[str, str]:
    """('wrapper', name) for r23's `python3 /opt/bench-sandbox/bin/<name>`, ('program', basename) otherwise.

    A program that rewrites its process title (Chrome does) leaves one cmdline entry holding all its arguments
    joined by spaces; its program is that entry's first word."""
    if len(argv) == 1 and " " in argv[0]:
        argv = argv[0].split()
    if len(argv) >= 2 and Path(argv[0]).name.startswith("python"):
        if argv[1].startswith(sandbox_bin) or Path(argv[1]).name == LAUNCHER_NAME:
            return "wrapper", Path(argv[1]).name
    return "program", Path(argv[0]).name if argv else ""


def identity_from(processes: list[dict[str, Any]], app: str, binaries: tuple[str, ...] = ()) -> dict[str, Any]:
    """The application's instances among `processes`: the program processes named `app` (or one of `binaries`)
    whose parent is not one of them, each with the sandbox wrapper that started it. Pure, for tests."""
    names = {app, *binaries}
    by_pid = {p["pid"]: p for p in processes}
    mine = {}
    wrappers = {}
    for p in processes:
        kind, name = program_of(p.get("argv") or [])
        if kind == "wrapper":
            wrappers[p["pid"]] = p
        elif name in names:
            mine[p["pid"]] = p
    instances = []
    for pid, p in sorted(mine.items()):
        if p.get("ppid") in mine:
            continue                                    # a child of the program (renderers, helpers)
        parent = by_pid.get(p.get("ppid"))
        instances.append({**p, "wrapper": parent["pid"] if parent and parent["pid"] in wrappers else None})
    relevant_wrappers = sorted({p.get("ppid") for p in mine.values() if p.get("ppid") in wrappers})
    return {"instances": instances, "programs": sorted(mine), "wrappers": relevant_wrappers}


def app_identity(server: str, app: str, *, binaries: tuple[str, ...] = (), uid: int = DESKTOP_UID) -> dict[str, Any]:
    """The desktop user's instances of `app` as r23 runs them (BUILD.md: a successful launch command is no proof):
    compare `len(result['instances']) == 1`, never a process tree."""
    out = shell(server, desktop.inline_python(IDENTITY_SOURCE, app), f"could not list processes for {app}")
    try:
        processes = json.loads((out.get("stdout") or "").strip().splitlines()[-1])
        if not isinstance(processes, list) or not all(isinstance(p, dict) for p in processes):
            raise ValueError("not a process list")
    except (ValueError, IndexError) as exc:
        raise EnvError(f"no process facts for {app}: {out.get('stdout')!r}") from exc
    processes = [p for p in processes if p.get("uid") == uid]
    return identity_from(processes, app, binaries)


# ---------------------------------------------------------------------------
# Windows and applications
# ---------------------------------------------------------------------------

def window_lines(server: str) -> list[str]:
    """`wmctrl -lx` through the display-capable channel: id, desktop, class, host, title per line."""
    return [line for line in desktop.windows(server).splitlines() if line.strip()]


def find_window(server: str, *fragments: str) -> str | None:
    matches = [line for line in window_lines(server) if desktop.line_matches(line, fragments)]
    return matches[0] if len(matches) == 1 else None


def window_id(line: str) -> int:
    wid = desktop.line_id(line)
    if wid is None:
        raise EnvError(f"no window id in {line!r}")
    return wid


@dataclasses.dataclass(frozen=True)
class AppSpec:
    """How a desktop application is started and recognised on r23."""
    name: str                                   # the program as /proc shows it (and the sandbox wrapper's name)
    command: str                                # the launch command, before its arguments
    window: tuple[str, ...]                     # fragments of its main window's wmctrl line (class, title)
    binaries: tuple[str, ...] = ()              # other program names the same application runs under
    environment: str = ""                       # variables put before the command
    surfaces: tuple[tuple[str, ...], ...] = ()  # first-run windows to close when they appear (wmctrl fragments)


def _window_frame(tree: Any, line: str) -> Any:
    """Resolve the visible accessibility frame by the requested window's title."""
    fields = line.split(None, 4)
    title = " ".join(fields[4].split()) if len(fields) == 5 else ""
    if not title:
        raise EnvError(f"window has no title: {line!r}")
    frames = [n for n in tree.iter()
              if accessibility_tree.local_name(n.tag) in ("frame", "window", "dialog")]
    visible_frames = [n for n in frames if accessibility_tree.visible(n)]
    if visible_frames:
        frames = visible_frames
    exact = [n for n in frames if " ".join((n.get("name") or "").split()) == title]
    if len(exact) == 1:
        return exact[0]
    if not exact:
        # Some toolkits omit the app suffix that wmctrl includes. Keep the
        # title association and uniqueness; never accept another app's frame.
        exact = [n for n in frames if n.get("name") and title.startswith(n.get("name") + " - ")]
    candidates = [accessibility_tree.normalized(n) for n in exact or frames[:5]]
    if len(exact) == 1:
        return exact[0]
    raise EnvError(f"no unique visible frame for {title!r}: {len(exact)} match(es); candidates: {candidates}"[:3000])


def _frame_signature(node: Any) -> tuple:
    return (node.tag, tuple(sorted(node.attrib.items())), node.text,
            tuple(_frame_signature(child) for child in node))


def start_app(server: str, spec: AppSpec, args: list[str] | tuple[str, ...] = (), *, window: tuple[str, ...] = (),
              timeout: float = 120.0) -> dict[str, Any]:
    """Launch once; wait for a focused window, one app and two equal frames.

    All launch, window, identity and accessibility calls share one deadline.
    Only named first-run windows are closed. Embedded first-run controls/tabs
    remain the application's recipe's responsibility.
    """
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be finite and positive")
    fragments = window or spec.window
    if not fragments or not all(fragments):
        raise ValueError("start_app needs a nonempty window match")
    deadline = time.monotonic() + timeout
    outer = _DEADLINE.get()
    token = _DEADLINE.set(min(deadline, outer) if outer is not None else deadline)
    previous = None
    try:
        quoted = " ".join(shlex.quote(str(a)) for a in args)
        shell(server, f"{spec.environment + ' ' if spec.environment else ''}nohup {spec.command} {quoted} "
                      ">/dev/null 2>&1 </dev/null &", f"could not start {spec.name}")

        def ready() -> dict[str, Any] | None:
            nonlocal previous
            try:
                listing = window_lines(server)
                for surface in spec.surfaces:
                    if not surface or not all(surface):
                        raise ValueError("first-run window match must be nonempty")
                    surfaces = [line for line in listing if desktop.line_matches(line, surface)]
                    if len(surfaces) == 1:
                        display(server, f"wmctrl -ic {window_id(surfaces[0]):#x}", f"could not close {surface}")
                        previous = None
                        return None
                matches = [line for line in listing if desktop.line_matches(line, fragments)]
                if len(matches) != 1:
                    note({"window_matches": matches})
                    previous = None
                    return None
                line = matches[0]
                wid = window_id(line)
                display(server, f"wmctrl -ia {wid:#x}", f"could not activate {fragments}")
                if not desktop.window_active(server, *fragments):
                    previous = None
                    return None
                identity = app_identity(server, spec.name, binaries=spec.binaries)
                if len(identity["instances"]) != 1:
                    note({"identity": identity})
                    previous = None
                    return None
                frame = _window_frame(a11y(server), line)
                signature = (wid, identity["instances"][0]["pid"], _frame_signature(frame))
                stable = signature == previous
                previous = signature
                if not desktop.window_active(server, *fragments):
                    previous = None
                    return None
                if stable:
                    return {"wid": wid, "line": line, "identity": identity, "frame": frame}
                note({"window": line, "frame": "waiting for the second equal read"})
            except (EnvError, OSError) as exc:
                previous = None
                note(str(exc))
            return None

        return wait_for(ready, timeout=_remaining(timeout), interval=1,
                        what=f"{spec.name}'s focused window and accessibility frame",
                        clock=time.monotonic, sleep=time.sleep)
    finally:
        _DEADLINE.reset(token)


def activate(server: str, wid: int) -> None:
    display(server, f"wmctrl -ia {wid:#x}", f"could not activate {wid:#x}")


def maximize(server: str, wid: int) -> None:
    display(server, f"wmctrl -ir {wid:#x} -b add,maximized_vert,maximized_horz", f"could not maximize {wid:#x}")


def workspaces(server: str) -> list[dict[str, Any]]:
    """`wmctrl -d`: each workspace's index and whether it is the current one."""
    out = display(server, "wmctrl -d", "could not list workspaces")
    return [{"index": int(line.split()[0]), "current": line.split()[1] == "*"} for line in out.splitlines() if line.strip()]


def move_to_workspace(server: str, wid: int, index: int) -> None:
    display(server, f"wmctrl -ir {wid:#x} -t {index}", f"could not move {wid:#x} to workspace {index}")


def switch_workspace(server: str, index: int) -> None:
    display(server, f"wmctrl -s {index}", f"could not switch to workspace {index}")


def window_workspace(server: str, wid: int) -> int | None:
    for line in window_lines(server):
        if desktop.line_id(line) == wid:
            return int(line.split()[1])
    return None
