"""Desktop and native mail helpers used by the contract fixture."""
from __future__ import annotations
import base64,json,shlex,time
from pathlib import Path
from .delivery_primitives import desktop_user
from .remote_execution import remote_python


def guest_json(b,source):
    r=b.setup_shell(shlex.join(['python3','-c',source]))
    if r['returncode']:raise RuntimeError(r)
    return json.loads(r['stdout'].splitlines()[-1])


def put(c,files,mode=0o644,directories=()):
    for path,data in files.items():
        c.backend.install_file(path,data if isinstance(data,bytes) else data.encode(),mode=mode)


def open_desktop(b,command,contains):
    desktop_user(b,'nohup '+command+' >/tmp/contract-launch.log 2>&1 </dev/null &')
    end=time.monotonic()+45
    while time.monotonic()<end:
        windows=b.display_shell('wmctrl -lx')
        if contains.lower() in windows.lower():return windows
        time.sleep(.5)
    raise RuntimeError('window missing: '+contains)
