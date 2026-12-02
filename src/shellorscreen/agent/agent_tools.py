#!/usr/bin/env python3
"""Agent tool transport for shell execution, file viewing, and GUI actions."""
from __future__ import annotations

import argparse
import base64
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

AGENT_SHELL = "/usr/local/libexec/bench/bench-cmd-exec"
VIEW_FILE = "/usr/local/libexec/bench/view-file"
# The sandbox entry drops to uid=user (with NoNewPrivs=1 and no
# supplementary groups) after joining /bench-cmd.slice; the harness ports
# are refused by the kernel cgroup rule.  agent-shell in `--shell` mode
# ends a command's process group after 110 s (+5 s to die); the OSWorld
# server's own limit is 120 s.  124/137 are what `timeout` exits with.
SHELL_TIMEOUT_SECONDS = 110
TIMEOUT_EXIT_CODES = (124, 137)
OUTPUT_HEAD_CHARS = 3000
OUTPUT_TAIL_CHARS = 1000
SHELL_CAPTURE = """import json,subprocess,sys,time
started=time.monotonic()
p=subprocess.run(sys.argv[1:],stdout=subprocess.PIPE,stderr=subprocess.PIPE)
print(json.dumps({'output':p.stdout.decode('utf-8','replace'),
                  'error':p.stderr.decode('utf-8','replace'),'returncode':p.returncode,
                  'execution_seconds':time.monotonic()-started}))
"""

# What the model is told about each tool: one line each, of about the same
# length, saying what it takes and what it does (the prompt's rule of
# 2026-09-24: nothing the model sees favors either surface). The older driver's
# gui entry carried an access_path line no other tool had, and said "one
# pyautogui call" where the tool takes several -- a model read the difference
# as an error.
GUI_TOOLS: tuple[dict[str, Any], ...] = (
    {"name": "gui",
     "arguments": {"actions": "a list of click, double_click, drag, scroll, type, key, wait or screenshot objects"}},
)

SHELL_TOOLS: tuple[dict[str, Any], ...] = (
    {"name": "run_shell",
     "description": "Run a shell command on this computer.",
     "access_path": "shell commands on this computer",
     "arguments": {"command": "a shell command"}},
    {"name": "view_file",
     "arguments": {"path": "a file to look at: text is shown as text, images as images, "
                           "PDFs as page images"}},
)


def guest_execute(base_url: str, command: Any, *, shell: bool, timeout: float = 140.0,
                  attempts: int = 20) -> dict[str, Any]:
    """POST the guest's /execute; transport failures are retried, not answers.

    The same contract and retry policy as hybrid_policy.guest_execute: the
    desktop is reached over a forward that drops, and a refused connection is
    the link's weather, not the guest's reply.
    """
    payload = json.dumps({"command": command, "shell": shell}).encode()
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            req = urllib.request.Request(base_url.rstrip("/") + "/execute", data=payload,
                                         headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            try:
                return {**json.loads(body), "http_status": exc.code}
            except ValueError:
                return {"status": "error", "message": body[:500], "http_status": exc.code}
        except (urllib.error.URLError, OSError) as exc:
            last = exc
            if attempt < attempts - 1:
                time.sleep(min(20.0, 2.0 ** attempt))
    raise ConnectionError(f"guest unreachable after {attempts} attempts: {last}")


def as_agent(*argv: str) -> list[str]:
    """Wrap argv into the sudo call the OSWorld server has been granted.

    The one sudo rule on the workstation is:
        bench-osworld ALL=(root) NOPASSWD: /usr/local/libexec/bench/bench-cmd-exec
    bench-cmd-exec joins /bench-cmd.slice, creates a fresh mount namespace,
    then bind-mounts the sandbox closures (X sockets, GDM cookie, Chrome
    secrets, keyring files, Thunderbird password stores, screen/input
    devices), and finally drops to uid=user with NoNewPrivs=1 and no
    supplementary groups before executing the caller's argv.
    """
    return ["sudo", "-n", AGENT_SHELL, *argv]


def truncate_stream(text: str) -> tuple[str, bool]:
    if len(text) <= OUTPUT_HEAD_CHARS + OUTPUT_TAIL_CHARS:
        return text, False
    omitted = len(text) - OUTPUT_HEAD_CHARS - OUTPUT_TAIL_CHARS
    return (text[:OUTPUT_HEAD_CHARS] + f"\n... [{omitted} characters omitted] ...\n"
            + text[-OUTPUT_TAIL_CHARS:]), True


# ---------------------------------------------------------------------------
# run_shell
# ---------------------------------------------------------------------------

def run_shell(base_url: str, command: str, *, truncate: bool = True,
              execute: Any = None, budget_seconds: float | None = None) -> dict[str, Any]:
    call = execute or (lambda c: guest_execute(base_url, c, shell=False))
    started = time.perf_counter()
    try:
        argv = as_agent("--shell", command)
        if budget_seconds is not None:
            argv = ["timeout", "--signal=TERM", "--kill-after=1s", f"{budget_seconds}s", *argv]
        out = call(["python3", "-c", SHELL_CAPTURE, *argv])
    except ConnectionError as exc:
        return {"command": command, "returncode": None, "stdout": "", "stderr": str(exc),
                "transport_error": str(exc), "stdout_truncated": False, "stderr_truncated": False}
    seconds = round(time.perf_counter() - started, 2)
    if out.get("status") == "error":
        return {"command": command, "returncode": None, "stdout": "",
                "stderr": str(out.get("message")), "guest_error": out.get("message"),
                "stdout_truncated": False, "stderr_truncated": False, "seconds": seconds}
    out = json.loads(out.get("output") or "{}")
    stdout, stderr = out.get("output") or "", out.get("error") or ""
    cut_out = cut_err = False
    if truncate:
        stdout, cut_out = truncate_stream(stdout)
        stderr, cut_err = truncate_stream(stderr)
    rc = out.get("returncode")
    return {"command": command, "returncode": rc, "stdout": stdout, "stderr": stderr,
            "stdout_truncated": cut_out, "stderr_truncated": cut_err,
            "timed_out": rc in TIMEOUT_EXIT_CODES, "seconds": seconds,
            "execution_seconds": out.get("execution_seconds")}


def run_shell_json(base_url: str, command: str, *, action: str,
                   execute: Any = None) -> dict[str, Any]:
    """Run a persona command and require a JSON object on its final stdout line.

    This centralizes the transport, return-code and report-shape checks.  The
    caller still validates task-specific fields such as actor uid, paths and
    hashes.
    """
    result = run_shell(base_url, command, truncate=False, execute=execute)
    if result.get("returncode") != 0:
        detail = (result.get("stderr") or result.get("guest_error")
                  or result.get("transport_error") or result.get("stdout")
                  or "persona command failed")
        raise RuntimeError(f"{action}: {detail}")
    try:
        report = json.loads((result.get("stdout") or "").strip().splitlines()[-1])
    except (ValueError, IndexError) as exc:
        raise RuntimeError(f"{action}: no JSON report") from exc
    if not isinstance(report, dict):
        raise RuntimeError(f"{action}: non-object report")
    return report


def render_shell(execution: dict[str, Any]) -> str:
    if execution.get("transport_error"):
        status = "could not reach the machine"
    elif execution.get("guest_error"):
        status = "could not start"
    elif execution.get("timed_out"):
        status = f"stopped after {SHELL_TIMEOUT_SECONDS} s (exit {execution['returncode']})"
    else:
        status = f"exit {execution['returncode']}"
    parts = [f"$ {execution['command']}", f"[{status}]"]
    if execution["stdout"]:
        parts.append("stdout:\n" + execution["stdout"])
    if execution["stderr"]:
        parts.append("stderr:\n" + execution["stderr"])
    if not execution["stdout"] and not execution["stderr"]:
        parts.append("(no output)")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# view_file
# ---------------------------------------------------------------------------

def view_file(base_url: str, path: str, *, execute: Any = None) -> dict[str, Any]:
    call = execute or (lambda c: guest_execute(base_url, c, shell=False, timeout=300.0))
    try:
        out = call(as_agent("--", VIEW_FILE, path))
    except ConnectionError as exc:
        return {"path": path, "kind": "error", "error": f"could not reach the machine: {exc}"}
    try:
        return json.loads(out.get("output") or "")
    except ValueError:
        return {"path": path, "kind": "error",
                "error": (out.get("error") or out.get("message") or "no output")[:500]}


def view_observation(result: dict[str, Any]) -> list[dict[str, Any]]:
    """The tool's result as message content blocks (the driver's chat format)."""
    head = f"{result.get('path')}"
    if result.get("mime"):
        head += f" ({result['mime']}, {result.get('bytes')} bytes)"
    kind = result.get("kind")
    if kind == "text":
        note = "\n[truncated]" if result.get("truncated") else ""
        return [{"type": "text", "text": f"{head}\n{result['text']}{note}"}]
    if kind == "image":
        return [{"type": "text", "text": head},
                {"type": "image_url",
                 "image_url": {"url": f"data:{result['mime']};base64,{result['data']}"}}]
    if kind == "pdf":
        shown = len(result["pages"])
        blocks = [{"type": "text", "text": f"{head}: pages 1-{shown} of {result.get('page_count')}"}]
        for page in result["pages"]:
            blocks.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{page}"}})
        return blocks
    if kind == "binary":
        return [{"type": "text", "text": f"{head}: a binary file with nothing to show here"}]
    return [{"type": "text", "text": f"{result.get('path')}: {result.get('error')}"}]


# ---------------------------------------------------------------------------
# The screen after a gui action
# ---------------------------------------------------------------------------

# Runs in the persona's session through the OSWorld server, like the gui tool's
# own calls: it only reads the screen. Frames are compared at a quarter of the
# size in grey; a blinking caret or the top bar's clock moves fewer than `tol`
# of those pixels, a page being drawn moves thousands. Only numbers cross the
# link, not frames.
_SETTLE = r"""
import json, time
from PIL import ImageChops, ImageGrab
def grab():
    return ImageGrab.grab().convert("L").resize((480, 270))
interval, hold, cap, tol = {interval}, {hold}, {cap}, {tol}
t0 = time.time(); prev = grab(); still_since = t0; frames = 1
while time.time() - t0 < cap:
    time.sleep(interval)
    cur = grab(); frames += 1
    moved = sum(1 for p in ImageChops.difference(prev, cur).getdata() if p > 16)
    if moved > tol:
        still_since = time.time()
    elif time.time() - still_since >= hold:
        print(json.dumps({{"settled": True, "seconds": round(still_since - t0, 2), "frames": frames}}))
        break
    prev = cur
else:
    print(json.dumps({{"settled": False, "seconds": round(time.time() - t0, 2), "frames": frames}}))
"""


def screen_settle(base_url: str, *, interval: float = 0.25, hold: float = 1.0, cap: float = 15.0,
                  tol: int = 20, execute=None) -> dict:
    """Wait until the screen has stopped changing for `hold` seconds (at most `cap`).

    `seconds` is how long after the call the screen last changed: the time a
    page took to finish drawing. A gui tool that screenshots after a fixed pause
    shorter than that shows the model a half-drawn screen.
    """
    code = _SETTLE.format(interval=interval, hold=hold, cap=cap, tol=tol)
    command = ["python3", "-c", code]
    out = execute(command) if execute is not None else guest_execute(
        base_url, command, shell=False, timeout=cap + 60)
    try:
        return json.loads((out.get("output") or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"settled": False, "error": (out.get("error") or out.get("message") or "")[-300:]}


# ---------------------------------------------------------------------------
# By hand
# ---------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", required=True, help="the VM's OSWorld server, e.g. http://127.0.0.1:15006")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("shell", help="run one command as the agent")
    s.add_argument("command")
    s = sub.add_parser("script", help="run a script file's text as one run_shell command")
    s.add_argument("file")
    s = sub.add_parser("view", help="what view_file returns for a path")
    s.add_argument("path")
    s.add_argument("--save", help="write images and pages to this directory")
    args = ap.parse_args()

    if args.cmd in ("shell", "script"):
        command = args.command if args.cmd == "shell" else Path(args.file).read_text()
        res = run_shell(args.url, command, truncate=False)
        sys.stdout.write(res["stdout"])
        sys.stderr.write(res["stderr"])
        if res.get("timed_out"):
            sys.stderr.write(f"[stopped after {SHELL_TIMEOUT_SECONDS} s]\n")
        return res["returncode"] if isinstance(res["returncode"], int) else 1

    res = view_file(args.url, args.path)
    shown = {k: (f"<{len(v)} chars>" if k in ("data",) else v) for k, v in res.items() if k != "pages"}
    if "pages" in res:
        shown["pages"] = [f"<png, {len(p)} base64 chars>" for p in res["pages"]]
    print(json.dumps(shown, indent=2)[:4000])
    if args.save and res.get("kind") in ("image", "pdf"):
        # Named after the viewed file, so views saved into one directory do not
        # overwrite each other: chart.png -> chart.png, report.pdf -> report-p1.png ...
        out = Path(args.save)
        out.mkdir(parents=True, exist_ok=True)
        stem = Path(res.get("path") or args.path).name
        if res["kind"] == "image":
            (out / stem).write_bytes(base64.b64decode(res["data"]))
        else:
            for i, page in enumerate(res["pages"], 1):
                (out / f"{Path(stem).stem}-p{i}.png").write_bytes(base64.b64decode(page))
    return 0 if res.get("kind") != "error" else 1


if __name__ == "__main__":
    raise SystemExit(main())
