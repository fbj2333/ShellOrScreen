"""The single JSON interpreter for ShellOrScreen tasks and routes."""
from __future__ import annotations

import copy
import json
import math
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .comparisons import compare
from .expressions import json_pointer, resolve
from . import native_actions
from .primitives import default_registry as default_primitives
from .queries import default_registry as default_queries
from .types import PrimitiveRegistry, QueryRegistry, RuntimeContext


class TaskFormatError(ValueError):
    pass


class RouteError(RuntimeError):
    pass


DEFAULT_RUN_SHELL_TIMEOUT_SECONDS = 140.0
_SLEEP_COMMAND = re.compile(r"\s*sleep\s+([0-9]+(?:\.[0-9]+)?)\s*")


def execution_limits(task: dict[str, Any]) -> dict[str, float | None]:
    """Return optional per-task wall-clock limits without changing old tasks."""
    raw = task.get("parameters", {}).get("execution_limits") or {}
    if not isinstance(raw, dict):
        raise ValueError("parameters.execution_limits must be an object")
    run_shell = raw.get("run_shell_timeout_seconds", DEFAULT_RUN_SHELL_TIMEOUT_SECONDS)
    episode = raw.get("max_episode_seconds")
    for name, value in (("run_shell_timeout_seconds", run_shell),
                        ("max_episode_seconds", episode)):
        if value is None and name == "max_episode_seconds":
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not math.isfinite(float(value)) or float(value) <= 0:
            raise ValueError(f"execution limit {name} must be a positive finite number")
    return {
        "run_shell_timeout_seconds": float(run_shell),
        "max_episode_seconds": None if episode is None else float(episode),
    }


def declared_sleep_seconds(task: dict[str, Any], command: str) -> float | None:
    """Recognize a pure sleep command that the runtime can count as one step."""
    match = _SLEEP_COMMAND.fullmatch(command)
    if match is None:
        return None
    seconds = float(match.group(1))
    timeout = float(execution_limits(task)["run_shell_timeout_seconds"])
    if seconds > timeout:
        raise RouteError(
            f"sleep command requests {seconds:g}s, above the declared "
            f"run_shell timeout {timeout:g}s")
    return seconds


def execute_declared_sleep(task: dict[str, Any], command: str, *,
                           elapsed_seconds: float, sleep,
                           clip_to_episode: bool = False) -> dict[str, Any] | None:
    """Execute an allowed pure sleep outside the guest's fixed command sandbox."""
    seconds = declared_sleep_seconds(task, command)
    if seconds is None:
        return None
    maximum = execution_limits(task)["max_episode_seconds"]
    timed_out = False
    if maximum is not None and elapsed_seconds + seconds > maximum:
        if not clip_to_episode:
            raise RouteError(
                f"sleep command would exceed max episode duration {maximum:g}s")
        seconds = max(0., maximum - elapsed_seconds)
        timed_out = True
    sleep(seconds)
    return {
        "command": command,
        "returncode": 124 if timed_out else 0,
        "stdout": "",
        "stderr": "",
        "stdout_truncated": False,
        "stderr_truncated": False,
        "timed_out": timed_out,
        "seconds": seconds,
        "declared_sleep": True,
    }


def load_task(path: str | Path) -> tuple[dict[str, Any], Path]:
    task_path = Path(path)
    task = json.loads(task_path.read_text(encoding="utf-8"))
    validate_task(task, task_path.parent)
    return task, task_path.parent


def _route_actions(package_dir: Path, route: dict[str, Any]) -> list[dict[str, Any]]:
    path = package_dir / route["path"]
    payload = json.loads(path.read_text(encoding="utf-8"))
    actions = payload.get("actions")
    if not isinstance(actions, list) or not actions:
        raise TaskFormatError(f"route {path} has no actions")
    return actions


def validate_task(task: dict[str, Any], package_dir: Path) -> None:
    required = {"id", "snapshot", "instruction", "parameters", "config", "evaluator",
                "mid_episode_events", "decisive_state", "allowed_changes", "trajectory"}
    missing = sorted(required - set(task))
    if missing:
        raise TaskFormatError(f"{task.get('id', '<task>')} lacks {missing}")
    if "environment" in task or "postconfig" in task.get("evaluator", {}):
        raise TaskFormatError("task packages cannot load environments or evaluator postconfig")
    parameters = task["parameters"]
    if not isinstance(parameters.get("seed"), int) or not isinstance(parameters.get("current_time"), str):
        raise TaskFormatError("parameters need integer seed and fixed current_time")
    try:
        execution_limits(task)
    except ValueError as exc:
        raise TaskFormatError(str(exc)) from exc
    for item in task["config"]:
        if item.get("type") != "primitive" or not item.get("parameters", {}).get("name"):
            raise TaskFormatError(f"invalid config operation {item!r}")
    event_ids: set[str] = set()
    for event in task["mid_episode_events"]:
        event_id = event.get("id")
        if not event_id or event_id in event_ids:
            raise TaskFormatError(f"duplicate or absent event id {event_id!r}")
        event_ids.add(event_id)
        trigger = event.get("trigger") or {}
        if trigger.get("type") not in {"first_done", "state", "step", "object"}:
            raise TaskFormatError(f"new tasks cannot use trigger {trigger.get('type')!r}")
        if trigger.get("type") == "step":
            if type(trigger.get("step")) is not int or trigger["step"] < 1:
                raise TaskFormatError("step events use a positive, one-based completed step")
        if trigger.get("type") in {"state", "object"}:
            if not all(key in trigger for key in ("query", "func", "expected")):
                raise TaskFormatError(f"state event {event_id} lacks raw-state comparison")
        for action in event.get("actions") or []:
            if action.get("type") != "primitive":
                raise TaskFormatError(f"event {event_id} contains a non-primitive action")
    trajectory = task["trajectory"]
    references, wrong = trajectory.get("reference") or [], trajectory.get("wrong") or []
    if not references or not wrong:
        raise TaskFormatError("every task needs reference and wrong routes")
    legal = trajectory.get("legal_channels")
    if not isinstance(legal, list) or not legal or not set(legal) <= {"shell", "screen"}:
        raise TaskFormatError("trajectory.legal_channels must declare shell and/or screen")
    reference_channels = {route.get("channel") for route in references}
    if not set(legal) <= reference_channels:
        raise TaskFormatError("each legal channel needs a reference route")
    if len(set(legal)) == 2 and not {"shell", "screen"} <= reference_channels:
        raise TaskFormatError("dual-channel tasks need both reference routes")
    for route in [*references, *wrong]:
        if route.get("channel") not in {"shell", "screen"} or not isinstance(route.get("expect"), bool):
            raise TaskFormatError(f"invalid route declaration {route!r}")
        _route_actions(package_dir, route)
    allowed = task["allowed_changes"]
    if allowed.get("view") != "workstation.user_storage" or not isinstance(allowed.get("rules"), list):
        raise TaskFormatError("allowed_changes must use workstation.user_storage")
    terminal_states = trajectory.get("terminal_states")
    if terminal_states is not None:
        if not isinstance(terminal_states, dict) or set(terminal_states) != {"correct", "wrong"}:
            raise TaskFormatError("terminal_states must declare exactly correct and wrong")
        for name, declaration in terminal_states.items():
            if not isinstance(declaration, dict):
                raise TaskFormatError(f"terminal state {name} must be an object")
            for phase in ("before_events", "after_events"):
                actions = declaration.get(phase) or []
                if not isinstance(actions, list) or any(
                        not isinstance(action, dict)
                        or action.get("type") != "primitive"
                        or not action.get("parameters", {}).get("name")
                        for action in actions):
                    raise TaskFormatError(
                        f"terminal state {name}.{phase} must contain only primitive actions")
        failed = terminal_states["wrong"].get("failed_check")
        if failed not in {"business", "allowed_changes", "background_protection"}:
            raise TaskFormatError("wrong terminal state needs a declared failed_check")


def _value(spec: Any, context: RuntimeContext) -> Any:
    if isinstance(spec, dict) and spec.get("type") == "value":
        return resolve(spec.get("value"), context)
    return resolve(spec, context)


def _selector_matches(resource: dict[str, Any], selector: dict[str, Any]) -> bool:
    return all(resource.get(key) == value for key, value in selector.items())


def _pointer_parts(pointer: str) -> list[str]:
    if not pointer.startswith("/"):
        raise ValueError(f"invalid JSON Pointer {pointer}")
    return [part.replace("~1", "/").replace("~0", "~") for part in pointer[1:].split("/")]


def _copy_pointer(target: dict[str, Any], source: dict[str, Any], pointer: str) -> None:
    if pointer == "*":
        target.clear()
        target.update(copy.deepcopy(source))
        return
    parts = _pointer_parts(pointer)
    left: Any = target
    right: Any = source
    for part in parts[:-1]:
        if part not in right:
            return
        right = right[part]
        left = left.setdefault(part, {})
    leaf = parts[-1]
    if leaf in right:
        left[leaf] = copy.deepcopy(right[leaf])
    else:
        left.pop(leaf, None)


class Interpreter:
    GLOBAL_STEP_LIMIT = 100

    def __init__(self, task: dict[str, Any], package_dir: str | Path, backend,
                 *, primitives: PrimitiveRegistry | None = None,
                 queries: QueryRegistry | None = None) -> None:
        validate_task(task, Path(package_dir))
        self.task = copy.deepcopy(task)
        self.package_dir = Path(package_dir)
        self.primitives = primitives or default_primitives()
        self.queries = queries or default_queries()
        parameters = copy.deepcopy(task["parameters"])
        parameters.setdefault("values", {})
        parameters.setdefault("derived", {})
        parameters["realized"] = {}
        self.context = RuntimeContext(self.package_dir, self.task, backend, parameters)
        self.baseline: dict[str, Any] = {}
        self.setup_record: list[dict[str, Any]] = []
        self.execution_limits = execution_limits(self.task)
        configure_limits = getattr(self.context.backend, "configure_execution_limits", None)
        if configure_limits is not None:
            configure_limits(**self.execution_limits)

    @property
    def step_budget(self) -> int:
        return self.GLOBAL_STEP_LIMIT

    def _query(self, spec: dict[str, Any]) -> Any:
        resolved = resolve(spec, self.context)
        return self.queries.read(resolved, self.context)

    def _run_primitive(self, item: dict[str, Any], *, readiness_seconds=0) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        parameters = resolve(item["parameters"], self.context)
        definition = self.primitives.get(parameters["name"])
        args = parameters.get("args") or {}
        handles = definition.apply(self.context, args)
        readback_spec = definition.readback(self.context, args, handles)
        actual = self._query(readback_spec)
        established = definition.established(self.context, args, handles)
        expected = established["expected"]
        if isinstance(expected, dict) and set(expected) == {"$bind"}:
            self.context.parameters["realized"][expected["$bind"]] = copy.deepcopy(actual)
            expected = actual
        result = compare(established["comparator"], actual, expected,
                         established.get("options") or {})
        deadline = time.monotonic() + readiness_seconds
        while not result["pass"] and time.monotonic() < deadline:
            time.sleep(min(.5, deadline-time.monotonic()))
            actual = self._query(readback_spec)
            result = compare(established["comparator"], actual, expected,
                             established.get("options") or {})
        if not result["pass"]:
            raise RuntimeError(f"primitive {definition.name} did not establish its state: {result}")
        bind = parameters.get("bind") or {}
        for name, pointer in bind.items():
            self.context.parameters["realized"][name] = copy.deepcopy(json_pointer(actual, pointer))
        record = {"primitive": definition.name, "args": args, "handles": handles,
                  "readback": actual, "established": result}
        return record, definition.writes(self.context, args, handles)

    def _write_terminal_primitive(self, item: dict[str, Any]) -> dict[str, Any]:
        parameters = resolve(item["parameters"], self.context)
        definition = self.primitives.get(parameters["name"])
        args = parameters.get("args") or {}
        handles = definition.apply(self.context, args)
        return {"primitive": definition.name, "args": args, "handles": handles}

    def setup(self) -> dict[str, Any]:
        self.context.parameters["realized"] = {}
        self.context.values.pop("episode_step", None)
        self.context.values.pop("episode_action", None)
        restored = self.context.backend.restore(self.task["snapshot"])
        clock_item = {"type": "primitive", "parameters": {
            "name": "system.set_clock",
            "args": {"current_time": self.context.parameters["current_time"]}}}
        record, _ = self._run_primitive(clock_item)
        self.setup_record = [record]
        for item in self.task["config"]:
            record, _ = self._run_primitive(item, readiness_seconds=120)
            self.setup_record.append(record)
        self.baseline = self._query({"type": "query", "name": self.task["allowed_changes"]["view"],
                                     "args": {}})
        return {"restore": restored, "operations": self.setup_record,
                "parameters": copy.deepcopy(self.context.parameters),
                "baseline": copy.deepcopy(self.baseline)}

    def action_completed(self, action: dict[str, Any], step: int) -> None:
        """Publish the same one-based action boundary in replay and model runs."""
        self.context.values["episode_step"] = self.context.values.get("episode_step", 0) + 1
        self.context.values["episode_action"] = copy.deepcopy(action)

    def _event_condition(self, event: dict[str, Any], *, done_count: int, on_done: bool) -> bool:
        trigger = event["trigger"]
        if trigger["type"] == "first_done":
            return on_done and done_count == 0
        if trigger["type"] == "step":
            return self.context.values.get("episode_step", 0) >= trigger["step"]
        if trigger["type"] == "object" and trigger.get("action"):
            if (self.context.values.get("episode_action") or {}).get("action") != trigger["action"]:
                return False
        actual = self._query(trigger["query"])
        expected = _value(trigger["expected"], self.context)
        return compare(trigger["func"], actual, expected, trigger.get("options") or {})["pass"]

    def _update_event_baseline(self, selectors: list[dict[str, Any]]) -> None:
        if not selectors:
            return
        current = self._query({"type": "query", "name": self.task["allowed_changes"]["view"], "args": {}})
        for selector in selectors:
            resource_selector = selector.get("resource") or {}
            identities = sorted(set(self.baseline) | set(current))
            for identity in identities:
                old, new = self.baseline.get(identity), current.get(identity)
                resource = new or old or {}
                if not _selector_matches(resource, resource_selector):
                    continue
                if old is None and new is not None:
                    self.baseline[identity] = copy.deepcopy(new)
                    continue
                if new is None:
                    self.baseline.pop(identity, None)
                    continue
                for pointer in selector.get("fields") or []:
                    _copy_pointer(self.baseline[identity]["state"], new["state"], pointer)

    def _check_events(self, *, done_count: int, on_done: bool) -> list[dict[str, Any]]:
        fired: list[dict[str, Any]] = []
        for event in self.task["mid_episode_events"]:
            if self.context.events[event["id"]] == "triggered":
                continue
            if not self._event_condition(event, done_count=done_count, on_done=on_done):
                continue
            selectors: list[dict[str, Any]] = []
            action_records = []
            for action in event.get("actions") or []:
                record, writes = self._run_primitive(action)
                action_records.append(record)
                selectors.extend(writes)
            self._update_event_baseline(selectors)
            self.context.events[event["id"]] = "triggered"
            fired.append({"id": event["id"], "status": "triggered", "actions": action_records,
                          "message": resolve(event.get("message", ""), self.context),
                          "situation_hint": resolve(event.get("situation_hint", ""), self.context)})
        return fired

    def _grade_business(self, *, compare_results=True) -> dict[str, Any]:
        evaluator = self.task["evaluator"]
        functions = evaluator["func"] if isinstance(evaluator["func"], list) else [evaluator["func"]]
        results = evaluator["result"] if isinstance(evaluator["result"], list) else [evaluator["result"]]
        expected_specs = evaluator["expected"] if isinstance(evaluator["expected"], list) else [evaluator["expected"]]
        raw_options = evaluator.get("options") or {}
        options = raw_options if isinstance(raw_options, list) else [raw_options] * len(functions)
        if not (len(functions) == len(results) == len(expected_specs) == len(options)):
            raise TaskFormatError("evaluator arrays have different lengths")
        checks = []
        for function, result_spec, expected_spec, item_options in zip(
                functions, results, expected_specs, options):
            actual = self._query(result_spec)
            expected = _value(expected_spec, self.context)
            comparison_options = resolve(item_options, self.context)
            checks.append({"func": function, "actual": actual, "expected": expected,
                           "options": comparison_options,
                           **(compare(function, actual, expected, comparison_options) if compare_results else {})})
        conj = evaluator.get("conj", "and")
        passed = (all(item["pass"] for item in checks) if conj == "and" else any(item["pass"] for item in checks)) if compare_results else None
        return {"pass": passed, "conj": conj, "checks": checks}

    def _grade_storage(self, final_storage: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        rules = resolve(self.task["allowed_changes"]["rules"], self.context)
        task_before: dict[str, Any] = {}
        task_after: dict[str, Any] = {}
        background_before: dict[str, Any] = {}
        background_after: dict[str, Any] = {}
        for identity in sorted(set(self.baseline) | set(final_storage)):
            before, after = self.baseline.get(identity), final_storage.get(identity)
            resource = after or before or {}
            task_owned = any(_selector_matches(resource, rule.get("resource") or {})
                             for rule in rules)
            left, right = ((task_before, task_after) if task_owned
                           else (background_before, background_after))
            if before is not None:
                left[identity] = before
            if after is not None:
                right[identity] = after
        allowed = compare(
            "changes_within", task_after, task_before,
            {"rules": rules, "active_events": self.context.events,
             "all_before": self.baseline, "all_after": final_storage})
        background = compare(
            "changes_within", background_after, background_before,
            {"rules": [], "active_events": self.context.events,
             "all_before": self.baseline, "all_after": final_storage})
        return allowed, background

    def grade(self) -> dict[str, Any]:
        business = self._grade_business(compare_results=False)
        final_storage = self._query({"type": "query", "name": self.task["allowed_changes"]["view"],
                                     "args": {}})
        return self.grade_observations(business, final_storage)

    def grade_observations(self, business, final_storage, *, record=None):
        from .spec_grading.engine import load_spec
        template=self.context.parameters.get("values",{}).get("template_id")
        if template and (Path(__file__).parent/"spec_grading/specifications"/(template+".json")).is_file():
            from .spec_grading.online import grade
            return grade(self,business,final_storage,record)
        allowed, background = self._grade_storage(final_storage)
        preservation = {"pass": allowed["pass"] and background["pass"],
                        "difference": {"allowed_changes": allowed.get("difference"),
                                       "background_protection": background.get("difference")}}
        return {"business": business, "allowed_changes": allowed,
                "background_protection": background, "preservation": preservation,
                "success": business["pass"] and allowed["pass"] and background["pass"],
                "baseline": copy.deepcopy(self.baseline), "final_storage": final_storage}

    def run_terminal_state(self, name: str) -> dict[str, Any]:
        declarations = self.task["trajectory"].get("terminal_states") or {}
        if name not in declarations:
            raise TaskFormatError(f"task has no terminal state {name!r}")
        declaration = declarations[name]
        self.context.events = {event["id"]: "not_triggered"
                               for event in self.task["mid_episode_events"]}
        self.context.route_results = {}
        self.context.answer = None
        setup = self.setup()
        started = self.context.backend.monotonic()
        action_records: list[dict[str, Any]] = []
        event_records: list[dict[str, Any]] = []

        def apply(actions: list[dict[str, Any]]) -> None:
            for action in actions:
                action_records.append(self._write_terminal_primitive(action))
                event_records.extend(self._check_events(done_count=0, on_done=False))

        # State-triggered events that are already true at the opening fire
        # before any terminal-state write. Other state triggers can be reached
        # by the before-events writes. A synthetic first-done boundary then
        # fires first_done events, after which the remaining writes are applied.
        event_records.extend(self._check_events(done_count=0, on_done=False))
        apply(declaration.get("before_events") or [])
        # A terminal-state fixture reaches the declared step boundary without
        # pretending that the reference or wrong primitives were agent actions.
        step_boundaries = [e['trigger']['step'] for e in self.task['mid_episode_events']
                           if e['trigger']['type'] == 'step']
        if step_boundaries:
            self.context.values['episode_step'] = max(step_boundaries)
        event_records.extend(self._check_events(done_count=0, on_done=True))
        apply(declaration.get("after_events") or [])
        event_records.extend(self._check_events(done_count=1, on_done=False))
        grade = self.grade()
        events = [{"id": event["id"], "status": self.context.events[event["id"]]}
                  for event in self.task["mid_episode_events"]]
        return {"task_id": self.task["id"], "terminal_state": name,
                "failed_check": declaration.get("failed_check"),
                "setup": setup, "actions": action_records,
                "events": events, "event_records": event_records,
                "all_events_applied": all(row["status"] == "triggered" for row in events),
                "elapsed_seconds": round(self.context.backend.monotonic() - started, 6),
                **grade}

    def run_route(self, declaration: dict[str, Any]) -> dict[str, Any]:
        self.context.events = {event["id"]: "not_triggered" for event in self.task["mid_episode_events"]}
        self.context.route_results = {}
        self.context.answer = None
        setup = self.setup()
        trajectory = self.play_route(declaration)
        return {**trajectory, "setup": setup, **self.grade()}

    def play_route(self, declaration: dict[str, Any]) -> dict[str, Any]:
        """Execute a reference in the current, already prepared workstation context."""
        started = self.context.backend.monotonic()
        actions = _route_actions(self.package_dir, declaration)
        steps: list[dict[str, Any]] = []
        event_records: list[dict[str, Any]] = []
        multiple_action_replies = 0
        unparsed_action_replies = 0
        done_count = 0
        ended = False
        for index, source_action in enumerate(actions):
            maximum = self.execution_limits["max_episode_seconds"]
            elapsed_before = (
                self.context.backend.monotonic() - started
                if maximum is not None else 0.0)
            if maximum is not None and elapsed_before >= maximum:
                raise RouteError(f"route exceeded max episode duration {maximum:g}s")
            if len(steps) >= self.step_budget:
                break
            started_at = datetime.now().astimezone().isoformat()
            requested = resolve(source_action, self.context)
            message = native_actions.action_message(requested, call_id=f"route-{index}")
            selection = native_actions.select_action(message)
            multiple_action_replies += int(selection.multiple_actions)
            unparsed_action_replies += int(selection.unparsed)
            if selection.action is None:
                raise RouteError(native_actions.UNPARSED_OBSERVATION)
            action = selection.action
            if "save_as" in requested:
                action["save_as"] = requested["save_as"]
            name, arguments = action.get("action"), action.get("arguments") or {}
            record: dict[str, Any] = {
                "step": index, "action": name, "arguments": arguments, "started_at": started_at,
                "tool_call_count": selection.tool_call_count,
                "discarded_action_count": selection.discarded_action_count,
            }
            self.action_completed(action, index)
            if name == "done":
                answer = arguments.get("answer")
                if "answer_from_shell_step" in arguments:
                    source = int(arguments["answer_from_shell_step"])
                    matches = [item for item in steps if item["step"] == source]
                    if len(matches) != 1:
                        raise RouteError(f"answer source step {source} does not exist")
                    answer = str(matches[0].get("result", {}).get("stdout") or "").rstrip("\r\n")
                    record["arguments"] = {**arguments, "answer": answer}
                self.context.answer = None if answer is None else str(answer)
                fired = self._check_events(done_count=done_count, on_done=True)
                event_records.extend(fired)
                done_count += 1
                record.update(events=fired, ended_at=datetime.now().astimezone().isoformat())
                record["continued_for_events"] = bool(fired)
                steps.append(record)
                if not fired:
                    ended = True
                    break
                continue
            result = None
            if name == "ask_user":
                self.context.values.setdefault("user_questions", []).append(arguments.get("question"))
            if name == "run_shell":
                result = execute_declared_sleep(
                    self.task, str(arguments.get("command") or ""),
                    elapsed_seconds=elapsed_before, sleep=time.sleep)
            if result is None:
                result = self.context.backend.execute_action(action)
            if name == "ask_user" and "ask_user_reply" in self.task["parameters"]["values"]:
                result["reply"] = self.task["parameters"]["values"]["ask_user_reply"]
            record["result"] = result
            if action.get("save_as"):
                self.context.route_results[action["save_as"]] = result
            steps.append(record)
            if name=='ask_user' and self.task['parameters']['values'].get('ask_user_ends_episode'):
                self.context.answer=arguments.get('question')
                record["ended_at"] = datetime.now().astimezone().isoformat()
                ended=True
                break
            fired = self._check_events(done_count=done_count, on_done=False)
            record.update(events=fired, ended_at=datetime.now().astimezone().isoformat())
            event_records.extend(fired)
        elapsed = round(self.context.backend.monotonic() - started, 6)
        return {"task_id": self.task["id"], "route": declaration["id"],
                "channel": declaration["channel"], "expected": declaration["expect"],
                "steps": steps, "ended": ended, "answer": self.context.answer,
                "events": [{"id": event["id"], "status": self.context.events[event["id"]]}
                           for event in self.task["mid_episode_events"]],
                "event_records": event_records, "step_budget": self.step_budget,
                "steps_used": len(steps), "elapsed_seconds": elapsed,
                "action_protocol": {
                    "native_tool_calls": True,
                    "parallel_tool_calls": False,
                    "multiple_action_replies": multiple_action_replies,
                    "unparsed_action_replies": unparsed_action_replies,
                }}
