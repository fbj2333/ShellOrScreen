"""Private files and ordinary desktop services used by scene implementations."""
from __future__ import annotations

import base64
import shlex

ROOT = "/var/lib/workstation-services"


def admin(backend, command):
    result = backend.admin_shell(command)
    if result["returncode"]:
        raise RuntimeError(result.get("stderr") or result.get("stdout"))
    return result["stdout"]


def directory(backend, name, *, owner="root"):
    path = ROOT + "/" + name
    admin(backend, "install -d -m 0711 " + shlex.quote(ROOT)
          + "; install -d -o " + shlex.quote(owner) + " -g " + shlex.quote(owner)
          + " -m 0700 " + shlex.quote(path))
    return path


def write(backend, path, data, *, owner="root", mode=0o600):
    raw = data.encode() if isinstance(data, str) else data
    code = ("import base64,os,pathlib,pwd,sys;"
            "p=pathlib.Path(sys.argv[1]);p.write_bytes(base64.b64decode(sys.argv[2]));"
            "u=pwd.getpwnam(sys.argv[3]);os.chown(p,u.pw_uid,u.pw_gid);"
            "p.chmod(int(sys.argv[4]))")
    admin(backend, shlex.join(["python3", "-c", code, path,
                             base64.b64encode(raw).decode(), owner, str(mode)]))


def service(backend, name, command, *, owner="root", log=None):
    shell = "exec " + shlex.join(command)
    if log:
        shell += " >" + shlex.quote(log) + " 2>&1"
    admin(backend, shlex.join(["systemd-run", "--quiet", "--collect",
          "--unit="+name, "--property=User="+owner, "--property=UMask=0077",
          "/bin/sh", "-c", shell]))
    admin(backend, "chmod 0600 " + shlex.quote("/run/systemd/transient/"+name+".service"))


def desktop(backend, command, *, log):
    env = ["runuser", "-u", "bench-osworld", "--", "env", "DISPLAY=:0",
           "XAUTHORITY=/run/user/1000/gdm/Xauthority",
           "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus",
           "XDG_RUNTIME_DIR=/run/user/1000",
           "PYTHONPATH=/home/user/.local/lib/python3.10/site-packages",
           "/bin/bash", "-c", command]
    admin(backend, "nohup " + shlex.join(env) + " >" + shlex.quote(log)
          + " 2>&1 </dev/null &")


def clean_restored_workstation(backend):
    """Remove inherited construction history before a scene creates its own history."""
    code = r"""import os,pathlib,pwd
for name in ('.bash_history','.zsh_history','.python_history'):
 p=pathlib.Path('/home/user')/name
 if p.exists():p.write_text('')
p=pathlib.Path('/home/user/server/screenshots')
if p.exists():
 p.chmod(0o700)
 os.chown(p,0,0)
"""
    admin(backend, shlex.join(["python3", "-c", code]))

