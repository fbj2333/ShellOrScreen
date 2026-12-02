"""OSWorld desktop VMs on a shared host, with mid-trajectory snapshots.

This replaces ``desktop_env.providers.docker.DockerProvider`` for the host side
only.  The guest is untouched: the image, the container options and the
definition of "ready" are copied from that provider at OSWorld commit fc31a90,
so a worker driving one of these VMs is driving the same desktop OSWorld itself
would have started.  Three things differ, each because the provider cannot be
used as-is on a box shared with thirty other people:

* the provider publishes every port on 0.0.0.0, which puts ``/execute`` — a
  remote shell into the guest — in front of everyone on the network.  Here every
  port is published on 127.0.0.1 and reaches the outside only through an ssh
  forward;
* the provider allocates ports by scanning upwards from 5000 under a lock file
  in ``/tmp`` that it shares with every other user's OSWorld run.  Here a slot
  index fixes the ports, so the worker can forward them statically;
* ``save_state`` raises ``NotImplementedError`` and ``revert_to_snapshot`` just
  stops the container, so a trajectory cannot be forked mid-run.  That is the
  whole point of the exercise, and clearing it needed two changes to how QEMU
  is started — see ``QEMU_ARGUMENTS`` and ``seed_pflash``.

The pinned OSWorld checkout is not modified.
"""

from __future__ import annotations

import json
import os
import selectors
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any

import docker
import requests

IMAGE = "happysixd/osworld-docker"

# desktop_env/providers/docker/provider.py:32 at fc31a90.
PROVIDER_ENVIRONMENT = {"DISK_SIZE": "32G", "RAM_SIZE": "4G", "CPU_CORES": "4"}

MAX_SLOTS = int(os.environ.get("ENVHOST_MAX_SLOTS", "8"))
# Measured 2026-09-18 while pass 2 held all eight slots: the eight VMs together
# used 1.13 host cores and 25.7 GB, on a 256-core / 1007 GB box whose load
# average was 8.36 (almost all of it other users -- this box is shared). A VM
# is idle most of a step: the driver's step is ~17 s of which ~4 s is model
# inference and the rest is the action's own settle, so the guest is waiting,
# not computing. RAM_SIZE/CPU_CORES below size the *guest*; they are not host
# reservations, so raising the slot count costs about 3.2 GB and a seventh of a
# core per slot. 24 slots is therefore ~77 GB and ~3.4 cores.
#
# Two things do NOT follow from the host having room, and both must be done
# before raising this:
#   * the worker's key on this host is restricted with an explicit
#     `permitopen` list -- 33 ports for 8 slots. 24 slots needs 97, or the
#     tunnel refuses the forwards for the new ports.
#   * the service loads this module at import, so the value only changes on a
#     restart, which drops nothing but must not happen mid-pass.
if not 1 <= MAX_SLOTS <= 1000:
    raise ValueError(f"ENVHOST_MAX_SLOTS={MAX_SLOTS} outside 1..1000")
# The four port ranges below are 3000 apart, so slots stay collision-free while
# MAX_SLOTS <= 3000; the 1000 cap above keeps that true with room to spare.
NAME_PREFIX = os.environ.get("ENVHOST_NAME_PREFIX", "se-envhost-vm")

GUEST_PORTS = {"server": 5000, "vnc": 8006, "chromium": 9222, "vlc": 8080}
_PORT_SHIFT = int(os.environ.get("ENVHOST_PORT_SHIFT", "0"))
PORT_BASE = {k: v + _PORT_SHIFT
             for k, v in {"server": 15000, "vnc": 18000,
                          "chromium": 19000, "vlc": 20000}.items()}
# ENVHOST_NAME_PREFIX and ENVHOST_PORT_SHIFT exist so a second pool can be
# brought up beside a running one -- to test a higher slot count without
# restarting the service that a pass is currently driving. A second pool must
# set both: the prefix keeps it from adopting or deleting the first pool's
# containers (`_container(slot)` looks a container up by name), and the shift
# keeps their published ports apart. Nothing else in the file assumes a
# particular value.

# QEMU's monitor, on the container's loopback only; never published.
QMP_PORT = 7200

# The image assembles its QEMU command line in /run/config.sh and appends
# $ARGUMENTS last.  QEMU keeps the last -cpu it is given, so re-stating -cpu
# here overrides the image's own "migratable=no,+invtsc": with those flags
# savevm refuses outright with
#   Error: State blocked by non-migratable CPU device (invtsc flag)
# because savevm runs through the migration machinery.  The guest loses the
# invariant-TSC hint and uses kvmclock instead, which is what an ordinary
# migratable VM does.  The QMP socket is added in the same breath: the image
# only exposes an HMP telnet monitor, whose readline echo has to be scraped.
QEMU_ARGUMENTS = (
    "-cpu host,kvm=on,l3-cache=on,+hypervisor "
    f"-qmp tcp:127.0.0.1:{QMP_PORT},server=on,wait=off"
)

# /run/boot.sh copies this file to $STORAGE/uefi.rom on first start and attaches
# it with -pflash, which gives a *raw* writable drive.  savevm then refuses with
#   Error: Device 'pflash0' is writable but does not support snapshots
# Seeding the same firmware as qcow2 — identical virtual size, a format that can
# hold snapshots — clears it, and boot.sh leaves a file that already exists
# alone.  This is the second and last blocker; after it savevm succeeds.
OVMF_ROM_IN_IMAGE = "/usr/share/OVMF/edk2-x86_64-code.fd"
PFLASH_NAME = "uefi.rom"
PFLASH_VARS_NAME = "uefi.vars"


class VMError(RuntimeError):
    pass


@dataclass
class VMPorts:
    server_port: int
    vnc_port: int
    chromium_port: int
    vlc_port: int


def ports_for_slot(slot: int) -> VMPorts:
    if not 0 <= slot < MAX_SLOTS:
        raise VMError(f"slot {slot} outside 0..{MAX_SLOTS - 1}")
    return VMPorts(
        server_port=PORT_BASE["server"] + slot,
        vnc_port=PORT_BASE["vnc"] + slot,
        chromium_port=PORT_BASE["chromium"] + slot,
        vlc_port=PORT_BASE["vlc"] + slot,
    )


class Qmp:
    """QMP over ``docker exec ... nc``.

    The monitor listens on the container's loopback, so nothing has to be
    published to reach it; ``docker exec -i`` gives a bidirectional pipe into
    that namespace, which is all a line protocol needs.

    QEMU serves one QMP client at a time, and killing the local ``docker exec``
    does not kill the ``nc`` it started inside the container.  A caller that
    dies without closing therefore leaves the monitor occupied, and the next
    client blocks before the greeting with nothing to say why.  Two habits keep
    that from happening: reap stray clients in this container before connecting,
    and read with a deadline so a monitor that is wedged for any other reason
    fails loudly instead of hanging.
    """

    GREETING_TIMEOUT = 30.0

    def __init__(self, container_name: str, timeout: float = 900.0):
        self.container_name = container_name
        self.timeout = timeout
        self._reap()
        self.proc = subprocess.Popen(
            ["docker", "exec", "-i", container_name, "nc", "-q", "0", "127.0.0.1", str(QMP_PORT)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
        )
        greeting = self._readline(self.GREETING_TIMEOUT)
        if greeting is None or "QMP" not in greeting:
            self.close()
            raise VMError(f"no QMP greeting from {container_name} in {self.GREETING_TIMEOUT}s: {greeting!r}")
        self.command("qmp_capabilities")

    def _reap(self) -> None:
        subprocess.run(
            ["docker", "exec", self.container_name, "pkill", "-f", f"nc .*{QMP_PORT}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
            check=False,
        )

    def _readline(self, timeout: float) -> str | None:
        selector = selectors.DefaultSelector()
        selector.register(self.proc.stdout, selectors.EVENT_READ)
        try:
            if not selector.select(timeout):
                return None
        finally:
            selector.close()
        line = self.proc.stdout.readline()
        return line.decode(errors="replace") if line else None

    def command(self, execute: str, **arguments: Any) -> Any:
        msg: dict[str, Any] = {"execute": execute}
        if arguments:
            msg["arguments"] = arguments
        self.proc.stdin.write((json.dumps(msg) + "\n").encode())
        self.proc.stdin.flush()
        deadline = time.monotonic() + self.timeout
        while True:
            line = self._readline(max(1.0, deadline - time.monotonic()))
            if line is None:
                raise VMError(f"QMP {execute} gave no reply within {self.timeout}s")
            reply = json.loads(line)
            if "event" in reply:
                continue
            if "error" in reply:
                raise VMError(f"QMP {execute} failed: {reply['error']}")
            return reply.get("return")

    def hmp(self, command_line: str) -> str:
        return self.command("human-monitor-command", **{"command-line": command_line})

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()
        self._reap()

    def __enter__(self) -> "Qmp":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


class VMPool:
    def __init__(self, image_path: str, storage_root: str, name_prefix: str = NAME_PREFIX):
        self.image_path = os.path.abspath(image_path)
        if not os.path.isfile(self.image_path):
            raise VMError(f"guest image not found: {self.image_path}")
        self.storage_root = Path(storage_root).absolute()
        self.storage_root.mkdir(parents=True, exist_ok=True)
        self.name_prefix = name_prefix
        self.client = docker.from_env(timeout=600)
        self._lock = threading.Lock()
        # QEMU serves one QMP client per VM, so snapshot and restore on the same
        # slot have to queue rather than race.
        self._qmp_locks: dict[int, threading.Lock] = {slot: threading.Lock() for slot in range(MAX_SLOTS)}

    # ---- naming and layout -------------------------------------------------

    def name_for(self, slot: int) -> str:
        return f"{self.name_prefix}{slot}"

    def storage_for(self, slot: int) -> Path:
        return self.storage_root / f"vm{slot}"

    def _container(self, slot: int):
        try:
            return self.client.containers.get(self.name_for(slot))
        except docker.errors.NotFound:
            return None

    # ---- firmware ----------------------------------------------------------

    def _template_pflash(self) -> Path:
        """A qcow2 copy of the image's own UEFI firmware, built once."""
        template = self.storage_root / "_pflash-template"
        rom = template / PFLASH_NAME
        if rom.is_file():
            return rom
        template.mkdir(parents=True, exist_ok=True)
        self.client.containers.run(
            IMAGE,
            entrypoint="sh",
            command=[
                "-c",
                f"qemu-img convert -f raw -O qcow2 {OVMF_ROM_IN_IMAGE} /out/{PFLASH_NAME} && "
                f"cp {OVMF_ROM_IN_IMAGE} /out/{PFLASH_VARS_NAME} && "
                f"chmod 666 /out/{PFLASH_NAME} /out/{PFLASH_VARS_NAME}",
            ],
            volumes={str(template): {"bind": "/out", "mode": "rw"}},
            remove=True,
        )
        if not rom.is_file():
            raise VMError("failed to build the qcow2 pflash template")
        return rom

    def seed_pflash(self, slot: int) -> None:
        storage = self.storage_for(slot)
        storage.mkdir(parents=True, exist_ok=True)
        template = self._template_pflash()
        for name in (PFLASH_NAME, PFLASH_VARS_NAME):
            target = storage / name
            if not target.is_file():
                shutil.copyfile(template.parent / name, target)
                os.chmod(target, 0o666)

    # ---- lifecycle ---------------------------------------------------------

    def start(self, slot: int | None = None) -> dict[str, Any]:
        with self._lock:
            if slot is None:
                slot = self._free_slot()
            existing = self._container(slot)
            if existing is not None:
                raise VMError(f"slot {slot} already holds container {existing.name}")
            self.seed_pflash(slot)
            ports = ports_for_slot(slot)
            environment = dict(PROVIDER_ENVIRONMENT)
            environment["ARGUMENTS"] = QEMU_ARGUMENTS
            self.client.containers.run(
                IMAGE,
                name=self.name_for(slot),
                environment=environment,
                cap_add=["NET_ADMIN"],
                devices=["/dev/kvm"],
                volumes={
                    self.image_path: {"bind": "/System.qcow2", "mode": "ro"},
                    str(self.storage_for(slot)): {"bind": "/storage", "mode": "rw"},
                },
                ports={
                    f"{GUEST_PORTS['server']}/tcp": ("127.0.0.1", ports.server_port),
                    f"{GUEST_PORTS['vnc']}/tcp": ("127.0.0.1", ports.vnc_port),
                    f"{GUEST_PORTS['chromium']}/tcp": ("127.0.0.1", ports.chromium_port),
                    f"{GUEST_PORTS['vlc']}/tcp": ("127.0.0.1", ports.vlc_port),
                },
                detach=True,
            )
            return {"id": slot, **asdict(ports)}

    def _free_slot(self) -> int:
        for slot in range(MAX_SLOTS):
            if self._container(slot) is None:
                return slot
        raise VMError(f"all {MAX_SLOTS} slots are in use")

    def stop(self, slot: int) -> dict[str, Any]:
        with self._lock:
            container = self._container(slot)
            if container is None:
                raise VMError(f"slot {slot} holds no container")
            t0 = time.monotonic()
            container.stop(timeout=30)
            container.remove(v=True)
            return {"id": slot, "stopped": True, "seconds": round(time.monotonic() - t0, 2)}

    # ---- readiness ---------------------------------------------------------

    def screenshot_ok(self, slot: int) -> bool:
        """OSWorld's own definition of ready, provider.py:71-77 at fc31a90."""
        port = ports_for_slot(slot).server_port
        try:
            return requests.get(f"http://127.0.0.1:{port}/screenshot", timeout=(10, 10)).status_code == 200
        except Exception:
            return False

    def state(self, slot: int) -> dict[str, Any]:
        container = self._container(slot)
        if container is None:
            return {"id": slot, "state": "absent"}
        container.reload()
        started_at = container.attrs["State"].get("StartedAt", "")
        uptime = None
        if started_at:
            try:
                stamp = time.strptime(started_at[:19], "%Y-%m-%dT%H:%M:%S")
                uptime = round(time.time() - time.mktime(stamp) + time.timezone, 1)
            except ValueError:
                uptime = None
        if container.status != "running":
            return {"id": slot, "state": "stopped", "docker_status": container.status, "uptime": uptime}
        state = "ready" if self.screenshot_ok(slot) else "booting"
        return {"id": slot, "state": state, "uptime": uptime, **asdict(ports_for_slot(slot))}

    def wait_ready(self, slot: int, timeout: float = 600.0, poll: float = 1.0) -> float:
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            if self.screenshot_ok(slot):
                return round(time.monotonic() - t0, 2)
            container = self._container(slot)
            if container is None:
                raise VMError(f"slot {slot} container vanished while booting")
            container.reload()
            if container.status != "running":
                raise VMError(f"slot {slot} container exited while booting: {container.status}")
            time.sleep(poll)
        raise VMError(f"slot {slot} not ready within {timeout}s")

    # ---- snapshots ---------------------------------------------------------

    def _qmp(self, slot: int, timeout: float = 900.0):
        container = self._container(slot)
        if container is None:
            raise VMError(f"slot {slot} holds no container")
        return Qmp(container.name, timeout=timeout)

    def _snapshot_bytes(self, qmp: Qmp, name: str) -> int | None:
        """Exact vm-state-size from query-block; ``info snapshots`` only rounds."""
        for device in qmp.command("query-block") or []:
            image = (device.get("inserted") or {}).get("image") or {}
            for snapshot in image.get("snapshots", []):
                if snapshot.get("name") == name:
                    return snapshot.get("vm-state-size")
        return None

    def snapshot(self, slot: int, name: str) -> dict[str, Any]:
        with self._qmp_locks[slot], self._qmp(slot) as qmp:
            t0 = time.monotonic()
            out = qmp.hmp(f"savevm {name}")
            seconds = round(time.monotonic() - t0, 2)
            if out and out.strip():
                raise VMError(f"savevm {name} failed: {out.strip()}")
            return {
                "id": slot,
                "name": name,
                "seconds": seconds,
                "bytes": self._snapshot_bytes(qmp, name),
            }

    def restore(self, slot: int, name: str) -> dict[str, Any]:
        with self._qmp_locks[slot], self._qmp(slot) as qmp:
            t0 = time.monotonic()
            out = qmp.hmp(f"loadvm {name}")
            seconds = round(time.monotonic() - t0, 2)
            if out and out.strip():
                raise VMError(f"loadvm {name} failed: {out.strip()}")
            return {"id": slot, "name": name, "seconds": seconds}

    def snapshots(self, slot: int) -> list[dict[str, Any]]:
        with self._qmp_locks[slot], self._qmp(slot) as qmp:
            found = []
            for device in qmp.command("query-block") or []:
                image = (device.get("inserted") or {}).get("image") or {}
                for snapshot in image.get("snapshots", []):
                    found.append({"name": snapshot.get("name"), "bytes": snapshot.get("vm-state-size")})
            return found

    # ---- inventory ---------------------------------------------------------

    def list(self) -> list[dict[str, Any]]:
        return [self.state(slot) for slot in range(MAX_SLOTS) if self._container(slot) is not None]
