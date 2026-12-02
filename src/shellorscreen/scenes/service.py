"""Build and inspect a local HTTP service with Chrome open on it on r23.

Service processes are launched through the account named by the recipe and are
identified by their uid and complete runtime argv. A daemon that deliberately rewrites
its process title may declare identity_argv separately from its launch argv.  Port and health facts are read from
the uid-1000 persona shell.  Chrome uses the existing ws-base profile, receives
the URL on its command line, and has its URL and title read back from AT-SPI.

The accepted shape of ``spec`` is::

    {
        "name": "card-import",
        "argv": ["python3", "/home/user/code/webapp/card_import_app.py"],
        "cwd": "/home/user/code/webapp",
        "environment": {"FLASK_RUN_PORT": "5001"},
        "port": 5001,
        "account": "user",  # or {"name": "gitea", "uid": 112}
        "files": [
            {"path": "/home/user/code/webapp/card_import_app.py",
             "data": b"...", "mode": 0o640},
        ],
        "health_path": "/health",
        "health_text": "ok",
    }

``files`` may alternatively be a path-to-bytes/path-to-entry mapping.  A mode
is checked only when the caller explicitly supplies one; the recipe never
assumes a raw file mode.
"""
from __future__ import annotations

import hashlib
import json
import posixpath
import re
import shlex
import urllib.parse
from typing import Any

from shellorscreen.scenes import accessibility_tree
from shellorscreen.scenes import desktop
from shellorscreen.scenes import env


CHROME = env.AppSpec(
    name="chrome",
    command="google-chrome",
    window=("google-chrome",),
    binaries=("google-chrome", "google-chrome-stable"),
)
SERVICE_TIMEOUT = 60.0
CHROME_TIMEOUT = 60.0
ADDRESS_NAME = "Address and search bar"
MEMORY_SUFFIX = re.compile(r"\s+-\s+Memory usage\s+-\s+[0-9.]+\s+[KMG]B$", re.I)


ACCOUNT_SOURCE = r"""
import json, os, pwd, sys
token, numeric = sys.argv[1:3]
entry = pwd.getpwuid(int(token)) if numeric == "1" else pwd.getpwnam(token)
print(json.dumps({"actor_uid": os.getuid(), "name": entry.pw_name, "uid": entry.pw_uid}, sort_keys=True))
"""


PROCESS_SOURCE = r"""
import json, os, sys
names = set(json.loads(sys.argv[1]))
candidates = []
for token in os.listdir("/proc"):
    if not token.isdigit():
        continue
    try:
        argv = [item.decode("utf-8", "replace")
                for item in open(f"/proc/{token}/cmdline", "rb").read().split(b"\0") if item]
        status = dict(line.split(":", 1)
                      for line in open(f"/proc/{token}/status").read().splitlines()
                      if ":" in line)
        uid = int(status["Uid"].split()[0])
    except (OSError, KeyError, ValueError):
        continue
    if uid == os.getuid() and argv and os.path.basename(argv[0]) in names:
        candidates.append({"pid": int(token), "uid": uid, "argv": argv})
print(json.dumps({"observer_uid": os.getuid(), "candidates": candidates}, sort_keys=True))
"""


RUNTIME_SOURCE = r"""
import http.client, json, os, pathlib, socket, sys
pids = json.loads(sys.argv[1]); wanted_cwd = sys.argv[2]
wanted_environment = json.loads(sys.argv[3]); port = int(sys.argv[4])
health_path = sys.argv[5]
details = []
for pid in pids:
    root = pathlib.Path("/proc") / str(pid)
    try:
        cwd = os.readlink(root / "cwd")
        raw = (root / "environ").read_bytes().split(b"\0")
        values = {}
        for item in raw:
            if b"=" not in item:
                continue
            key, value = item.split(b"=", 1)
            values[key.decode("utf-8", "replace")] = value.decode("utf-8", "replace")
        details.append({
            "pid": pid,
            "cwd": cwd,
            "cwd_target": os.path.realpath(wanted_cwd),
            "environment": {key: values.get(key) for key in wanted_environment},
        })
    except (FileNotFoundError, PermissionError, ProcessLookupError, OSError) as exc:
        details.append({"pid": pid, "error": type(exc).__name__})

probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
probe.settimeout(1.0)
try:
    port_listening = probe.connect_ex(("127.0.0.1", port)) == 0
finally:
    probe.close()

health = {"path": health_path, "status": None,
          "body": None, "error": None}
if port_listening:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        connection.request("GET", health_path)
        response = connection.getresponse()
        body = response.read(65536).decode("utf-8", "replace")
        health.update({"status": response.status, "body": body})
    except Exception as exc:
        health["error"] = type(exc).__name__ + ": " + str(exc)
    finally:
        connection.close()

print(json.dumps({"observer_uid": os.getuid(), "process_details": details,
                  "port_listening": port_listening, "health": health}, sort_keys=True))
"""


def _json_result(result: dict[str, Any], action: str) -> dict[str, Any]:
    try:
        value = json.loads((result.get("stdout") or "").strip().splitlines()[-1])
    except (IndexError, TypeError, ValueError) as exc:
        raise env.EnvError(f"{action}: no JSON object") from exc
    if not isinstance(value, dict):
        raise env.EnvError(f"{action}: result is not an object")
    return value


def _file_entries(files: Any) -> list[dict[str, Any]]:
    if isinstance(files, dict):
        raw_entries = []
        for path, value in files.items():
            entry = dict(value) if isinstance(value, dict) else {"data": value}
            if "path" in entry and entry["path"] != path:
                raise ValueError(f"file entry path differs from mapping key {path!r}")
            entry["path"] = path
            raw_entries.append(entry)
    elif isinstance(files, (list, tuple)):
        raw_entries = list(files)
    else:
        raise ValueError("spec files must be a mapping or a list of entries")

    entries = []
    for raw in raw_entries:
        if not isinstance(raw, dict):
            raise ValueError("each service file must be an entry object")
        path = raw.get("path", raw.get("dest"))
        data = raw.get("data", raw.get("contents"))
        mode = raw.get("mode")
        if not isinstance(path, str) or not path.startswith("/") or "\0" in path:
            raise ValueError(f"service file path must be absolute: {path!r}")
        if not isinstance(data, (bytes, bytearray)):
            raise ValueError(f"service file data must be bytes: {path!r}")
        if mode is not None and (not isinstance(mode, int) or isinstance(mode, bool)
                                 or not 0 <= mode <= 0o7777):
            raise ValueError(f"service file mode is invalid: {path!r}")
        entries.append({"path": posixpath.normpath(path), "data": bytes(data), "mode": mode})
    paths = [entry["path"] for entry in entries]
    if len(paths) != len(set(paths)):
        raise ValueError("service file paths must be unique")
    return entries


def _normalized_spec(spec: dict) -> dict[str, Any]:
    if not isinstance(spec, dict):
        raise ValueError("spec must be a dictionary")
    required = {"name", "argv", "cwd", "environment", "port", "account", "files"}
    missing = sorted(required - set(spec))
    if missing:
        raise ValueError(f"service spec is missing {', '.join(missing)}")
    name, argv, cwd = spec["name"], spec["argv"], spec["cwd"]
    environment, port = spec["environment"], spec["port"]
    identity_argv = spec.get("identity_argv", argv)
    health = spec.get("health")
    health_path = spec.get("health_path", health.get("path") if isinstance(health, dict) else None)
    health_text = spec.get("health_text", health.get("text") if isinstance(health, dict) else None)
    if not isinstance(name, str) or not name or posixpath.basename(name) != name:
        raise ValueError("service name must be a non-empty process name")
    if (not isinstance(argv, (list, tuple)) or not argv
            or not all(isinstance(value, str) and value and "\0" not in value for value in argv)):
        raise ValueError("service argv must contain non-empty strings")
    if (not isinstance(identity_argv, (list, tuple)) or not identity_argv
            or not all(isinstance(value, str) and value and "\0" not in value for value in identity_argv)):
        raise ValueError("service identity_argv must contain non-empty strings")
    if not isinstance(cwd, str) or not cwd.startswith("/") or "\0" in cwd:
        raise ValueError("service cwd must be an absolute path")
    if (not isinstance(environment, dict)
            or not all(isinstance(key, str) and key and "=" not in key and "\0" not in key
                       and isinstance(value, str) and "\0" not in value
                       for key, value in environment.items())):
        raise ValueError("service environment must map variable names to strings")
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise ValueError("service port must be an integer from 1 through 65535")
    if (not isinstance(health_path, str) or not health_path.startswith("/")
            or "\0" in health_path):
        raise ValueError("service health_path must start with /")
    if not isinstance(health_text, str) or not health_text:
        raise ValueError("service health_text must be non-empty")
    return {
        "name": name,
        "argv": list(argv),
        "identity_argv": list(identity_argv),
        "cwd": posixpath.normpath(cwd),
        "environment": dict(environment),
        "port": port,
        "account": spec["account"],
        "files": _file_entries(spec["files"]),
        "health_path": health_path,
        "health_text": health_text,
    }


def _resolve_account(server: str, account: Any) -> dict[str, Any]:
    if account in ("desktop", "desktop-user", "user", env.DESKTOP_UID):
        return {"name": "user", "uid": env.DESKTOP_UID}
    if isinstance(account, dict):
        name, uid = account.get("name", account.get("user")), account.get("uid")
        if (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", name)
                or not isinstance(uid, int) or isinstance(uid, bool) or uid < 0):
            raise ValueError("service account needs a safe name and non-negative integer uid")
        return {"name": name, "uid": uid}
    if not isinstance(account, (str, int)) or isinstance(account, bool):
        raise ValueError("service account must name a user or provide name and uid")
    numeric = isinstance(account, int)
    result = env.shell(
        server,
        desktop.inline_python(ACCOUNT_SOURCE, str(account), "1" if numeric else "0"),
        f"could not resolve service account {account!r}",
    )
    value = _json_result(result, f"could not resolve service account {account!r}")
    if value.get("actor_uid") != env.DESKTOP_UID:
        raise env.EnvError(f"account lookup did not run as uid {env.DESKTOP_UID}: {value!r}")
    if (not isinstance(value.get("name"), str) or not isinstance(value.get("uid"), int)
            or value["uid"] < 0):
        raise env.EnvError(f"account lookup returned invalid facts: {value!r}")
    return {"name": value["name"], "uid": value["uid"]}


def _argv_matches(actual: Any, expected: list[str]) -> bool:
    if not isinstance(actual, list) or len(actual) != len(expected) or not actual:
        return False
    return (posixpath.basename(actual[0]) == posixpath.basename(expected[0])
            and actual[1:] == expected[1:])


def _identity(server: str, spec: dict[str, Any], account: dict[str, Any]) -> dict[str, Any]:
    program = posixpath.basename(spec["argv"][0])
    command = desktop.inline_python(
        PROCESS_SOURCE,
        json.dumps(sorted({spec["name"], program, posixpath.basename(spec.get("identity_argv", spec["argv"])[0])})),
    )
    if account["uid"] != env.DESKTOP_UID:
        command = f"sudo -n -u {shlex.quote(account['name'])} -- {command}"
    result = env.shell(server, command, f"could not list processes for {spec['name']}")
    raw = _json_result(result, f"could not list processes for {spec['name']}")
    if raw.get("observer_uid") != account["uid"]:
        raise env.EnvError(
            f"process facts were not read as uid {account['uid']}: {raw!r}"
        )
    candidates = [
        {"pid": item.get("pid"), "uid": item.get("uid"), "argv": item.get("argv")}
        for item in raw.get("candidates", [])
        if isinstance(item, dict)
    ]
    matches = [item for item in candidates if _argv_matches(item.get("argv"), spec.get("identity_argv", spec["argv"]))]
    return {"candidates": candidates, "matches": matches}


def _runtime_facts(
    server: str,
    spec: dict[str, Any],
    pids: list[int],
    account: dict[str, Any],
) -> dict[str, Any]:
    command = desktop.inline_python(
        RUNTIME_SOURCE,
        json.dumps(pids),
        spec["cwd"],
        json.dumps(sorted(spec["environment"])),
        str(spec["port"]),
        spec["health_path"],
    )
    if account["uid"] != env.DESKTOP_UID:
        command = f"sudo -n -u {shlex.quote(account['name'])} -- {command}"
    result = env.shell(server, command, f"could not inspect {spec['name']} runtime")
    return compare_runtime(_json_result(result, f"could not inspect {spec['name']} runtime"), spec)


def compare_runtime(state, spec):
    for process in state['process_details']:
        values = process.get('environment', {})
        process['cwd_matches'] = ('error' not in process
                                  and process['cwd'] == process['cwd_target'])
        process['environment_matches'] = ('error' not in process and all(
            values.get(key) == value for key, value in spec['environment'].items()))
        process['missing_environment'] = sorted(
            key for key, value in spec['environment'].items() if values.get(key) != value)
    state['health']['text_present'] = (state['health']['body'] is not None
                                     and spec['health_text'] in state['health']['body'])
    return state


def service_facts(server: str, spec: dict) -> dict:
    """Read process, diagnostic runtime, port, health and installed-file facts."""
    wanted = _normalized_spec(spec)
    account = _resolve_account(server, wanted["account"])
    identity = _identity(server, wanted, account)
    pids = [item["pid"] for item in identity["matches"] if isinstance(item.get("pid"), int)]
    runtime = _runtime_facts(server, wanted, pids, account)
    details = {item.get("pid"): item for item in runtime.get("process_details", [])
               if isinstance(item, dict)}
    processes = [{**item, **details.get(item.get("pid"), {})} for item in identity["matches"]]
    files = {entry["path"]: env.file_fact(server, entry["path"])
             for entry in wanted["files"]}
    return {
        "name": wanted["name"],
        "account": account,
        "observer_uid": runtime.get("observer_uid"),
        "process_candidates": identity["candidates"],
        "processes": processes,
        "port": wanted["port"],
        "port_listening": runtime.get("port_listening"),
        "health": runtime.get("health") if isinstance(runtime.get("health"), dict) else {},
        "files": files,
    }


def _expected_file(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "size": len(entry["data"]),
        "sha256": hashlib.sha256(entry["data"]).hexdigest(),
        "mode": entry["mode"],
    }


def _service_problems(facts: dict[str, Any], spec: dict[str, Any], *, running: bool) -> list[str]:
    problems = []
    observer_uid = facts.get("account", {}).get("uid")
    if facts.get("observer_uid") != observer_uid:
        problems.append(f"service runtime facts were not read as uid {observer_uid}")
    processes = facts.get("processes")
    if not isinstance(processes, list):
        problems.append("service process facts are malformed")
        processes = []
    if running:
        # a running command is a process with that command line running as its account's uid (hub, 10-06 20:35): a
        # dev server with a reloader runs two, and its cwd and parent are not checked
        if not any(process.get("uid") == facts.get("account", {}).get("uid") for process in processes):
            problems.append(f"no service process runs as uid {facts.get('account', {}).get('uid')} "
                            f"({len(processes)} matching process(es))")
        # r23 can deny same-uid reads of /proc/<pid>/{cwd,environ}.  Those
        # fields are diagnostics; the start state names uid/argv and health.
        if facts.get("port_listening") is not True:
            problems.append(f"port {spec['port']} is not listening")
        health = facts.get("health") if isinstance(facts.get("health"), dict) else {}
        status = health.get("status")
        if not isinstance(status, int) or not 200 <= status < 300:
            problems.append(f"health status is {status!r}, expected 2xx")
        if health.get("text_present") is not True:
            problems.append(f"health response does not contain {spec['health_text']!r}")
    else:
        if processes:
            problems.append(f"service still has {len(processes)} matching process(es)")
        if facts.get("port_listening") is not False:
            problems.append(f"port {spec['port']} is still listening")
    actual_files = facts.get("files") if isinstance(facts.get("files"), dict) else {}
    for entry in spec["files"]:
        path = entry["path"]
        file_problems = env.check_owner_mode(actual_files.get(path, {"exists": False}),
                                             _expected_file(entry))
        problems.extend(f"{path}: {problem}" for problem in file_problems)
    return problems


def ready(server: str, spec: dict, *, running: bool = True) -> dict:
    """Reread the service without changing it and explain every mismatching fact."""
    wanted = _normalized_spec(spec)
    if not isinstance(running, bool):
        raise ValueError("running must be a boolean")
    try:
        facts = service_facts(server, wanted)
    except Exception as exc:
        return {
            "ok": False,
            "facts": {"error": f"{type(exc).__name__}: {exc}"},
            "problems": ["could not read service facts"],
        }
    problems = _service_problems(facts, wanted, running=running)
    return {"ok": not problems, "facts": facts, "problems": problems}


def _terminate_command(pids: list[int], account: dict[str, Any]) -> str:
    targets = " ".join(str(pid) for pid in pids)
    if account["uid"] == env.DESKTOP_UID:
        return f'test "$(id -u)" = {env.DESKTOP_UID} && kill -TERM -- {targets}'
    return f"sudo -n -u {shlex.quote(account['name'])} -- kill -TERM -- {targets}"


def stop(server: str, spec: dict) -> dict:
    """Terminate only exact matching service processes and wait for the port to be free."""
    wanted = _normalized_spec(spec)
    initial = service_facts(server, wanted)
    pids = [item.get("pid") for item in initial.get("processes", [])
            if isinstance(item.get("pid"), int) and item["pid"] > 1]
    if pids:
        env.shell(server, _terminate_command(pids, initial["account"]),
                  f"could not stop {wanted['name']}")

    def stopped() -> dict[str, Any] | None:
        try:
            facts = service_facts(server, wanted)
        except env.EnvError as exc:
            env.note(f"{type(exc).__name__}: {exc}")
            return None
        env.note(facts)
        if not facts.get("processes") and facts.get("port_listening") is False:
            return facts
        return None

    return env.wait_for(
        stopped,
        timeout=SERVICE_TIMEOUT,
        interval=0.5,
        what=f"{wanted['name']} to stop and port {wanted['port']} to become free",
    )


def _launch_command(spec: dict[str, Any], account: dict[str, Any]) -> str:
    command = ["env", *(f"{key}={value}" for key, value in sorted(spec["environment"].items())),
               *spec["argv"]]
    rendered = " ".join(shlex.quote(part) for part in command)
    cwd = shlex.quote(spec["cwd"])
    if account["uid"] == env.DESKTOP_UID:
        return (f'test "$(id -u)" = {env.DESKTOP_UID} && cd -- {cwd} && '
                f"nohup {rendered} </dev/null >/dev/null 2>&1 &")
    inner = "cd -- \"$1\" && shift && exec \"$@\""
    arguments = " ".join(shlex.quote(part) for part in [spec["name"], spec["cwd"], *command])
    return (f"nohup sudo -n -u {shlex.quote(account['name'])} -- sh -c {shlex.quote(inner)} "
            f"{arguments} </dev/null >/dev/null 2>&1 &")


def start(server: str, spec: dict) -> dict:
    """Install the fixture files, launch one detached service, and wait for its health contract."""
    wanted = _normalized_spec(spec)
    stop(server, wanted)
    for entry in wanted["files"]:
        env.install_file(server, entry["path"], entry["data"], mode=entry["mode"])
    account = _resolve_account(server, wanted["account"])
    env.shell(server, _launch_command(wanted, account), f"could not start {wanted['name']}")

    def healthy() -> dict[str, Any] | None:
        try:
            facts = service_facts(server, wanted)
        except env.EnvError as exc:
            env.note(f"{type(exc).__name__}: {exc}")
            return None
        problems = _service_problems(facts, wanted, running=True)
        env.note({"problems": problems, "facts": facts})
        return facts if not problems else None

    return env.wait_for(
        healthy,
        timeout=SERVICE_TIMEOUT,
        interval=0.5,
        what=f"{wanted['name']} to listen on {wanted['port']} and pass its health check",
    )


def _address_value(node: Any) -> str | None:
    values = []
    for value in (node.text, accessibility_tree.attribute(node, "value", "value")):
        if isinstance(value, str) and value.strip() and value.strip() not in values:
            values.append(value.strip())
    return values[0] if len(values) == 1 else None


def _normalized_url(value: str | None, *, scheme: str = "http") -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if "://" not in text:
        text = scheme + "://" + text
    parsed = urllib.parse.urlsplit(text)
    path = parsed.path.rstrip("/") or "/"
    return urllib.parse.urlunsplit(
        (parsed.scheme.casefold(), parsed.netloc.casefold(), path, parsed.query, parsed.fragment)
    )


def _same_url(observed: str | None, expected: str) -> bool:
    scheme = urllib.parse.urlsplit(expected).scheme or "http"
    return _normalized_url(observed, scheme=scheme) == _normalized_url(expected, scheme=scheme)


def _chrome_identity(server: str) -> dict[str, Any]:
    raw = env.app_identity(server, CHROME.name, binaries=CHROME.binaries)
    instances = [
        {"pid": item.get("pid"), "uid": item.get("uid"), "argv": item.get("argv")}
        for item in raw.get("instances", [])
        if isinstance(item, dict)
    ]
    safe = (len(instances) == 1 and instances[0].get("uid") == env.DESKTOP_UID
            and not any(argument.startswith("--user-data-dir")
                        or argument.startswith("--remote-debugging-")
                        for argument in (instances[0].get("argv") or [])))
    return {"count": len(instances), "instances": instances, "ws_base_profile": safe}


def _selected_browser_tab_title(frame: Any) -> str | None:
    titles = [
        MEMORY_SUFFIX.sub("", node.attrib.get("name", "")).strip()
        for node in accessibility_tree.nodes(frame, tag="page-tab")
        if accessibility_tree.state(node, "selected")
    ]
    titles = [title for title in titles if title]
    frame_title = frame.attrib.get("name", "").strip()
    chrome_suffix = " - Google Chrome"
    window_title = (frame_title[:-len(chrome_suffix)]
                    if frame_title.endswith(chrome_suffix) else frame_title)
    matching = [title for title in titles if title == window_title]
    if len(matching) == 1:
        return matching[0]
    return titles[0] if len(titles) == 1 else None


def _chrome_page_facts(server: str, url: str) -> dict[str, Any]:
    tree = env.a11y(server)
    applications = list(accessibility_tree.nodes(tree, tag="application", name="Google Chrome"))
    if len(applications) != 1:
        raise env.EnvError(
            f"Google Chrome application is not unique: {len(applications)} match(es)"
        )
    application = applications[0]
    frames = [node for node in accessibility_tree.nodes(application, tag="frame")
              if accessibility_tree.visible(node)]
    observed = []
    for frame in frames:
        try:
            address_node = env.find_unique(
                frame, tags=("entry",), name=ADDRESS_NAME, what="Chrome address bar")
        except env.EnvError:
            continue
        title = _selected_browser_tab_title(frame)
        if title is None:
            continue
        address = _address_value(address_node)
        documents = [node for node in accessibility_tree.nodes(frame, tag="document-web")
                     if accessibility_tree.visible(node)]
        observed.append({
            "frame": frame,
            "frame_title": frame.attrib.get("name", "").strip(),
            "title": title,
            "url": address,
            "document_count": len(documents),
        })
    matching = [item for item in observed if _same_url(item["url"], url)]
    page = matching[0] if len(matching) == 1 else None
    frame_title = page["frame_title"] if page else ""
    line = env.find_window(server, "google-chrome", frame_title) if frame_title else None
    if line is None and len(frames) == 1:
        line = env.find_window(server, "google-chrome")
    wid = env.window_id(line) if line is not None else None
    active = bool(desktop.window_active(
        server, "google-chrome", frame_title) if frame_title
        else desktop.window_active(server, "google-chrome"))
    identity = _chrome_identity(server)
    return {
        "application_count": 1,
        "visible_frame_count": len(frames),
        "matching_page_count": len(matching),
        "wid": wid,
        "window": line,
        "active": active,
        "url": page["url"] if page else None,
        "title": page["title"] if page else None,
        "document_count": page["document_count"] if page else 0,
        "identity": identity,
    }


def _chrome_page_ready(facts: dict[str, Any], url: str, wid: int) -> bool:
    return bool(
        facts.get("application_count") == 1
        and facts.get("matching_page_count") == 1
        and facts.get("wid") == wid
        and facts.get("active") is True
        and _same_url(facts.get("url"), url)
        and isinstance(facts.get("title"), str)
        and bool(facts["title"])
        and facts.get("document_count", 0) >= 1
        and facts.get("identity", {}).get("ws_base_profile") is True
    )


def open_in_chrome(server: str, url: str, *, new_tab: bool = True) -> dict:
    """Open an HTTP(S) URL in the normal ws-base Chrome profile and return its live title."""
    parsed = urllib.parse.urlsplit(url) if isinstance(url, str) else None
    if (parsed is None or parsed.scheme not in {"http", "https"} or not parsed.netloc
            or not url.isascii() or "\0" in url):
        raise ValueError("url must be an ASCII absolute HTTP(S) URL")
    if not isinstance(new_tab, bool):
        raise ValueError("new_tab must be a boolean")

    before = _chrome_identity(server)
    if before["count"] > 1:
        raise env.EnvError(f"expected at most one Chrome instance: {before!r}")
    if before["count"] == 1 and before["ws_base_profile"] is not True:
        raise env.EnvError(f"running Chrome is not the uid-1000 ws-base instance: {before!r}")

    cold = before["count"] == 0
    if cold:
        handle = env.start_app(server, CHROME, [url])
        wid = handle.get("wid")
        if not isinstance(wid, int):
            raise env.EnvError(f"Chrome start returned no window id: {handle!r}")
    else:
        def existing_window() -> str | None:
            line = env.find_window(server, "google-chrome")
            env.note(line)
            return line

        line = env.wait_for(
            existing_window,
            timeout=30,
            interval=0.5,
            what="the existing Chrome window",
        )
        wid = env.window_id(line)

        tab_flag = "--new-tab " if new_tab else ""
        env.shell(
            server,
            f"nohup {CHROME.command} {tab_flag}{shlex.quote(url)} "
            "</dev/null >/dev/null 2>&1 &",
            f"could not open {url} in Chrome",
        )

    env.activate(server, wid)
    env.maximize(server, wid)

    def opened() -> dict[str, Any] | None:
        try:
            facts = _chrome_page_facts(server, url)
        except env.EnvError as exc:
            env.note(f"{type(exc).__name__}: {exc}")
            return None
        env.note(facts)
        return facts if _chrome_page_ready(facts, url, wid) else None

    return env.wait_for(
        opened,
        timeout=CHROME_TIMEOUT,
        interval=1,
        what=f"Chrome to show {url}",
    )
