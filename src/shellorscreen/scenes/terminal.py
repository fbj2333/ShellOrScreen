"""A terminal window on the desktop, for start states that have a program running in one.

A person's terminal holds a shell that they typed commands into, so setup does the same: it opens a plain
terminal, types the command (and whatever the session needs: a `cd`, the lines of a Python session) through
pyautogui, and leaves the window in front. The process tree is the ordinary one (terminal server, bash, the
program), the command is in the shell's history, and nothing of ours is on the machine.

    launch_command()            the shell command that opens a terminal (as the persona, output to /dev/null)
    typing_code(lines)          the pyautogui code that types lines, Enter after each (pure, so it can be tested)
    type_lines(server, lines)   type them into the terminal that has the focus
    terminal_line(server)       the wmctrl line of an open terminal window, or ''
    wait_terminal_active(server)  wait until a terminal window has the focus
    processes(server, pattern)  the command lines of the processes matching `pattern`, as the model's shell sees them
    persona_processes(server, pattern)  the same for the desktop user's processes, listed as the desktop user: what a
                                grade reads (the model's shell may not see the desktop user's processes at all)

Which terminal program the VM image carries (gnome-terminal is the Ubuntu default), how its window reads in
wmctrl, and whether typed text arrives at the speed used here are for the VM step.
"""
from __future__ import annotations

import shlex
from typing import Sequence

from shellorscreen.agent import agent_tools as tools
from shellorscreen.scenes import desktop

PERSONA = "user"                             # the desktop user (uid 1000); the model's shell runs as another uid
TERMINAL_PROGRAM = "gnome-terminal"
TERMINAL_FRAGMENTS = ("terminal",)           # matches gnome-terminal's class and "user@host: ~" titles, as the runner does


def launch_command(program: str = TERMINAL_PROGRAM) -> str:
    return f"nohup {shlex.quote(program)} >/dev/null 2>&1 &"


def typing_code(lines: Sequence[str], *, pause: float = 0.4, interval: float = 0.01) -> str:
    """Code for desktop.run_gui that types each line and presses Enter, pausing after it (a blank line is just Enter)."""
    parts = []
    for line in lines:
        if line:
            parts.append(f"pyautogui.write({line!r}, interval={interval!r})")
        parts.append("pyautogui.press('enter')")
        parts.append(f"time.sleep({pause!r})")
    return "\n".join(parts)


def type_lines(server: str, lines: Sequence[str], *, pause: float = 0.4, interval: float = 0.01) -> None:
    desktop.run_gui(server, typing_code(lines, pause=pause, interval=interval), timeout=60 + 2 * len(lines))


def terminal_line(server: str) -> str:
    return desktop.window_present(server, *TERMINAL_FRAGMENTS)


def wait_terminal_active(server: str, timeout: float = 60.0) -> str:
    return desktop.wait_window_active(server, *TERMINAL_FRAGMENTS, timeout=timeout)


def processes(server: str, pattern: str) -> list[str]:
    """Command lines of the processes whose command line matches the regular expression `pattern` (pgrep -af)."""
    out = tools.run_shell(server, f"pgrep -af {shlex.quote(pattern)}")
    if out.get("returncode") is None:
        raise RuntimeError(f"could not list processes: {out.get('stderr')}")
    return [line.split(" ", 1)[1] for line in out["stdout"].splitlines() if " " in line and "pgrep" not in line]


def persona_processes(server: str, pattern: str) -> list[str]:
    """Command lines of the desktop user's processes matching the regular expression `pattern`, listed as the desktop user.

    The model's shell may or may not see the desktop user's processes (the VM's command sandbox decides); a grade
    must not depend on that, so it asks from the desktop side. Raises when the list cannot be made (no match is
    exit status 1).
    """
    out = tools.guest_execute(server, f"pgrep -u {PERSONA} -af {shlex.quote(pattern)}", shell=True, timeout=60)
    if out.get("returncode") not in (0, 1):                                   # an error reply has no status at all
        raise RuntimeError(f"could not list the desktop user's processes: {out.get('error') or out.get('message')}")
    return [line.split(" ", 1)[1] for line in (out.get("output") or "").splitlines() if " " in line and "pgrep" not in line]
