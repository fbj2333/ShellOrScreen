"""Shared types for the ShellOrScreen registries and interpreter."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import time
from typing import Any, Callable, Protocol

JSON = Any
QuerySpec = dict[str, Any]
ResourceSelector = dict[str, Any]


class Backend(Protocol):
    """The OSWorld-facing operations used by the common libraries."""

    def restore(self, snapshot: str) -> JSON: ...
    def setup_shell(self, command: str, *, timeout: float = 140) -> dict[str, Any]: ...
    def admin_shell(self, command: str, *, timeout: float = 140) -> dict[str, Any]: ...
    def display_shell(self, command: str, *, timeout: float = 60) -> str: ...
    def install_file(self, path: str, data: bytes, *, mode: int = 0o644) -> JSON: ...
    def open_application(self, command: list[str], *, contains: list[str], timeout: float = 120) -> JSON: ...
    def click_accessible(self, *, role: str, name: str, timeout: float = 30) -> JSON: ...
    def execute_action(self, action: dict[str, Any]) -> JSON: ...
    def user_storage(self, context: "RuntimeContext") -> dict[str, JSON]: ...
    def monotonic(self) -> float: ...


@dataclass
class RuntimeContext:
    package_dir: Path
    task: dict[str, Any]
    backend: Backend
    parameters: dict[str, Any]
    values: dict[str, Any] = field(default_factory=dict)
    events: dict[str, str] = field(default_factory=dict)
    answer: str | None = None
    route_results: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PrimitiveDefinition:
    name: str
    apply: Callable[[RuntimeContext, dict[str, Any]], JSON]
    readback: Callable[[RuntimeContext, dict[str, Any], JSON], QuerySpec]
    established: Callable[[RuntimeContext, dict[str, Any], JSON], dict[str, Any]]
    writes: Callable[[RuntimeContext, dict[str, Any], JSON], list[ResourceSelector]]


@dataclass(frozen=True)
class QueryDefinition:
    name: str
    read: Callable[[RuntimeContext, dict[str, Any]], JSON]


class RegistryError(ValueError):
    pass


class PrimitiveRegistry:
    def __init__(self) -> None:
        self._items: dict[str, PrimitiveDefinition] = {}

    def register(self, definition: PrimitiveDefinition) -> None:
        if definition.name in self._items:
            raise RegistryError(f"duplicate primitive {definition.name}")
        self._items[definition.name] = definition

    def get(self, name: str) -> PrimitiveDefinition:
        try:
            return self._items[name]
        except KeyError as exc:
            raise RegistryError(f"unknown primitive {name}") from exc

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._items))


class QueryRegistry:
    def __init__(self) -> None:
        self._items: dict[str, QueryDefinition] = {}

    def register(self, definition: QueryDefinition) -> None:
        if definition.name in self._items:
            raise RegistryError(f"duplicate query {definition.name}")
        self._items[definition.name] = definition

    def read(self, spec: QuerySpec, context: RuntimeContext) -> JSON:
        if spec.get("type") != "query":
            raise RegistryError(f"not a query spec: {spec!r}")
        try:
            definition = self._items[spec["name"]]
        except KeyError as exc:
            raise RegistryError(f"unknown query {spec.get('name')}") from exc
        for attempt in range(3):
            try:
                return definition.read(context, spec.get("args") or {})
            except (StopIteration, ProcessLookupError, RuntimeError) as error:
                transient = isinstance(error, (StopIteration, ProcessLookupError)) or any(
                    text in str(error) for text in ('ProcessLookupError:', 'StopIteration:',
                                                     'org.a11y.atspi.Error.NoReply'))
                if not transient:
                    raise
                context.values.setdefault('query_read_errors', []).append({
                    'query':spec['name'], 'attempt':attempt+1, 'at':time.time(),
                    'error':f'{type(error).__name__}: {error}'})
                if attempt == 2:
                    raise
                time.sleep(1)

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._items))
