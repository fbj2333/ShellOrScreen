"""Read and inspect the desktop accessibility tree through OSWorld.

The workstation server's ``GET /accessibility`` response is a JSON object
whose ``AT`` field contains an XML AT-SPI tree.  This is a grader-side,
read-only channel: it sends no input to the desktop and the agent sandbox
cannot reach the server or the session accessibility bus.

Task graders can import this module with the Python 3.10 standard library.
"""
from __future__ import annotations

import contextvars
import json
import time
import re
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any, Callable, Iterator


NAMESPACES = {
    "state": "https://accessibility.ubuntu.example.org/ns/state",
    "attribute": "https://accessibility.ubuntu.example.org/ns/attributes",
    "component": "https://accessibility.ubuntu.example.org/ns/component",
    "document": "https://accessibility.ubuntu.example.org/ns/document",
    "document_attribute": "https://accessibility.ubuntu.example.org/ns/document/attributes",
    "text": "https://accessibility.ubuntu.example.org/ns/text",
    "value": "https://accessibility.ubuntu.example.org/ns/value",
    "action": "https://accessibility.ubuntu.example.org/ns/action",
}
MAX_BYTES = 4_000_000
READ_TIMEOUT = 90.0
READ_ATTEMPTS = 6
RETRY_DELAYS = (2, 5, 10, 10, 10)
DEADLINE = contextvars.ContextVar("env_deadline", default=None)


class ReadError(RuntimeError):
    """The shared accessibility read could not complete."""


def endpoint(server: str) -> str:
    if not server.startswith(("http://", "https://")):
        raise ValueError("server must be an HTTP URL")
    return server.rstrip("/") + "/accessibility"


def _fetch_xml(server: str, *, timeout: float, max_bytes: int = MAX_BYTES,
              opener: Callable[..., Any] | None = None) -> str:
    """Fetch one accessibility snapshot with an HTTP GET and return its XML."""
    if max_bytes < 1:
        raise ValueError("max_bytes must be positive")
    with (opener or urllib.request.urlopen)(endpoint(server), timeout=timeout) as response:
        body = response.read(max_bytes + 1)
    if len(body) > max_bytes:
        raise RuntimeError(f"accessibility response exceeds {max_bytes} bytes")
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("accessibility response is not UTF-8 JSON") from exc
    xml = payload.get("AT") if isinstance(payload, dict) else None
    if not isinstance(xml, str) or not xml.strip():
        raise RuntimeError("accessibility response has no non-empty AT tree")
    return xml


def parse(xml: str) -> ET.Element:
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise RuntimeError("accessibility AT field is not XML") from exc
    if local_name(root.tag) != "desktop-frame":
        raise RuntimeError(f"accessibility tree root is {local_name(root.tag)!r}, not 'desktop-frame'")
    return root


def read(server: str, *, deadline: float | None = None,
         timeout=None, retries=None, backoff=None,
         max_bytes: int = MAX_BYTES, opener: Callable[..., Any] | None = None,
         sleep: Callable[[float], None] = time.sleep) -> ET.Element:
    """Read with 90 s per attempt, five retries, and the enclosing operation's deadline.

    A successful in-flight read is accepted even if the deadline has just elapsed.
    The deadline prevents another request or wait from starting afterwards.
    """
    # Frozen family modules still pass these old policy arguments. All use this policy.
    del timeout, retries, backoff
    outer = DEADLINE.get()
    if outer is not None:
        deadline = outer if deadline is None else min(outer, deadline)
    last = None
    for attempt in range(READ_ATTEMPTS):
        timeout = READ_TIMEOUT if deadline is None else min(READ_TIMEOUT, deadline - time.monotonic())
        if timeout <= 0:
            raise ReadError("environment operation exceeded its deadline") from last
        try:
            root = parse(_fetch_xml(server, timeout=timeout, max_bytes=max_bytes, opener=opener))
            if len(root) == 0:
                raise RuntimeError("accessibility tree is empty")
            return root
        except Exception as exc:
            last = exc
        if attempt < READ_ATTEMPTS - 1:
            delay = RETRY_DELAYS[attempt]
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ReadError("environment operation exceeded its deadline") from last
                delay = min(delay, remaining)
            sleep(delay)
    raise ReadError(f"accessibility read failed {READ_ATTEMPTS} times: {type(last).__name__}: {last}") from last


def fetch_xml(server: str, **kwargs: Any) -> str:
    """Serialize a snapshot obtained with the same read policy."""
    return ET.tostring(read(server, **kwargs), encoding="unicode")


def local_name(name: str) -> str:
    return name.rsplit("}", 1)[-1]


def attribute(node: ET.Element, name: str, namespace: str | None = None,
              default: str | None = None) -> str | None:
    """Read a plain attribute or one in a named namespace from ``NAMESPACES``."""
    if namespace is None:
        key = name
    else:
        uri = NAMESPACES.get(namespace)
        if uri is None:
            raise ValueError(f"unknown accessibility namespace {namespace!r}")
        key = f"{{{uri}}}{name}"
    return node.attrib.get(key, default)


def state(node: ET.Element, name: str) -> bool:
    return attribute(node, name, "state") == "true"


def nodes(root: ET.Element, *, tag: str | None = None,
          name: str | None = None) -> Iterator[ET.Element]:
    """Iterate the subtree, optionally matching the local tag and exact name."""
    for node in root.iter():
        if tag is not None and local_name(node.tag) != tag:
            continue
        if name is not None and node.attrib.get("name") != name:
            continue
        yield node


def visible(node: ET.Element) -> bool:
    """Whether AT-SPI reports a node as both showing and visible."""
    return state(node, "showing") and state(node, "visible")


def unique_visible(root: ET.Element | None, *, tags: set[str] | tuple[str, ...] | None = None,
                   name: str | None = None,
                   predicate: Callable[[ET.Element], bool] | None = None) -> ET.Element | None:
    """Return one semantic visible control, or ``None`` for zero or multiple matches."""
    if root is None:
        return None
    wanted_tags = set(tags) if tags is not None else None
    matches = []
    for node in root.iter():
        if not visible(node):
            continue
        if wanted_tags is not None and local_name(node.tag) not in wanted_tags:
            continue
        if name is not None and node.attrib.get("name") != name:
            continue
        if predicate is not None and not predicate(node):
            continue
        matches.append(node)
    return matches[0] if len(matches) == 1 else None


def component_pair(node: ET.Element, name: str) -> tuple[int, int] | None:
    """Parse one ``(x, y)`` component attribute without guessing malformed geometry."""
    raw = attribute(node, name, "component")
    match = re.fullmatch(r"\(\s*(-?\d+)\s*,\s*(-?\d+)\s*\)", raw or "")
    return (int(match.group(1)), int(match.group(2))) if match else None


def center(node: ET.Element | None) -> tuple[int, int] | None:
    """Return the center of a node's positive live bounds, or ``None``."""
    if node is None:
        return None
    coord = component_pair(node, "screencoord")
    size = component_pair(node, "size")
    if coord is None or size is None or size[0] <= 0 or size[1] <= 0:
        return None
    return coord[0] + size[0] // 2, coord[1] + size[1] // 2


def application(root: ET.Element, name: str) -> ET.Element | None:
    return next(nodes(root, tag="application", name=name), None)


def normalized(node: ET.Element) -> dict[str, Any]:
    """Return stable fields useful in grader details without serializing the subtree."""
    return {
        "tag": local_name(node.tag),
        "name": node.attrib.get("name"),
        "description": attribute(node, "description", "attribute"),
        "class": attribute(node, "class", "attribute"),
        "coord": attribute(node, "screencoord", "component"),
        "size": attribute(node, "size", "component"),
        "states": sorted(name for name in (
            "active", "checked", "enabled", "expanded", "focusable", "focused", "pressed",
            "selected", "showing", "visible",
        ) if state(node, name)),
    }
