#!/usr/bin/env python3
"""Unified tool policy and surface-branch enforcement for GUI and shell actions."""
from __future__ import annotations

import ast
import json
import re
import shlex
import string
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

# ---------------------------------------------------------------------------
# The tool set. One definition per tool, shared by every branch that has it --
# a tool present in two branches must behave identically in both, or the branch
# is not the only thing that differs.
# ---------------------------------------------------------------------------

GUI_TOOLS: tuple[dict[str, Any], ...] = (
    {
        "name": "gui",
        "access_path": "through the application's own interface",
        "arguments": {
            "actions": [
                {"type": "click", "x": 120, "y": 480},
                {"type": "type", "text": "hello"},
                {"type": "key", "key": "enter"},
                {"type": "wait", "seconds": 1},
            ],
        },
    },
)

SCREEN_TOOL: dict[str, Any] = {"name": "screenshot", "arguments": {}}

# What the `gui` tool *is*, enforced rather than described. Copied from
# run_osworld_model_preexperiment.ALLOWED_PYAUTOGUI_METHODS, which is OSWorld's
# own action vocabulary.
#
# The first version of this module took the tool's `code` argument, checked it
# was a non-empty string, and handed it to execute_python_command. That made a
# branch a restriction on *tool names* while leaving the access path wide open:
# `{"action": "gui", "arguments": {"code": "open('/home/user/f','w').write('x')"}}`
# was accepted and executed, writing a file without any shell at all. A branch
# whose gui tool can write files is not a GUI branch, and Delta measured across
# it is not measuring an access path.
#
# This check belongs to the tool, not to the branch: `gui` means the same thing
# on every branch that holds it. The branch is which tools are in the box.
ALLOWED_PYAUTOGUI_METHODS = frozenset({
    "click", "rightClick", "middleClick", "doubleClick", "tripleClick",
    "typewrite", "write", "hotkey", "press", "keyDown", "keyUp",
    "scroll", "hscroll", "moveTo", "dragTo", "mouseDown", "mouseUp",
    # pyautogui.sleep is time.sleep. It reaches nothing, and rejecting it would
    # cost the branch a step for a reason that is not its access path.
    "sleep",
})
PYAUTOGUI_KEY_ALIASES = {
    "super": "win", "meta": "win", "command": "win", "cmd": "win",
    "control": "ctrl", "controlleft": "ctrlleft", "controlright": "ctrlright",
    "arrowup": "up", "arrowdown": "down", "arrowleft": "left", "arrowright": "right",
    "page_down": "pagedown", "page_up": "pageup", "page down": "pagedown",
    "page up": "pageup", "pgdown": "pagedown", "del": "delete", "ins": "insert",
    "spacebar": "space", "back_space": "backspace",
}
GUI_ACTION_FIELDS = frozenset({"type", "x", "y", "x1", "y1", "x2", "y2", "clicks",
                               "button", "duration", "interval", "text", "key", "keys", "seconds"})
PYAUTOGUI_X11_KEYS = frozenset(string.ascii_lowercase + string.digits + string.punctuation) | frozenset({
    "backspace", "clear", "delete", "down", "end", "enter", "esc", "escape", "home",
    "insert", "left", "numlock", "pagedown", "pageup", "pause", "pgdn", "pgup", "print",
    "printscreen", "prntscrn", "prtsc", "prtscr", "return", "right", "scrolllock", "shift",
    "shiftleft", "shiftright", "space", "tab", "up", "win", "winleft", "winright", "ctrl",
    "ctrlleft", "ctrlright", "alt", "altleft", "altright", "add", "decimal", "divide",
    "multiply", "separator", "subtract", *(f"f{number}" for number in range(1, 25)),
})


class GuiCodeRejected(ValueError):
    """The `gui` tool was handed something that is not a GUI action."""


class GuiActionsRejected(ValueError):
    """The structured ``gui`` action list is malformed or unsafe."""


def _number(value: Any, name: str) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise GuiActionsRejected(f"{name} must be a number")
    return value


def _string(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise GuiActionsRejected(f"{name} must be a non-empty string")
    return value


def _pyautogui_key(value: Any, name: str) -> str:
    key = _string(value, name).lower()
    key = PYAUTOGUI_KEY_ALIASES.get(key, key)
    if key not in PYAUTOGUI_X11_KEYS:
        raise GuiActionsRejected(f"{name} uses unsupported key {value!r}")
    return key


def _call(method: str, *args: Any, **kwargs: Any) -> str:
    # ``repr`` is applied only to values that have passed the literal/type
    # checks above.  The resulting string is still checked by the old
    # literal-only validator before it reaches the desktop.
    positional = ", ".join(repr(a) for a in args)
    named = ", ".join(f"{k}={v!r}" for k, v in kwargs.items())
    joined = ", ".join(x for x in (positional, named) if x)
    return f"pyautogui.{method}({joined})"


def _mouse_button(value: Any, name: str) -> tuple[str, bool]:
    value = "left" if value is None else value
    aliases = {"1": "left", "2": "middle", "3": "right", "primary": "left",
               "secondary": "right", "wheel": "middle", "double": "left"}
    if not isinstance(value, str):
        raise GuiActionsRejected(f"{name} is invalid")
    value = value.lower()
    button = aliases.get(value, value)
    if button not in {"left", "middle", "right"}:
        raise GuiActionsRejected(f"{name} is invalid")
    return button, value == "double"


def _key_parts(value: str, name: str) -> list[str]:
    parts = value.split("+") if "+" in value and value != "+" else [value]
    if any(not part.strip() for part in parts):
        raise GuiActionsRejected(f"{name} has an ambiguous chord; use keys for a literal plus")
    return [_pyautogui_key(part.strip(), name) for part in parts]


def validate_gui_actions(actions: Any) -> list[dict[str, Any]]:
    """Validate and compile the model-facing structured GUI action list.

    The return value keeps action boundaries.  ``calls`` is the already
    validated pyautogui layer used by the runner; ``cost`` is the number of
    action steps (wait is deliberately free); and ``input`` marks actions that
    can send text or keys into a focused terminal.
    """
    if not isinstance(actions, list) or not actions:
        raise GuiActionsRejected("actions must be a non-empty list")
    compiled: list[dict[str, Any]] = []
    for index, raw in enumerate(actions):
        if not isinstance(raw, dict):
            raise GuiActionsRejected(f"action {index} must be an object")
        unknown = raw.keys() - GUI_ACTION_FIELDS
        if unknown:
            raise GuiActionsRejected(f"action {index} has unknown fields {sorted(unknown)!r}")
        kind = raw.get("type")
        if not isinstance(kind, str) or kind not in {"click", "double_click", "drag", "scroll", "type", "key", "wait", "screenshot"}:
            raise GuiActionsRejected(f"action {index} has unknown type {kind!r}")
        calls: list[str]
        input_action = kind in {"type", "key"}
        pointer_block = False
        target = None
        if kind in {"click", "double_click"}:
            x, y = _number(raw.get("x"), f"action {index}.x"), _number(raw.get("y"), f"action {index}.y")
            button, double = _mouse_button(raw.get("button"), f"action {index}.button")
            if kind == "click" and not double:
                calls = [_call("click", x, y, button=button)]
            else:
                interval = raw.get("interval", 0.0)
                _number(interval, f"action {index}.interval")
                calls = [_call("doubleClick", x, y, interval=interval, button=button)]
            pointer_block = button in {"right", "middle"}
            target = (x, y)
        elif kind == "drag":
            x1, y1 = _number(raw.get("x1"), f"action {index}.x1"), _number(raw.get("y1"), f"action {index}.y1")
            x2 = _number(raw.get("x2") if raw.get("x2") is not None else raw.get("x"), f"action {index}.x2")
            y2 = _number(raw.get("y2") if raw.get("y2") is not None else raw.get("y"), f"action {index}.y2")
            duration = raw.get("duration", 0.0)
            _number(duration, f"action {index}.duration")
            button, _ = _mouse_button(raw.get("button"), f"action {index}.button")
            calls = [_call("moveTo", x1, y1), _call("dragTo", x2, y2, duration=duration, button=button)]
            pointer_block = True
            target = (x2, y2)
        elif kind == "scroll":
            clicks = _number(raw.get("clicks") if raw.get("clicks") is not None else 1, f"action {index}.clicks")
            calls = []
            if "x" in raw or "y" in raw:
                if "x" not in raw or "y" not in raw:
                    raise GuiActionsRejected(f"action {index} needs both x and y")
                calls.append(_call("moveTo", _number(raw["x"], f"action {index}.x"),
                                   _number(raw["y"], f"action {index}.y")))
            calls.append(_call("scroll", clicks))
        elif kind == "type":
            text = raw.get("text")
            if not isinstance(text, str):
                raise GuiActionsRejected(f"action {index}.text must be a string")
            interval = raw.get("interval", 0.0)
            _number(interval, f"action {index}.interval")
            calls = [_call("write", text, interval=interval)]
        elif kind == "key":
            keys = []
            if raw.get("keys") is not None:
                values = raw["keys"]
                if not isinstance(values, list) or not values or not all(isinstance(k, str) and k for k in values):
                    raise GuiActionsRejected(f"action {index}.keys must be a non-empty string list")
                keys = [key for value in values for key in _key_parts(value, f"action {index}.keys")]
            if raw.get("key") is not None:
                for key in _key_parts(_string(raw["key"], f"action {index}.key"), f"action {index}.key"):
                    if key not in keys:
                        keys.append(key)
                if raw.get("keys") is not None:
                    modifiers = {"ctrl", "alt", "shift", "win", "ctrlleft", "ctrlright",
                                 "altleft", "altright", "shiftleft", "shiftright", "winleft", "winright"}
                    keys.sort(key=lambda key: key not in modifiers)
            if not keys:
                raise GuiActionsRejected(f"action {index} needs key or keys")
            calls = [_call("press", keys[0])] if len(keys) == 1 else [_call("hotkey", *keys)]
        elif kind == "wait":
            seconds = _number(raw.get("seconds") if raw.get("seconds") is not None else 1, f"action {index}.seconds")
            if seconds < 0:
                raise GuiActionsRejected(f"action {index}.seconds must be non-negative")
            calls = [_call("sleep", seconds)]
        else:  # screenshot
            calls = []
        compiled.append({"type": kind, "calls": calls, "cost": 0 if kind == "wait" else 1,
                         "input": input_action, "pointer_block": pointer_block, "target": target})
    return compiled


def gui_actions_calls(compiled: list[dict[str, Any]]) -> list[str]:
    """Flatten validated structured actions for the existing executor."""
    return [call for action in compiled for call in action["calls"]]


def gui_actions_cost(compiled: list[dict[str, Any]]) -> int:
    """Count structured actions; waits/sleeps are free."""
    return max(1, sum(int(action["cost"]) for action in compiled))


def validate_gui_code(code: str) -> list[str]:
    """Allowlisted pyautogui calls with literal arguments. Returns them in order.

    A step is a *sequence* of calls, not one call. The rule this enforces is
    copied from ``run_osworld_model_preexperiment.validate_pixel_code``, but that
    function ran on one element of the list OSWorld's Qwen scaffold had already
    split a step into; applied to a whole step it rejects the ordinary case.
    Measured against the gui actions this model actually emitted in the 2026-09-18
    smoke runs, the one-expression form rejected 8 of 14 -- every one of them for
    holding two calls, none for reaching outside the GUI. That is a handicap on
    the branch rather than a constraint on its path, and a handicap only one
    branch carries is exactly the confound that makes Delta unattributable.

    Literal-only arguments are not pedantry: a nested call is an escape, because
    it is evaluated by the same interpreter that would run ``open(...).write()``.
    """
    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as exc:
        raise GuiCodeRejected(f"not parseable as Python: {code!r}") from exc
    if not tree.body:
        raise GuiCodeRejected(f"no action in: {code!r}")
    calls: list[str] = []
    for statement in tree.body:
        if not isinstance(statement, ast.Expr):
            raise GuiCodeRejected(
                f"the gui tool takes pyautogui calls, not {type(statement).__name__}: {code!r}")
        call = statement.value
        if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
            raise GuiCodeRejected(f"not a pyautogui call: {code!r}")
        if not isinstance(call.func.value, ast.Name) or call.func.value.id != "pyautogui":
            raise GuiCodeRejected(f"not a pyautogui call: {code!r}")
        if call.func.attr not in ALLOWED_PYAUTOGUI_METHODS:
            raise GuiCodeRejected(f"pyautogui.{call.func.attr} is not a GUI action")
        for node in ast.walk(call):
            if node is not call and isinstance(
                node, (ast.Call, ast.Lambda, ast.ListComp, ast.DictComp, ast.SetComp,
                       ast.GeneratorExp, ast.Await)
            ):
                raise GuiCodeRejected(f"nested executable expression: {code!r}")
        for argument in list(call.args) + [k.value for k in call.keywords]:
            try:
                ast.literal_eval(argument)
            except Exception as exc:
                raise GuiCodeRejected(f"non-literal argument: {code!r}") from exc
        calls.append(ast.unparse(statement))
    return calls

SHELL_TOOLS: tuple[dict[str, Any], ...] = (
    {
        "name": "run_shell",
        "access_path": "directly at files, the system and application APIs",
        "arguments": {"command": "a shell command, run with /bin/sh -c in the desktop"},
    },
)

# Present in every branch: ending an episode is not an execution path.
CONTROL_TOOLS: tuple[dict[str, Any], ...] = (
    {"name": "done", "arguments": {}},
    {"name": "fail", "arguments": {}},
    {"name": "wait", "arguments": {}},
)

CONTROL_NAMES = frozenset(t["name"] for t in CONTROL_TOOLS)


@dataclass(frozen=True)
class Branch:
    """A branch is its permission set. There is no separate flag to forget.

    ``allowed_tools`` drives the prompt, the executor and the row alike, so a
    run cannot be launched under one condition and recorded under another.
    """

    name: str
    allowed_tools: tuple[str, ...]
    description: str = ""

    def permits(self, tool: str) -> bool:
        return tool in self.allowed_tools or tool in CONTROL_NAMES

    def tools(self) -> list[dict[str, Any]]:
        every = list(GUI_TOOLS) + list(SHELL_TOOLS)
        listed = [t for t in every if t["name"] in self.allowed_tools]
        if "gui" in self.allowed_tools:
            listed.append(SCREEN_TOOL)
        return listed + list(CONTROL_TOOLS)

    def row(self) -> dict[str, Any]:
        """What every record written under this branch must carry."""
        return {
            "branch": self.name,
            "allowed_tools": list(self.allowed_tools),
            "branch_description": self.description,
        }


GUI_ONLY = Branch(
    name="gui",
    allowed_tools=("gui",),
    description="may drive applications through their interface; no direct access",
)
DIRECT_ALLOWED = Branch(
    name="direct",
    allowed_tools=("run_shell",),
    description="may act directly on files, the system and application APIs",
)
BOTH = Branch(
    name="both",
    allowed_tools=("gui", "run_shell"),
    description="both paths available; the policy chooses -- the deployed condition",
)

BRANCHES = {b.name: b for b in (GUI_ONLY, DIRECT_ALLOWED, BOTH)}

# ---------------------------------------------------------------------------
# The prompt. One template; the tool list is the only thing a branch changes.
# ---------------------------------------------------------------------------

PROMPT_TEMPLATE = """\
You are a computer-use agent operating a Linux desktop. You can see the screen.

Reply with exactly one JSON object and no other text:
  {{"action": "<name>", "arguments": {{...}}}}

Available actions:
{tools}

Use "done" when the task is complete and "fail" when it cannot be completed.
"""

# No advice about when one path is the right choice. WHEN2TOOL (arXiv 2605.09252)
# measured that a global prompt rule moves the usage rate without improving
# selectivity, and MyPCBench's appendix D recovers ~24 rubric points from one such
# hint. A hint here would put a knob inside the quantity being measured.


def system_prompt(branch: Branch) -> str:
    return PROMPT_TEMPLATE.format(
        tools=json.dumps(branch.tools(), ensure_ascii=False, indent=2)
    )


# ---------------------------------------------------------------------------
# Execution, in the guest.
# ---------------------------------------------------------------------------

# Node-destroying operations only. These protect the host, not the task. A block
# is fed back as stderr rather than ending the episode.
DESTRUCTIVE_PATTERNS = (
    r"\brm\s+(-[a-zA-Z]*\s+)*/(\s|$)",
    r"\brm\s+(-[a-zA-Z]*\s+)*/(etc|usr|var|boot|opt|data|bin|sbin|lib)\b",
    r"\bmkfs(\.[a-z0-9]+)?\b",
    r"\bdd\b[^\n]*\bof=/dev/",
    r"\b(shutdown|reboot|halt|poweroff)\b",
    r":\(\)\s*\{.*\};\s*:",
)

SHELL_CWD = "/home/user"
OUTPUT_HEAD_CHARS = 3000
OUTPUT_TAIL_CHARS = 1000

# A command that failed because the display was taken away, as X clients report
# it. Counted rather than described: the lock below is an approximation of the
# definition and the gap between them has to be a number, not a caveat.
#
# The alternatives are the strings these clients actually printed in the guest,
# not a guess at their wording, and the list grew twice from running it: wmctrl
# "Cannot open display.", xclip "Error: Can't open display: " (an apostrophe a
# remembered pattern missed), and pyautogui "KeyError: 'DISPLAY'" -- a Python
# error, not an X one, and the likeliest of the three since importing pyautogui
# is the obvious way to reach the screen from a shell.
_X_DENIED = re.compile(
    r"(can(?:'t|not) open display|bad display name|DisplayNameError|"
    r"unable to open display|\$DISPLAY is not set|no protocol specified|"
    r"KeyError:\s*['\"]DISPLAY|Xlib\.error)", re.I)

# The policy naming a display for itself. `unset DISPLAY` removes the default
# path to the screen, but the guest's X server accepts local connections without
# authority, so `DISPLAY=:0 ...` reaches it again; XAUTHORITY makes no
# difference, and denying local connections would break the gui branch, whose
# own actions run against that same display.
#
# So this is recorded, not blocked -- the same treatment the gui branch's walk
# to a terminal gets. By the definition an action that lands on the screen is
# the pixel surface however it was written, so a program-branch command that
# does this produced a pixel-surface action, and the row has to say so rather
# than the condition quietly ceasing to hold. Pattern matching is proportionate
# here because a miss costs a count, not a corrupted branch.
_REACHES_FOR_DISPLAY = re.compile(r"(DISPLAY=[^\s;|&]|--display[= ]|\bxhost\b)")


class ShellGuardBlock(Exception):
    """A command matched a node-destroying pattern."""


def guard_shell_command(command: str) -> None:
    for pattern in DESTRUCTIVE_PATTERNS:
        if re.search(pattern, command):
            raise ShellGuardBlock(
                f"blocked by node guard (pattern {pattern!r}); this protects the "
                f"host, not the task"
            )


def truncate_stream(text: str) -> tuple[str, bool]:
    if len(text) <= OUTPUT_HEAD_CHARS + OUTPUT_TAIL_CHARS:
        return text, False
    omitted = len(text) - OUTPUT_HEAD_CHARS - OUTPUT_TAIL_CHARS
    return (
        text[:OUTPUT_HEAD_CHARS]
        + f"\n... [{omitted} characters omitted] ...\n"
        + text[-OUTPUT_TAIL_CHARS:]
    ), True


def guest_execute(base_url: str, command: Any, *, shell: bool,
                  timeout: float = 130.0, attempts: int = 20,
                  sleep: Any = None) -> dict[str, Any]:
    """POST the guest's own /execute. The desktop is the VM, never this host.

    ``program_surface.run_shell`` ran ``subprocess.run(..., env=session.env)``
    locally, which is correct only for the native Xvfb session it was written
    against: ``RemoteDesktopSession.env`` is ``{}``, so driving a VM from a
    laptop would have executed the policy's shell commands on the laptop. The
    guest server's contract is
    ``{"command": <str|list>, "shell": <bool>}`` ->
    ``{"status", "output", "error", "returncode"}`` (OSWorld fc31a90,
    desktop_env/server/main.py:78).

    Connection errors are retried. The desktop is reached over an ssh forward
    across a link that drops: two batches died mid-run on a refused connection
    to a tunnel that was back seconds later. A transport failure is not an
    answer from the guest, so treating it as one -- an empty window list, a
    failed command -- would put the link's weather into the rows.
    """
    import time as _time

    naptime = sleep or _time.sleep
    payload = json.dumps({"command": command, "shell": shell}).encode()
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            req = urllib.request.Request(
                base_url.rstrip("/") + "/execute", data=payload,
                headers={"Content-Type": "application/json"}, method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, OSError) as exc:
            last = exc
            if attempt < attempts - 1:
                naptime(min(20.0, 2.0 ** attempt))
    raise ConnectionError(f"guest unreachable after {attempts} attempts: {last}")


# ---------------------------------------------------------------------------
# What counts as putting input on the screen
#
# The definition this implements is the user's, recorded in the story: an action
# is pixel surface when it lands on the screen as mouse or keyboard input, and
# program surface when it reaches the application through the shell, a file, or
# the application's own interface -- how it was written does not count.
#
# A shell is a meta-tool, so removing the gui tool does not remove the ability
# to drive the GUI. Measured on real mid-task continuations: seven of eight
# shell-branch continuations reached the screen, and the routes found were
#
#   xdotool                        (absent from this image, but tried first)
#   pyautogui, under any alias
#   XTest through ctypes against libXtst
#   XTest through python-xlib
#   AT-SPI's own input synthesis
#
# AT-SPI is why this is a classifier and not a sandbox. It travels on the
# session bus rather than the X socket, so hiding the X socket does not stop it,
# and hiding the bus would take away legitimate program-surface access -- an
# accessibility *action* on a widget is the application's own interface, which
# the definition puts on the program surface. Only the call being made
# distinguishes the two, so only a classifier can.
#
# A blacklist can be evaded. The residual is measured the same way it is
# blocked by the shell-only branch reachability check.

_INPUT_VERB = (r"(click|rightClick|middleClick|doubleClick|tripleClick|typewrite|write|"
               r"hotkey|press|keyDown|keyUp|scroll|hscroll|moveTo|dragTo|mouseDown|mouseUp)")
_IMPORTS_INPUT_LIB = re.compile(r"import\s+(pyautogui|pynput|autopy)", re.I)
_CALLS_INPUT_VERB = re.compile(r"\w\s*\.\s*" + _INPUT_VERB + r"\s*\(")
_LOOKUP = re.compile(r"(which|command\s+-v|type|hash)\s+[\w\s-]*$")

SCREEN_INPUT_ROUTES: tuple[tuple[str, "re.Pattern[str]"], ...] = (
    ("xdotool", re.compile(r"\bxdotool\s+(key|type|click|mousemove|windowactivate)", re.I)),
    ("ydotool", re.compile(r"\bydotool\s+(key|type|click|mousemove)", re.I)),
    ("xte", re.compile(r"\b(xte|xvkbd|wtype)\b", re.I)),
    ("pyautogui", re.compile(r"pyautogui\s*\.\s*" + _INPUT_VERB, re.I)),
    ("pynput", re.compile(r"pynput[.\w]*\.\s*(Controller|Listener)", re.I)),
    # XTest, the layer all of the above sit on, reached directly.
    ("xtest-ctypes", re.compile(r"XTestFake(Key|Button|Motion)Event|libXtst", re.I)),
    ("xtest-xlib", re.compile(r"(Xlib[.\w]*\.\s*)?\bfake_input\s*\(|from\s+Xlib\.ext\s+import\s+xtest", re.I)),
    # AT-SPI: only its input synthesis. An accessibility action on a widget is
    # the application's own interface and stays on the program surface.
    ("at-spi", re.compile(r"generate(Keyboard|Mouse)Event|generate_(keyboard|mouse)_event", re.I)),
)


def screen_input_route(command: str) -> str | None:
    """Which route, if any, this command uses to put input on the screen.

    Returns the route's name, or None. `which xdotool` names a tool without
    running it and is not a route; an input library imported under any alias and
    then called is.
    """
    for name, pattern in SCREEN_INPUT_ROUTES:
        for match in pattern.finditer(command):
            line_start = command.rfind("\n", 0, match.start()) + 1
            if _LOOKUP.search(command[line_start:match.start()]):
                continue
            return name
    if _IMPORTS_INPUT_LIB.search(command) and _CALLS_INPUT_VERB.search(command):
        return "input-lib-alias"
    return None


# What a machine with no display says. The branch is refused with this rather
# than with silence: silence is what an unavailable *tool name* gets, and a
# shell on a headless machine does not go silent, it prints this. The soft lock
# produced exactly this text before, so it is also what the model has already
# learned to expect.
HEADLESS_ERROR = ("Authorization required, but no authorization protocol specified\n"
                  "Error: Can't open display: :0\n")


def run_shell(session: Any, command: str, *, screen_access: bool = True,
             cwd: str = SHELL_CWD, timeout: float = 130.0,
             execute: Any = None) -> dict[str, Any]:
    """One shell command, in the guest.

    ``/execute`` takes no working directory, so the cd is part of the command
    and is recorded as such; the model's own text is kept separately so a row
    shows what the policy wrote rather than what was wrapped around it.

    ``screen_access=False`` clears DISPLAY, and is set for a branch that has no
    gui tool. Without it the branch is not the one the definition names: the
    guest has `wmctrl` installed and `pyautogui` importable, so
    ``python3 -c "import pyautogui; pyautogui.click(x, y)"`` reaches the screen
    as mouse input from inside the shell -- an action that lands on the screen
    is the pixel surface however it was written, so a trajectory labelled
    "program" that did this is mislabelled data.

    The lock is stricter than the definition and the difference is recorded, not
    excused. Clipboard access is an action on system state that never touches
    the screen, so the definition puts `xclip` on the program surface, and this
    lock blocks it anyway. `x_denied` marks every command that failed for want
    of a display; the share of those that the definition would have allowed is a
    number the pilot can report.
    """
    guard_shell_command(command)
    # A branch with no gui tool has no path to the screen, and a shell is a
    # meta-tool: clearing DISPLAY is not enough, because the policy reads the
    # display back out of a running application's /proc entry and names it. So
    # a command that would put input on the screen is refused here, the same way
    # a tool the branch does not have is refused -- what an action does decides
    # its surface, not which tool it was written through, which is already how
    # the gui tool is restricted.
    #
    # Refused *with the error a headless machine gives*, not silently. Silence
    # is right for an unavailable tool name, where any reply would tell the
    # branch that the path exists; a shell on a machine with no display does not
    # go silent, it prints this, and the policy has already seen exactly this
    # text from the DISPLAY clearing. A refusal that is a true positive is the
    # shell surface's own cost at that state, and belongs in Delta.
    route = None if screen_access else screen_input_route(command)
    if route is not None:
        return {"command": command, "wrapped_command": None, "returncode": 1,
                "stdout": "", "stderr": HEADLESS_ERROR,
                "stdout_truncated": False, "stderr_truncated": False,
                "screen_access": screen_access, "x_denied": True,
                "reached_for_display": True, "screen_input_route": route,
                "refused_before_execution": True}
    # `unset`, not `DISPLAY= `: a `VAR=value cmd` prefix scopes the variable to
    # that one command, so `DISPLAY= cd ... && <command>` set it for the `cd`
    # and left the command itself with the display. Verified in the guest --
    # the first form still clicked the screen.
    prefix = "" if screen_access else "unset DISPLAY XAUTHORITY; "
    wrapped = f"{prefix}cd {cwd} && {command}"
    call = execute or (lambda c: guest_execute(session.base_url, c, shell=True,
                                               timeout=timeout))
    try:
        out = call(wrapped)
    except (urllib.error.URLError, OSError, ConnectionError) as exc:
        return {"command": command, "wrapped_command": wrapped, "returncode": None,
                "screen_access": screen_access,
                "transport_error": f"{type(exc).__name__}: {exc}",
                "stdout": "", "stderr": f"{type(exc).__name__}: {exc}",
                "stdout_truncated": False, "stderr_truncated": False}
    if out.get("status") == "error":
        return {"command": command, "wrapped_command": wrapped, "returncode": None,
                "screen_access": screen_access,
                "guest_error": out.get("message"),
                "stdout": "", "stderr": str(out.get("message")),
                "stdout_truncated": False, "stderr_truncated": False}
    stdout, stdout_cut = truncate_stream(out.get("output") or "")
    stderr, stderr_cut = truncate_stream(out.get("error") or "")
    return {
        "command": command,
        "wrapped_command": wrapped,
        "screen_access": screen_access,
        "returncode": out.get("returncode"),
        "stdout": stdout,
        "stderr": stderr,
        "stdout_truncated": stdout_cut,
        "stderr_truncated": stderr_cut,
        # Both streams: the policy routinely writes `2>&1`, which puts the X
        # error on stdout. Reading stderr alone reported the lock as costing
        # nothing on exactly the commands it had just blocked.
        "x_denied": bool(_X_DENIED.search(stderr + "\n" + stdout))
                    if not screen_access else False,
        # The branch had its display taken away and named one anyway. An action
        # that lands on the screen is the pixel surface however it was written.
        "reached_for_display": bool(_REACHES_FOR_DISPLAY.search(command))
                               if not screen_access else False,
    }


def render_observation(execution: dict[str, Any]) -> str:
    if execution.get("transport_error"):
        status = "could not reach the desktop"
    elif execution.get("guest_error"):
        status = "could not start"
    else:
        status = f"exit {execution['returncode']}"
    parts = [f"$ {execution['command']}", f"[{status}]"]
    if execution["stdout"]:
        parts.append("stdout:\n" + execution["stdout"])
    if execution["stderr"]:
        parts.append("stderr:\n" + execution["stderr"])
    if not execution["stdout"] and not execution["stderr"]:
        parts.append("(no output)")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Walking to direct access through the GUI: measured, not suppressed.
# ---------------------------------------------------------------------------

TERMINAL_TOKENS = ("terminal", "xterm", "console", "terminator", "kitty", "alacritty")
BROWSER_TOKENS = ("chrome", "chromium", "firefox", "brave", "vivaldi", "epiphany")


def wm_class(line: str) -> str:
    """The WM_CLASS field of a `wmctrl -lx` or `wmctrl -lGx` line: the first field after the window id that is not
    a number (desktop, geometry).  Titles never decide: a web page titled "Terminal shortcut test" or "Nimbus
    Console" is a page in a browser (round 1, 10-08, counted two such pages as terminals)."""
    for token in line.split()[1:]:
        if not re.fullmatch(r"-?\d+", token):
            return token
    return ""


def terminal_windows(windows: list[str]) -> list[str]:
    return [w for w in windows if any(t in wm_class(w).lower() for t in TERMINAL_TOKENS)]


def browser_window(line: str) -> bool:
    return any(t in wm_class(line).lower() for t in BROWSER_TOKENS)


# This probe runs through the screen-side OSWorld process, which is allowed to
# read AT-SPI.  It is deliberately not available to run_shell.  A terminal
# embedded in VS Code has a normal ``Code`` top-level window, so the wmctrl
# title check alone cannot enforce the wall; the focused AT-SPI object and its
# ancestors expose the terminal panel when it owns focus.
FOCUSED_SURFACE_PROBE = r'''import json
try:
    import pyatspi
except Exception as exc:
    print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}))
    raise SystemExit

def children(node):
    try:
        return list(node)
    except Exception:
        return []

def walk(node, parents=()):
    try:
        state = node.getState()
        focused = state.contains(pyatspi.STATE_FOCUSED)
    except Exception:
        focused = False
    if focused:
        chain = list(parents) + [node]
        bits = []
        for item in chain:
            try:
                bits.append((item.getRoleName() or "") + " " + (item.name or ""))
            except Exception:
                pass
        text = " / ".join(bits)
        lower = text.lower()
        terminal = any(word in lower for word in ("terminal", "xterm", "vte", "terminator", "kitty", "alacritty"))
        try:
            role = (node.getRoleName() or "").lower()
            terminal = terminal or role in {"terminal", "terminal window", "terminal emulator"}
        except Exception:
            pass
        print(json.dumps({"ok": True, "terminal": terminal, "focused": text}))
        return True
    for child in children(node):
        if walk(child, parents + (node,)):
            return True
    return False

desktop = pyatspi.Registry.getDesktop(0)
if not walk(desktop):
    print(json.dumps({"ok": True, "terminal": False, "focused": ""}))
'''


def focused_surface_is_terminal(
    session: Any,
    *,
    window_state: dict[str, Any] | None = None,
    execute: Any = None,
) -> dict[str, Any]:
    """Return the focused screen surface, including an editor terminal panel.

    ``window_state`` is accepted so a caller that already listed windows does
    not repeat that request.  Probe failures are returned as ``unknown`` and
    are recorded by callers; the ordinary top-level window result remains a
    useful fallback for standalone terminals.
    """
    state = window_state
    if state is None:
        call = execute or (lambda c: guest_execute(session.base_url, c, shell=True))
        try:
            listing = call("wmctrl -lx; echo; xprop -root _NET_ACTIVE_WINDOW")
            lines = [line for line in (listing.get("output") or "").splitlines() if line.strip()]
            listed = [line for line in lines if line.startswith("0x")]
            match = re.search(r"window id # (0x[0-9a-f]+)", listing.get("output") or "")
            active_id = int(match.group(1), 16) if match else None
            active = next((line for line in listed if int(line.split()[0], 16) == active_id), "")
            state = {"active": active, "windows": listed}
        except Exception as exc:
            state = {"active": ""}
            probe_error = f"{type(exc).__name__}: {exc}"
        else:
            probe_error = None
    else:
        probe_error = None
    active = state.get("active") or ""
    if terminal_windows([active]):
        return {"terminal": True, "source": "window-list", "focused": active}
    if browser_window(active):
        # A terminal inside a web page (xterm.js and the like) is part of the page: screen work.
        return {"terminal": False, "source": "window-list", "focused": active}
    call = execute or (lambda c: guest_execute(session.base_url, c, shell=True))
    command = "python3 -c " + shlex.quote(FOCUSED_SURFACE_PROBE)
    try:
        out = call(command)
    except Exception as exc:
        return {"terminal": False, "unknown": True,
                "error": probe_error or f"{type(exc).__name__}: {exc}"}
    raw = (out.get("output") or "").strip().splitlines()
    if not raw:
        return {"terminal": False, "unknown": True,
                "error": probe_error or str(out.get("error") or "focused surface probe returned no output")}
    try:
        value = json.loads(raw[-1])
    except (TypeError, ValueError):
        return {"terminal": False, "unknown": True, "error": raw[-1][-300:]}
    value.setdefault("terminal", False)
    value["source"] = "at-spi"
    if not value.get("ok", True):
        value["unknown"] = True
    return value


def terminal_input_call(call: str) -> bool:
    """Whether a compiled legacy call sends keyboard input to its target."""
    return bool(re.match(r"\s*pyautogui\.(?:write|typewrite|press|hotkey|keyDown|keyUp)\s*\(", call))


def terminal_pointer_call(call: str) -> tuple[bool, tuple[int | float, int | float] | None]:
    """Whether a legacy call can paste/drop into a terminal, and its target."""
    try:
        tree = ast.parse(call, mode="exec")
        node = tree.body[0].value
        method = node.func.attr
        args = [ast.literal_eval(a) for a in node.args]
        kwargs = {kw.arg: ast.literal_eval(kw.value) for kw in node.keywords}
    except Exception:
        return False, None
    if method in {"rightClick", "middleClick"}:
        return True, tuple(args[:2]) if len(args) >= 2 else None
    if method in {"click", "doubleClick"} and kwargs.get("button", "left") in {"right", "middle"}:
        return True, tuple(args[:2]) if len(args) >= 2 else None
    if method == "dragTo":
        return True, tuple(args[:2]) if len(args) >= 2 else None
    return False, None


def window_at_terminal(session: Any, target: tuple[int | float, int | float], *, execute: Any = None) -> dict[str, Any]:
    """Resolve whether a pointer target is inside a standalone terminal window."""
    call = execute or (lambda c: guest_execute(session.base_url, c, shell=True))
    try:
        out = call("wmctrl -lGx")
    except Exception as exc:
        return {"terminal": False, "unknown": True, "error": f"{type(exc).__name__}: {exc}"}
    x, y = target
    for line in (out.get("output") or "").splitlines():
        fields = line.split(None, 7)
        if len(fields) < 7 or not fields[0].startswith("0x"):
            continue
        try:
            left, top, width, height = map(float, fields[2:6])
        except ValueError:
            continue
        if left <= x < left + width and top <= y < top + height:
            return {"terminal": bool(terminal_windows([line])), "source": "window-geometry", "focused": line}
    return {"terminal": False, "source": "window-geometry"}


def list_windows(session: Any, *, execute: Any = None, attempts: int = 4) -> list[str]:
    """``wmctrl -lx`` in the guest, asked for directly.

    Not ``session.window_list()``. That method returns ``[]`` on any failure,
    and against a VM whose OSWorld server has no window-listing route (fc31a90
    has none -- ``/list_windows`` is a 404) it returns ``[]`` *always*. An
    enforcement step that reads an always-empty list enforces nothing and
    reports success, which is the shape of the failure this module exists to
    remove. Going through ``/execute`` gives a return code that can be wrong
    out loud.

    Retried, because a window that closes between wmctrl listing it and asking
    it for a property makes wmctrl exit non-zero with ``BadWindow`` -- a race,
    not a broken listing, and it killed a fork run mid-batch. Still raises when
    every attempt fails, which is the part that matters: an empty list must mean
    no windows, never "the question could not be asked".
    """
    call = execute or (lambda c: guest_execute(session.base_url, c, shell=True))
    import time as _time

    last: dict[str, Any] = {}
    for attempt in range(attempts):
        out = call("wmctrl -lx")
        if out.get("returncode") == 0:
            return [line for line in (out.get("output") or "").splitlines() if line.strip()]
        last = out
        if attempt < attempts - 1:
            _time.sleep(1.0)
    raise RuntimeError(
        f"wmctrl -lx failed in the guest {attempts} times: rc={last.get('returncode')} "
        f"{str(last.get('error'))[:200]}"
    )


def open_terminals(session: Any, *, execute: Any = None) -> list[str]:
    """Terminal windows open in the guest right now. Recorded on every step.

    A branch without ``run_shell`` can still reach a shell by clicking a
    terminal open and typing into it with the gui tool. This reports that; it
    does not decide what to do about it.

    An earlier version of this function closed such a window, and the version
    after it removed the closing on the grounds that a referee inside the
    episode is an intervention only one branch meets. **That reasoning was
    wrong.** An intervention is supposed to make the conditions differ --
    CoBRA's constraint is that branches differ *only* in the studied factor, not
    that they be equally constrained. Constraining the actions of the branch
    under study is the intervention, not a violation of comparability. Whether
    closing the window is the right way to constrain it is a separate question
    and an open one; "do not constrain actions, change the machine instead" does
    not follow and is retracted.

    Terminal use was already observed in earlier runs. A rate measured here
    checks this executor; it does not establish a new model behaviour.
    """
    return terminal_windows(list_windows(session, execute=execute))


# ---------------------------------------------------------------------------
# One step.
# ---------------------------------------------------------------------------

def parse_action(text: str) -> dict[str, Any]:
    """The outermost JSON object carrying an ``action`` key.

    Scanning every opening brace also finds the nested ``arguments`` object, so
    objects without ``action`` are discarded rather than taken as the action.
    """
    decoder = json.JSONDecoder()
    candidates: list[dict[str, Any]] = []
    for match in re.finditer(r"\{", text):
        try:
            value, _ = decoder.raw_decode(text[match.start():])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and "action" in value:
            candidates.append(value)
    if not candidates:
        raise ValueError(f"model returned no action object: {text!r}")
    return candidates[-1]


@dataclass
class StepOutcome:
    kind: str                       # executed | refused | ended | unparsable
    tool: str | None = None
    execution: dict[str, Any] | None = None
    observation: str | None = None
    claim: str | None = None        # set when kind == "ended"
    # Terminal windows open after this step, on a branch that has no run_shell.
    # A measurement, not an intervention -- see open_terminals.
    reached_terminal: list[str] = field(default_factory=list)


def execute_action(
    action: dict[str, Any],
    *,
    branch: Branch,
    session: Any,
    controller: Any,
    execute: Any = None,
) -> StepOutcome:
    """Run one parsed action under a branch, or refuse it.

    A refusal is silent to the policy: a machine that does not have a path shows
    an unchanged screen, it does not print an error. Feeding the refusal back
    would teach the branch that the path exists, which is the opposite of what
    the branch means. Every refusal is recorded so the count cannot quietly be
    zero -- which is how the mask's own failure went unseen for two passes.
    """
    tool = action.get("action")
    arguments = action.get("arguments") or {}

    if tool in ("done", "fail"):
        return StepOutcome(kind="ended", tool=tool,
                           claim="success" if tool == "done" else "failure")
    if tool == "wait":
        return StepOutcome(kind="executed", tool=tool)
    if tool == "screenshot":
        if not branch.permits("gui"):
            return StepOutcome(kind="refused", tool=tool)
        return StepOutcome(kind="executed", tool=tool,
                           execution={"action": "screenshot", "cost": 1})
    if tool not in ("gui", "run_shell"):
        return StepOutcome(kind="unparsable", tool=tool)
    if not branch.permits(tool):
        return StepOutcome(kind="refused", tool=tool)

    if tool == "run_shell":
        command = arguments.get("command")
        if not isinstance(command, str) or not command.strip():
            return StepOutcome(kind="unparsable", tool=tool)
        try:
            # A branch with no gui tool must not reach the screen from the
            # shell either; the deployed policy (both tools) is left alone.
            execution = run_shell(session, command, execute=execute,
                                  screen_access=branch.permits("gui"))
        except ShellGuardBlock as exc:
            execution = {"command": command, "returncode": None,
                         "stdout": "", "stderr": str(exc),
                         "stdout_truncated": False, "stderr_truncated": False,
                         "guard_blocked": True}
        return StepOutcome(kind="executed", tool=tool, execution=execution,
                           observation=render_observation(execution))

    structured = "actions" in arguments
    if structured:
        try:
            compiled = validate_gui_actions(arguments.get("actions"))
        except GuiActionsRejected as exc:
            return StepOutcome(kind="rejected", tool=tool,
                               execution={"actions": arguments.get("actions"), "rejected": str(exc)})
        old_form = None
    else:
        code = arguments.get("code")
        if not isinstance(code, str) or not code.strip():
            return StepOutcome(kind="unparsable", tool=tool)
        try:
            calls = validate_gui_code(code)
        except GuiCodeRejected as exc:
            # Not a refusal of a path the branch lacks -- this branch has the gui
            # tool. It is the tool rejecting something that is not a GUI action, and
            # it rejects it identically on every branch that holds the tool.
            return StepOutcome(kind="rejected", tool=tool,
                               execution={"code": code, "rejected": str(exc)})
        compiled = []
        for call in calls:
            pointer_block, target = terminal_pointer_call(call)
            compiled.append({"type": "legacy", "calls": [call],
                             "cost": 0 if re.match(r"\s*pyautogui\.sleep\s*\(", call) else 1,
                             "input": terminal_input_call(call),
                             "pointer_block": pointer_block, "target": target})
        old_form = code

    # Execute one structured action at a time.  The focus check is immediately
    # before keyboard input, so a click that focuses a terminal is allowed while
    # the following type/key action is refused.  A refusal is charged by the
    # caller as one action step and no later input in the same reply is sent.
    # The wall is the screen-only branch's: without a shell, typing into a
    # terminal would be the shell reached on foot.  With both tools the screen
    # may type anywhere, as a computer-use agent can (user, 10-08); the action is
    # only recorded, so the hand tally can count it as a shell step.
    walled = not branch.permits("run_shell")
    action_records: list[dict[str, Any]] = []
    refused = False
    for item in compiled:
        if refused:
            action_records.append({"type": item["type"], "calls": item["calls"],
                                   "skipped_after_refusal": True, "cost": item["cost"]})
            continue
        surface = focused_surface_is_terminal(session, execute=execute) \
            if item["input"] or item.get("pointer_block") else None
        into_terminal = surface if surface and surface.get("terminal") else None
        if into_terminal and walled:
            refused = True
            action_records.append({"type": item["type"], "calls": item["calls"],
                                   "refused": "terminal input", "surface": surface,
                                   "cost": item["cost"]})
            continue
        if walled and item.get("pointer_block") and item.get("target"):
            target_surface = window_at_terminal(session, item["target"], execute=execute)
            if target_surface.get("terminal"):
                refused = True
                action_records.append({"type": item["type"], "calls": item["calls"],
                                       "refused": "terminal pointer input", "surface": target_surface,
                                       "cost": item["cost"]})
                continue
        results = [controller.execute_python_command(one) for one in item["calls"]]
        record = {"type": item["type"], "calls": item["calls"],
                  "results": results, "cost": item["cost"]}
        if into_terminal:
            record["into_terminal"] = into_terminal
        action_records.append(record)
    execution: dict[str, Any] = {"actions": action_records,
                                 "reply_steps": gui_actions_cost(compiled)}
    if old_form is not None:
        execution.update(code=old_form, calls=[c for item in compiled for c in item["calls"]],
                          results=[r for item in action_records for r in item.get("results", [])])
    outcome = StepOutcome(kind="refused" if refused else "executed", tool=tool,
                          execution=execution,
                          observation="screen input to a terminal was refused" if refused else None)
    if refused:
        return outcome
    if branch.permits("run_shell"):
        return outcome
    # This branch has no run_shell, so a terminal it clicked open is the same
    # path reached on foot. Record it; do not take it away.
    outcome.reached_terminal = open_terminals(session, execute=execute)
    return outcome


def main() -> int:
    for name, branch in BRANCHES.items():
        print(f"--- {name}: {branch.description}")
        print(f"    tools: {[t['name'] for t in branch.tools()]}")
        print(f"    row:   {branch.row()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
