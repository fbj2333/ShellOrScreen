#!/usr/bin/env python3
"""Build the stage 3 workstation inside one OSWorld guest, from the env host.

Runs on the environment host beside the VM, standard library only. It reaches the guest two
ways, both from outside it: the OSWorld server's /execute and /setup/upload
(which run as the desktop user), and Gitea's HTTP API through the container's
address. Nothing it knows -- the persona's password, the admin token -- is left
in the guest: secrets go in through a tmpfs only the desktop user can enter and
are deleted at the end, and the rest stays in --secrets on the host.

    python3 build.py --slot 6 --container se-envhost-vm6 all
    python3 build.py --slot 6 --container se-envhost-vm6 seed home   # phases, in order

Phases, in the order `all` runs them:
    payload  upload binaries and files into the guest's tmpfs
    root     guest/build_root.sh as root: accounts, permissions, Gitea, firewall
    admin    the site admin and its token (kept on the host, used by the grader)
    seed     team, org, repository and its history, labels, earlier rounds' issues
    backdate move that history back to when it happened (run by seed)
    home     the persona's files: ~/qa, ~/Documents, a checkout in ~/code/webapp
    chrome   Chrome logged into Gitea as the persona, remember-me ticked
    export   power off and keep the disk as the workstation image (--image-out)

`clean` (delete the tmpfs payload) is for a guest that is kept running instead.
"""
from __future__ import annotations

import argparse
import base64
import csv
import io
import json
import os
import secrets
import string
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from shellorscreen.paths import ROOT, SCENES, WORKSTATION
GUEST_FILES = WORKSTATION / "guest"
SEED = SCENES / "seed"
PAYLOAD = "/run/user/1000/bench-build"
OSWORLD_DEFAULT_PASSWORD = "password"
ADMIN = "gitadmin"


def log(msg: str) -> None:
    print(f"{time.strftime('%H:%M:%S')}  {msg}", flush=True)


def random_password(n: int = 20) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(n))


# ---------------------------------------------------------------------------
# The guest, through its OSWorld server
# ---------------------------------------------------------------------------

class Guest:
    def __init__(self, url: str):
        self.url = url.rstrip("/")

    def execute(self, command, *, shell: bool = True, timeout: float = 180) -> dict:
        body = json.dumps({"command": command, "shell": shell}).encode()
        req = urllib.request.Request(self.url + "/execute", data=body,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return json.loads(exc.read() or b"{}") | {"returncode": None}

    def sh(self, command: str, *, check: bool = True, timeout: float = 180) -> str:
        out = self.execute(command, timeout=timeout)
        if check and out.get("returncode") != 0:
            raise RuntimeError(f"guest command failed ({out.get('returncode')}): {command[:200]}\n"
                               f"stdout: {(out.get('output') or '')[-2000:]}\n"
                               f"stderr: {(out.get('error') or out.get('message') or '')[-2000:]}")
        return out.get("output") or ""

    def upload(self, data: bytes, remote_path: str) -> None:
        boundary = uuid.uuid4().hex
        parts = [
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file_path\"\r\n\r\n{remote_path}\r\n".encode(),
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file_data\"; filename=\"f\"\r\n"
            f"Content-Type: application/octet-stream\r\n\r\n".encode(),
            data, f"\r\n--{boundary}--\r\n".encode(),
        ]
        req = urllib.request.Request(self.url + "/setup/upload", data=b"".join(parts),
                                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        try:
            with urllib.request.urlopen(req, timeout=600) as resp:
                reply = resp.read().decode()
        except urllib.error.HTTPError as exc:
            detail = exc.read(300).decode("utf-8", "replace")
            raise RuntimeError(
                f"upload of {remote_path} failed: HTTP {exc.code}: {detail}"
            ) from exc
        if "Uploaded" not in reply:
            raise RuntimeError(f"upload of {remote_path} failed: {reply[:200]}")

    def as_root(self, command: str, password_file: str, *, timeout: float = 180) -> str:
        """Root through sudo, the password read from a file in the user-only tmpfs."""
        return self.sh(f"sudo -S -p '' bash -c {sh_quote(command)} < {password_file}", timeout=timeout)

    def as_agent(self, command: str, *, check: bool = True, timeout: float = 180) -> str:
        return self.sh(f"sudo -n -u agent /usr/local/libexec/bench/agent-shell {sh_quote(command)}",
                       check=check, timeout=timeout)

    def wait_background(self, logfile: str, done_marker: str, timeout: float) -> str:
        deadline = time.monotonic() + timeout
        seen = 0
        while time.monotonic() < deadline:
            text = self.sh(f"cat {logfile} 2>/dev/null || true")
            if len(text) > seen:
                sys.stdout.write(text[seen:])
                sys.stdout.flush()
                seen = len(text)
            if done_marker in text:
                return text
            if "BUILD_FAILED" in text or "INSTALL_FAILED" in text:
                raise RuntimeError(f"background job failed; see {logfile}")
            time.sleep(5)
        raise TimeoutError(f"{logfile} did not reach {done_marker!r} in {timeout}s")


def sh_quote(s: str) -> str:
    return "'" + s.replace("'", "'\"'\"'") + "'"


# ---------------------------------------------------------------------------
# Gitea's API, from the host
# ---------------------------------------------------------------------------

class Gitea:
    def __init__(self, url: str, token: str | None = None):
        self.url = url.rstrip("/")
        self.token = token

    def call(self, method: str, path: str, body=None, *, sudo: str | None = None,
             ok=(200, 201, 204), basic: tuple[str, str] | None = None):
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if basic:
            headers["Authorization"] = "Basic " + base64.b64encode(f"{basic[0]}:{basic[1]}".encode()).decode()
        elif self.token:
            headers["Authorization"] = f"token {self.token}"
        if sudo:
            headers["Sudo"] = sudo
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + "/api/v1" + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                status, raw = resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            status, raw = exc.code, exc.read()
        if status not in ok:
            raise RuntimeError(f"{method} {path} -> {status}: {raw[:400]!r}")
        return json.loads(raw) if raw.strip() else None

    def paged(self, path: str, **kw):
        out, page = [], 1
        sep = "&" if "?" in path else "?"
        while True:
            chunk = self.call("GET", f"{path}{sep}page={page}&limit=50", **kw)
            out.extend(chunk)
            if len(chunk) < 50:
                return out
            page += 1


def container_ip(container: str) -> str:
    return subprocess.run(["docker", "inspect", "-f", "{{.NetworkSettings.IPAddress}}", container],
                          check=True, capture_output=True, text=True).stdout.strip()


# ---------------------------------------------------------------------------
# Phases
# ---------------------------------------------------------------------------

def phase_payload(g: Guest, sec: dict, args) -> None:
    g.sh(f"install -d -m 0700 {PAYLOAD}")
    files = {
        "gitea": Path(args.cache) / "gitea-1.27.3-linux-amd64",
        "tea": Path(args.cache) / "tea-0.15.0-linux-amd64",
    }
    for name in ("build_root.sh", "app.ini", "gitea.service", "agent-firewall",
                 "agent-firewall.service", "agent-shell", "view_file.py", "gitconfig",
                 "persona-browser", "persona-browser.desktop", "osworld-cwd.conf",
                 "install_clipboard.sh", "clipboard-bridge", "clip-client", "clip-client-user",
                 "bench-agent-session-policy.conf",
                 "bench-clipboard.service", "bench-clipboard.tmpfiles",
                 "install_pyautogui_fix.sh", "pyautogui_shift_fix.py",
                 "install_no_watchdog.sh"):
        files[name] = GUEST_FILES / name
    for name, path in files.items():
        log(f"upload {name} ({path.stat().st_size} bytes)")
        g.upload(path.read_bytes(), f"{PAYLOAD}/{name}")
    g.upload(f"{OSWORLD_DEFAULT_PASSWORD}\n".encode(), f"{PAYLOAD}/pw-old")
    g.upload(f"{sec['user_password']}\n".encode(), f"{PAYLOAD}/pw")
    g.upload(f"user:{sec['user_password']}\n".encode(), f"{PAYLOAD}/user-password")
    g.sh(f"chmod 0600 {PAYLOAD}/pw-old {PAYLOAD}/pw {PAYLOAD}/user-password")


def phase_root(g: Guest, sec: dict, args) -> None:
    # Whichever password is current: OSWorld's before the first run, ours after.
    pw = f"{PAYLOAD}/pw"
    if g.execute(f"sudo -S -p '' true < {PAYLOAD}/pw")["returncode"] != 0:
        pw = f"{PAYLOAD}/pw-old"
    logfile = f"{PAYLOAD}/root.log"
    g.sh(f"nohup sh -c 'sudo -S -p \"\" bash {PAYLOAD}/build_root.sh {PAYLOAD} < {pw}"
         f" || echo BUILD_FAILED' > {logfile} 2>&1 &")
    g.wait_background(logfile, "\n== done", timeout=1800)


def phase_admin(g: Guest, sec: dict, args) -> None:
    if sec.get("admin_token") and g.as_root(
        f"""sudo -u git sqlite3 /var/lib/gitea/data/gitea.db "SELECT count(*) FROM user WHERE lower_name='{ADMIN}'" """,
        f"{PAYLOAD}/pw",
    ).strip() == "1":
        log("admin exists")
        return
    out = g.as_root(
        f"sudo -u git gitea --config /etc/gitea/app.ini admin user create --admin --username {ADMIN} "
        f"--email admin@acme.dev --random-password --random-password-length 24 "
        f"--must-change-password=false --access-token --access-token-name grader "
        f"--access-token-scopes all", f"{PAYLOAD}/pw")
    token = next((w for line in out.splitlines() for w in line.split()
                  if len(w) == 40 and all(c in "0123456789abcdef" for c in w)), None)
    if not token:
        raise RuntimeError(f"no token in: {out[-300:]}")
    sec["admin_token"] = token
    save_secrets(args.secrets, sec)
    log("admin token stored on the host")


def phase_seed(g: Guest, sec: dict, args) -> None:
    team = json.loads((SEED / "team.json").read_text())
    api = Gitea(args.gitea_url, sec["admin_token"])
    # users
    existing = {u["login"] for u in api.paged("/admin/users")}
    for m in team["members"]:
        if m["username"] in existing:
            continue
        pw = sec["passwords"].setdefault(m["username"], random_password())
        save_secrets(args.secrets, sec)
        api.call("POST", "/admin/users", {
            "username": m["username"], "full_name": m["full_name"], "email": m["email"],
            "password": pw, "must_change_password": False, "send_notify": False,
            "visibility": "public"})
        log(f"user {m['username']}")
    # org, team, repo
    org = team["org"]
    if not any(o["username"] == org["username"] for o in api.paged("/admin/orgs")):
        api.call("POST", "/orgs", {"username": org["username"], "full_name": org["full_name"],
                                   "description": org["description"], "visibility": org["visibility"]})
        log("org acme")
    teams = {t["name"]: t for t in api.paged(f"/orgs/{org['username']}/teams")}
    if team["team"]["name"] not in teams:
        t = api.call("POST", f"/orgs/{org['username']}/teams", {
            "name": team["team"]["name"], "description": team["team"]["description"],
            "permission": team["team"]["permission"], "includes_all_repositories": True,
            "can_create_org_repo": False,
            "units": ["repo.code", "repo.issues", "repo.pulls", "repo.releases", "repo.wiki",
                      "repo.projects", "repo.actions", "repo.packages"]})
        teams[t["name"]] = t
        log("team Developers")
    tid = teams[team["team"]["name"]]["id"]
    for m in team["members"]:
        api.call("PUT", f"/teams/{tid}/members/{m['username']}")
    repo = team["repo"]
    full = f"{org['username']}/{repo['name']}"
    try:
        api.call("GET", f"/repos/{full}")
    except RuntimeError:
        api.call("POST", f"/orgs/{org['username']}/repos", {
            "name": repo["name"], "description": repo["description"], "private": repo["private"],
            "default_branch": "main", "auto_init": False})
        log(f"repo {full}")
        seed_history(api, full, team)
    # labels
    have = {l["name"] for l in api.paged(f"/repos/{full}/labels")}
    for lab in team["labels"]:
        if lab["name"] not in have:
            api.call("POST", f"/repos/{full}/labels", lab)
    log("labels")
    # the earlier rounds, filed by the persona
    if not api.paged(f"/repos/{full}/issues?state=all&type=issues"):
        seed_issues(g, api, full, team, sec, args)


def seed_history(api: Gitea, full: str, team: dict) -> None:
    hist = json.loads((SEED / "repo_history.json").read_text())
    members = {m["username"]: m for m in team["members"]}
    now = datetime.now(timezone.utc)
    for c in hist["commits"]:
        who = members[c["author"]]
        when = (now - timedelta(days=c["days_ago"], hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        ident = {"name": who["full_name"], "email": who["email"]}
        api.call("POST", f"/repos/{full}/contents", {
            "branch": "main", "message": c["message"], "author": ident, "committer": ident,
            "dates": {"author": when, "committer": when},
            "files": [{"operation": "create", "path": p,
                       "content": base64.b64encode((SEED / "repo" / p).read_bytes()).decode()}
                      for p in c["files"]]}, sudo=c["author"])
        log(f"commit: {c['message']}")


def seed_issues(g: Guest, api: Gitea, full: str, team: dict, sec: dict, args) -> None:
    labels = {l["name"]: l["id"] for l in api.paged(f"/repos/{full}/labels")}
    hist = json.loads((SEED / "history.json").read_text())
    for rnd in hist["rounds"]:
        for row in csv.DictReader(open(SEED / rnd["file"], newline="")):
            issue = api.call("POST", f"/repos/{full}/issues", {
                "title": row["title"], "body": row["description"],
                "labels": [labels[f"severity:{row['severity']}"], labels[f"component:{row['component']}"]],
                "assignees": [row["assignee"]]}, sudo=team["persona"])
            if row["title"] in rnd["closed"]:
                api.call("PATCH", f"/repos/{full}/issues/{issue['number']}", {"state": "closed"},
                         sudo=row["assignee"])
            log(f"issue #{issue['number']} {row['title'][:50]}")
    phase_backdate(g, sec, args)


def phase_backdate(g: Guest, sec: dict, args) -> None:
    """Move the history back to when it happened, so the tracker does not look
    created a minute ago: the earlier rounds' issues, their timeline events, the
    activity feed, the repository and the accounts. Done in Gitea's database
    while it runs; nothing caches these."""
    team = json.loads((SEED / "team.json").read_text())
    full = f"{team['org']['username']}/{team['repo']['name']}"
    api = Gitea(args.gitea_url, sec["admin_token"])
    repo_id = api.call("GET", f"/repos/{full}")["id"]
    by_title = {i["title"]: i["number"] for i in api.paged(f"/repos/{full}/issues?state=all&type=issues")}
    hist = json.loads((SEED / "history.json").read_text())
    now = int(time.time())
    sql = []
    for rnd in hist["rounds"]:
        for k, row in enumerate(csv.DictReader(open(SEED / rnd["file"], newline=""))):
            index = by_title[row["title"]]
            created = now - rnd["filed_days_ago"] * 86400 + k * 97
            closed = (now - rnd["closed"][row["title"]] * 86400 + 3600 * (k % 7)
                      if row["title"] in rnd["closed"] else None)
            sub = f"(SELECT id FROM issue WHERE repo_id={repo_id} AND \"index\"={index})"
            sql.append(f"UPDATE issue SET created_unix={created}, updated_unix={closed or created}"
                       f"{f', closed_unix={closed}' if closed else ''} WHERE id={sub};")
            sql.append(f"UPDATE comment SET created_unix={created}, updated_unix={created} "
                       f"WHERE issue_id={sub} AND type<>2;")
            sql.append(f"UPDATE action SET created_unix={created} WHERE repo_id={repo_id} "
                       f"AND op_type=6 AND content LIKE '{index}|%';")
            if closed:
                sql.append(f"UPDATE comment SET created_unix={closed}, updated_unix={closed} "
                           f"WHERE issue_id={sub} AND type=2;")
                sql.append(f"UPDATE action SET created_unix={closed} WHERE repo_id={repo_id} "
                           f"AND op_type=12 AND content LIKE '{index}|%';")
    # The repository and its pushes: a push carries its commit's own date.
    first = json.loads((SEED / "repo_history.json").read_text())["commits"][0]["days_ago"]
    sql.append(f"UPDATE repository SET created_unix={now - (first + 1) * 86400} WHERE id={repo_id};")
    sql.append(f"UPDATE action SET created_unix={now - (first + 1) * 86400} "
               f"WHERE repo_id={repo_id} AND op_type=1;")
    sql.append("UPDATE action SET created_unix=CAST(strftime('%s', "
               "json_extract(content, '$.HeadCommit.Timestamp')) AS INTEGER) "
               f"WHERE repo_id={repo_id} AND op_type=5 AND json_valid(content);")
    # The first push, which created the branch, carries no commit list.
    sql.append(f"UPDATE action SET created_unix={now - first * 86400 - 3 * 3600} "
               f"WHERE repo_id={repo_id} AND op_type=5 AND NOT json_valid(content);")
    sql.append(f"UPDATE user SET created_unix={now - 420 * 86400} WHERE created_unix > {now - 30 * 86400};")
    g.upload("\n".join(sql).encode(), f"{PAYLOAD}/backdate.sql")
    g.as_root(f"sudo -u git sqlite3 /var/lib/gitea/data/gitea.db < {PAYLOAD}/backdate.sql",
              f"{PAYLOAD}/pw")
    g.sh(f"rm -f {PAYLOAD}/backdate.sql")
    log("history backdated")


def phase_home(g: Guest, sec: dict, args) -> None:
    # The agent cannot read the user-only tmpfs, so files are handed over on stdin.
    home_files = {
        "qa/round1.csv": SEED / "qa" / "round1.csv",
        "qa/round2.csv": SEED / "qa" / "round2.csv",
        "Documents/release-checklist.md": SEED / "documents" / "release-checklist.md",
        "Documents/standup-notes.md": SEED / "documents" / "standup-notes.md",
    }
    for rel, src in home_files.items():
        g.upload(src.read_bytes(), f"{PAYLOAD}/f")
        g.sh(f"sudo -n -u agent /usr/local/libexec/bench/agent-shell 'cat > ~/{rel}' < {PAYLOAD}/f")
        log(f"~/{rel}")
    # Dated like the history they belong to.
    g.as_agent("touch -d '23 days ago' ~/qa/round1.csv && touch -d '9 days ago' ~/qa/round2.csv && "
               "touch -d '12 days ago' ~/Documents/release-checklist.md && "
               "touch -d '2 days ago 09:40' ~/Documents/standup-notes.md")
    # A checkout of the repository, cloned with a header that git does not keep.
    if "webapp" not in g.as_agent("ls ~/code"):
        g.upload(f"Authorization: token {sec['admin_token']}\n".encode(), f"{PAYLOAD}/hdr")
        g.sh(f"sudo -n -u agent /usr/local/libexec/bench/agent-shell "
             f"'git -c http.extraHeader=\"$(cat)\" clone -q http://localhost:3000/acme/webapp.git ~/code/webapp'"
             f" < {PAYLOAD}/hdr")
        g.sh(f"rm -f {PAYLOAD}/hdr")
        log("~/code/webapp")
    print(g.as_agent("ls -la ~ ~/qa ~/Documents ~/code/webapp && git -C ~/code/webapp log --oneline"))


def gui(g: Guest, *calls: str, pause: float = 0.6) -> None:
    """pyautogui calls in the desktop session, the way the gui tool sends them."""
    for call in calls:
        g.sh(f"python3 -c {sh_quote('import pyautogui; pyautogui.' + call)}")
        time.sleep(pause)


def windows(g: Guest) -> str:
    return g.sh("wmctrl -lx")


def phase_chrome(g: Guest, sec: dict, args) -> None:
    """Chrome in the persona's session, signed in to Gitea with remember-me.

    Chrome runs as a user service rather than as a child of the OSWorld server,
    so it lives in the desktop session like a browser the persona opened. The
    password is typed into the page and nowhere else: Chrome is told not to
    save it, and no file in the guest ever holds it.
    """
    persona = json.loads((SEED / "team.json").read_text())["persona"]
    if "Google-chrome" not in windows(g):
        g.sh("systemd-run --user --collect --unit=persona-chrome /usr/bin/google-chrome-stable "
             "--start-maximized --no-first-run --no-default-browser-check "
             "http://localhost:3000/user/login")
        for _ in range(30):
            if "Google-chrome" in windows(g):
                break
            time.sleep(1)
        time.sleep(4)
    # Chrome 130 is old enough to show a "Can't update Chrome" bubble; close it.
    gui(g, "click(1890, 139)")
    # The sign-in form of Gitea 1.27.3 in a maximized 1920x1080 window.
    gui(g, "hotkey('ctrl', 'l')", "write('localhost:3000/user/login\\n', interval=0.02)", pause=2.0)
    gui(g, "click(994, 280)", f"write({persona!r}, interval=0.03)",
        "click(994, 355)", f"write({sec['passwords'][persona]!r}, interval=0.03)",
        "click(789, 399)", "click(994, 441)", pause=1.0)
    time.sleep(3)
    gui(g, "press('escape')")   # the save-password bubble
    title = [line for line in windows(g).splitlines() if "Google-chrome" in line]
    log(f"chrome: {title}")
    if not any("Dashboard" in line for line in title):
        raise RuntimeError("Chrome is not on the Gitea dashboard after signing in")


def phase_clean(g: Guest, sec: dict, args) -> None:
    g.sh(f"rm -rf {PAYLOAD}")
    log("payload removed")


def phase_export(g: Guest, sec: dict, args) -> None:
    """Power the guest off and keep its disk as the workstation image.

    The container's /boot.qcow2 is an overlay over OSWorld's Ubuntu.qcow2 that
    holds everything the build did. It is copied out, and its backing-file
    path is rewritten (metadata only) to where benchpool mounts Ubuntu.qcow2.
    The tmpfs payload goes with the power-off.
    """
    out = Path(args.image_out)
    if out.exists():
        raise SystemExit(f"{out} exists")
    # Chrome first, so the next start is not a crash recovery.
    g.sh("systemctl --user stop persona-chrome 2>/dev/null || pkill -TERM -x chrome || true")
    time.sleep(5)
    g.execute(f"nohup sh -c 'sleep 2; sudo -S -p \"\" systemctl poweroff < {PAYLOAD}/pw' >/dev/null 2>&1 &")
    for _ in range(120):
        status = subprocess.run(["docker", "inspect", "-f", "{{.State.Status}}", args.container],
                                capture_output=True, text=True).stdout.strip()
        if status != "running":
            break
        time.sleep(5)
    log(f"container {args.container}: {status}")
    if status == "running":
        raise RuntimeError("the guest did not power off")
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["docker", "cp", f"{args.container}:/boot.qcow2", str(out)], check=True)
    img = str(out.parent.resolve())
    subprocess.run(["docker", "run", "--rm", "-v", f"{img}:/img", "--entrypoint", "qemu-img",
                    "happysixd/osworld-docker", "rebase", "-u", "-F", "qcow2",
                    "-b", "/osworld/Ubuntu.qcow2", f"/img/{out.name}"], check=True)
    info = subprocess.run(["docker", "run", "--rm", "-v", f"{img}:/img", "--entrypoint", "qemu-img",
                           "happysixd/osworld-docker", "info", f"/img/{out.name}"],
                          check=True, capture_output=True, text=True).stdout
    print(info)
    log(f"workstation image: {out} ({out.stat().st_size} bytes)")


PHASES = {  # in build order
    "payload": phase_payload, "root": phase_root, "admin": phase_admin, "seed": phase_seed,
    "backdate": phase_backdate, "home": phase_home, "chrome": phase_chrome,
    "export": phase_export, "clean": phase_clean,
}


def load_secrets(path: str) -> dict:
    p = Path(path)
    if p.exists():
        return json.loads(p.read_text())
    sec = {"user_password": random_password(24), "passwords": {}}
    save_secrets(path, sec)
    return sec


def save_secrets(path: str, sec: dict) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(sec, indent=2))
    os.chmod(tmp, 0o600)
    tmp.replace(p)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--slot", type=int, required=True)
    ap.add_argument("--port-base", type=int, default=15000, help="OSWorld server port of slot 0")
    ap.add_argument("--container", required=True)
    ap.add_argument("--secrets", default=str(ROOT / "secrets" / "ws.json"))
    ap.add_argument("--cache", default=str(ROOT / "cache"))
    ap.add_argument("--image-out", help="export: where to write the workstation image")
    ap.add_argument("phases", nargs="+")
    args = ap.parse_args()
    g = Guest(f"http://127.0.0.1:{args.port_base + args.slot}")
    args.gitea_url = f"http://{container_ip(args.container)}:3000"
    sec = load_secrets(args.secrets)
    phases = [p for p in PHASES if p != "clean"] if args.phases == ["all"] else args.phases
    for name in phases:
        log(f"--- {name}")
        PHASES[name](g, sec, args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
