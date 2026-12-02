#!/usr/bin/env python3
"""HTTP front for the local workstation pool and episode lease gate.

    POST /vm {"id": n}  GET /vm/{n}  POST /vm/{n}/snapshot {"name"}
    POST /vm/{n}/restore {"name"}  DELETE /vm/{n}  GET /vms  GET /health

    POST   /episodes {"slot": n, "run": "..."}  -> {lease, ttl, waited_for_saves}
    POST   /episodes/{lease}/renew              -> {lease, ttl}
    DELETE /episodes/{lease}                    -> {lease, ended}
    GET    /episodes                            -> [{lease, slot, run, seconds, expires_in}]
"""
from __future__ import annotations

import argparse
import re
import sys
import threading
import traceback
from http.server import ThreadingHTTPServer

from shellorscreen.workstation.benchpool import BenchPool

from shellorscreen.workstation import service
from shellorscreen.workstation.vmpool import VMError

EPISODE_RE = re.compile(r"^/episodes/([0-9a-f]+)$")
RENEW_RE = re.compile(r"^/episodes/([0-9a-f]+)/renew$")
POWER_OFF_RE = re.compile(r"^/vm/(\d+)/power-off$")


class Handler(service.Handler):
    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/episodes":
            return self._dispatch(lambda: (200, self.pool.episodes.active()))
        return super().do_GET()

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/episodes":
            def begin():
                body = self._body()
                if not isinstance(body.get("slot"), int):
                    raise VMError("an episode needs its slot")
                return 200, self.pool.begin_episode(body["slot"], str(body.get("run") or ""))
            return self._dispatch(begin)
        match = POWER_OFF_RE.match(path)
        if match:
            return self._dispatch(lambda: (200, self.pool.stop_idle(int(match.group(1)))))
        match = RENEW_RE.match(path)
        if match:
            return self._dispatch(lambda: (200, self.pool.episodes.renew(match.group(1))))
        return super().do_POST()

    def do_DELETE(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        match = EPISODE_RE.match(path)
        if match:
            return self._dispatch(lambda: (200, self.pool.episodes.end(match.group(1))))
        return super().do_DELETE()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--workstation", required=True, help="the workstation overlay (qcow2)")
    ap.add_argument("--base", required=True, help="OSWorld's Ubuntu.qcow2, the overlay's backing file")
    ap.add_argument("--storage-root", required=True)
    ap.add_argument("--overlay-root", help="optional host directory for per-slot /boot.qcow2 files")
    ap.add_argument("--port", type=int, default=15400)
    ap.add_argument("--slots", help="comma-separated slots managed by this service")
    ap.add_argument("--resident-qemu", help="QMP sockets and server URLs for resident QEMU processes")
    args = ap.parse_args()
    slots = [int(value) for value in args.slots.split(",") if value.strip()] if args.slots is not None else None
    if args.resident_qemu:
        from shellorscreen.workstation.resident_pool import ResidentPool
        Handler.pool = ResidentPool(args.resident_qemu, slots=slots)
    else:
        Handler.pool = BenchPool(args.workstation, args.base, args.storage_root, args.overlay_root,
                                slots=slots)
    Handler.pool.stop_idle()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.daemon_threads = True
    sys.stderr.write(f"workstation pool listening on http://127.0.0.1:{args.port}\n")
    stopped = threading.Event()

    def reap_expired():
        while not stopped.wait(30):
            try:
                Handler.pool.episodes.active()
            except Exception:
                traceback.print_exc()

    reaper = threading.Thread(target=reap_expired, daemon=True)
    reaper.start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stopped.set()
        reaper.join()
        server.server_close()
        Handler.pool.stop_idle()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
