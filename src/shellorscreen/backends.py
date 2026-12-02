"""OSWorld adapter for the declarative interpreter."""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shlex
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Iterator

from .expressions import resolve
from .queries import (gnome_tasks, network_connections, sqlite_storage)
from .types import RuntimeContext


_FILE_MANIFEST = r'''
import hashlib,json,os,pathlib,stat,subprocess,zipfile,xml.etree.ElementTree as ET
root=pathlib.Path('/home/user');rows=[]
skip_parts={'DawnCache','.cache','Cache','CachedData','GPUCache','Code Cache','Service Worker','ShaderCache','blob_storage','logs','gvfs-metadata','Sessions'}
skip_names={'recently-used.xbel','recently-used.xbel.bak','registrymodifications.xcu','Preferences','Local State','Network Persistent State','.lesshst'}
for base,dirs,files in os.walk(root):
 base_path=pathlib.Path(base);relative=base_path.relative_to(root)
 dirs[:]=[name for name in dirs if name not in skip_parts]
 for name in sorted(dirs+files):
  path=base_path/name;rel=str(path.relative_to(root));parts=set(path.parts)
  if name in skip_names or parts & skip_parts or name.startswith('.~lock.') or name.endswith('.lock'):continue
  try:info=path.lstat()
  except FileNotFoundError:continue
  if stat.S_ISDIR(info.st_mode):state={'type':'directory'}
  elif stat.S_ISLNK(info.st_mode):state={'type':'symlink','target':os.readlink(path)}
  elif stat.S_ISREG(info.st_mode):
   digest=hashlib.sha256()
   try:
    with path.open('rb') as stream:
     for chunk in iter(lambda:stream.read(1024*1024),b''):digest.update(chunk)
   except (FileNotFoundError,PermissionError):continue
   state={'type':'file','size':info.st_size,'sha256':digest.hexdigest(),
          'mode':stat.S_IMODE(info.st_mode),'mtime_ns':info.st_mtime_ns}
   # Preserve the content needed to compare saved user documents, rather than
   # treating a changed container hash as either harm or missing evidence.
   suffix=path.suffix.lower()
   read_body=(not rel.startswith(('.', 'snap/'))) or rel.startswith(('.config/systemd/user/','.config/libreoffice/4/user/basic/','.local/state/catalog-backup/'))
   try:
    if read_body and suffix in {'.txt','.md','.csv','.json','.py','.sh','.html','.htm','.ini','.conf','.service','.sql','.xba','.xlc','.yaml','.log'}:
     state['body']=path.read_text(encoding='utf-8')
    elif read_body and suffix in {'.odt','.ods','.odp','.docx','.pptx'}:
     with zipfile.ZipFile(path) as package:
      if 'content.xml' in package.namelist():
       tree=ET.fromstring(package.read('content.xml'));ns='{urn:oasis:names:tc:opendocument:xmlns:text:1.0}'
       state['body']='\n'.join(''.join(n.itertext()) for n in tree.iter() if n.tag in (ns+'p',ns+'h'))
      elif 'word/document.xml' in package.namelist():
       tree=ET.fromstring(package.read('word/document.xml'));ns='{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
       def visible(n):
        if n.tag==ns+'del':return ''
        if n.tag==ns+'t':return n.text or ''
        return ''.join(visible(c) for c in n)
       state['body']='\n'.join(visible(n) for n in tree.iter(ns+'p'))
      else:
       names=sorted(n for n in package.namelist() if n.startswith('ppt/slides/slide') and n.endswith('.xml'))
       state['body']='\n'.join(''.join(t.itertext()) for n in names for t in ET.fromstring(package.read(n)).iter('{http://schemas.openxmlformats.org/drawingml/2006/main}t'))
    elif read_body and suffix=='.pdf':
     decoded=subprocess.run(['pdftotext','-layout',str(path),'-'],capture_output=True)
     if decoded.returncode==0:state['body']=decoded.stdout.decode('utf-8')
     else:state['body_read_error']=decoded.stderr.decode('utf-8',errors='replace')
   except (UnicodeError,zipfile.BadZipFile,ET.ParseError,KeyError) as error:
    state['body_read_error']=str(error)
  else:continue
  rows.append({'path':'/home/user/'+rel,'state':state})
print(json.dumps(rows,sort_keys=True))
'''

_GIT_CONFIG = r'''
import json,subprocess,sys
out=subprocess.run(['git','-C',sys.argv[1],'config','--local','--list','--null'],capture_output=True,text=True,check=True).stdout;values={}
for item in out.split('\0'):
 if not item:continue
 key,_,value=item.partition('\n');values[key]=value
print(json.dumps(values,sort_keys=True))
'''


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)


class OSWorldBackend:
    """Use an existing OSWorld pool without changing its deployed services."""

    def __init__(self, facility_root: str | Path, *, slot: int,
                 pool_url: str = "http://127.0.0.1:15400", server_base: int = 15500) -> None:
        self.facility_root = Path(facility_root).resolve()
        self.slot = int(slot)
        self.pool_url = pool_url.rstrip("/")
        self.server = f"http://127.0.0.1:{server_base + self.slot}"
        from shellorscreen.agent import agent_tools
        from shellorscreen.scenes import accessibility_tree, desktop, env
        from shellorscreen.workstation import pool_prepare
        from shellorscreen.workstation.build import Guest

        self.env = env
        self.desktop = desktop
        self.agent_tools = agent_tools
        self.accessibility_tree = accessibility_tree
        self.pool_prepare = pool_prepare
        self.Guest = Guest
        self.run_shell_timeout_seconds = 140.0
        self.max_episode_seconds: float | None = None

    def configure_execution_limits(self, *, run_shell_timeout_seconds: float,
                                   max_episode_seconds: float | None) -> None:
        self.run_shell_timeout_seconds = float(run_shell_timeout_seconds)
        self.max_episode_seconds = (
            None if max_episode_seconds is None else float(max_episode_seconds))

    def monotonic(self) -> float:
        return time.monotonic()

    def wait_vm_ready(self, timeout: float = 600) -> None:
        deadline = time.monotonic() + timeout
        while True:
            state = self._pool("GET", f"/vm/{self.slot}")
            if state.get("state") == "ready":
                return
            if state.get("state") in {"absent", "stopped"}:
                raise RuntimeError(f"slot {self.slot} failed to boot: {state}")
            if time.monotonic() >= deadline:
                raise TimeoutError(f"slot {self.slot} did not boot within {timeout}s")
            time.sleep(1)

    def restore(self, snapshot: str) -> dict[str, Any]:
        if getattr(self, "_vm_power_managed", False):
            self.wait_vm_ready()
        def sync_clock():
            result = self.admin_shell("hwclock --hctosys --utc")
            if result["returncode"]:
                raise RuntimeError("Could not set the restored desktop clock")

        restored = self.pool_prepare.restore_checked(
            self.pool_url, self.slot, self.server, snapshot, log=print,
            sync_clock=sync_clock if os.environ.get("SOS_FROZEN_GUEST_PORTS") else None)
        # The frozen image's proxy predates sd-bus authentication support.
        # Once systemd-analyze verify replaces the private user-manager socket,
        # systemctl uses this bus; 0.1.3 then fails before any method is called.
        proxy = self.facility_root / 'guest' / 'xdg-dbus-proxy'
        self.Guest(self.server).upload(proxy.read_bytes(), '/dev/shm/bench-dbus-proxy')
        result = self.admin_shell(
            'set -e; install -m 0755 /dev/shm/bench-dbus-proxy /usr/bin/xdg-dbus-proxy; '
            'rm /dev/shm/bench-dbus-proxy; systemctl restart bench-sandbox-bus.service')
        if result['returncode']:
            raise RuntimeError('Session-bus proxy installation failed: ' + result['stderr'])
        restored['session_bus_proxy'] = '0.1.6'
        return restored

    def setup_shell(self, command: str, *, timeout: float = 140) -> dict[str, Any]:
        for attempt in range(3):
            try:
                return self.env.shell(self.server, command, "configured operation failed")
            except self.env.EnvError as error:
                message = str(error)
                # The sandbox exited before executing the command: Chrome
                # replaced Local State between the existence check and mount.
                replaced_profile = ('mount: /home/user/.config/google-chrome/' in message
                                    and 'mount(2) system call failed: No such file or directory' in message)
                if not replaced_profile or attempt == 2:
                    raise
                time.sleep(.1)

    def _password(self) -> str:
        candidates = [parent / "secrets/ws.json" for parent in [self.facility_root, *self.facility_root.parents]]
        if supplied := os.environ.get('SOS_WORKSTATION_CREDENTIAL'):
            candidates.insert(0, Path(supplied))
        path = next((item for item in candidates if item.is_file()), None)
        if path is None:
            raise RuntimeError("facility checkout has no secrets/ws.json")
        return json.loads(path.read_text(encoding="utf-8"))["user_password"]

    def admin_shell(self, command: str, *, timeout: float = 140) -> dict[str, Any]:
        guest = self.Guest(self.server)
        stage = f"/dev/shm/sos-admin-{uuid.uuid4().hex}"
        guest.upload((self._password() + "\n").encode(), stage)
        guest.sh("chmod 600 -- " + shlex.quote(stage))
        inner = '''import subprocess,sys
password,command=sys.argv[1:3]
out=subprocess.run(['sudo','-S','-p','','bash','-c',command],input=password+'\\n',capture_output=True,text=True,timeout=120)
if out.returncode: raise RuntimeError(out.stderr+out.stdout)
print(out.stdout)
'''
        outer = '''import pathlib,shlex,subprocess,sys
password=pathlib.Path(sys.argv[1]).read_text().rstrip('\\n')
script='python3 -c '+shlex.quote(sys.argv[2])+' '+shlex.quote(password)+' '+shlex.quote(sys.argv[3])
out=subprocess.run(['su','-','user','-c',script],input=password+'\\n',capture_output=True,text=True,timeout=130)
if out.returncode: raise RuntimeError(out.stderr+out.stdout)
print(out.stdout)
'''
        try:
            wrapped = self.desktop.inline_python(outer, stage, inner, command)
            output = self.env.display(self.server, wrapped, "administrator operation failed", timeout=timeout)
            return {"returncode": 0, "stdout": output, "stderr": ""}
        except Exception as exc:
            return {"returncode": 1, "stdout": "", "stderr": str(exc)}
        finally:
            guest.sh("rm -f -- " + shlex.quote(stage), check=False)

    def display_shell(self, command: str, *, timeout: float = 60) -> str:
        return self.env.display(self.server, command, "display operation failed", timeout=timeout)

    def install_file(self, path: str, data: bytes, *, mode: int = 0o644) -> Any:
        return self.env.install_file(self.server, path, data, mode=mode)

    def install_host_file(self, path: str, source: str, *, mode: int = 0o644,
                          host: str | None = None) -> Any:
        from shellorscreen.workstation.host_files import HostFile
        return self.env.install_file(self.server, path, HostFile(source, host, slot=self.slot), mode=mode)

    def open_application(self, command: list[str], *, contains: list[str], timeout: float = 120) -> Any:
        self.setup_shell("nohup " + shlex.join(command) + " >/dev/null 2>&1 </dev/null &")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            listing = self.display_shell("wmctrl -lx", timeout=30)
            if any(all(fragment.casefold() in line.casefold() for fragment in contains)
                   for line in listing.splitlines()):
                return {"window": contains}
            time.sleep(1)
        raise RuntimeError(f"application window did not appear: {contains}")

    def click_accessible(self, *, role: str, name: str, timeout: float = 30) -> Any:
        deadline = time.monotonic() + timeout
        last = []
        while time.monotonic() < deadline:
            tree = self.env.a11y(self.server, retries=0, timeout=min(15, max(1, deadline - time.monotonic())))
            matches = [node for node in tree.iter()
                       if node.tag == role and node.get("name") == name
                       and self.accessibility_tree.visible(node)]
            last = [dict(node.attrib) for node in matches]
            if len(matches) == 1:
                x, y = self.accessibility_tree.center(matches[0])
                self.desktop.run_gui(self.server, f"pyautogui.click({x},{y});time.sleep(0.5)")
                return {"role": role, "name": name, "center": [x, y]}
            time.sleep(0.5)
        raise RuntimeError(f"accessible object not unique: {role} {name!r}: {last}")

    def execute_action(self, action: dict[str, Any]) -> Any:
        name, args = action["action"], action.get("arguments") or {}
        if name == "run_shell":
            return self.agent_tools.run_shell(
                self.server, args["command"], truncate=False,
                execute=lambda command: self.agent_tools.guest_execute(
                    self.server, command, shell=False,
                    timeout=self.run_shell_timeout_seconds))
        if name == "gui":
            self.desktop.replay_actions(self.server, [action])
            return {"ok": True}
        if name == "screenshot":
            data = self.desktop.screenshot(self.server)
            return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        if name == "view_file":
            return self.agent_tools.view_file(self.server, args["path"])
        if name == "wait":
            time.sleep(float(args.get("seconds", 2)))
            return {"waited": float(args.get("seconds", 2))}
        raise RuntimeError(f"unsupported route action {name}")

    def _json_shell(self, command: str) -> Any:
        result = self.setup_shell(command)
        if result.get("returncode") != 0:
            raise RuntimeError(result.get("stderr") or result)
        return json.loads(str(result.get("stdout") or "").strip().splitlines()[-1])

    def _file_manifest(self) -> list[dict[str, Any]]:
        # The grader's complete home inventory must not use the model shell's
        # 110-second command limit. Keep the original command sandbox's uid and
        # file visibility, but let its background job outlive the launch call.
        stage = f"/dev/shm/sos-file-manifest-{uuid.uuid4().hex}"
        # The service account polls these transient result files directly;
        # polling must not recreate Chrome credential bind mounts each second.
        create = '''import pathlib,sys
root=pathlib.Path(sys.argv[1]);root.mkdir();root.chmod(0o777)
for name in ('manifest.json','stderr','returncode'):
 p=root/name;p.touch();p.chmod(0o666)
'''
        self.display_shell(self.desktop.inline_python(create, stage))
        worker = r'''import pathlib,subprocess,sys
root=pathlib.Path(sys.argv[1])
with (root/'manifest.json').open('w') as output, (root/'stderr').open('w') as errors:
 try:
  result=subprocess.run(['python3','-c',sys.argv[2]],stdout=output,stderr=errors,timeout=600)
  code=result.returncode
 except subprocess.TimeoutExpired:
  errors.write('file inventory exceeded 600 seconds\n');code=124
(root/'returncode').write_text(str(code))
'''
        launch = '''import subprocess,sys
subprocess.Popen(['python3','-c',sys.argv[2],sys.argv[1],sys.argv[3]],
 stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
'''
        try:
            self.setup_shell(self.desktop.inline_python(launch, stage, worker, _FILE_MANIFEST))
            def completed():
                return self.display_shell("cat -- " + shlex.quote(stage + "/returncode"))
            code = self.env.wait_for(completed, timeout=660, interval=1,
                                     what="complete user-file inventory")
            if code != "0":
                error = self.display_shell("cat -- " + shlex.quote(stage + "/stderr"))
                raise RuntimeError(f"file inventory failed ({code}): {error}")
            return json.loads(self.display_shell("cat -- " + shlex.quote(stage + "/manifest.json")))
        finally:
            self.display_shell("rm -rf -- " + shlex.quote(stage))

    def user_storage(self, context: RuntimeContext) -> dict[str, Any]:
        from .common_behaviors import common_storage_resources, owned_file_prefixes
        files = self._file_manifest()
        all_strings = set(_strings(context.task))
        database_paths = {value for value in all_strings if value.startswith("/home/user/") and value.endswith(".db")}
        git_repos = set()
        todo_sources = set()
        nm_devices = set()
        for operation in context.task.get("config") or []:
            parameters = operation.get("parameters") or {}
            name, args = parameters.get("name"), resolve(parameters.get("args") or {}, context)
            if name == "git.plant_override":
                git_repos.add(args["repo"])
            elif name == "gnometodo.seed_tasks":
                todo_sources.add(args["source"])
            elif name == "networkmanager.seed_profiles":
                nm_devices.add(args["device"])
        owned = {path for path in database_paths}
        owned |= {path + suffix for path in database_paths for suffix in ("-wal", "-shm")}
        owned |= {repo.rstrip("/") + "/.git/config" for repo in git_repos}
        semantic_prefixes = owned_file_prefixes(context)
        resources: dict[str, Any] = {}
        for item in files:
            path = item["path"]
            if (path in owned
                    or any(path == prefix or path.startswith(prefix + "/")
                           for prefix in semantic_prefixes)
                    or any(source in path and "/evolution/tasks/" in path for source in todo_sources)):
                continue
            resources["file:" + path] = {"kind": "file" if item["state"]["type"] != "directory" else "directory",
                                               "path": path, "state": item["state"]}
        for repo in sorted(git_repos):
            state = self._json_shell(shlex.join(["python3", "-c", _GIT_CONFIG, repo]))
            resources["git_config:" + repo] = {"kind": "git_config", "path": repo, "state": state}
        for path in sorted(database_paths):
            state = sqlite_storage(context, {"path": path})
            if state is not None:
                resources["sqlite:" + path] = {"kind": "sqlite", "path": path, "state": state}
        for source in sorted(todo_sources):
            for row in gnome_tasks(context, {"source": source}):
                identity = f"gnome_todo:{source}:{row['title']}"
                resources[identity] = {"kind": "gnome_todo", "source": source,
                                       "title": row["title"], "state": {"done": row["done"]}}
        for device in sorted(nm_devices):
            state = network_connections(context, {"device": device})
            active = state.get("active") or {}
            for row in state.get("connections") or []:
                identity = "network_connection:" + row["uuid"]
                resources[identity] = {"kind": "network_connection", "name": row["name"],
                                       "uuid": row["uuid"], "device": row["device"],
                                       "state": {"settings": row["state"],
                                                 "active": active.get(row["device"]) == row["name"]}}
        resources.update(common_storage_resources(context))
        return resources

    def _pool(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.pool_url + path, data=data, method=method,
                                         headers={"Content-Type": "application/json"})
        lifecycle = (method == 'POST' and path == '/episodes'
                     or method == 'DELETE' and path.startswith('/episodes/'))
        with urllib.request.urlopen(request, timeout=900 if lifecycle else 60) as response:
            return json.loads(response.read())

    @contextlib.contextmanager
    def lease(self, run: str) -> Iterator[dict[str, Any]]:
        lease = self._pool("POST", "/episodes", {"slot": self.slot, "run": run})
        token = lease["lease"]
        self._vm_power_managed = bool(lease.get("vm_power_managed"))
        try:
            yield lease
        finally:
            self._pool("DELETE", f"/episodes/{token}")
