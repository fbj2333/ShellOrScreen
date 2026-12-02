"""First-boot checks for the workstation that will be saved as ws-base."""
import json
import time

from shellorscreen.scenes import accessibility_tree as at
from shellorscreen.agent.agent_tools import as_agent

UNITS = ('osworld', 'gitea', 'bench-screen-access', 'bench-xhost-close', 'bench-clipboard',
         'bench-sandbox-launcher', 'bench-sandbox-bus', 'bench-cmd-firewall',
         'bench-profile-acl', 'bench-grader-guard')
DASHBOARD = 'Jordan Lee - Dashboard - Acme Git'
BUBBLE_ROLES = ('alert', 'dialog')
BUBBLES = ("Can't update Chrome", 'Restore pages?')

# Execute both probes inside the same sandbox used by the command tool.
SANDBOX_PROBE = """
import errno, json, socket, subprocess
with socket.socket() as sock:
    sock.settimeout(3)
    refused = sock.connect_ex(('127.0.0.1', 5000)) == errno.ECONNREFUSED
x = subprocess.run(['/usr/bin/xdpyinfo', '-display', ':0'], capture_output=True)
print(json.dumps([refused, x.returncode != 0 and b'unable to open display' in x.stderr.lower()]))
"""


def service_status(guest):
    jobs = guest.sh('systemctl list-jobs --no-legend --no-pager', timeout=10).strip()
    if jobs:
        return jobs
    states = guest.sh('systemctl is-active ' + ' '.join(UNITS), check=False, timeout=10).splitlines()
    if len(states) != len(UNITS):
        return f'Incomplete unit states: {states}'
    return ', '.join(f'{unit}={state}' for unit, state in zip(UNITS, states) if state != 'active')


def verify_isolation(guest):
    acl = [line.strip() for line in guest.sh('LC_ALL=C xhost').splitlines()]
    if (not acl or not acl[0].startswith('access control enabled')
            or set(acl[1:]) != {'SI:localuser:bench-osworld', 'SI:localuser:bench-clipboard'}):
        raise RuntimeError(f'Unexpected xhost access: {acl}')
    result = guest.execute(as_agent('--', '/usr/bin/python3', '-c', SANDBOX_PROBE), shell=False)
    if result.get('returncode') != 0:
        raise RuntimeError(f'Could not execute sandbox probes: {result}')
    if json.loads(result['output']) != [True, True]:
        raise RuntimeError(f'Sandbox isolation check failed (control port, X display): {result["output"]}')


def wait_services(guest):
    deadline = time.monotonic() + 600
    while True:
        pending = service_status(guest)
        if not pending:
            return
        if time.monotonic() >= deadline:
            raise TimeoutError(f'Workstation services did not settle: {pending}')
        time.sleep(1)


def native_nodes(node):
    # Page alerts and buttons belong to the Gitea document.
    if node is None or at.local_name(node.tag).startswith('document'):
        return
    yield node
    for child in node:
        yield from native_nodes(child)


def clear_startup_ui(backend):
    from shellorscreen.scenes.browser_app_access import dismiss_browser_alerts

    deadline = time.monotonic() + 240
    quiet_since = None
    dismissed = []
    unresolved = []
    while time.monotonic() < deadline:
        tree = at.read(backend.server, deadline=deadline)
        chrome = at.application(tree, 'Google Chrome')
        shell = at.application(tree, 'gnome-shell')
        notification = shell is not None and any(
            at.local_name(n.tag) in ('notification', 'alert') and at.visible(n) for n in shell.iter())
        dashboard = chrome is not None and any(
            DASHBOARD in n.get('name', '') for n in at.nodes(chrome, tag='frame'))
        alerts = []
        unhandled = []
        for node in native_nodes(chrome):
            role = at.local_name(node.tag)
            if role not in BUBBLE_ROLES:
                continue
            name = node.get('name', '')
            known = name.replace('’', "'") in BUBBLES
            if not known and not at.visible(node):
                continue
            buttons = [n.get('name', '') for n in native_nodes(node)
                       if at.local_name(n.tag) in ('push-button', 'button')]
            details = (role, name, buttons)
            alerts.append(details)
            if known and dismiss_browser_alerts(
                    backend, [name], roles=(role,),
                    button_names=('Close', 'Dismiss', 'Close dialog')):
                dismissed.append(name)
                continue
            unhandled.append(details)
        if unhandled and unhandled == unresolved:
            raise RuntimeError(f'Chrome startup UI has no recognized dismissal (role, name, buttons): {unhandled!r}')
        unresolved = unhandled
        if dashboard and not alerts and not notification:
            now = time.monotonic()
            if quiet_since is None:
                quiet_since = now
            elif now - quiet_since >= 60:
                return dismissed
        else:
            quiet_since = None
        time.sleep(1)
    raise TimeoutError(f'Desktop did not settle: dashboard={dashboard}, alerts={alerts}, '
                       f'login notification={notification}')


def prepare_desktop(bundle, control_port, process):
    from shellorscreen.paths import WORKSTATION
    from shellorscreen.backends import OSWorldBackend
    from shellorscreen.workstation.build import Guest
    from shellorscreen.workstation.selfhost import sign_in_workstation, wait_http
    from shellorscreen.workstation.pool_prepare import POINTER_REST, gui, screen_ready

    started = time.monotonic()
    server = f'http://127.0.0.1:{control_port}'
    guest = Guest(server)
    print('Cold boot: waiting for screenshot and systemd units', flush=True)
    wait_http(server + '/screenshot', process, timeout=600)
    wait_services(guest)
    print('Checking desktop and command sandbox isolation', flush=True)
    verify_isolation(guest)
    backend = OSWorldBackend(WORKSTATION, slot=0, server_base=control_port)
    used_sign_in = False
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        if DASHBOARD in guest.sh('wmctrl -lx', timeout=10):
            break
        time.sleep(1)
    else:
        print('Signing in to the seeded Gitea account', flush=True)
        credentials = json.loads((bundle / 'fixture-accounts/ws.json').read_text())
        sign_in_workstation(guest, credentials, backend)
        used_sign_in = True
    size = guest.sh("python -c 'import pyautogui; print(*pyautogui.size())'").strip()
    if size != '1920 1080':
        raise RuntimeError(f'Expected a 1920x1080 workstation display, got {size!r}')
    dismissed = clear_startup_ui(backend)
    gui(server, f'moveTo{POINTER_REST}')
    state = screen_ready(server)
    if not state['ok'] or DASHBOARD not in state['chrome']:
        raise RuntimeError(f'Workstation display is not ready: {state}')
    uptime = float(guest.sh('cat /proc/uptime').split()[0])
    return {
        'bubbles_dismissed': dismissed,
        'sign_in_fallback_used': used_sign_in,
        'display_geometry': list(map(int, size.split())),
        'guest_uptime_seconds_before_save': uptime,
        'prepare_seconds': round(time.monotonic() - started, 3),
    }
