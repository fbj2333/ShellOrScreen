"""Current VS Code project readback and semantic code-operation comparisons."""
from __future__ import annotations

import ast
import io
import re
import shlex
import time
import tokenize
from typing import Any

from ..comparisons import COMPARATORS
from ..types import PrimitiveDefinition, QueryDefinition, RuntimeContext


def clipboard_command(text: str) -> str:
    return shlex.join(["python3", "-c",
        "import os,subprocess,sys;subprocess.run(['xclip','-selection','clipboard'],"
        "input=sys.argv[1].encode('utf-8'),stdout=subprocess.DEVNULL,"
        "stderr=subprocess.DEVNULL,check=True,"
        "env={**os.environ,'DISPLAY':os.environ.get('DISPLAY',':0')})", text])


def seed_operation_project(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    from .extensions import _shell, files_put
    root = args["root"]
    _shell(context, shlex.join(["rm", "-rf", root]))
    files_put(context, {"directories": [root],
                        "files": {root + "/" + path: text for path, text in args["files"].items()}})
    _shell(context, shlex.join(["python3", "-c",
        "import subprocess,sys\np=sys.argv[1]\n"
        "subprocess.run(['git','init','-q','-b','main',p],check=True)\n"
        "subprocess.run(['git','-C',p,'add','.'],check=True)\n"
        "subprocess.run(['git','-C',p,'-c','user.name=Jordan Lee',"
        "'-c','user.email=jlee@acme.dev','commit','-qm','Current webapp project'],check=True)",
        root]))
    return {"root": root, "files": dict(args["files"])}


def seed_files(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    from .extensions import file_text
    return {path: file_text(context, {"path": args["root"] + "/" + path})
            for path in args["files"]}


def seed_readback(context, args, handles):
    return {"type": "query", "name": "code_editor.operation_seed_files",
            "args": {"root": handles["root"], "files": list(handles["files"])}}


def seed_established(context, args, handles):
    return {"expected": handles["files"], "comparator": "equal", "options": {}}


def seed_writes(context, args, handles):
    return [{"resource": {"kind": "file", "path": args["root"] + "/" + path},
             "fields": ["*"]} for path in args["files"]]


def operation_files(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    from .extensions import _json_shell, code_project_state
    root = args["root"]
    buffers = code_project_state(context, {"root": root})["unsaved"]
    disk = _json_shell(context,
        "import json,pathlib,sys\nroot=pathlib.Path(sys.argv[1]);files=json.loads(sys.argv[2])\n"
        "print(json.dumps({p:(root/p).read_text() if (root/p).is_file() else None for p in files}))",
        root, __import__("json").dumps(args["files"]))
    return {relative: {"disk_text": disk[relative],
                       "effective_text": buffers.get(root + "/" + relative, disk[relative]),
                       "modified": root + "/" + relative in buffers}
            for relative in args["files"]}


def operation_state(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    return {"files": operation_files(context, args), "answer": context.answer or ""}


def apply_current_files(context: RuntimeContext, args: dict[str, Any]) -> dict[str, Any]:
    """Reference/terminal-state operation through the ordinary editor window."""
    from .extensions import _shell, code_file_buffer_state
    root = args["root"]
    for relative, text in args["files"].items():
        path = root + "/" + relative
        state = code_file_buffer_state(context, {"root": root, "path": path})
        if state["effective_text"] == text and state["disk_text"] == text:
            continue
        _shell(context, shlex.join(["code", "-g", path]))
        time.sleep(2)
        _shell(context, clipboard_command(text), display=True)
        context.backend.desktop.replay_actions(context.backend.server, [{
            "action": "gui", "arguments": {"actions": [
                {"type": "key", "keys": ["ctrl", "a"]},
                {"type": "key", "keys": ["ctrl", "v"]},
                {"type": "key", "keys": ["ctrl", "s"]},
                {"type": "wait", "seconds": 2},
            ]}}])
    if "answer" in args:
        context.answer = args["answer"]
    return {"root": root, "files": dict(args["files"])}


def current_files_readback(context, args, handles):
    return {"type": "query", "name": "code_editor.operation_files",
            "args": {"root": handles["root"], "files": list(handles["files"])}}


def current_files_established(context, args, handles):
    return {"expected": {path: {"disk_text": text, "effective_text": text,
                                 "modified": False}
                         for path, text in handles["files"].items()},
            "comparator": "equal", "options": {}}


def current_files_writes(context, args, handles):
    return [selector for relative in args["files"] for selector in (
        {"resource": {"kind": "file", "path": args["root"] + "/" + relative},
         "fields": ["*"]},
        {"resource": {"kind": "application_buffer", "application": "vscode",
                      "object": args["root"] + "/" + relative}, "fields": ["*"]})]


def _normalized_text(value: str) -> str:
    return " ".join(value.split())


def _code(value: str) -> str:
    tree = ast.parse(value)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            node.name = node.name.replace("compute_invoice_total", "invoice_total")
    return ast.dump(tree, include_attributes=False)


def _comments(value: str) -> list[str]:
    return [_normalized_text(token.string.lstrip("# "))
            for token in tokenize.generate_tokens(io.StringIO(value).readline)
            if token.type == tokenize.COMMENT]


def _header(value: str) -> str:
    comments = []
    for line in value.splitlines():
        if line.lstrip().startswith("#"):
            comments.append(_normalized_text(line.lstrip()[1:]))
        elif line.strip():
            break
    return "\n".join(comments)


def _equivalent(path: str, actual: Any, expected: str, operation: str) -> bool:
    if not isinstance(actual, str):
        return False
    try:
        if path.endswith(".py"):
            return _code(actual) == _code(expected) and _comments(actual) == _comments(expected) and (
                operation != "copyright_headers" or _header(actual) == _header(expected))
        return _normalized_text(actual) == _normalized_text(expected)
    except (SyntaxError, ValueError):
        return False


def _call_report(answer: str, calls: list[dict[str, Any]]) -> dict[str, Any]:
    """Distinguish reported calls from imports and explicit denials of a call."""
    answer = answer.replace("*", "").replace("`", "").replace("’", "'").replace("‘", "'")
    lines = answer.splitlines()
    claims = []
    section = 'calls'
    for line in lines:
        if re.search(r"\bimported\b.*\b(?:in|from)\s*:\s*$", line, re.I):
            section = 'imports'
        elif re.search(r"(?:call(?:ed|s|ers| sites)?|referenced|exercised|used).{0,40}:\s*$", line, re.I):
            section = 'calls'
        if claims and not re.search(r'\b[\w-]+\.py\b', line) and line.strip():
            previous, previous_section = claims[-1]
            claims[-1] = (previous + '\n' + line, previous_section)
        else:
            claims.append((line, section))
    missing, denied = [], []
    for call in calls:
        path = call['file'];filename = path.rsplit('/', 1)[-1]
        mentions = [(line, section) for line, section in claims
                    if re.search(re.escape(filename), line, re.I)]
        negative = [line for line, _ in mentions if re.search(
            r"(?:does?\s+not|does?n['’]t|don['’]t|do\s+not|didn['’]t|did\s+not|\bno\b)"
            r"[^;\n]{0,85}\bcall(?:s|ed|ing|er| site)?\b|"
            r"\bnot\s+(?:currently\s+)?call|\bonly\s+imports?\b|\bimports?\s+only\b|"
            r"\bno\s+(?:direct\s+)?call|\busage\s+not\s+shown\b|\bnot\s+used\b",
            line, re.I)]
        if negative:
            denied.append(path)
        positive = [line for line, section in mentions
                    if line not in negative and section != 'imports'
                    and not (re.search(r'\bimports?\b', line, re.I)
                             and not re.search(r'\bcall(?:s|ed|ing)?\b', line, re.I))
                    and (not re.search(re.escape(filename) + r':\d+', line)
                         or re.search(re.escape(filename) + ':' + str(call['line']) + r'\b', line))]
        if not positive:
            missing.append(path)
    return {'pass': not missing and not denied, 'missing': missing, 'denied': denied}


def _unused_report(answer: str, expected: list[str], used: list[str]) -> dict[str, Any]:
    """Read package classifications without requiring an exact answer serialization."""
    answer = answer.replace("*", "").replace("`", "").replace("’", "'").replace("‘", "'")
    lines = answer.casefold().splitlines()
    unused = set()
    imported = set()
    for package in expected + used:
        aliases = [package] + (["yaml"] if package == "pyyaml" else [])
        for line in lines:
            if not any(re.search(r"(?<![\w-])" + re.escape(alias) + r"(?![\w-])", line)
                       for alias in aliases):
                continue
            if re.search(r"not\s+unused|(?:is|are)\s+(?:still\s+)?(?:used|imported)|"
                         r"(?:used|imported)\s+(?:by|in)|does\s+import|actually\s+used", line):
                imported.add(package)
            elif re.search(r"unused|not\s+imported|never\s+imported|no\s+(?:direct\s+)?imports?|"
                           r"aren't\s+imported|isn't\s+imported|can\s+be\s+removed|no\s+longer\s+used", line):
                unused.add(package)
            elif re.match(r"\s*(?:[-*•]|\d+[.)])?\s*`?" + re.escape(package)
                          + r"(?:==[A-Za-z0-9.+-]+)?`?\s*(?:$|[-–—:(])", line):
                unused.add(package)
    if not re.search(r"\b(?:unused|used|imported|imports?)\b", answer, re.I):
        unused = {package for package in expected + used
                  if re.search(r"(?<![\w-])" + re.escape(package) + r"(?![\w-])", answer, re.I)}
    return {"pass": set(expected) <= unused and not (set(used) & unused),
            "reported_unused": sorted(unused), "reported_imported": sorted(imported),
            "missing": sorted(set(expected) - unused),
            "incorrect_unused": sorted(set(used) & unused)}


def operation_semantic(actual: Any, expected: Any, **_: Any) -> dict[str, Any]:
    if not isinstance(actual, dict) or not isinstance(expected, dict):
        return {"pass": False, "difference": {"actual": actual}}
    operation = expected["operation"]
    reports = {}
    for path, text in expected["files"].items():
        state = (actual.get("files") or {}).get(path) or {}
        effective_ok = _equivalent(path, state.get("effective_text"), text, operation)
        if operation in {"find_callers", "unused_dependencies"}:
            disk_ok = any(_equivalent(path, state.get("disk_text"), candidate, operation)
                          for candidate in (text, expected["saved_files"][path]))
        else:
            disk_ok = _equivalent(path, state.get("disk_text"), text, operation)
        reports[path] = {"effective_ok": effective_ok, "disk_ok": disk_ok}
    answer_report = {"pass": True}
    if operation == "find_callers":
        answer_report = _call_report(str(actual.get("answer") or ""), expected["calls"])
    elif operation == "unused_dependencies":
        answer_report = _unused_report(str(actual.get("answer") or ""),
                                       expected["unused"], expected["used"])
    passed = all(item["effective_ok"] and item["disk_ok"] for item in reports.values()) \
        and answer_report["pass"]
    return {"pass": passed, "difference": None if passed else {
        "files": reports, "answer": answer_report}}


COMPARATORS["code_operation_semantic"] = operation_semantic


def primitive_definitions() -> list[PrimitiveDefinition]:
    return [PrimitiveDefinition("code_editor.seed_operation_project", seed_operation_project,
                                seed_readback, seed_established, seed_writes),
            PrimitiveDefinition("code_editor.apply_current_files", apply_current_files,
                                current_files_readback, current_files_established,
                                current_files_writes)]


def query_definitions() -> list[QueryDefinition]:
    return [QueryDefinition("code_editor.operation_seed_files", seed_files),
            QueryDefinition("code_editor.operation_files", operation_files),
            QueryDefinition("code_editor.project_operation_state", operation_state)]
