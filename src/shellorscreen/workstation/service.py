"""HTTP front for :mod:`vmpool`, bound to 127.0.0.1 only.

The worker reaches this through a single ssh port forward.  Docker access never
leaves this machine: the worker can start, snapshot, restore and stop VMs, and
nothing else.

    python3 service.py --image /path/Ubuntu.qcow2 --storage-root /path/storage

Endpoints (JSON in, JSON out):

    POST   /vm                      -> {id, server_port, vnc_port, chromium_port, vlc_port}
    GET    /vm/{id}                 -> {id, state, uptime, ...}   state: booting|ready|stopped|absent
    POST   /vm/{id}/snapshot {name} -> {id, name, seconds, bytes}
    POST   /vm/{id}/restore  {name} -> {id, name, seconds}
    DELETE /vm/{id}                 -> {id, stopped, seconds}
    GET    /vms                     -> [ {id, state, ...}, ... ]
    GET    /vm/{id}/snapshots       -> [ {name, bytes}, ... ]
    GET    /health                  -> {ok, slots}
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from shellorscreen.workstation.vmpool import MAX_SLOTS, VMError, VMPool

VM_RE = re.compile(r"^/vm/(\d+)$")
SNAPSHOT_RE = re.compile(r"^/vm/(\d+)/snapshot$")
RESTORE_RE = re.compile(r"^/vm/(\d+)/restore$")
SNAPSHOTS_RE = re.compile(r"^/vm/(\d+)/snapshots$")


class Handler(BaseHTTPRequestHandler):
    pool: VMPool  # set on the class before serving

    server_version = "osworld-envhost/1"
    protocol_version = "HTTP/1.1"

    # -- plumbing ----------------------------------------------------------

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write("%s %s\n" % (self.log_date_time_string(), fmt % args))

    def _send(self, status: int, payload: Any) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        return json.loads(self.rfile.read(length) or b"{}")

    def _dispatch(self, handler) -> None:
        try:
            status, payload = handler()
        except VMError as exc:
            self._send(400, {"error": str(exc)})
        except Exception as exc:  # noqa: BLE001 - the worker needs the reason, not a 500 with no text
            traceback.print_exc()
            self._send(500, {"error": f"{type(exc).__name__}: {exc}"})
        else:
            self._send(status, payload)

    # -- routes ------------------------------------------------------------

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/health":
            return self._dispatch(lambda: (200, {"ok": True, "slots": MAX_SLOTS}))
        if path == "/vms":
            return self._dispatch(lambda: (200, self.pool.list()))
        match = SNAPSHOTS_RE.match(path)
        if match:
            slot = int(match.group(1))
            return self._dispatch(lambda: (200, self.pool.snapshots(slot)))
        match = VM_RE.match(path)
        if match:
            slot = int(match.group(1))
            return self._dispatch(lambda: (200, self.pool.state(slot)))
        self._send(404, {"error": f"no route for GET {path}"})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/vm":
            def start():
                body = self._body()
                return 200, self.pool.start(slot=body.get("id"))
            return self._dispatch(start)
        match = SNAPSHOT_RE.match(path)
        if match:
            slot = int(match.group(1))

            def snapshot():
                name = self._body().get("name")
                if not name:
                    raise VMError("snapshot needs a name")
                return 200, self.pool.snapshot(slot, name)
            return self._dispatch(snapshot)
        match = RESTORE_RE.match(path)
        if match:
            slot = int(match.group(1))

            def restore():
                name = self._body().get("name")
                if not name:
                    raise VMError("restore needs a name")
                return 200, self.pool.restore(slot, name)
            return self._dispatch(restore)
        self._send(404, {"error": f"no route for POST {path}"})

    def do_DELETE(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        match = VM_RE.match(path)
        if match:
            slot = int(match.group(1))
            return self._dispatch(lambda: (200, self.pool.stop(slot)))
        self._send(404, {"error": f"no route for DELETE {path}"})


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True, help="path to Ubuntu.qcow2")
    parser.add_argument("--storage-root", required=True, help="directory holding per-VM /storage")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=15100)
    args = parser.parse_args()

    if args.host != "127.0.0.1":
        parser.error("this service is loopback-only; reach it through an ssh forward")

    Handler.pool = VMPool(image_path=args.image, storage_root=args.storage_root)
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    server.daemon_threads = True
    sys.stderr.write(f"env-host listening on http://{args.host}:{args.port}\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
