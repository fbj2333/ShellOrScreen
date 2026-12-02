"""Small Chrome DevTools Protocol client for host-side task setup and grading.

The workstation exposes Chrome's harness-only debugging endpoint on host port
19500 + slot.  The guest firewall keeps that endpoint out of the model's shell.
This module deliberately uses only the Python standard library because grades
run with the host's /usr/bin/python3.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import struct
import urllib.parse
import urllib.request
from typing import Any, Callable


def port_for(slot: int, port_base: int = 19500) -> int:
    if slot < 0:
        raise ValueError("slot must be non-negative")
    return port_base + slot


def endpoint(slot: int, path: str, port_base: int = 19500) -> str:
    return f"http://127.0.0.1:{port_for(slot, port_base)}{path}"


def targets(slot: int, *, port_base: int = 19500,
            opener: Callable[..., Any] | None = None) -> list[dict[str, Any]]:
    with (opener or urllib.request.urlopen)(endpoint(slot, "/json/list", port_base), timeout=30) as response:
        value = json.loads(response.read())
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise RuntimeError("Chrome /json/list did not return a target list")
    return value


def find_target(items: list[dict[str, Any]], *, target_type: str | None = None,
                url_contains: str | None = None, title_contains: str | None = None) -> dict[str, Any] | None:
    for item in items:
        if target_type is not None and item.get("type") != target_type:
            continue
        if url_contains is not None and url_contains not in str(item.get("url", "")):
            continue
        if title_contains is not None and title_contains.lower() not in str(item.get("title", "")).lower():
            continue
        return item
    return None


def websocket_url(target: dict[str, Any], slot: int, port_base: int = 19500) -> str:
    raw = str(target.get("webSocketDebuggerUrl") or "")
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme not in ("ws", "wss") or not parsed.path:
        raise RuntimeError("target has no WebSocket debugger URL")
    return urllib.parse.urlunsplit(("ws", f"127.0.0.1:{port_for(slot, port_base)}",
                                    parsed.path, parsed.query, ""))


def client_text_frame(payload: bytes, *, mask: bytes | None = None) -> bytes:
    mask = os.urandom(4) if mask is None else mask
    if len(mask) != 4:
        raise ValueError("a WebSocket mask is four bytes")
    length = len(payload)
    head = bytearray([0x81])
    if length < 126:
        head.append(0x80 | length)
    elif length < 65536:
        head.append(0x80 | 126)
        head.extend(struct.pack(">H", length))
    else:
        head.append(0x80 | 127)
        head.extend(struct.pack(">Q", length))
    head.extend(mask)
    head.extend(byte ^ mask[i % 4] for i, byte in enumerate(payload))
    return bytes(head)


def _read_exact(sock: socket.socket, size: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < size:
        part = sock.recv(size - len(chunks))
        if not part:
            raise RuntimeError("Chrome closed the WebSocket")
        chunks.extend(part)
    return bytes(chunks)


def read_frame(sock: socket.socket) -> tuple[int, bytes]:
    first, second = _read_exact(sock, 2)
    opcode, length = first & 0x0f, second & 0x7f
    masked = bool(second & 0x80)
    if length == 126:
        length = struct.unpack(">H", _read_exact(sock, 2))[0]
    elif length == 127:
        length = struct.unpack(">Q", _read_exact(sock, 8))[0]
    mask = _read_exact(sock, 4) if masked else b""
    payload = _read_exact(sock, length)
    if mask:
        payload = bytes(byte ^ mask[i % 4] for i, byte in enumerate(payload))
    return opcode, payload


def call(slot: int, target: dict[str, Any], method: str, params: dict[str, Any] | None = None,
         *, port_base: int = 19500, timeout: float = 30.0,
         include_events: bool = False, before: list[dict] | None = None) -> dict[str, Any]:
    parsed = urllib.parse.urlsplit(websocket_url(target, slot, port_base))
    key = base64.b64encode(os.urandom(16)).decode()
    request = (f"GET {parsed.path}{'?' + parsed.query if parsed.query else ''} HTTP/1.1\r\n"
               f"Host: {parsed.netloc}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode()
    with socket.create_connection((parsed.hostname or "127.0.0.1", parsed.port or 80), timeout=timeout) as sock:
        sock.sendall(request)
        response = bytearray()
        while b"\r\n\r\n" not in response:
            response.extend(_read_exact(sock, 1))
            if len(response) > 16384:
                raise RuntimeError("oversized WebSocket handshake")
        if not response.startswith(b"HTTP/1.1 101"):
            raise RuntimeError(f"Chrome refused the WebSocket: {bytes(response[:200])!r}")
        accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest())
        if b"sec-websocket-accept: " + accept.lower() not in bytes(response).lower():
            raise RuntimeError("Chrome returned a bad WebSocket accept key")
        commands = iter([*(before or []), {'method': method, 'params': params or {}}])
        message_id = 0
        def send_next():
            nonlocal message_id
            command = next(commands, None)
            if command is None:
                return False
            message_id += 1
            wire = json.dumps({'id': message_id, **command}, separators=(',', ':')).encode()
            sock.sendall(client_text_frame(wire))
            return True
        send_next()
        events = []
        while True:
            opcode, payload = read_frame(sock)
            if opcode == 8:
                raise RuntimeError("Chrome closed the WebSocket before replying")
            if opcode == 9:
                sock.sendall(bytes([0x8A, len(payload)]) + payload)
                continue
            if opcode != 1:
                continue
            reply = json.loads(payload)
            if reply.get("id") != message_id:
                if include_events:
                    events.append(reply)
                continue
            if "error" in reply:
                raise RuntimeError(f"CDP {method} failed: {reply['error']}")
            if send_next():
                continue
            result = reply.get("result")
            if include_events:
                return {'result': result, 'events': events}
            return result if isinstance(result, dict) else {"value": result}


def evaluate(slot: int, target: dict[str, Any], expression: str, *, port_base: int = 19500,
             return_by_value: bool = True) -> Any:
    result = call(slot, target, "Runtime.evaluate",
                  {"expression": expression, "returnByValue": return_by_value, "awaitPromise": True},
                  port_base=port_base)
    remote = result.get("result") or {}
    if result.get("exceptionDetails"):
        raise RuntimeError(f"CDP evaluation failed: {result['exceptionDetails']}")
    return remote.get("value") if return_by_value else remote
