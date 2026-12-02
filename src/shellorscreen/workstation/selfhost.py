"""Process and sign-in helpers for the frozen workstation launcher."""
from contextlib import contextmanager
import json
import secrets
import subprocess
import time
import urllib.request

from shellorscreen.paths import ROOT, SCENES, WORKSTATION
from shellorscreen.scenes.delivery_primitives import desktop_user


def save_json(path, value):
    path.write_text(json.dumps(value, indent=2) + '\n')


def wait_http(url, process=None, timeout=300, token=None):
    headers = {'Authorization': f'Bearer {token}'} if token else {}
    request = urllib.request.Request(url, headers=headers)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process is not None and process.poll() is not None:
            raise RuntimeError(f'{url}: service exited with status {process.returncode}')
        try:
            with urllib.request.urlopen(request, timeout=3) as response:
                response.read()
            return
        except (OSError, urllib.error.URLError):
            time.sleep(1)
    raise TimeoutError(f'{url}: service did not become ready')


@contextmanager
def service(command, log, env):
    with log.open('ab') as stream:
        process = subprocess.Popen(command, cwd=ROOT, env=env, stdout=stream, stderr=stream)
        try:
            yield process
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=40)


def sign_in_workstation(guest, credentials, backend):
    """Sign in within the same desktop session that the snapshot will restore."""

    def as_admin(command):
        reply = backend.admin_shell(command)
        if reply['returncode']:
            raise RuntimeError(reply['stderr'])

    persona = json.loads((SCENES / 'seed/team.json').read_text())['persona']
    stage = '/dev/shm/shellorscreen-sign-in-' + secrets.token_hex(8)
    as_admin(f'install -d -m 0700 -o bench-osworld {stage}')
    try:
        guest.upload((SCENES / 'cdp.py').read_bytes(), f'{stage}/cdp.py')
        guest.upload((WORKSTATION / 'sign-in-workstation.py').read_bytes(), f'{stage}/sign-in.py')
        account = {'name': persona, 'password': credentials['passwords'][persona]}
        guest.upload(json.dumps(account).encode(), f'{stage}/account.json')
        as_admin(f'chown -R user:user {stage} && chmod 0600 {stage}/account.json')
        wait_closed = ('for i in $(seq 1 50); do ps -u user -o stat=,comm= | grep -Eq "^[[:space:]]*[^Z ][^ ]* +chrome$" || exit 0; '
                       'sleep .4; done; exit 1')
        desktop_user(backend, '/usr/bin/pkill -KILL -u user -x chrome || true; ' + wait_closed)
        desktop_user(backend, 'nohup google-chrome --password-store=basic --disable-background-mode --no-first-run '
                     '--no-default-browser-check --start-maximized --remote-debugging-port=9222 '
                     '--remote-debugging-address=127.0.0.1 http://localhost:3000/user/login '
                     '>/dev/null 2>&1 </dev/null &')
        desktop_user(backend, f'python3 {stage}/sign-in.py {stage}/account.json')
        desktop_user(backend, wait_closed)
    finally:
        as_admin(f'rm -r -- {stage}')
    desktop_user(backend, 'nohup /usr/local/bin/persona-browser >/dev/null 2>&1 </dev/null &')
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        if 'Dashboard - Acme Git' in guest.sh('wmctrl -l'):
            return
        time.sleep(1)
    raise RuntimeError('Chrome reopened without the seeded Gitea account')
