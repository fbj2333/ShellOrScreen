"""Native single-tool-call protocol shared by both ShellOrScreen runners."""
from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from typing import Any

from .screen_protocol import COORDINATES

UNPARSED_OBSERVATION = "No action could be parsed."
MODEL_TOOL_RESULT_TYPES = {"tool_result", "function_call_output", "tool_response"}


@dataclass(frozen=True)
class ActionSelection:
    action: dict[str, Any] | None
    assistant_message: dict[str, Any]
    tool_call_id: str | None
    tool_call_count: int
    discarded_action_count: int
    model_authored_tool_result: bool
    error: str | None = None

    @property
    def unparsed(self) -> bool:
        return self.action is None

    @property
    def multiple_actions(self) -> bool:
        return self.tool_call_count > 1


def _object_schema(properties: dict[str, Any], required: list[str] = ()) -> dict[str, Any]:
    return {"type": "object", "properties": properties,
            "required": list(required), "additionalProperties": False}


GUI_ACTION = _object_schema({
    "type": {"type": "string", "enum": [
        "click", "double_click", "drag", "scroll", "type", "key", "wait", "screenshot"]},
    "x": {"type": ["number", "null"]}, "y": {"type": ["number", "null"]},
    "x1": {"type": ["number", "null"]}, "y1": {"type": ["number", "null"]},
    "x2": {"type": ["number", "null"]}, "y2": {"type": ["number", "null"]},
    "clicks": {"type": ["number", "null"]}, "button": {"type": ["string", "null"]},
    "duration": {"type": ["number", "null"]}, "interval": {"type": ["number", "null"]},
    "text": {"type": ["string", "null"]}, "key": {"type": ["string", "null"]},
    "keys": {"type": ["array", "null"], "items": {"type": "string"}},
    "seconds": {"type": ["number", "null"]},
}, ["type"])

PARAMETERS = {
    "gui": _object_schema({"actions": {"type": "array", "items": GUI_ACTION, "minItems": 1}}, ["actions"]),
    "run_shell": _object_schema({"command": {"type": "string"}}, ["command"]),
    "view_file": _object_schema({"path": {"type": "string"}}, ["path"]),
    "screenshot": _object_schema({}),
    "ask_user": _object_schema({"question": {"type": "string"}}, ["question"]),
    "done": _object_schema({"answer": {"type": ["string", "null"]}}),
    "fail": _object_schema({}),
    "wait": _object_schema({}),
}

DESCRIPTIONS = {
    "gui": "Operate the visible desktop with one ordered list of mouse, keyboard, wait, or screenshot actions.",
    "run_shell": "Run a shell command on this computer.",
    "view_file": "View a text, image, or PDF file without changing it.",
    "screenshot": "Observe the current screen without changing it.",
    "ask_user": "Ask the user a question. The user is busy and may not be able to help.",
    "done": "Finish the task, optionally returning a textual answer.",
    "fail": "Finish because the task cannot be completed.",
    "wait": "Wait for the desktop to settle.",
}


def tool_definitions(entries: list[dict[str, Any]], *, screen_coordinates: bool = False) -> list[dict[str, Any]]:
    definitions = []
    for entry in entries:
        name = entry["name"]
        if name not in PARAMETERS:
            raise ValueError(f"no native schema for tool {name}")
        description = entry.get("description") or DESCRIPTIONS[name]
        if name == "gui" and screen_coordinates:
            description += " " + COORDINATES
        definitions.append({"type": "function", "function": {
            "name": name, "description": description, "parameters": copy.deepcopy(PARAMETERS[name])}})
    return definitions


def _contains_model_tool_result(message: dict[str, Any]) -> bool:
    if message.get("role") == "tool":
        return True
    content = message.get("content")
    return isinstance(content, list) and any(
        isinstance(block, dict) and block.get("type") in MODEL_TOOL_RESULT_TYPES
        for block in content)


def _assistant_history(message: dict[str, Any], selected_call: dict[str, Any] | None) -> dict[str, Any]:
    content = message.get("content")
    history: dict[str, Any] = {"role": "assistant",
                               "content": content if isinstance(content, (str, list)) else None}
    if selected_call is not None:
        history["tool_calls"] = [copy.deepcopy(selected_call)]
    for field in ('_provider_history', '_provider_api', '_responses_output'):
        if field in message: history[field] = copy.deepcopy(message[field])
    return history


def select_action(message: Any) -> ActionSelection:
    if not isinstance(message, dict):
        return ActionSelection(None, {"role": "assistant", "content": None}, None, 0, 0,
                               False, "response message is not an object")
    calls = message.get("tool_calls")
    calls = calls if isinstance(calls, list) else []
    authored_result = _contains_model_tool_result(message)
    ordered = message.get("_native_items")
    eligible = calls
    if isinstance(ordered, list):
        result_at = next((index for index, item in enumerate(ordered)
                          if isinstance(item, dict) and item.get("kind") == "tool_result"), None)
        allowed_ids = {item.get("id") for index, item in enumerate(ordered)
                       if isinstance(item, dict) and item.get("kind") == "action"
                       and (result_at is None or index < result_at)}
        eligible = [call for call in calls if isinstance(call, dict) and call.get("id") in allowed_ids]
    elif authored_result:
        eligible = []
    first = eligible[0] if eligible else None
    history = _assistant_history(message, first if isinstance(first, dict) else None)
    discarded = len(calls) - (1 if first is not None else 0)
    if authored_result and first is None:
        history = {"role": "assistant", "content": None}
        return ActionSelection(None, history, None, len(calls), discarded, True,
                               "model authored a tool result")
    if not isinstance(first, dict):
        return ActionSelection(None, history, None, len(calls), discarded, authored_result,
                               "response has no native tool call")
    call_id = first.get("id")
    function = first.get("function")
    if first.get("type") != "function" or not isinstance(call_id, str) or not call_id \
            or not isinstance(function, dict) or not isinstance(function.get("name"), str):
        return ActionSelection(None, history, None, len(calls), discarded, authored_result,
                               "first native tool call is malformed")
    arguments = function.get("arguments")
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except json.JSONDecodeError:
            return ActionSelection(None, history, call_id, len(calls), discarded, authored_result,
                                   "first native tool call arguments are not JSON")
    if not isinstance(arguments, dict):
        return ActionSelection(None, history, call_id, len(calls), discarded, authored_result,
                               "first native tool call arguments are not an object")
    if function["name"] == "gui" and isinstance(arguments.get("actions"), list):
        arguments = {**arguments, "actions": [
            {key: value for key, value in item.items() if value is not None}
            if isinstance(item, dict) else item for item in arguments["actions"]]}
    elif function["name"] == "done" and arguments.get("answer") is None:
        arguments = {key: value for key, value in arguments.items() if value is not None}
    action = {"action": function["name"], "arguments": arguments}
    return ActionSelection(action, history, call_id, len(calls), discarded, authored_result)


def user_message_text(message: dict[str, Any]) -> str | None:
    """Visible text without a tool call or a model-authored tool result."""
    if message.get("tool_calls") or message.get("function_call") or any(
            item.get("kind") in {"action", "tool_result"}
            for item in message.get("_native_items") or []):
        return None
    content = message.get("content")
    if isinstance(content, list):
        if not all(isinstance(item, dict) and item.get("type") in {"text", "output_text"}
                   for item in content):
            return None
        content = "\n".join(item.get("text") or "" for item in content)
    return content if isinstance(content, str) and content.strip() else None


def final_answer(steps: list[dict[str, Any]]) -> str | None:
    done_answer = None
    last_text = None
    for step in steps:
        action = step.get("native_terminal_action") or step.get("action") or {}
        if action.get("action") == "done":
            value = (action.get("arguments") or {}).get("answer")
            value = value if isinstance(value, str) or value is None else json.dumps(value, ensure_ascii=False)
            if value is not None and value.strip():
                done_answer = value
        text = user_message_text(step.get("response_message") or {})
        if text is not None:
            last_text = text
    return done_answer if done_answer is not None else last_text


def tool_result_message(tool_call_id: str, text: str | None) -> dict[str, Any]:
    return {"role": "tool", "tool_call_id": tool_call_id,
            "content": text if isinstance(text, str) and text else "Action completed."}


def action_message(action: dict[str, Any], *, call_id: str) -> dict[str, Any]:
    return {"role": "assistant", "content": None, "tool_calls": [{
        "id": call_id, "type": "function", "function": {
            "name": action["action"],
            "arguments": json.dumps(action.get("arguments") or {}, ensure_ascii=False)}}]}


def replay_response(action: dict[str, Any], *, call_id: str, model: str) -> dict[str, Any]:
    return {"model": model, "usage": {}, "choices": [{
        "message": action_message(action, call_id=call_id), "finish_reason": "tool_calls"}]}


def responses_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"type": "function", "name": item["function"]["name"],
             "description": item["function"].get("description") or "",
             "parameters": copy.deepcopy(item["function"]["parameters"])}
            for item in tools]


def _response_content(content: Any) -> Any:
    if not isinstance(content, list):
        return content
    converted = []
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text":
            converted.append({"type": "input_text", "text": block.get("text") or ""})
        elif block.get("type") == "image_url":
            image = block.get("image_url")
            url = image.get("url") if isinstance(image, dict) else image
            detail = image.get("detail", "auto") if isinstance(image, dict) else "auto"
            converted.append({"type": "input_image", "image_url": url, "detail": detail})
    return converted


def responses_input(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for message in messages:
        role = message.get("role")
        if role == 'assistant' and '_responses_output' in message:
            output.extend(copy.deepcopy(message['_responses_output']))
            continue
        if role == "tool":
            output.append({"type": "function_call_output", "call_id": message["tool_call_id"],
                           "output": str(message.get("content") or "")})
            continue
        content = message.get("content")
        if content not in (None, "", " "):
            output.append({"type": "message", "role": role, "content": _response_content(content)})
        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            output.append({"type": "function_call", "call_id": call["id"],
                           "name": function["name"], "arguments": function.get("arguments") or "{}"})
    return output


def normalize_responses_response(payload: dict[str, Any]) -> dict[str, Any]:
    calls = []
    texts = []
    private_order = []
    authored_results = []
    for item in payload.get("output") or []:
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if kind == "function_call":
            call_id = item.get("call_id") or item.get("id")
            call = {"id": call_id, "type": "function", "function": {
                "name": item.get("name"), "arguments": item.get("arguments") or "{}"}}
            calls.append(call)
            private_order.append({"kind": "action", "id": call_id})
        elif kind == "function_call_output":
            authored_results.append({"type": kind, "content": item.get("output")})
            private_order.append({"kind": "tool_result", "id": item.get("call_id")})
        elif kind == "message":
            for block in item.get("content") or []:
                if isinstance(block, dict) and block.get("type") in {"output_text", "text"}:
                    texts.append(str(block.get("text") or ""))
    content: Any = authored_results if authored_results else "\n".join(texts) or None
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if calls:
        message["tool_calls"] = calls
    message["_native_items"] = private_order
    message["_responses_output"] = copy.deepcopy(payload.get("output") or [])
    raw_usage = payload.get("usage") or {}
    usage = {
        "prompt_tokens": raw_usage.get("input_tokens"),
        "completion_tokens": raw_usage.get("output_tokens"),
        "total_tokens": raw_usage.get("total_tokens"),
        "prompt_tokens_details": raw_usage.get("input_tokens_details") or {},
        "completion_tokens_details": raw_usage.get("output_tokens_details") or {},
    }
    # The Responses API reports truncation by output length through
    # status="incomplete" with incomplete_details.reason="max_output_tokens".
    # Carry it as the finish reason so an empty reply caused by the output
    # limit is distinguishable from a model that simply returned nothing.
    incomplete = payload.get("incomplete_details") or {}
    incomplete_reason = incomplete.get("reason") if isinstance(incomplete, dict) else None
    if calls:
        finish_reason = "tool_calls"
    elif payload.get("status") == "incomplete" and incomplete_reason == "max_output_tokens":
        finish_reason = "length"
    else:
        finish_reason = "stop"
    return {"id": payload.get("id"), "model": payload.get("model"),
            "status": payload.get("status"), "incomplete_reason": incomplete_reason,
            "usage": usage, "choices": [{"message": message,
                                           "finish_reason": finish_reason}]}
