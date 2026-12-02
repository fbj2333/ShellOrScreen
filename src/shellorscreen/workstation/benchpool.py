"""VMs that boot the stage 3 workstation instead of OSWorld's stock image.

The env-host pool (workstation/vmpool.py) starts OSWorld's container with
Ubuntu.qcow2 as the system disk. This pool starts the same container, with the
same options, on the workstation's disk instead: an overlay over Ubuntu.qcow2
holding everything build.py did, kept on the host so that any number of VMs can
boot it and each take its own snapshots. It runs beside the env-host pool
without touching it -- its own container names, ports shifted by 500, its own
storage and its own service port:

    slot i:  OSWorld server 15500+i   Gitea 21500+i   VNC 18500+i
             Chromium 19500+i         VLC 20500+i     service 15400

Gitea's port is published for the grader, which reads issues with the admin
token from the driver's side. The agent never sees that address.

    ENVHOST_NAME_PREFIX=se-bench-vm ENVHOST_PORT_SHIFT=500 \\
    python3 bench_service.py --workstation images/ws-20260923.qcow2 \\
        --base /srv/shellorscreen/images/Ubuntu.qcow2 \\
        --storage-root pool/storage
"""
from __future__ import annotations

import contextlib
import fcntl
import os
import sys
import threading
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any

os.environ.setdefault("ENVHOST_NAME_PREFIX", "se-bench-vm")
os.environ.setdefault("ENVHOST_PORT_SHIFT", "500")

from shellorscreen.workstation import vmpool  # noqa: E402
from shellorscreen.workstation.vmpool import (GUEST_PORTS, IMAGE, PROVIDER_ENVIRONMENT, QEMU_ARGUMENTS,  # noqa: E402
                    VMError, VMPool, ports_for_slot)

# One savevm at a time on this machine. The VMs' overlays share one spinning
# disk: a save alone takes about 80 s, and saves at once make it seek until each
# takes 12-15 min (and the guests stall behind them). A file lock, because the
# same disk is also saved to by processes outside this service; the old env-host
# driver used this same file for the same reason.
SAVE_LOCK = os.environ.get("SNAPSHOT_LOCK", "/tmp/.se-savevm.lock")

class EpisodeGate:
    """No snapshot is saved while an episode runs, and no episode starts while
    a snapshot is being saved.

    A save fills the one spinning disk every VM's overlay lives on; a guest
    whose own writes queue behind it stalls -- keystrokes lost, Gitea answering
    500 -- and an episode run then measures the disk, not the agent. The episode
    runner holds a lease for each episode it runs: `begin` before the episode's
    restore, `renew` as it goes, `end` when it is over. A lease that is not
    renewed within `ttl` seconds expires, so a runner that dies does not block
    saves forever. Saves are still one at a time across the machine (SAVE_LOCK);
    this gate only keeps them apart from episodes.
    """

    def __init__(self, ttl: float = 600.0, clock=time.monotonic, *, on_begin=None, on_end=None):
        self.ttl = ttl
        self.clock = clock
        self._cv = threading.Condition()
        self._leases: dict[str, dict[str, Any]] = {}
        self._saving = 0
        self._on_begin = on_begin
        self._on_end = on_end

    def _expire(self) -> None:
        now = self.clock()
        for lease in [k for k, v in self._leases.items() if v["expires"] <= now]:
            self._end(lease)

    def _end(self, lease: str) -> bool:
        row = self._leases.get(lease)
        if row is None:
            return False
        if self._on_end is not None:
            self._on_end(row["slot"])
        del self._leases[lease]
        return True

    def active(self) -> list[dict[str, Any]]:
        with self._cv:
            self._expire()
            now = self.clock()
            return [{"lease": k, "slot": v["slot"], "run": v["run"],
                     "seconds": round(now - v["since"], 1),
                     "expires_in": round(v["expires"] - now, 1)} for k, v in self._leases.items()]

    def begin(self, slot: int, run: str, *, timeout: float = 3600.0) -> dict[str, Any]:
        """Wait until no save is running, then hold a lease for one episode."""
        t0 = self.clock()
        with self._cv:
            while self._saving:
                if self.clock() - t0 > timeout:
                    raise VMError(f"a snapshot was being saved for {timeout} s; episode not started")
                self._cv.wait(timeout=5.0)
            self._expire()
            if any(row["slot"] == slot for row in self._leases.values()):
                raise VMError(f"slot {slot} already has an active episode")
            lease = uuid.uuid4().hex[:12]
            now = self.clock()
            self._leases[lease] = {"slot": slot, "run": run, "since": now, "expires": now + self.ttl}
            try:
                if self._on_begin is not None:
                    self._on_begin(slot)
            except Exception:
                # A timed-out start may still be inside dockerd. Do not enqueue
                # stop behind that request before a lease was handed out.
                del self._leases[lease]
                raise
            self._leases[lease]['expires'] = self.clock() + self.ttl
            return {"lease": lease, "ttl": self.ttl, "waited_for_saves": round(now - t0, 1)}

    def renew(self, lease: str) -> dict[str, Any]:
        with self._cv:
            self._expire()
            if lease not in self._leases:
                raise VMError(f"no active episode lease {lease} (ended, or expired after {self.ttl} s)")
            self._leases[lease]["expires"] = self.clock() + self.ttl
            return {"lease": lease, "ttl": self.ttl}

    def end(self, lease: str) -> dict[str, Any]:
        with self._cv:
            known = self._end(lease)
            self._cv.notify_all()
            return {"lease": lease, "ended": known}

    @contextlib.contextmanager
    def saving(self, *, timeout: float = 7200.0):
        """Wait until no episode holds a lease, then keep new ones out while saving."""
        t0 = self.clock()
        with self._cv:
            while True:
                self._expire()
                if not self._leases:
                    break
                if self.clock() - t0 > timeout:
                    raise VMError(f"episodes were running for {timeout} s; snapshot not saved")
                self._cv.wait(timeout=5.0)
            self._saving += 1
        try:
            yield round(self.clock() - t0, 1)
        finally:
            with self._cv:
                self._saving -= 1
                self._cv.notify_all()


GITEA_GUEST_PORT = 3000
GITEA_PORT_BASE = 21000 + int(os.environ["ENVHOST_PORT_SHIFT"])
# Where the workstation overlay expects its backing file inside the container;
# build.py's export rebases the overlay onto this path.
BASE_IN_CONTAINER = "/osworld/Ubuntu.qcow2"


class _StatusQmp(vmpool.Qmp):
    """QMP client for a best-effort state probe, not a long snapshot job."""

    GREETING_TIMEOUT = 5.0


def gitea_port(slot: int) -> int:
    ports_for_slot(slot)          # range check
    return GITEA_PORT_BASE + slot


class BenchPool(VMPool):
    def __init__(self, workstation: str, base: str, storage_root: str,
                 overlay_root: str | None = None, *, slots: list[int] | None = None):
        super().__init__(image_path=workstation, storage_root=storage_root)
        self.slots = tuple(range(vmpool.MAX_SLOTS) if slots is None else slots)
        for slot in self.slots:
            ports_for_slot(slot)
        self.base_path = os.path.abspath(base)
        if not os.path.isfile(self.base_path):
            raise VMError(f"base image not found: {self.base_path}")
        self.overlay_root = Path(overlay_root).absolute() if overlay_root else None
        if self.overlay_root:
            self.overlay_root.mkdir(parents=True, exist_ok=True)
        self.episodes = EpisodeGate(on_begin=self.power_on, on_end=self.power_off)
        self.saving_slots: set[int] = set()

    def _container(self, slot: int):
        if slot not in self.slots:
            raise VMError(f"slot {slot} is not managed by this pool")
        return super()._container(slot)

    def _free_slot(self) -> int:
        for slot in self.slots:
            if self._container(slot) is None:
                return slot
        raise VMError("all managed slots are in use")

    def list(self) -> list[dict[str, Any]]:
        return [self.state(slot) for slot in self.slots if self._container(slot) is not None]

    def power_on(self, slot: int) -> dict[str, Any]:
        """Boot a prepared container without recreating its frozen snapshot disk."""
        with self._qmp_locks[slot]:
            container = self._container(slot)
            if container is None:
                raise VMError(f"slot {slot} has no prepared container")
            container.reload()
            started = container.status != "running"
            if started:
                container.start()
            return {"id": slot, "started": started}

    def power_off(self, slot: int) -> dict[str, Any]:
        """Stop QEMU's container, retaining its container, overlays and snapshots."""
        with self._qmp_locks[slot]:
            container = self._container(slot)
            if container is None:
                return {"id": slot, "stopped": False}
            container.reload()
            running = container.status in {"running", "restarting", "paused"}
            if running:
                container.stop(timeout=30)
            return {"id": slot, "stopped": running}

    def begin_episode(self, slot: int, run: str) -> dict[str, Any]:
        if slot not in self.slots:
            raise VMError(f"slot {slot} is not managed by this pool")
        return {**self.episodes.begin(slot, run), "vm_power_managed": True}

    def stop_idle(self, slot: int | None = None) -> list[dict[str, Any]]:
        # Keep lease checks and stop atomic with begin/end, including new arrivals.
        with self.episodes._cv:
            active = {row["slot"] for row in self.episodes.active()}
            if slot is not None and slot in active:
                raise VMError(f"slot {slot} still has an active episode")
            slots = self.slots if slot is None else [slot]
            return [self.power_off(i) for i in slots if i not in active]

    def overlay_for(self, slot: int) -> Path | None:
        return self.overlay_root / f"vm{slot}.qcow2" if self.overlay_root else None

    def start(self, slot: int | None = None) -> dict[str, Any]:
        """VMPool.start, plus the base image the overlay backs onto and Gitea's port."""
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
            volumes = {
                self.image_path: {"bind": "/System.qcow2", "mode": "ro"},
                self.base_path: {"bind": BASE_IN_CONTAINER, "mode": "ro"},
                str(self.storage_for(slot)): {"bind": "/storage", "mode": "rw"},
            }
            overlay = self.overlay_for(slot)
            if overlay:
                if overlay.exists():
                    raise VMError(f"slot {slot} already has overlay {overlay}")
                overlay.touch()
                volumes[str(overlay)] = {"bind": "/boot.qcow2", "mode": "rw"}
            try:
                self.client.containers.run(
                    IMAGE,
                    name=self.name_for(slot),
                    environment=environment,
                    cap_add=["NET_ADMIN"],
                    devices=["/dev/kvm"],
                    volumes=volumes,
                    ports={
                        f"{GUEST_PORTS['server']}/tcp": ("127.0.0.1", ports.server_port),
                        f"{GUEST_PORTS['vnc']}/tcp": ("127.0.0.1", ports.vnc_port),
                        f"{GUEST_PORTS['chromium']}/tcp": ("127.0.0.1", ports.chromium_port),
                        f"{GUEST_PORTS['vlc']}/tcp": ("127.0.0.1", ports.vlc_port),
                        f"{GITEA_GUEST_PORT}/tcp": ("127.0.0.1", gitea_port(slot)),
                    },
                    detach=True,
                )
            except Exception:
                if overlay:
                    overlay.unlink(missing_ok=True)
                raise
            return {"id": slot, **asdict(ports), "gitea_port": gitea_port(slot)}

    def stop(self, slot: int) -> dict[str, Any]:
        out = super().stop(slot)
        overlay = self.overlay_for(slot)
        if overlay:
            overlay.unlink(missing_ok=True)
        return out

    def snapshot(self, slot: int, name: str) -> dict[str, Any]:
        t0 = time.monotonic()
        with open(SAVE_LOCK, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            waited = round(time.monotonic() - t0, 1)
            with self.episodes.saving() as waited_for_episodes:
                self.saving_slots.add(slot)
                try:
                    out = super().snapshot(slot, name)
                finally:
                    self.saving_slots.discard(slot)
        return {**out, "waited_for_other_saves": waited, "waited_for_episodes": waited_for_episodes}

    def restore(self, slot: int, name: str) -> dict[str, Any]:
        """Restore an existing snapshot without leaving QEMU stopped on failure."""
        with self._qmp_locks[slot], self._qmp(slot) as qmp:
            names = sorted({snapshot.get("name") for device in qmp.command("query-block") or []
                            for snapshot in (((device.get("inserted") or {}).get("image") or {})
                                             .get("snapshots", []))
                            if snapshot.get("name")})
            if name not in names:
                available = ", ".join(names) if names else "<none>"
                raise VMError(f"snapshot {name!r} not found on slot {slot}; available: {available}")

            t0 = time.monotonic()
            load_error: Exception | None = None
            try:
                out = qmp.hmp(f"loadvm {name}")
                if out and out.strip():
                    load_error = VMError(f"loadvm {name} failed: {out.strip()}")
            except Exception as exc:
                load_error = exc
            seconds = round(time.monotonic() - t0, 2)

            status = qmp.command("query-status") or {}
            resumed = not status.get("running", False)
            if resumed:
                qmp.command("cont")
                after = qmp.command("query-status") or {}
                if not after.get("running", False):
                    resume_error = VMError(
                        f"slot {slot} stayed paused after cont: {after.get('status', 'unknown')}"
                    )
                    if load_error is not None:
                        raise VMError(f"{load_error}; {resume_error}") from load_error
                    raise resume_error
            if load_error is not None:
                raise load_error

            result = {"id": slot, "name": name, "seconds": seconds}
            if resumed:
                result["resumed"] = True
            return result

    def state(self, slot: int) -> dict[str, Any]:
        if slot in self.saving_slots:
            return {"id": slot, "state": "saving", **asdict(ports_for_slot(slot)),
                    "gitea_port": gitea_port(slot)}
        out = super().state(slot)
        if out.get("state") == "booting":
            container = self._container(slot)
            lock = self._qmp_locks[slot]
            if container is not None and lock.acquire(timeout=1.0):
                try:
                    with _StatusQmp(container.name, timeout=5.0) as qmp:
                        status = qmp.command("query-status") or {}
                    if not status.get("running", False):
                        out["state"] = "paused"
                        out["qemu_status"] = status.get("status", "unknown")
                except (OSError, VMError):
                    pass
                finally:
                    lock.release()
        if out.get("state") in ("ready", "booting", "paused"):
            out["gitea_port"] = gitea_port(slot)
        return out


__all__ = ["BenchPool", "EpisodeGate", "gitea_port", "vmpool"]
