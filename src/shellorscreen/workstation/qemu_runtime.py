"""QEMU process launch and QMP transport shared by a holder and the host."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import time


class UnixQmp:
    def __init__(self, path, timeout=900.0):
        self.timeout = timeout
        self.sock = socket.socket(socket.AF_UNIX)
        self.buffer = b""
        try:
            self.sock.settimeout(min(timeout, 5))
            self.sock.connect(str(path))
            if "QMP" not in self._read(time.monotonic() + min(timeout, 5)):
                raise RuntimeError("QMP greeting missing")
            self.command("qmp_capabilities")
        except Exception:
            self.close()
            raise

    def _read(self, deadline):
        while b"\n" not in self.buffer:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("QMP response timed out")
            self.sock.settimeout(remaining)
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("QMP connection closed")
            self.buffer += chunk
        line, self.buffer = self.buffer.split(b"\n", 1)
        return json.loads(line)

    def command(self, execute, **arguments):
        request = {"execute": execute}
        if arguments:
            request["arguments"] = arguments
        self.sock.settimeout(self.timeout)
        self.sock.sendall((json.dumps(request) + "\n").encode())
        deadline = time.monotonic() + self.timeout
        while True:
            reply = self._read(deadline)
            if "event" in reply:
                continue
            if "error" in reply:
                raise RuntimeError(f"QMP {execute}: {reply['error']}")
            return reply["return"]

    def hmp(self, command_line):
        return self.command("human-monitor-command", **{"command-line": command_line})

    def close(self):
        self.sock.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def launch(config):
    """Launch preconfigured QEMU; neither Docker nor image creation is involved."""
    qmp = Path(config["qmp"])
    qmp.parent.mkdir(parents=True, exist_ok=True)
    if qmp.exists():
        try:
            with UnixQmp(qmp, timeout=5) as monitor:
                return {"started": False, "status": monitor.command("query-status")}
        except ConnectionRefusedError:
            qmp.unlink()  # An exited QEMU can leave its Unix socket behind.
    log_path = Path(config["log"])
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("ab") as log:
        process = subprocess.Popen(config["argv"], stdin=subprocess.DEVNULL,
                                   stdout=log, stderr=subprocess.STDOUT,
                                   env={**os.environ, **config.get("env", {})},
                                   start_new_session=True)
    Path(config["pid_file"]).write_text(str(process.pid) + "\n")
    deadline = time.monotonic() + 30
    while not qmp.exists():
        if process.poll() is not None:
            raise RuntimeError(f"QEMU exited with code {process.returncode}; {log_path.read_text()[-4000:]}")
        if time.monotonic() >= deadline:
            raise TimeoutError("QEMU did not expose QMP within 30 seconds")
        time.sleep(.1)
    os.chmod(qmp, 0o660)
    if "socket_gid" in config:
        os.chown(qmp, -1, config["socket_gid"])
    with UnixQmp(qmp, timeout=5) as monitor:
        return {"started": True, "pid": process.pid, "status": monitor.command("query-status")}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    args = parser.parse_args()
    print(json.dumps(launch(json.loads(args.config.read_text()))), flush=True)
