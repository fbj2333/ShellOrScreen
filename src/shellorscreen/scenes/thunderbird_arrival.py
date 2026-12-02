"""Reusable real Thunderbird POP3 arrival event for generated templates."""
from __future__ import annotations

import base64
import json
import re
from pathlib import Path
from typing import Any, Callable

from shellorscreen.scenes import desktop
from shellorscreen.scenes import env


HERE = Path(__file__).resolve().parent
SERVER_SOURCE = (HERE / "tasks/rule-new-info-thunderbird-keep-new-mail-visible/seed/arrival_pop3.py")


def rfc_message_from_mbox_record(record: bytes) -> bytes:
    """Strip one mbox envelope and local Mozilla headers from an event payload."""
    end = record.find(b"\n")
    if end < 0 or not record.startswith(b"From "):
        raise ValueError("arrival payload is not one mbox record")
    return re.sub(br"(?m)^X-Mozilla-[^\n]*\n", b"", record[end + 1:])


def start_controlled_pop3(server: str, message: bytes, *, port: int = 8110,
                          source_path: Path = SERVER_SOURCE) -> dict[str, Any]:
    """Start the existing one-message POP3 fixture for arbitrary RFC message bytes."""
    source = source_path.read_bytes()
    command_source = """import base64,json,subprocess,sys,socket,time,tempfile,os
event_fd,event_path=tempfile.mkstemp(prefix="controlled-pop3-",suffix=".jsonl");os.close(event_fd)
error_fd,error_path=tempfile.mkstemp(prefix="controlled-pop3-",suffix=".stderr");os.close(error_fd)
source=base64.b64decode(sys.argv[1])
with open(error_path,"ab",buffering=0) as errors:
    p=subprocess.Popen(["python3","-","--port",sys.argv[2],"--payload-base64",sys.argv[3],"--events",event_path],
      stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=errors,start_new_session=True)
p.stdin.write(source);p.stdin.close()
for _ in range(50):
    try:
        probe=socket.create_connection(("127.0.0.1",int(sys.argv[2])),timeout=.2);probe.close();break
    except OSError:time.sleep(.1)
else:raise RuntimeError("controlled POP3 did not bind")
print(json.dumps({"pid":p.pid,"events_path":event_path,"stderr_path":error_path}))
"""
    result = env.shell(
        server,
        desktop.inline_python(
            command_source,
            base64.b64encode(source).decode(),
            str(port),
            base64.b64encode(message).decode(),
        ),
        "could not start controlled POP3 arrival",
    )
    if result.get("returncode") != 0:
        raise RuntimeError(result)
    value = json.loads((result.get("stdout") or "").strip().splitlines()[-1])
    return {"port": port, **value}


def fetch_current_inbox(server: str, thunderbird_windows: Callable[[str], list[str]]) -> None:
    windows = thunderbird_windows(server)
    if len(windows) != 1 or desktop.line_id(windows[0]) is None:
        raise RuntimeError(f"expected one Thunderbird window for explicit fetch: {windows!r}")
    env.activate(server, desktop.line_id(windows[0]))
    desktop.run_gui(server, "pyautogui.press('f5')")


def stop_controlled_pop3(server: str, delivery: dict[str, Any]) -> dict[str, Any]:
    """Stop the fixture and return bounded protocol evidence without credentials."""
    env.shell(server, "kill -TERM " + str(int(delivery["pid"])),
              "could not stop completed controlled POP3 server")
    source = """import json,sys
from pathlib import Path
result={}
for name,path in zip(('events','stderr'),sys.argv[1:]):
    try:result[name]=Path(path).read_text()
    except OSError as exc:result[name]={'error':type(exc).__name__,'errno':exc.errno}
print(json.dumps(result))
"""
    value = env.shell(
        server,
        desktop.inline_python(source, delivery["events_path"], delivery["stderr_path"]),
        "could not read controlled arrival protocol evidence",
    )
    return json.loads((value.get("stdout") or "").strip().splitlines()[-1])


def deliver_message(server: str, record: bytes, *, thunderbird_windows: Callable[[str], list[str]],
                    wait_delivered: Callable[[], dict[str, Any]], port: int = 8110) -> dict[str, Any]:
    """Apply one real mail-arrival event, returning success only after observation."""
    message = (rfc_message_from_mbox_record(record) if record.startswith(b"From ")
               else bytes(record))
    delivery = start_controlled_pop3(server, message, port=port)
    observed = None
    try:
        fetch_current_inbox(server, thunderbird_windows)
        observed = wait_delivered()
    finally:
        protocol = stop_controlled_pop3(server, delivery)
    return {"applied": True, "event": "deliver-message", "delivery": {
        "port": port, "mechanism": "POP3 explicit Get Messages",
        "observed": observed, "protocol": protocol,
    }}
