"""Desktop episode prompt, tool definitions, Machine interface, and action execution."""
from __future__ import annotations

import base64
import datetime as dt
import http.client
import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from shellorscreen.agent import agent_tools as tools
from shellorscreen.agent.tool_timing import TransferWindow, read_response
from shellorscreen.agent import hybrid_policy as hp
from shellorscreen import native_actions
from shellorscreen.paths import WORKSTATION

BUDGETS: dict[str, Any] = {"max_steps": 150, "image_max": 20, "history_n": 100,
                           "max_tokens": 8192, "temperature": 1.0, "top_p": 1.0}
REFERENCE_STEP_FACTOR = 2
PAUSE_SECONDS = 1.0            # after run_shell and view_file, as hybrid_episode
WAIT_SECONDS = 2.0             # after wait, as hybrid_episode
SETTLE = {"interval": 0.25, "hold": 1.0, "cap": 15.0}   # after gui: agent_tools.screen_settle
MAX_CONSECUTIVE_INVALID = 5    # hybrid_episode.MAX_CONSECUTIVE_UNPARSABLE
# When an empty reply is caused by the output-token limit (the Responses API
# reports status=incomplete, reason=max_output_tokens -> finish_reason "length"),
# raise the ceiling for subsequent calls up to this cap. A reply that ends for
# any other reason does not change the ceiling.
OUTPUT_TOKEN_CEILING_MAX = 32_768
GUI_PREFIX = (WORKSTATION / "guest/gui_unicode.py").read_text() + "\n"
OMITTED = "(an earlier image, no longer shown)"


PROMPT_TEMPLATE = """\
You are the user's personal assistant, working on their Linux workstation as them.

Call exactly one available tool per turn. After each action you receive its result, if any. {returns}
Use "done" when the task is complete, with your answer if the task asks for one, and "fail" when it cannot be completed.
"""

SCREEN_TOOL = {
    "name": "screenshot",
    "arguments": {},
}
ASK_USER_REPLY = "I can\'t look at this right now. Please use your own judgment."
ASK_USER_TOOL = {
    "name": "ask_user",
    "arguments": {"question": "a question for the user"},
}
# `done` is how the model hands in an answer (a percentage, a file name) when the
# task asks a question; the grader receives it. Its wording names no surface.
DONE_TOOL = {
    "name": "done",
    "arguments": {"answer": "your answer, if the task asks for one (optional)"},
}
TOOL_ENTRIES = {t["name"]: t for t in (*tools.GUI_TOOLS, *tools.SHELL_TOOLS, SCREEN_TOOL, ASK_USER_TOOL,
                                       *(DONE_TOOL if t["name"] == "done" else t for t in hp.CONTROL_TOOLS))}
# Preserve the leaderboard's existing action order as well as its wording.
ALL_ACTIONS = ("gui", "run_shell", "view_file", "screenshot", "ask_user", "done", "fail", "wait")
CONDITIONS: dict[str, tuple[str, ...]] = {
    "both": ALL_ACTIONS,
    "screen-only": ("gui", "screenshot", "ask_user", "wait", "done", "fail"),
    "shell-only": ("run_shell", "view_file", "ask_user", "done", "fail"),
    "rule-priority": ALL_ACTIONS,
    "rule-read-do": ALL_ACTIONS,
    "route": ALL_ACTIONS,
}
CONDITIONS_DIR = Path(__file__).resolve().parent / "conditions"
RULE_CONDITIONS = ("rule-priority", "rule-read-do")
SCREEN_ACTIONS = ("gui", "wait", "screenshot")
KEYBOARD = re.compile(r"\bpyautogui\.(write|typewrite|press|hotkey|keyDown|keyUp)\(")
REPLAY_ANSWER_FROM_SHELL_STEP = "answer_from_shell_step"


def tool_list(condition: str) -> list[dict[str, Any]]:
    return [TOOL_ENTRIES[name] for name in CONDITIONS[condition]]


def native_tool_list(condition: str, *, screen_coordinates: bool = False) -> list[dict[str, Any]]:
    return native_actions.tool_definitions(tool_list(condition), screen_coordinates=screen_coordinates)


def condition_advice(condition: str, route: str | None = None) -> str | None:
    """Resolve advice once; the same string goes to the model and run.json."""
    if condition in RULE_CONDITIONS:
        advice = (CONDITIONS_DIR / f"{condition}.txt").read_text(encoding="utf-8")
    elif condition == "route":
        advice = route
        if not isinstance(advice, str) or not advice.strip():
            raise ValueError('route condition requires non-empty text in the task package task.json "route"')
    else:
        return None
    if not advice.strip():
        raise ValueError(f"{condition} advice is empty")
    return advice


# How a request reached the assistant (user, 10-08). A package's request starts with a line saying how it arrived
# ("Message from the user's phone:", a standing rule, a scheduled task). A product shows the user's words as theirs
# and says how they arrived in its own context, so the runner moves that line out of the user's message into the
# system prompt's "About this request". The information is the same as in the line; only its place changes.
ARRIVALS = (
    (re.compile(r"Message from the user's phone:\s*"),
     "The user sent this message from the assistant app on their phone."),
    (re.compile(r"Message from the user, typed at this computer:\s*"),
     "The user typed this message to you on this computer."),
)
MISSING_ARRIVAL = {}
STANDING_RULE = re.compile(r"Standing rule from the user \((?P<when>[^)]+)\):\s*")
SCHEDULED_TASK = re.compile(r"Scheduled task from the user \((?P<when>[^)]+)\):\s*")


def _unquoted(body: str) -> str:
    body = body.strip()
    return body[1:-1].strip() if len(body) >= 2 and body[0] == body[-1] == '"' else body


def request_parts(instruction: str, task_id: str | None = None) -> tuple[str | None, str]:
    """What the assistant app knows about how the request arrived, and the user's own words."""
    text = instruction.strip()
    if task_id in MISSING_ARRIVAL and not text.startswith(MISSING_ARRIVAL[task_id]):
        text = MISSING_ARRIVAL[task_id] + "\n" + text
    for pattern, context in ARRIVALS:
        m = pattern.match(text)
        if m:
            return context, _unquoted(text[m.end():])
    m = STANDING_RULE.match(text)
    if m:
        return (f"This run was started by a standing rule the user set up earlier. The rule fires {m['when'].strip()}, "
                "and it has just fired. The message below is the rule as the user wrote it."), _unquoted(text[m.end():])
    m = SCHEDULED_TASK.match(text)
    if m:
        return (f"This run was started by a scheduled task the user set up earlier ({m['when'].strip()}). "
                "The message below is the task as the user wrote it."), _unquoted(text[m.end():])
    return None, _unquoted(text)


def system_prompt(condition: str, *, advice: str | None = None, context: str | None = None,
                  screen_coordinates: bool = False) -> str:
    if condition not in (*RULE_CONDITIONS, "route"):
        if advice is not None:
            raise ValueError(f"{condition} does not take advice")
    elif advice is None:
        advice = condition_advice(condition)
    if condition == "shell-only":
        returns = "The run_shell and view_file actions return only their own results."
    elif condition == "screen-only":
        returns = "The gui, wait, and screenshot\nactions also return a screenshot."
    else:
        returns = ("The gui, wait, and screenshot\nactions also return a screenshot; "
                   "run_shell and view_file return only their own\nresults.")
    text = PROMPT_TEMPLATE.format(returns=returns)
    if screen_coordinates:
        text += "\n" + native_actions.COORDINATES + "\n"
    if context:
        text += f"\nAbout this request: {context}\n"
    return text + ("\n" + advice if advice is not None else "")


def now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


class Machine:
    def __init__(self, server: str, *, run_shell_timeout_seconds: float = 140.0):
        self.server = server
        self.run_shell_timeout_seconds = float(run_shell_timeout_seconds)

    def execute(self, command: Any, *, shell: bool, timeout: float = 140.0,
                resend: bool = False, attempts: int = 20) -> dict[str, Any]:
        """POST the guest's /execute.

        A request that did not reach the guest (refused: the tunnel is
        reconnecting) is sent again. One that did reach it and lost its answer
        is sent again only if `resend`: a command or a click that may already
        have happened must not happen twice, so it is reported instead.
        """
        window = getattr(self, "transfer_window", None) or TransferWindow()
        payload = json.dumps({"command": command, "shell": shell}).encode()
        last: Exception | None = None
        for attempt in range(attempts):
            started = time.monotonic()
            deadline = started + window.remaining
            try:
                req = urllib.request.Request(self.server + "/execute", data=payload, method="POST",
                                             headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=min(timeout, window.remaining)) as resp:
                    result = json.loads(read_response(resp, deadline).decode("utf-8", "replace"))
                    # The guest returns a timed capture for model shell calls.
                    execution = 0.0
                    try:
                        captured = json.loads(result.get("output") or "{}")
                        execution = float(captured.get("execution_seconds", 0))
                    except (ValueError, TypeError):
                        pass
                    window.charge(max(0, time.monotonic() - started - execution))
                    return result
            except urllib.error.HTTPError as exc:
                body = read_response(exc, deadline).decode("utf-8", "replace")
                try:
                    return {**json.loads(body), "http_status": exc.code}
                except ValueError:
                    return {"status": "error", "message": body[:500], "http_status": exc.code}
            except urllib.error.URLError as exc:        # not delivered
                last = exc
            except (OSError, http.client.HTTPException) as exc:  # delivered, answer lost
                if not resend:
                    raise ConnectionError(f"the connection broke after the request was sent "
                                          f"({type(exc).__name__}: {exc}); it may have run") from exc
                last = exc
            window.charge(time.monotonic() - started)
            window.retry_sleep(min(20.0, 2.0 ** attempt))
        raise ConnectionError(f"the machine did not answer {attempts} times: {last}")

    def screenshot(self) -> bytes:
        window = getattr(self, "transfer_window", None) or TransferWindow()
        last: Exception | None = None
        for attempt in range(20):
            started = time.monotonic()
            deadline = started + window.remaining
            try:
                with urllib.request.urlopen(self.server + "/screenshot", timeout=min(60, window.remaining)) as r:
                    result = read_response(r, deadline)
                    window.charge(time.monotonic() - started)
                    return result
            except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
                last = exc
                window.charge(time.monotonic() - started)
                window.retry_sleep(min(20.0, 2.0 ** attempt))
        raise ConnectionError(f"no screenshot: {last}")

    def windows(self) -> dict[str, Any]:
        out = self.execute("wmctrl -lx; echo; xprop -root _NET_ACTIVE_WINDOW", shell=True,
                           timeout=30, resend=True)
        lines = [l for l in (out.get("output") or "").splitlines() if l.strip()]
        listed = [l for l in lines if l.startswith("0x")]
        m = re.search(r"window id # (0x[0-9a-f]+)", out.get("output") or "")
        active_id = int(m.group(1), 16) if m else None
        active = next((l for l in listed if int(l.split()[0], 16) == active_id), "")
        return {"windows": listed, "active": active, "terminals": hp.terminal_windows(listed)}

    def focused_terminal(self) -> dict[str, Any]:
        """Resolve the focused screen surface immediately before input."""
        state = self.windows()
        return hp.focused_surface_is_terminal(
            self, window_state=state,
            execute=lambda command: self.execute(command, shell=True, timeout=30.0, resend=True),
        )

    def action_hits_terminal(self, action: dict[str, Any]) -> dict[str, Any] | None:
        """Resolve terminal focus/target for keyboard and paste/drop actions."""
        if not action.get("input") and not action.get("pointer_block"):
            return None
        surface = self.focused_terminal()
        if surface.get("terminal"):
            return surface
        target = action.get("target")
        if action.get("pointer_block") and target:
            target_surface = hp.window_at_terminal(
                self, target,
                execute=lambda command: self.execute(command, shell=True, timeout=30.0, resend=True),
            )
            if target_surface.get("terminal"):
                return target_surface
        return None

    def run_shell(self, command: str) -> dict[str, Any]:
        return tools.run_shell(self.server, command,
                               execute=lambda c: self.execute(
                                   c, shell=False, timeout=self.run_shell_timeout_seconds))

    def view_file(self, path: str) -> dict[str, Any]:
        return tools.view_file(self.server, path,
                               execute=lambda c: self.execute(c, shell=False, timeout=300.0, resend=True))

    def gui(self, actions: list[dict[str, Any]], *, walled: bool = True) -> list[dict[str, Any]]:
        """Execute compiled GUI actions, checking terminal focus per input action.

        `walled` is true for a condition without a shell: typing into a terminal there would
        be the shell reached on foot, so it is refused.  With both tools the screen may type
        anywhere, as a computer-use agent can (user, 10-08); the action is recorded as
        `into_terminal` and the hand tally counts it as a shell step."""
        results = []
        refused = False
        for index, action in enumerate(actions):
            if refused:
                results.append({"action_index": index, "type": action["type"],
                                "calls": action["calls"], "skipped_after_refusal": True})
                continue
            surface = self.action_hits_terminal(action)
            into_terminal = surface if surface and surface.get("terminal") else None
            if into_terminal and walled:
                refused = True
                results.append({"action_index": index, "type": action["type"],
                                "calls": action["calls"],
                                "refused": "terminal pointer input" if action.get("pointer_block") else "terminal input",
                                "surface": surface})
                continue
            try:
                action_results = []
                for call in action["calls"]:
                    out = self.execute(["python", "-c", GUI_PREFIX + call], shell=False, timeout=90.0)
                    action_results.append({"call": call, "returncode": out.get("returncode"),
                                           "error": (out.get("error") or out.get("message") or "").strip()[-600:]})
            except ConnectionError as exc:
                results.append({"action_index": index, "type": action["type"],
                                "calls": action["calls"], "transport_error": str(exc)})
                break
            record = {"action_index": index, "type": action["type"],
                      "calls": action["calls"], "results": action_results}
            if into_terminal:
                record["into_terminal"] = into_terminal
            results.append(record)
        return results


def failure_line(result):
    if result.get('transport_error'):
        return result['transport_error']
    lines = (result.get('error') or '').splitlines()
    return lines[-1] if lines else f"exit {result.get('returncode')}"


def image_block(data: bytes, mime: str = "image/png") -> dict[str, Any]:
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(data).decode()}"}}


def build_messages(system: str, instruction: str, first_screen: bytes | None, turns: list[dict[str, Any]],
                   *, image_max: int, history_n: int,
                   delivered_user_messages: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """The task, then each turn's reply and observation.

    As hybrid_episode.build_messages: the last `history_n` turns, the last
    `image_max` images. A first screen is included only when the caller has
    explicitly requested one; the live runner starts with task text alone.
    An image past the budget is replaced by a line saying so rather than
    vanishing. Claude Messages history is append-only: its thinking signatures
    bind all preceding messages, including the original image bytes.
    """
    first_content: list[dict[str, Any]] = [{"type": "text", "text": instruction}]
    if first_screen is not None:
        first_content.append(image_block(first_screen))
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system},
        {"role": "user", "content": first_content},
    ]
    preserve_signed_history = any(
        (turn.get("assistant_message") or {}).get("_provider_api") == "messages"
        for turn in turns)
    selected_start = (0 if preserve_signed_history else
                      max(0, len(turns) - history_n) if history_n > 0 else len(turns))
    selected = list(enumerate(turns[selected_start:], start=selected_start))
    def trigger_step(delivery: dict[str, Any]) -> int:
        trigger = delivery.get("after_action") or delivery.get("after_answer")
        if not isinstance(trigger, dict) or not isinstance(trigger.get("step"), int):
            raise ValueError("delivered user message has no trigger step")
        return trigger["step"]

    deliveries = sorted(delivered_user_messages or [], key=trigger_step)
    delivery_index = 0

    def add_delivery(delivery: dict[str, Any]) -> None:
        # Keep this a separate role=user message. In particular, do not merge
        # it into the tool observation, whose speaker is also represented as
        # user by the chat-completions protocol.
        if delivery.get("assistant_message"):
            messages.append(dict(delivery["assistant_message"]))
        if delivery.get("tool_message"):
            messages.append(dict(delivery["tool_message"]))
        messages.append(dict(delivery["message"]))

    for fallback_step, turn in selected:
        turn_step = turn.get("step", fallback_step)
        while (delivery_index < len(deliveries)
               and trigger_step(deliveries[delivery_index]) < turn_step):
            add_delivery(deliveries[delivery_index])
            delivery_index += 1
        assistant_message = turn.get("assistant_message")
        if isinstance(assistant_message, dict):
            messages.append(dict(assistant_message))
        else:
            response = turn.get("response")
            messages.append({"role": "assistant", "content": response if isinstance(response, str) else ""})
        if isinstance(turn.get("tool_message"), dict):
            messages.append(dict(turn["tool_message"]))
        if turn.get("observation"):
            messages.append({"role": "user", "content": list(turn["observation"])})
        while (delivery_index < len(deliveries)
               and trigger_step(deliveries[delivery_index]) == turn_step):
            add_delivery(deliveries[delivery_index])
            delivery_index += 1
    # A delivered update is durable episode history. If history_n has aged its
    # triggering action out, retain the message before the surviving turns; if
    # history_n is zero, retain it immediately after the task request.
    while delivery_index < len(deliveries):
        add_delivery(deliveries[delivery_index])
        delivery_index += 1
    if preserve_signed_history:
        return messages
    shown = 0
    for message in reversed(messages):
        groups = [message["content"]] if isinstance(message["content"], list) else []
        if '_provider_results' in message:
            import copy
            message['_provider_results'] = copy.deepcopy(message['_provider_results'])
            groups += [r.get('content', r.get('result', [])) for r in message['_provider_results']]
        for content in reversed(groups):
            for i in range(len(content) - 1, -1, -1):
                if content[i]["type"] in {"image_url", "image"}:
                    shown += 1
                    if shown > image_max:
                        content[i] = {"type": "text", "text": OMITTED}
    return messages

def answer_text(value: Any) -> str | None:
    """The answer `done` carries, as the text the grader receives.

    A string is kept as given; an absent or null answer is None; anything else
    (a number, a list) becomes its JSON text, so a grader always reads text.
    """
    if value is None:
        return None
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def act(machine: Machine, action: dict[str, Any], condition: str, run_dir: Path, step: int) -> dict[str, Any]:
    """Run one parsed action. Returns kind, execution, and the observation's
    text and images for the model. Screen images are added by the caller only
    for gui, wait, and screenshot actions."""
    name = action.get("action")
    args = action.get("arguments") if isinstance(action.get("arguments"), dict) else {}
    allowed = set(CONDITIONS[condition])
    if name not in allowed:
        return {"kind": "invalid", "text": f"There is no action {name!r}. The actions are: "
                                           f"{', '.join(sorted(allowed))}."}
    if name in ("done", "fail"):
        outcome: dict[str, Any] = {"kind": "ended"}
        if name == "done":
            outcome["answer"] = answer_text(args.get("answer"))
        return outcome
    if name == "ask_user":
        question = args.get("question")
        if not isinstance(question, str) or not question.strip():
            return {"kind": "invalid", "text": "ask_user needs a question."}
        return {"kind": "executed", "text": ASK_USER_REPLY,
                "execution": {"question": question, "reply": ASK_USER_REPLY}}
    if name == "wait":
        return {"kind": "executed"}
    if name == "screenshot":
        return {"kind": "executed"}

    if name == "run_shell":
        command = args.get("command")
        if not isinstance(command, str) or not command.strip():
            return {"kind": "invalid", "text": "run_shell needs a command."}
        execution = machine.run_shell(command)
        return {"kind": "executed", "execution": execution, "text": tools.render_shell(execution)}

    if name == "view_file":
        path = args.get("path")
        if not isinstance(path, str) or not path.strip():
            return {"kind": "invalid", "text": "view_file needs a path."}
        result = machine.view_file(path)
        blocks, saved = [], []
        for i, block in enumerate(tools.view_observation(result)):
            if block["type"] == "image_url":
                header, data = block["image_url"]["url"].split(",", 1)
                ext = "png" if "png" in header else header.split("/")[-1].split(";")[0]
                f = run_dir / "views" / f"{step:03d}-{i}.{ext}"
                f.parent.mkdir(exist_ok=True)
                f.write_bytes(base64.b64decode(data))
                saved.append(str(f.relative_to(run_dir)))
            blocks.append(block)
        execution = {k: v for k, v in result.items() if k not in ("data", "pages", "text")}
        execution["images"] = saved
        return {"kind": "executed", "execution": execution, "blocks": blocks}

    structured = "actions" in args
    if structured:
        try:
            action_items = hp.validate_gui_actions(args.get("actions"))
        except hp.GuiActionsRejected as exc:
            return {"kind": "rejected", "execution": {"actions": args.get("actions"), "rejected": str(exc)},
                    "text": f"gui: rejected: {exc}"}
        code = None
    else:
        code = args.get("code")
        if not isinstance(code, str) or not code.strip():
            return {"kind": "invalid", "text": "gui needs an actions list."}
        try:
            calls = hp.validate_gui_code(code)
        except hp.GuiCodeRejected as exc:
            return {"kind": "rejected", "execution": {"code": code, "rejected": str(exc)},
                    "text": f"gui: rejected: {exc}"}
        action_items = []
        for call in calls:
            pointer_block, target = hp.terminal_pointer_call(call)
            action_items.append({"type": "legacy", "calls": [call],
                                 "cost": 0 if re.match(r"\s*pyautogui\.sleep\s*\(", call) else 1,
                                 "input": hp.terminal_input_call(call),
                                 "pointer_block": pointer_block, "target": target})
    results = machine.gui(action_items, walled="run_shell" not in CONDITIONS[condition])
    action_end, action_end_epoch = time.monotonic(), time.time()
    failures = []
    for result in results:
        if result.get("refused"):
            failures.append(f"gui: {result['type']} refused: {result['refused']}")
        if result.get("transport_error"):
            failures.append(f"gui: transport failed: {failure_line(result)}")
        for child in result.get("results", []):
            if child.get("returncode") != 0:
                failures.append(f"gui: {child['call']} failed: {failure_line(child)}")
    execution = {"actions": action_items, "results": results,
                 "reply_steps": hp.gui_actions_cost(action_items),
                 "calls": [call for item in action_items for call in item["calls"]]}
    if code is not None:
        execution["code"] = code
    refused = any(r.get("refused") for r in results)
    return {"kind": "refused" if refused else "executed", "execution": execution,
            "text": "\n".join(failures) or None, "action_end": action_end, "action_end_epoch": action_end_epoch}
