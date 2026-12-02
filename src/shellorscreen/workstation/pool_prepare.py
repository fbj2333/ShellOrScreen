#!/usr/bin/env python3
"""Start a workstation VM and give it the base snapshot `ws-base`.

    python3 pool_prepare.py --slot 1
    python3 pool_prepare.py --slot 1 --pool http://127.0.0.1:15400 --server-base 15500

Boots the workstation image in the given slot of the workstation pool, waits for
the persona's Chrome to reach the Gitea dashboard (it starts at login and signs
in from its remember-me cookie), lets the desktop's login-time notification
pass, closes the two bubbles Chrome 130 shows after a cold start ("Can't update
Chrome", "Restore pages?"), parks the pointer, and saves the snapshot. Every
episode then starts from `ws-base` or a variant snapshot taken on top of it.
"""
from __future__ import annotations

import argparse
import email.utils
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from shellorscreen.agent.agent_tools import guest_execute

# The close button of Chrome's top-right bubble in a maximized 1920x1080 window.
BUBBLE_CLOSE = (1890, 139)
POINTER_REST = (1400, 700)
CLOCK_TOLERANCE_SECONDS = 2.0
CLOCK_WAIT_SECONDS = 90.0
RESTORE_READY_TIMEOUT_SECONDS = 120.0
RESTORE_OPERATION_TIMEOUT_SECONDS = 900.0
RESTORE_PROBE_TIMEOUT_SECONDS = 5.0
RESTORE_SETTLE_SECONDS = 8.0
SERVER_TIME_PATH = "/episodes"


class ServerTimeUnavailable(RuntimeError):
    """A transient failure while reading the pool host's authoritative clock."""


def pool(url: str, method: str, path: str, body: dict | None = None, timeout: float = 900) -> dict:
    req = urllib.request.Request(url + path, method=method, data=json.dumps(body).encode() if body else None,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        response_body = exc.read().decode("utf-8", "replace").strip()
        detail = f"HTTP Error {exc.code}: {exc.reason}"
        if response_body:
            detail += f"; response body: {response_body}"
        raise RuntimeError(detail) from exc


def start_vm(pool_url: str, slot: int) -> dict:
    """Create a slot, trying up to three times: on the shared host Docker sometimes takes longer than the
    pool's 60 s to create a container.  Only an empty slot is created, and only a container that never
    started is cleaned between tries; a slot that holds a VM is never deleted here."""
    held = pool(pool_url, "GET", f"/vm/{slot}")
    if held.get("state") != "absent":
        raise RuntimeError(f"slot {slot} is not empty: {held}")
    for attempt in range(1, 4):
        try:
            return pool(pool_url, "POST", "/vm", {"id": slot})
        except Exception as exc:
            if attempt == 3:
                raise
            now = pool(pool_url, "GET", f"/vm/{slot}")
            if now.get("state") == "stopped" and now.get("docker_status") == "created":
                pool(pool_url, "DELETE", f"/vm/{slot}")
            elif now.get("state") != "absent":
                raise
            print(f"create slot {slot} attempt {attempt} failed: {exc}; retrying")
            time.sleep(5)


def gui(server: str, call: str) -> None:
    guest_execute(server, ["python", "-c", f"import pyautogui; pyautogui.FAILSAFE = False; pyautogui.{call}"],
                  shell=False)


def _remaining_timeout(deadline: float | None, maximum: float) -> float:
    if deadline is None:
        return maximum
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("restore did not produce a live guest before its deadline")
    return min(maximum, remaining)


def chrome_title(server: str, *, deadline: float | None = None) -> str:
    kwargs = ({"timeout": _remaining_timeout(deadline, RESTORE_PROBE_TIMEOUT_SECONDS), "attempts": 1}
              if deadline is not None else {})
    out = guest_execute(server, "wmctrl -lx", shell=True, **kwargs).get("output") or ""
    return next((line for line in out.splitlines() if "Google-chrome" in line), "")


def snapshot(pool_url: str, slot: int, name: str, *, patience: float = 3600) -> dict:
    """Save a snapshot, waiting out a slow save.

    A save can take longer than the pool's monitor timeout (900 s) when several
    VMs save at once; the service then answers 400 while QEMU goes on saving,
    and its monitor stays busy until it is done. So a failed request is not a
    failed save: wait for the name to appear in the VM's snapshot list.
    """
    if os.environ.get("BENCH_SETUP_SAVE") == "0":
        return {"id": slot, "name": name, "saved": False, "disabled_by": "BENCH_SETUP_SAVE"}
    t0 = time.monotonic()
    try:
        return pool(pool_url, "POST", f"/vm/{slot}/snapshot", {"name": name}, timeout=patience)
    except Exception as exc:  # the request gave up; the save may still be running
        print(f"snapshot {name} on slot {slot}: {type(exc).__name__}; waiting for the save to finish")
    while time.monotonic() - t0 < patience:
        time.sleep(30)
        try:
            names = [s["name"] for s in pool(pool_url, "GET", f"/vm/{slot}/snapshots", timeout=120)]
        except Exception:
            continue                    # the monitor is still busy saving
        if name in names:
            return {"id": slot, "name": name, "seconds": round(time.monotonic() - t0, 1), "waited": True}
    raise RuntimeError(f"snapshot {name} on slot {slot} did not appear within {patience} s")


def display_state(server: str, *, deadline: float | None = None) -> dict:
    """Is the persona's desktop on the screen? After a restore the display can be
    taken by GDM's login screen (see install_no_watchdog.sh); a screenshot of it
    is black, about 6.5 KB of PNG, where the desktop is 150 KB or more."""
    kwargs = ({"timeout": _remaining_timeout(deadline, RESTORE_PROBE_TIMEOUT_SECONDS), "attempts": 1}
              if deadline is not None else {})
    out = guest_execute(server, "cat /sys/class/drm/card0-Virtual-1/dpms; "
                                "loginctl list-sessions --no-legend | awk '{print $3}' | sort -u | tr '\\n' ' '; echo; "
                                "journalctl -b --no-pager --since '-2min' | grep -c 'Watchdog timeout' || true",
                        shell=True, **kwargs).get("output", "").splitlines()
    screenshot_timeout = _remaining_timeout(deadline, 60.0)
    with urllib.request.urlopen(server + "/screenshot", timeout=screenshot_timeout) as r:
        png = len(r.read())
    state = {"dpms": out[0].strip() if out else "?", "session_users": out[1].split() if len(out) > 1 else [],
             "watchdog_kills": int(out[2]) if len(out) > 2 and out[2].strip().isdigit() else None,
             "screenshot_bytes": png}
    state["ok"] = (state["dpms"] == "On" and "gdm" not in state["session_users"]
                   and not state["watchdog_kills"] and png > 50_000)
    return state


def screen_ready(server: str, *, require_chrome: bool = True,
                 deadline: float | None = None) -> dict:
    """What an episode needs before it starts: the persona's desktop on a live
    display (display_state) and the persona's Chrome among the windows."""
    state = display_state(server, deadline=deadline)
    title = chrome_title(server, deadline=deadline)
    state["chrome"] = title.split(None, 4)[-1] if title else ""
    state["ok"] = state["ok"] and (bool(state["chrome"]) if require_chrome else True)
    return state


def server_time_reference(pool_url: str, *, deadline: float | None = None) -> dict:
    """Read the environment host's wall clock from its pool HTTP response.

    The HTTP Date header has one-second resolution, so its midpoint is the
    parsed second plus 0.5.  The local monotonic midpoint accounts for request
    latency without consulting this Mac's wall clock.
    """
    endpoint = pool_url.rstrip("/") + SERVER_TIME_PATH
    before = time.monotonic()
    try:
        with urllib.request.urlopen(
                endpoint, timeout=_remaining_timeout(deadline, RESTORE_PROBE_TIMEOUT_SECONDS)) as response:
            header = response.headers.get("Date")
            response.read()
    except Exception as exc:
        raise ServerTimeUnavailable(
            f"restore startup could not read environment server time from {endpoint}: "
            f"{type(exc).__name__}: {exc}"
        ) from exc
    after = time.monotonic()
    try:
        parsed = email.utils.parsedate_to_datetime(header or "")
        if parsed.tzinfo is None:
            raise ValueError("Date header has no timezone")
        epoch = parsed.timestamp() + 0.5
    except (TypeError, ValueError, OverflowError) as exc:
        raise ServerTimeUnavailable(
            f"restore startup could not read environment server time from {endpoint}: "
            f"invalid Date header {header!r}: {exc}"
        ) from exc
    return {
        "source": f"pool HTTP Date header at {endpoint}",
        "header": header,
        "epoch": epoch,
        "monotonic": (before + after) / 2.0,
        "round_trip_seconds": after - before,
        "resolution_seconds": 1.0,
    }


def wait_guest_clock(server: str, *, tolerance: float = CLOCK_TOLERANCE_SECONDS,
                     timeout: float = CLOCK_WAIT_SECONDS, deadline: float | None = None,
                     reference_url: str = "http://127.0.0.1:15400", log=print) -> dict:
    """Wait until the guest epoch is within `tolerance` of the pool host.

    Snapshot restore can resume with a stale guest clock.  Use the midpoint of
    each request's monotonic interval and project a fresh server-time sample to
    the guest sample.  This accounts for transport latency without depending on
    the Mac wall clock.  A clock that never converges is a failed restore
    precondition, not a reason to start an episode on a misleading desktop.
    """
    local_deadline = time.monotonic() + timeout
    deadline = min(deadline, local_deadline) if deadline is not None else local_deadline
    attempts = 0
    last: dict = {}
    while time.monotonic() < deadline:
        attempts += 1
        try:
            reference = server_time_reference(reference_url, deadline=deadline)
            request_timeout = _remaining_timeout(deadline, RESTORE_PROBE_TIMEOUT_SECONDS)
            before = time.monotonic()
            reply = guest_execute(server, ["date", "+%s.%N"], shell=False,
                                  timeout=request_timeout, attempts=1)
            after = time.monotonic()
            raw = (reply.get("output") or "").strip()
            try:
                guest_epoch = float(raw)
            except ValueError:
                last = {"attempts": attempts, "raw": raw,
                        "error": reply.get("error") or reply.get("message") or "invalid guest time"}
            else:
                guest_midpoint = (before + after) / 2.0
                checker_epoch = reference["epoch"] + guest_midpoint - reference["monotonic"]
                offset = guest_epoch - checker_epoch
                last = {
                    "attempts": attempts,
                    "guest_epoch": round(guest_epoch, 6),
                    "checker_epoch": round(checker_epoch, 6),
                    "reference_source": reference["source"],
                    "server_time_header": reference["header"],
                    "server_sample_epoch": round(reference["epoch"], 6),
                    "server_round_trip_seconds": round(reference["round_trip_seconds"], 6),
                    "server_time_resolution_seconds": reference["resolution_seconds"],
                    "offset_seconds": round(offset, 6),
                    "round_trip_seconds": round(after - before, 6),
                    "tolerance_seconds": tolerance,
                }
                if abs(offset) <= tolerance:
                    last["ok"] = True
                    return last
        except (ConnectionError, OSError, TimeoutError, ServerTimeUnavailable) as exc:
            last = {"attempts": attempts, "error": f"{type(exc).__name__}: {exc}"}
        log(f"guest clock is not ready on attempt {attempts}: {last}")
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(1.0, remaining))
    raise RuntimeError(f"guest clock did not come within {tolerance} s in {timeout} s: {last}")


def restore_checked(pool_url: str, slot: int, server: str, name: str, *, attempts: int = 3,
                    require_chrome: bool = True, sync_clock=None,
                    timeout: float = RESTORE_READY_TIMEOUT_SECONDS,
                    log=print) -> dict:
    """Restore a snapshot and start only from a screen that is really there.

    A restore can come back with the display taken by GDM's login screen; the
    watchdogs that caused it are off, but the check stays for causes not met
    yet. An observed unhealthy screen is logged and the snapshot restored
    again. A transport failure says nothing about the screen: retry the read
    on the same restored guest within the original deadline. After `attempts`
    unhealthy restores or expiry, the episode is not started or scored.
    """
    state: dict = {}
    attempt = 0
    for attempt in range(1, attempts + 1):
        try:
            pool(pool_url, "POST", f"/vm/{slot}/restore", {"name": name},
                 timeout=RESTORE_OPERATION_TIMEOUT_SECONDS)
        except Exception as exc:
            raise RuntimeError(
                f"restore request for {name} on slot {slot} failed before the guest became live: "
                f"{type(exc).__name__}: {exc}"
            ) from exc
        deadline = time.monotonic() + timeout
        if sync_clock is not None:
            sync_clock()
        clock = wait_guest_clock(server, timeout=_remaining_timeout(deadline, CLOCK_WAIT_SECONDS),
                                 deadline=deadline, reference_url=pool_url, log=log)
        time.sleep(_remaining_timeout(deadline, RESTORE_SETTLE_SECONDS))
        while True:
            transport_failed = False
            try:
                state = screen_ready(server, require_chrome=require_chrome, deadline=deadline)
            except urllib.error.HTTPError as exc:
                state = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            except (OSError, urllib.error.URLError) as exc:
                state = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
                transport_failed = True
            except Exception as exc:
                state = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            state["attempt"] = attempt
            state["clock"] = clock
            if state["ok"]:
                return state
            remaining = deadline - time.monotonic()
            failed_session = ('gdm' in state.get('session_users', [])
                              or bool(state.get('watchdog_kills')))
            if failed_session or remaining <= 0:
                break
            log(f"restore {attempt}/{attempts} of {name} on slot {slot}: "
                f"waiting for the restored desktop: {state}")
            time.sleep(min(1.0, remaining))
        log(f"restore {attempt}/{attempts} of {name} on slot {slot}: the screen is not ready: {state}")
        if time.monotonic() >= deadline:
            break
    raise RuntimeError(
        f"{name} on slot {slot}: no usable screen within {timeout} s after {attempt} restore attempt(s): {state}"
    )


def check_snapshot(pool_url: str, slot: int, server: str, name: str) -> dict:
    """Restore the snapshot just taken and check that it wakes up on the desktop."""
    try:
        state = restore_checked(pool_url, slot, server, name, attempts=1)
    except RuntimeError as exc:
        raise SystemExit(f"{name} on slot {slot} does not restore to the persona's desktop: {exc}")
    print(f"{name} restored: {state}")
    return state


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--slot", type=int, required=True)
    ap.add_argument("--pool", default="http://127.0.0.1:15400")
    ap.add_argument("--server-base", type=int, default=15500)
    ap.add_argument("--snapshot", default="ws-base")
    ap.add_argument("--screenshot", help="save the screen just before the snapshot here")
    args = ap.parse_args()
    server = f"http://127.0.0.1:{args.server_base + args.slot}"

    t0 = time.monotonic()
    print(start_vm(args.pool, args.slot))
    try:
        while pool(args.pool, "GET", f"/vm/{args.slot}").get("state") != "ready":
            time.sleep(3)
        print(f"ready after {time.monotonic() - t0:.0f} s")
        deadline = time.monotonic() + 300
        while "Jordan Lee - Dashboard" not in (title := chrome_title(server)):
            if time.monotonic() > deadline:
                print(f"Chrome did not reach the dashboard: {title!r}", file=sys.stderr)
                return 1
            time.sleep(3)
        print(f"Chrome on the dashboard after {time.monotonic() - t0:.0f} s")
        time.sleep(60)            # the login-time notification dismisses itself
        for _ in range(2):        # "Can't update Chrome", then "Restore pages?"
            gui(server, f"click{BUBBLE_CLOSE}")
            time.sleep(1.5)
        gui(server, f"moveTo{POINTER_REST}")
        time.sleep(2)
        if args.screenshot:
            with urllib.request.urlopen(server + "/screenshot", timeout=30) as r:
                Path(args.screenshot).write_bytes(r.read())
        title = chrome_title(server)
        if "Jordan Lee - Dashboard" not in title:
            print(f"closing the bubbles left Chrome on {title!r}", file=sys.stderr)
            return 1
        print(snapshot(args.pool, args.slot, args.snapshot))
        print(f"{args.snapshot} on slot {args.slot} after {time.monotonic() - t0:.0f} s")
        check_snapshot(args.pool, args.slot, server, args.snapshot)
        return 0
    finally:
        pool(args.pool, "POST", f"/vm/{args.slot}/power-off", {})



if __name__ == "__main__":
    raise SystemExit(main())
