"""Install setup assets already on the application host without downloading them."""
from __future__ import annotations

from dataclasses import dataclass
import inspect
import json
import os
import subprocess
import textwrap


def _python(host: str | None, source: str) -> str:
    if host is None and os.environ.get('SOS_ENVIRONMENT_HOST_LOCAL') != '1':
        host = os.environ['SOS_ENVIRONMENT_SSH_HOST']
    command = ['python3', '-']
    if host:
        command = ['ssh', '-S', 'none', '-o', 'ControlMaster=no', '--', host, 'python3 -']
    result = subprocess.run(
        command,
        input=source, text=True, capture_output=True, timeout=660)
    if result.returncode:
        raise RuntimeError(result.stderr or result.stdout)
    return result.stdout


@dataclass(frozen=True)
class HostFile:
    path: str
    host: str | None = None
    slot: int | None = None

    def facts(self) -> dict:
        source = ('import hashlib,json,pathlib\n'
                  f'data=pathlib.Path({self.path!r}).read_bytes()\n'
                  'print(json.dumps({"size":len(data),"sha256":hashlib.sha256(data).hexdigest()}))\n')
        return json.loads(_python(self.host, source))

    def upload(self, server: str, destination: str) -> None:
        from shellorscreen.workstation.build import Guest
        # Execute the existing upload protocol beside the VM. Only this small
        # program crosses SSH; the asset bytes stay on the application host.
        source = ('import json,pathlib,types,urllib.request,urllib.error,uuid\n'
                  + f'server={server!r}\n')
        runtime = os.environ.get('SOS_REMOTE_RUNTIME')
        if runtime and self.slot is not None:
            source += (f'runtime=json.loads(pathlib.Path({runtime!r}).read_text())\n'
                       'pools=json.loads(pathlib.Path(runtime["SOS_RESIDENT_QEMU"]).read_text())\n'
                       + f'server=pools["slots"][{str(self.slot)!r}]["server"]\n')
        source += (textwrap.dedent(inspect.getsource(Guest.upload))
                   + f'upload(types.SimpleNamespace(url=server), '
                     f'pathlib.Path({self.path!r}).read_bytes(), {destination!r})\n')
        _python(self.host, source)
