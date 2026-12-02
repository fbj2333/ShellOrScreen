"""Resolve the deliberately small data-expression language in task JSON."""
from __future__ import annotations

import shlex
from typing import Any

from .types import RuntimeContext


class ExpressionError(ValueError):
    pass


def _lookup(context: RuntimeContext, path: str, resolving: set[str]) -> Any:
    parts = path.split(".")
    if parts[:2] == ["parameters", "derived"] and len(parts) >= 3:
        name = parts[2]
        if name in resolving:
            raise ExpressionError(f"cyclic derived parameter {name}")
        derived = context.parameters.get("derived", {})
        if name not in derived:
            raise ExpressionError(f"unknown derived parameter {name}")
        resolving.add(name)
        value = resolve(derived[name], context, resolving=resolving)
        resolving.remove(name)
        current: Any = value
        parts = parts[3:]
    else:
        roots: dict[str, Any] = {
            "parameters": context.parameters,
            "route": {"results": context.route_results},
            "values": context.values,
        }
        try:
            current = roots[parts.pop(0)]
        except KeyError as exc:
            raise ExpressionError(f"unknown reference root in {path}") from exc
    for part in parts:
        try:
            current = current[int(part)] if isinstance(current, list) else current[part]
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ExpressionError(f"reference does not exist: {path}") from exc
    return current


def resolve(value: Any, context: RuntimeContext, *, resolving: set[str] | None = None) -> Any:
    resolving = resolving if resolving is not None else set()
    if isinstance(value, list):
        return [resolve(item, context, resolving=resolving) for item in value]
    if not isinstance(value, dict):
        return value
    if set(value) == {"$ref"}:
        return _lookup(context, value["$ref"], resolving)
    if set(value) == {"$concat"}:
        parts = resolve(value["$concat"], context, resolving=resolving)
        result: list[Any] = []
        for part in parts:
            if not isinstance(part, list):
                raise ExpressionError("$concat operands must be lists")
            result.extend(part)
        return result
    if "$when" in value:
        allowed = {"$when", "then", "else"}
        if set(value) != allowed:
            raise ExpressionError("$when must contain only then and else")
        branch = "then" if context.events.get(value["$when"]) == "triggered" else "else"
        return resolve(value[branch], context, resolving=resolving)
    if "$format" in value:
        if not set(value) <= {"$format", "values", "quoting"}:
            raise ExpressionError("invalid $format fields")
        values = {key: resolve(item, context, resolving=resolving)
                  for key, item in (value.get("values") or {}).items()}
        if value.get("quoting") == "shell":
            values = {key: shlex.quote(str(item)) for key, item in values.items()}
        elif value.get("quoting") not in (None, "text"):
            raise ExpressionError(f"unknown quoting mode {value.get('quoting')}")
        return value["$format"].format(**values)
    if any(str(key).startswith("$") for key in value):
        raise ExpressionError(f"unknown expression {value!r}")
    return {key: resolve(item, context, resolving=resolving) for key, item in value.items()}


def json_pointer(value: Any, pointer: str) -> Any:
    if pointer == "":
        return value
    if not pointer.startswith("/"):
        raise ExpressionError(f"invalid JSON Pointer {pointer!r}")
    current = value
    for raw in pointer[1:].split("/"):
        part = raw.replace("~1", "/").replace("~0", "~")
        current = current[int(part)] if isinstance(current, list) else current[part]
    return current
