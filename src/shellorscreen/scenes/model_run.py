"""Run one generated catalogue instance with a declared model profile."""
from __future__ import annotations

import ast
import contextlib
import json
from pathlib import Path
import time
from typing import Any

from shellorscreen.paths import ROOT, WORKSTATION

from shellorscreen.agent import episode  # noqa: E402
from shellorscreen.agent.gateway import limited_chat, empty_completion_response, GatewayTransportExhausted, GatewayRequestRejected, GatewayEpisodeDeadline  # noqa: E402

from .. import native_actions  # noqa: E402
from ..provider_refusal import ModelRefusal, mark_failed  # noqa: E402
from ..screen_protocol import VERSION, prepare_screen  # noqa: E402
from ..interpreter import (  # noqa: E402
    execute_declared_sleep,
    execution_limits,
    load_task,
)
from .acceptance import CatalogueOSWorldBackend  # noqa: E402
from .action_time import ActionBudget, ActionTimeExhausted
from shellorscreen.agent.tool_timing import TransferWindow, measure
from .extensions import CatalogueInterpreter, catalogue_registries  # noqa: E402
SCREEN_TOOLS = {"gui", "wait", "screenshot"}
MAX_INVALID = 5


class ModelEnvironmentFault(RuntimeError):
    """A VM or API transport failure invalidates the model attempt."""


def requested_gui_seconds(command):
    if not (isinstance(command, (list, tuple)) and len(command) == 3
            and command[1] == '-c' and isinstance(command[2], str)
            and command[2].startswith(episode.GUI_PREFIX)):
        return 0
    call = ast.parse(command[2][len(episode.GUI_PREFIX):], mode='eval').body
    args = [ast.literal_eval(value) for value in call.args]
    kwargs = {item.arg: ast.literal_eval(item.value) for item in call.keywords}
    name = call.func.attr
    if name == 'sleep':
        return float(args[0])
    duration = kwargs.get('duration', args[2] if name in {'moveTo', 'dragTo', 'moveRel', 'dragRel'} and len(args) > 2 else 0)
    interval = kwargs.get('interval', 0)
    count = len(args[0]) if name in {'write', 'typewrite'} and args else (
        2 * len(args) if name == 'hotkey' else kwargs.get('clicks', kwargs.get('presses', 1)))
    if name == 'doubleClick':
        count = 2
    return float(duration) + float(interval) * count


def execute_gui_wait(command, deadline=None):
    if not (isinstance(command,(list,tuple)) and len(command)==3 and command[1]=='-c'
            and isinstance(command[2],str) and command[2].startswith(episode.GUI_PREFIX+'pyautogui.sleep(')):
        return None
    requested=requested_gui_seconds(command)
    seconds=requested if deadline is None else min(requested,max(0,deadline-time.monotonic()))
    time.sleep(seconds)
    return {'status':'success','output':'','error':'','returncode':124 if seconds<requested else 0,
            'timed_out':seconds<requested,'seconds':seconds}


class CatalogueMachine(episode.Machine):
    """Expose the user's laptop display when a task also has a projector."""

    def __init__(self, *args, desktop_viewport=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.desktop_viewport = desktop_viewport
        self.tool_timings = []

    def begin_tool(self):
        self.tool_timings = []
        self.transfer_window = TransferWindow()

    def end_tool(self):
        self.transfer_window = None

    def guest_execute(self, command, *, shell, timeout, attempts):
        return super().execute(command, shell=shell, timeout=timeout, resend=False, attempts=attempts)

    def execute(self, command, *, shell, timeout=140.0, resend=False, attempts=20):
        budget = getattr(self, 'action_budget', None)
        deadline = getattr(self, 'episode_deadline', None)
        if budget is not None:
            budget.check()
            remaining_deadline = time.monotonic() + budget.remaining
            deadline = min(deadline, remaining_deadline) if deadline is not None else remaining_deadline
        waited = execute_gui_wait(command, deadline)
        if waited is not None:
            if budget is not None: budget.add(waited['seconds'])
            return waited
        timeout = max(timeout, requested_gui_seconds(command) + 60)
        try:
            started = time.monotonic()
            result = self.guest_execute(command, shell=shell, timeout=timeout, attempts=attempts)
            self.tool_timings.append({'operation':'execute', 'vm_execution_roundtrip_seconds':time.monotonic()-started})
            if budget is not None: budget.check()
            return result
        except ConnectionError as error:
            raise ModelEnvironmentFault(f'VM execute transport failed: {error}') from error

    def run_shell(self, command):
        budget = getattr(self, 'action_budget', None)
        if budget is not None: budget.check()
        result = episode.tools.run_shell(self.server, command,
            budget_seconds=budget.remaining if budget is not None else None,
            execute=lambda c: self.execute(c, shell=False, timeout=self.run_shell_timeout_seconds))
        if budget is not None:
            if result.get('execution_seconds') is None:
                raise ModelEnvironmentFault('shell command returned no guest execution timing')
            self.tool_timings.append({'operation':'run_shell','execution_seconds':result['execution_seconds'],
                                      'transport_and_dispatch_seconds':max(0,result['seconds']-result['execution_seconds'])})
            budget.add(result['execution_seconds'])
        return result

    def screenshot(self):
        try:
            started = time.monotonic()
            raw = super().screenshot()
            self.tool_timings.append({'operation':'screenshot', 'screenshot_service_seconds':time.monotonic()-started})
        except ConnectionError as error:
            raise ModelEnvironmentFault(f'VM screenshot transport failed: {type(error).__name__}: {error}') from error
        if self.desktop_viewport is None:
            return raw
        import io
        from PIL import Image
        x, y, width, height = self.desktop_viewport
        out = io.BytesIO()
        Image.open(io.BytesIO(raw)).crop((x, y, x + width, y + height)).save(out, format="PNG")
        return out.getvalue()


def condition_advice(task: dict[str, Any], condition: str) -> str | None:
    if condition == "free":
        return None
    if condition == "informed" and task["parameters"].get("derived", {}).get("mid_episode_situation"):
        return None
    key = "situation_hint" if condition == "informed" else "selection_hint"
    try:
        return task["parameters"]["derived"][key]
    except KeyError as exc:
        raise ValueError(f"task has no {key} for condition {condition}") from exc


def declared_sleep_outcome(task: dict[str, Any], command: str, *,
                           elapsed_seconds: float, sleep) -> dict[str, Any] | None:
    execution = execute_declared_sleep(
        task, command, elapsed_seconds=elapsed_seconds, sleep=sleep,
        clip_to_episode=True)
    if execution is None:
        return None
    return {
        "kind": "executed",
        "execution": execution,
        "text": episode.tools.render_shell(execution),
    }


def _write(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


@contextlib.contextmanager
def capture_terminal_storage(interpreter, run_dir, state, record):
    """Capture an invalid episode's last state before its lease cleans up."""
    try:
        yield
    finally:
        if state.get('setup_completed') and not state.get('final_saved'):
            try:
                if hasattr(interpreter, 'capture_terminal_storage'):
                    interpreter.capture_terminal_storage()
                else:
                    _write(run_dir/'baseline.json', interpreter.baseline)
                    final = interpreter._query({'type':'query', 'name':interpreter.task['allowed_changes']['view'], 'args':{}})
                    _write(run_dir/'final_storage.json', final)
            except Exception as error:
                record['terminal_storage_error'] = f'{type(error).__name__}: {error}'


def empty_gateway_response(response: dict[str, Any]) -> bool:
    """Recognize the gateway's observed zero-output, zero-metadata reply."""
    return empty_completion_response(response)


def material_action_snapshot(interpreter, template_id):
    """Controller-only evidence for the requested K23/K72 delivery timelines."""
    if template_id not in {"K23", "K72"}:
        return None
    if hasattr(interpreter, 'material_snapshot'):
        return interpreter.material_snapshot()
    from .material_delivery import material_state
    return {"at": episode.now(), "material": material_state(interpreter.context)}


def _event_delivery(event: dict[str, Any], step: int, condition: str = "free") -> dict[str, Any] | None:
    content = event.get("message") or ""
    if condition == "informed" and event.get("situation_hint"):
        content = "\n\n".join(x for x in (content, event["situation_hint"]) if x)
    if not isinstance(content, str) or not content:
        return None
    return {
        "id": event["id"], "content": content,
        "message": {"role": "user", "content": content},
        "after_action": {"step": step},
    }


def _view_blocks(result: dict[str, Any], run_dir: Path, step: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    blocks, saved = [], []
    for index, block in enumerate(episode.tools.view_observation(result)):
        if block["type"] == "image_url":
            import base64
            header, data = block["image_url"]["url"].split(",", 1)
            extension = "png" if "png" in header else header.split("/")[-1].split(";")[0]
            target = run_dir / "views" / f"{step:03d}-{index}.{extension}"
            target.parent.mkdir(exist_ok=True)
            target.write_bytes(base64.b64decode(data))
            saved.append(str(target.relative_to(run_dir)))
        blocks.append(block)
    execution = {key: value for key, value in result.items()
                 if key not in {"data", "pages", "text"}}
    execution["images"] = saved
    return blocks, execution


def _compact_setup(setup: dict[str, Any]) -> dict[str, Any]:
    return {
        "restore": setup.get("restore"),
        "operations": [{"primitive": row["primitive"],
                        "established": row["established"]["pass"]}
                       for row in setup.get("operations") or []],
    }


def run(task_path: Path, *, condition: str, slot: int, run_dir: Path,
        facility_root: Path = WORKSTATION, pool: str = "http://127.0.0.1:15400", server_base: int = 15500,
        credential: Path | None = None, budget_root: Path | None = None,
        model_alias: str | None = None, profile, environment=None) -> dict[str, Any]:
    model_alias = model_alias or profile['alias']
    task, package_dir = load_task(task_path)
    limits = execution_limits(task)
    limits["max_action_seconds"] = json.loads((ROOT / "benchmark/action-time-policy.json").read_text())["max_action_seconds"]
    timed_gateway_policy = (limits['max_episode_seconds'] == 900
                            and profile.get('timed_gateway_retry_policy') == 'invalidate_deadline')
    run_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
    (run_dir / "screens").mkdir()
    values = task["parameters"]["values"]
    advice = condition_advice(task, condition)
    screen_coordinates = profile.get('screen_coordinates', True)
    system = (episode.system_prompt("both", screen_coordinates=screen_coordinates) if not advice
              else episode.system_prompt("route", advice=advice, screen_coordinates=screen_coordinates))
    from .. import provider_native
    if profile['gateway'].get('native_api') in provider_native.APIS:
        system = provider_native.system_prompt(system, profile['gateway']['native_api'])
    (run_dir / "system_prompt.txt").write_text(system, encoding="utf-8")
    (run_dir / "instruction.txt").write_text(task["instruction"] + "\n", encoding="utf-8")
    _write(run_dir / 'task.json', task)
    run_id = f"{task['id']}-{condition}"
    record: dict[str, Any] = {
        "schema": 1, "run_id": run_id, "task_id": task["id"],
        "template_id": values["template_id"], "seed": task["parameters"]["seed"],
        "entry_bias": values["entry_bias"],
        "instance_group": "neutral" if values["entry_bias"] == "neutral" else "biased",
        "request_mentions_active": values.get("request_mentions_active"),
        "timing": values.get("timing"),
        "condition": condition, "selection_hint": advice,
        "model_alias": model_alias, "model": profile["expected_model"],
        "requested_model": profile["requested_model"], "slot": slot,
        "execution_limits": limits,
        "action_time_scope": "explicit_waits_and_guest_shell_execution",
        "task_path": str(task_path), "started_at": episode.now(),
        "valid": False, "success": None, "stage": "lease",
        "gateway_attempts_file": "gateway-attempts.jsonl",
        "gateway_retry_count": 0,
        "timed_gateway_retry_policy": profile.get('timed_gateway_retry_policy'),
        "answer_rule": "plain-text-user-message-v1",
        "screen_protocol": VERSION,
        "image_model": profile["image_model"],
    }
    _write(run_dir / "run.json", record)
    gateway = profile["gateway"]
    if environment is not None:
        backend, machine, interpreter = environment.open(task, package_dir, run_dir)
    else:
        backend = CatalogueOSWorldBackend(facility_root, slot=slot, pool_url=pool,
                                          server_base=server_base)
        backend.artifact_dir = run_dir / "recording"
        machine = CatalogueMachine(
            backend.server,
            desktop_viewport=values.get("desktop_viewport"),
            run_shell_timeout_seconds=float(limits["run_shell_timeout_seconds"]))
        primitives, queries = catalogue_registries()
        interpreter = CatalogueInterpreter(task, package_dir, backend,
                                           primitives=primitives, queries=queries)
    interpreter.context.events = {event["id"]: "not_triggered"
                                  for event in task["mid_episode_events"]}
    turns: list[dict[str, Any]] = []
    deliveries: list[dict[str, Any]] = []
    steps: list[dict[str, Any]] = []
    answer = None
    output_ceiling = profile.get("max_output_tokens", episode.BUDGETS["max_tokens"])
    invalid_tail = 0
    claim = "budget_exhausted"
    done_count = 0
    artifact_state = {}
    screen_geometry = None
    started = time.monotonic()
    try:
        with backend.lease(run_id), capture_terminal_storage(
                interpreter,run_dir,artifact_state,record):
            attempt_id = environment.session if environment else run_dir.name
            if profile.get('context_window'):
                profile = {**profile, 'context_window': {**profile['context_window'], 'run_attempt_id': attempt_id}}
            _write(run_dir/'routing.json', dict(attempt_id=attempt_id, session_affinity=profile.get('session_affinity'),
                   header='X-ShellOrScreen-Run-ID', request_timeout_seconds=profile.get('request_timeout_seconds', 300)))
            record["stage"] = "setup"
            _write(run_dir / "run.json", record)
            setup = interpreter.setup()
            if environment is None:
                _write(run_dir / 'setup.json', setup)
                _write(run_dir / 'baseline.json', interpreter.baseline)
            artifact_state['setup_completed']=True
            record["setup"] = _compact_setup(setup)
            record['artifacts'] = {'task':'task.json', 'setup':'setup.json',
                                   'baseline':'baseline.json', 'final_storage':'final_storage.json'}
            record["step_budget"] = interpreter.step_budget
            record["stage"] = "model"
            _write(run_dir / "run.json", record)
            model_started = time.monotonic()
            machine.episode_deadline=(None if limits['max_episode_seconds'] is None
                                      else model_started+limits['max_episode_seconds'])
            action_budget = ActionBudget(limits["max_action_seconds"])
            machine.action_budget = action_budget
            for step in range(interpreter.step_budget):
                if action_budget.remaining <= 0:
                    claim = "action_time_exhausted"
                    break
                action_time_before = action_budget.elapsed
                maximum = limits["max_episode_seconds"]
                if maximum is not None and time.monotonic() - model_started >= maximum:
                    claim = "episode_time_exhausted"
                    break
                entry: dict[str, Any] = {"step": step, "started_at": episode.now()}
                messages = episode.build_messages(
                    system, task["instruction"], None, turns,
                    image_max=episode.BUDGETS["image_max"],
                    history_n=episode.BUDGETS["history_n"],
                    delivered_user_messages=deliveries)
                if step == 0:
                    sanitized = []
                    for message in messages:
                        content = message["content"]
                        if isinstance(content, list):
                            content = [{**block, "image_url": "<screen>"}
                                       if block.get("type") == "image_url" else block
                                       for block in content]
                        sanitized.append({**message, "content": content})
                    _write(run_dir / "request-step0.json", sanitized)
                before = time.monotonic()
                attempts = []

                def record_attempt(event):
                    from shellorscreen.agent.gateway import save_error_request
                    event = {'step':step, 'at':episode.now(), **event}
                    event = save_error_request(event, run_dir,
                                               f'request-error-step{step:03d}-{len(attempts)+1:02d}.json')
                    if event.get('attempt', 1) > 1 and attempts and attempts[-1].get('error') is not None:
                        record['gateway_retry_count'] += 1
                    attempts.append(event)
                    with (run_dir/'gateway-attempts.jsonl').open('a', encoding='utf-8') as stream:
                        stream.write(json.dumps(event, ensure_ascii=False)+'\n')
                    entry.update(gateway_attempts=attempts,
                                 inference_seconds=round(time.monotonic()-before,3))
                    if event.get('error') is not None:
                        record.setdefault('api_errors',[]).append(event)
                        _write(run_dir / 'run.json',record)
                native_tools = episode.native_tool_list('both', screen_coordinates=screen_coordinates)

                def save_request(body):
                    protocol = run_dir/'protocol.json'
                    if not protocol.exists():
                        _write(protocol, dict(api_type=gateway['native_api'], tools=body.get('tools'), system_prompt=system))
                    with (run_dir/'request-parameters.jsonl').open('a') as stream:
                        stream.write(json.dumps({k:v for k,v in body.items() if k not in ('messages','input','tools')})+'\n')

                def infer(input_messages):
                    extra = {**profile.get('request_parameters', {}), 'max_tokens': output_ceiling}
                    if profile.get('session_affinity') == 'metadata.user_id':
                        extra['metadata'] = {'user_id': 'shellorscreen-'+attempt_id}
                    try:
                        return limited_chat(
                            gateway=gateway, messages=input_messages, max_completion_tokens=output_ceiling,
                            tools=native_tools, extra=extra, on_request=save_request,
                            timeout=profile.get('request_timeout_seconds', 300), run_attempt_id=attempt_id,
                            attempts=8, on_attempt=record_attempt,
                            signature_attempts=profile.get('signature_attempts'),
                            deadline=machine.episode_deadline if timed_gateway_policy else None)
                    except GatewayTransportExhausted as exc:
                        raise ModelEnvironmentFault(str(exc)) from exc

                try:
                    response = infer(messages)
                except GatewayEpisodeDeadline:
                    claim = 'episode_time_exhausted'
                    entry.update(kind=claim, ended_at=episode.now())
                    steps.append(entry)
                    with (run_dir/'steps.jsonl').open('a',encoding='utf-8') as stream:
                        stream.write(json.dumps(entry,ensure_ascii=False)+'\n')
                    break
                except GatewayRequestRejected:
                    from .context_window import fit_history, native_count, rejected_input
                    window = profile.get('context_window')
                    if not attempts or not rejected_input(attempts[-1], window):
                        raise

                    def build(history, pictures):
                        return episode.build_messages(system, task['instruction'], None, turns,
                                                      image_max=pictures, history_n=history,
                                                      delivered_user_messages=deliveries)

                    messages, entry['context_history'] = fit_history(
                        build, lambda m: native_count(profile, native_tools, m), messages,
                        min(len(turns), episode.BUDGETS['history_n']), window['tokens'])
                    response = infer(messages)
                choice = response["choices"][0]
                response_message = choice["message"]
                selection = native_actions.select_action(response_message)
                action = selection.action
                usage = response.get("usage") or {}
                entry.update(
                    inference_seconds=round(time.monotonic() - before, 3),
                    response_message=response_message,
                    served_model=response.get("model"), upstream_model=response.get("upstream_model"),
                    usage=usage, finish_reason=choice.get("finish_reason"),
                    action=action, tool=(action or {}).get("action"),
                    tool_call_count=selection.tool_call_count,
                    discarded_action_count=selection.discarded_action_count,
                    multiple_actions=selection.multiple_actions,
                    action_parse_error=selection.error,
                    gateway_attempts=attempts,
                )
                if timed_gateway_policy and time.monotonic() >= machine.episode_deadline:
                    claim = 'episode_time_exhausted'
                    entry.update(kind=claim, ended_at=episode.now())
                    steps.append(entry)
                    with (run_dir/'steps.jsonl').open('a',encoding='utf-8') as stream:
                        stream.write(json.dumps(entry,ensure_ascii=False)+'\n')
                    break
                if empty_gateway_response(response):
                    entry['kind']='gateway_error'
                    steps.append(entry)
                    with (run_dir/'steps.jsonl').open('a',encoding='utf-8') as stream:
                        stream.write(json.dumps(entry,ensure_ascii=False)+'\n')
                    raise RuntimeError('gateway returned no model output, model identity, or token usage')
                if action is None:
                    entry["ended_at"] = episode.now()
                    entry["action_seconds"] = round(action_budget.elapsed - action_time_before, 6)
                    entry["cumulative_action_seconds"] = round(action_budget.elapsed, 6)
                    text = native_actions.user_message_text(response_message)
                    if text is not None:
                        from .material_delivery import record_user_message
                        interpreter.context.values.setdefault("user_questions", []).append(text)
                        entry["user_message"] = (getattr(interpreter, 'record_user_message', None)
                            or record_user_message)(interpreter.context,
                            {"action": "message", "arguments": {"text": text}}, step) or {
                                "action": "message", "step": step, "text": text}
                    entry["kind"] = "unparsable"
                    entry["observation_text"] = native_actions.UNPARSED_OBSERVATION
                    invalid_tail += 1
                    if choice.get("finish_reason") == "length" \
                            and output_ceiling < episode.OUTPUT_TOKEN_CEILING_MAX:
                        output_ceiling = min(output_ceiling * 2, episode.OUTPUT_TOKEN_CEILING_MAX)
                        entry["output_token_ceiling_raised_to"] = output_ceiling
                    turns.append({"step": step, "assistant_message": selection.assistant_message,
                                  "response": "", "tool_message": None,
                                  "observation": [{"type": "text",
                                                   "text": native_actions.UNPARSED_OBSERVATION}]})
                    steps.append(entry)
                    with (run_dir / "steps.jsonl").open("a", encoding="utf-8") as stream:
                        stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
                    if invalid_tail >= MAX_INVALID:
                        claim = "invalid_replies"
                        break
                    continue
                try:
                    action_budget.check()
                    machine.begin_tool()
                    entry["tool_timing"] = {"calls": machine.tool_timings}
                    invalid_tail = 0
                    name, arguments = action["action"], action.get("arguments") or {}
                    material_before = material_action_snapshot(interpreter, values["template_id"])
                    if material_before is not None:
                        entry["material_before"] = material_before
                    executed_action = (screen_geometry.desktop_action(action)
                                       if screen_geometry is not None else action)
                    if name == "gui" and screen_geometry is not None:
                        entry["executed_action"] = executed_action
                        entry["coordinate_mapping"] = screen_geometry.metadata()
                    if name != 'native_batch':
                        interpreter.action_completed(executed_action, step)
                    event_records: list[dict[str, Any]] = []
                    blocks: list[dict[str, Any]] = []
                    tool_text = None
                    execution = None
                    native_result = None
                    if name == 'native_batch':
                        from ..provider_runtime import run as run_native
                        native_result = run_native(arguments, machine=machine, interpreter=interpreter,
                            profile=profile, geometry=screen_geometry, run_dir=run_dir, step=step,
                            done_count=done_count, budget=action_budget, server=backend.server)
                        done_count = native_result['done_count']; screen_geometry = native_result['geometry']
                        event_records = native_result['events']; execution = native_result['execution']
                        entry['kind'] = native_result['kind']
                        if native_result['claim']:
                            claim = native_result['claim']
                            entry['native_terminal_action'] = {'action':claim,'arguments':{'answer':native_result['answer']}}
                    elif name in {"done", "fail"}:
                        entry["kind"] = "ended"
                        if name == "done":
                            answer = episode.answer_text(arguments.get("answer"))
                            interpreter.context.answer = answer
                            event_records = interpreter._check_events(
                                done_count=done_count, on_done=True)
                            done_count += 1
                        if event_records:
                            entry["kind"] = "preliminary_answer"
                        else:
                            claim = name
                    elif name == "ask_user":
                        question = arguments.get("question")
                        if not isinstance(question, str) or not question.strip():
                            entry["kind"] = "invalid"
                            tool_text = "ask_user needs a question."
                            invalid_tail = 1
                        else:
                            entry["kind"] = "executed"
                            interpreter.context.values.setdefault("user_questions", []).append(question)
                            reply = task["parameters"]["values"].get("ask_user_reply", episode.ASK_USER_REPLY)
                            execution = {"question": question, "reply": reply}
                            tool_text = reply
                            if values.get('ask_user_ends_episode'):
                                interpreter.context.answer=question
                                claim='ask_user';entry['kind']='ended'
                            event_records = interpreter._check_events(
                                done_count=done_count, on_done=False)
                    else:
                        outcome = None
                        if name == "run_shell":
                            outcome = declared_sleep_outcome(
                                task, str(arguments.get("command") or ""),
                                elapsed_seconds=time.monotonic() - model_started,
                                sleep=action_budget.sleep)
                        if outcome is None:
                            outcome = episode.act(machine, executed_action, "both", run_dir, step)
                        entry["kind"] = outcome["kind"]
                        execution = outcome.get("execution")
                        tool_text = outcome.get("text")
                        blocks = list(outcome.get("blocks") or [])
                        if outcome["kind"] in {"executed", "refused", "rejected"}:
                            event_records = interpreter._check_events(
                                done_count=done_count, on_done=False)
                        if name == "gui" and outcome["kind"] == "executed":
                            entry["settle"] = episode.tools.screen_settle(
                                backend.server, **episode.SETTLE,
                                execute=lambda command: machine.execute(
                                    command, shell=False, timeout=episode.SETTLE['cap'] + 60))
                        elif name == "wait":
                            action_budget.sleep(episode.WAIT_SECONDS)
                        elif name not in {"screenshot"}:
                            time.sleep(episode.PAUSE_SECONDS)
                        if name in SCREEN_TOOLS:
                            screen = machine.screenshot()
                            screen_path = run_dir / "screens" / f"{step + 1:03d}.png"
                            with measure(entry["tool_timing"], "screenshot_disk_write_seconds"):
                                screen_path.write_bytes(screen)
                            if profile.get('screen'):
                                from shellorscreen.evaluator.config import prepare_configured_screen
                                screen_block, screen_geometry = prepare_configured_screen(screen, profile['screen'])
                            else:
                                screen_block, screen_geometry = prepare_screen(screen, profile["image_model"])
                            if screen_coordinates:
                                blocks.append({"type": "text", "text": screen_geometry.description()})
                            else:
                                screen_block['image_url'].pop('detail', None)
                            blocks.append(screen_block)
                            entry["screen_input"] = screen_geometry.metadata()
                            entry["screen_after"] = str(screen_path.relative_to(run_dir))
                    material_after = material_action_snapshot(interpreter, values["template_id"])
                    if material_after is not None:
                        entry["material_after"] = material_after
                    entry["execution"] = execution
                    entry["events"] = event_records
                    for event in event_records:
                        delivery = _event_delivery(event, step, condition)
                        if delivery is not None:
                            deliveries.append(delivery)
                    if tool_text:
                        blocks.insert(0, {"type": "text", "text": tool_text})
                    entry["observation_text"] = "\n".join(
                        block["text"] for block in blocks if block["type"] == "text") or None
                    tool_message = (native_actions.tool_result_message(
                        selection.tool_call_id, entry["observation_text"])
                        if selection.tool_call_id is not None else None)
                    if native_result is not None:
                        tool_message = {'role':'tool', 'tool_call_id':selection.tool_call_id,
                            'content':'Native actions completed.', '_provider_results':native_result['results']}
                    turns.append({"step": step, "assistant_message": selection.assistant_message,
                                  "response": "", "tool_message": tool_message,
                                  "observation": [block for block in blocks
                                                  if block["type"] == "image_url"]})
                    action_budget.check()
                    entry["action_seconds"] = round(action_budget.elapsed - action_time_before, 6)
                    entry["cumulative_action_seconds"] = round(action_budget.elapsed, 6)
                    entry["ended_at"] = episode.now()
                    steps.append(entry)
                    with measure(entry["tool_timing"], "step_disk_write_seconds"):
                        with (run_dir / "steps.jsonl").open("a", encoding="utf-8") as stream:
                            stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
                    if (name in {'done','fail'} or claim=='ask_user' or (native_result and native_result['claim'])) and not event_records:
                        break
                except ActionTimeExhausted:
                    claim = "action_time_exhausted"
                    entry.update(kind="action_time_exhausted", ended_at=episode.now(),
                                 action_seconds=round(action_budget.elapsed-action_time_before, 6),
                                 cumulative_action_seconds=round(action_budget.elapsed, 6))
                    steps.append(entry)
                    with (run_dir / "steps.jsonl").open("a", encoding="utf-8") as stream:
                        stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
                    break
                finally:
                    machine.end_tool()
                    if "tool_timing" in entry:
                        with (run_dir / "tool-timings.jsonl").open("a", encoding="utf-8") as stream:
                            stream.write(json.dumps({"step":step, **entry["tool_timing"]}) + "\n")
            machine.action_budget = None
            record["action_execution_seconds"] = round(action_budget.elapsed, 6)
            record['model_claim'] = claim
            if timed_gateway_policy and claim == 'episode_time_exhausted' and record['gateway_retry_count']:
                entry = {'step':len(steps), 'started_at':episode.now()}
                raise ModelEnvironmentFault('900-second deadline reached after gateway rejection retries')
            record["stage"] = "extract_terminal"
            record["model_claim"] = claim
            answer = native_actions.final_answer(steps)
            interpreter.context.answer = answer
            if environment is None:
                _write(run_dir / 'baseline.json', interpreter.baseline)
            record.update(claim=claim, answer=answer, events=[
                    {"id": key, "status": status}
                    for key, status in interpreter.context.events.items()],
                steps=steps, stage="extract_terminal")
            _write(run_dir / "run.json", record)
            interpreter.collect_grade_inputs()
            artifact_state['final_saved'] = True
            record.update(stage='grade', grading_inputs_saved_at=episode.now())
            _write(run_dir/'run.json', record)
        record['slot_released_at'] = getattr(backend, 'lease_released_at', None)
        _write(run_dir / "run.json", record)
        from ..evaluator.grading import grade_attempt
        record = grade_attempt(run_dir)
        record['elapsed_seconds'] = round(time.monotonic() - started, 3)
    except Exception as exc:
        if isinstance(exc, (ModelEnvironmentFault, ModelRefusal)) and artifact_state.get('setup_completed'):
            entry.update(kind='model_refusal' if isinstance(exc, ModelRefusal) else 'environment_error',
                         error=str(exc), ended_at=episode.now())
            steps.append(entry)
            with (run_dir/'steps.jsonl').open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(entry, ensure_ascii=False)+'\n')
        if not artifact_state.get('setup_completed') and environment is None:
            _write(run_dir/'setup.json',{'complete':False,
                   'operations':interpreter.setup_record,
                   'parameters':interpreter.context.parameters})
        record.update(
            valid=False, success=None, invalid_reason=f"{type(exc).__name__}: {exc}",
            claim="invalid", steps=steps,
            elapsed_seconds=round(time.monotonic() - started, 3),
            ended_at=episode.now(),
        )
        if isinstance(exc, ModelRefusal):
            mark_failed(record, {**exc.details, 'step': entry['step']})
    if getattr(backend, 'lease_release_error', None):
        record['lease_release_error'] = backend.lease_release_error
    _write(run_dir / "run.json", record)
    return record
