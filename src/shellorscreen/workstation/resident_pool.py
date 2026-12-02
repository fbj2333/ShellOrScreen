"""Leases and snapshots for QEMU processes kept running during an experiment."""
from __future__ import annotations

from dataclasses import asdict
import json
from pathlib import Path
import threading
import time

import requests

from shellorscreen.workstation.benchpool import BenchPool, EpisodeGate, gitea_port, ports_for_slot, VMError
from shellorscreen.workstation.qemu_runtime import UnixQmp


class ResidentPool(BenchPool):
    def __init__(self, config_path, slots=None):
        config = json.loads(Path(config_path).read_text())
        self.runtime = {int(slot): row for slot, row in config["slots"].items()}
        self.slots = tuple(self.runtime if slots is None else slots)
        for slot in self.slots:
            ports_for_slot(slot)
            if slot not in self.runtime:
                raise VMError(f"slot {slot} has no QEMU configuration")
        self._qmp_locks = {slot: threading.Lock() for slot in self.slots}
        self.saving_slots = set()
        self.episodes = EpisodeGate()

    def _qmp(self, slot, timeout=900):
        if slot not in self.slots:
            raise VMError(f"slot {slot} is not managed by this pool")
        return UnixQmp(self.runtime[slot]["qmp"], timeout)

    def begin_episode(self, slot, run):
        if slot not in self.slots:
            raise VMError(f"slot {slot} is not managed by this pool")
        return {**self.episodes.begin(slot, run), "vm_power_managed": False}

    def stop_idle(self, slot=None):
        return []

    def start(self, slot=None):
        raise VMError("Resident QEMU processes are prepared before the experiment")

    def stop(self, slot):
        raise VMError("Resident QEMU processes remain running during the experiment")

    def screenshot_ok(self, slot):
        try:
            return requests.get(self.runtime[slot]["server"] + "/screenshot",
                                timeout=(3, 10)).status_code == 200
        except requests.RequestException:
            return False

    def state(self, slot):
        result = {"id": slot, **asdict(ports_for_slot(slot)), "gitea_port": gitea_port(slot)}
        if slot in self.saving_slots:
            return {**result, "state": "saving"}
        lock = self._qmp_locks[slot]
        if not lock.acquire(timeout=1):
            return {**result, "state": "restoring"}
        try:
            with self._qmp(slot, timeout=5) as qmp:
                status = qmp.command("query-status")
        except OSError as exc:
            return {**result, "state": "stopped", "error": str(exc)}
        finally:
            lock.release()
        if not status.get("running"):
            return {**result, "state": "paused", "qemu_status": status.get("status")}
        return {**result, "state": "ready" if self.screenshot_ok(slot) else "booting"}

    def wait_ready(self, slot, timeout=600, poll=1):
        start = time.monotonic()
        while time.monotonic() - start < timeout:
            if self.screenshot_ok(slot):
                return round(time.monotonic() - start, 2)
            time.sleep(poll)
        raise VMError(f"slot {slot} not ready within {timeout}s")

    def list(self):
        return [self.state(slot) for slot in self.slots]
