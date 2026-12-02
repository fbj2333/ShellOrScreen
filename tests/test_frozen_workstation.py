import asyncio
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import os
import shlex
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, call, patch
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from shellorscreen.paths import WORKSTATION
spec = importlib.util.spec_from_file_location('frozen_boot', WORKSTATION / 'boot-frozen-workstation.py')
boot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(boot)
from shellorscreen.workstation import frozen_desktop as desktop


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.bundle = Path(tmp.name)
        self.slot = self.bundle / 'state/slots/0'
        self.slot.mkdir(parents=True)
        self.marker = self.slot.parent / 'ws-base.fingerprint'
        self.receipt = self.marker.with_suffix('.receipt.json')
        for name in ('qemu-tools/qemu-system-x86_64', 'qemu-tools/usr/bin/qemu-system-x86_64',
                     'qemu-tools/qemu-img', 'workstation/disks/Ubuntu.qcow2',
                     'workstation/disks/workstation.qcow2', 'workstation/frozen/uefi.vars'):
            file = self.bundle / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b'fixture')
        self.boot = self.slot / 'boot.qcow2'
        self.flash = self.slot / 'uefi.rom'

    def test_fingerprint_tracks_cpu_kernel_qemu_and_backing_chain(self):
        cpu = 'vendor_id: GenuineIntel\nmodel: 85\nflags: vmx sse\ncpu MHz: 1234'
        def fingerprint(info=cpu, kernel='6.1'):
            return boot.fingerprint(self.bundle, info, kernel)
        original = fingerprint()
        self.assertEqual(original, fingerprint(cpu.replace('1234', '4321').replace('vmx sse', 'sse vmx')))
        for change in [('vmx', 'svm'), ('GenuineIntel', 'AuthenticAMD'), ('85', '86')]:
            self.assertNotEqual(original, fingerprint(cpu.replace(*change)))
        self.assertNotEqual(original, fingerprint(kernel='6.2'))
        for path in ['qemu-tools/usr/bin/qemu-system-x86_64', 'workstation/disks/Ubuntu.qcow2',
                     'workstation/disks/workstation.qcow2', 'workstation/frozen/uefi.vars']:
            before = fingerprint()
            (self.bundle / path).write_bytes(b'changed!')
            self.assertNotEqual(before, fingerprint())

    def test_stale_or_missing_marker_discards_both_images(self):
        def create(argv, check):
            self.assertTrue(check)
            self.assertFalse(self.marker.exists())
            self.assertFalse(argv[-1].exists())
            argv[-1].touch()
        for marker in (None, b'old', b'\xff'):
            with self.subTest(marker=marker):
                self.boot.write_bytes(b'AMD snapshot')
                self.flash.write_bytes(b'partial save')
                self.receipt.write_text('stale receipt')
                if marker is not None:
                    self.marker.write_bytes(marker)
                with patch.object(subprocess, 'run', side_effect=create) as run:
                    cold = boot.prepare_slot(self.bundle, self.slot, self.marker, 'new')
                self.assertTrue(cold)
                self.assertEqual(run.call_args_list, [
                    call([self.bundle / 'qemu-tools/qemu-img', 'create', '-f', 'qcow2', '-F', 'qcow2',
                          '-b', self.bundle / 'workstation/disks/workstation.qcow2', self.boot], check=True),
                    call([self.bundle / 'qemu-tools/qemu-img', 'convert', '-f', 'raw', '-O', 'qcow2',
                          self.bundle / 'workstation/frozen/uefi.vars', self.flash], check=True)])
                self.assertFalse(self.marker.exists())
                self.assertFalse(self.receipt.exists())

    def test_interrupted_conversion_and_rom_only_bundle(self):
        (self.bundle / 'workstation/frozen/uefi.vars').unlink()
        rom = self.bundle / 'workstation/frozen/uefi.rom'
        rom.touch()
        self.marker.write_text('matching')
        self.boot.touch()  # Missing flash invalidates even a matching marker.
        def fail_conversion(argv, check):
            argv[-1].write_text('partial')
            if 'convert' in argv:
                self.assertIn(rom, argv)
                self.assertEqual(argv[argv.index('-f') + 1], 'qcow2')
                raise OSError('interrupted')
        with patch.object(subprocess, 'run', side_effect=fail_conversion), self.assertRaises(OSError):
            boot.prepare_slot(self.bundle, self.slot, self.marker, 'matching')
        self.assertFalse(self.marker.exists())
        with patch.object(subprocess, 'run') as run:
            self.assertTrue(boot.prepare_slot(self.bundle, self.slot, self.marker, 'matching'))
            self.assertEqual(run.call_count, 2)
            self.assertFalse(self.boot.exists())
            self.assertFalse(self.flash.exists())

    def test_first_save_then_fast_restore(self):
        mon = MagicMock()
        mon.hmp.return_value = ''
        def prepare():
            mon.command.assert_called_once_with('cont')
            mon.hmp.assert_not_called()
            self.assertFalse(self.marker.exists())
            self.assertFalse(self.receipt.exists())
            return {'bubbles_dismissed': ['Restore pages?']}
        boot.initialize(mon, True, prepare, self.marker, 'local')
        mon.hmp.assert_called_once_with('savevm ws-base')
        self.assertEqual(self.marker.read_text(), 'local')
        receipt = json.loads(self.receipt.read_text())
        self.assertEqual(receipt['bubbles_dismissed'], ['Restore pages?'])
        self.assertEqual(receipt['fingerprint'], 'local')
        self.assertGreaterEqual(receipt['savevm_seconds'], 0)
        self.boot.touch()
        self.flash.touch()
        mon.reset_mock()
        with patch.object(subprocess, 'run') as run:
            cold = boot.prepare_slot(self.bundle, self.slot, self.marker, 'local')
        run.assert_not_called()
        boot.initialize(mon, cold, lambda: self.fail('unexpected preparation'), self.marker, 'local')
        self.assertEqual(mon.method_calls, [call.hmp('loadvm ws-base'), call.command('cont')])
        self.assertEqual(json.loads(self.receipt.read_text()), receipt)

    def test_failed_gate_or_save_leaves_no_marker(self):
        mon = MagicMock()
        mon.hmp.return_value = 'save failed'
        with self.assertRaisesRegex(RuntimeError, 'gate'):
            boot.initialize(mon, True, MagicMock(side_effect=RuntimeError('gate')), self.marker, 'local')
        mon.hmp.assert_not_called()
        with self.assertRaisesRegex(RuntimeError, 'save failed'):
            boot.initialize(mon, True, MagicMock(), self.marker, 'local')
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.receipt.exists())

    def test_receipt_write_failure_leaves_snapshot_unpublished(self):
        mon = MagicMock()
        mon.hmp.return_value = ''
        with patch.object(boot, 'atomic_write', side_effect=OSError('disk full')) as write:
            with self.assertRaisesRegex(OSError, 'disk full'):
                boot.initialize(mon, True, dict, self.marker, 'local')
        mon.hmp.assert_called_once_with('savevm ws-base')
        write.assert_called_once()
        self.assertEqual(write.call_args.args[0], self.receipt)
        self.assertFalse(self.marker.exists())

    def test_launch_configuration(self):
        argv = boot.qemu_argv(self.bundle, self.slot.parent.parent, self.bundle / 'firmware')
        self.assertEqual(argv[argv.index('-cpu') + 1], 'host,kvm=on,l3-cache=on,+hypervisor')
        self.assertIn('-S', argv)
        self.assertIn(str(self.flash), argv)
        self.assertIn(str(self.boot), argv)
        self.assertEqual(boot.SNAPSHOT_GATEWAY_MAC, '4a:0a:7a:c3:b2:df')
        dns = boot.dnsmasq_argv(self.bundle, self.slot)
        self.assertIn('--interface=sos0', dns)
        self.assertIn('--listen-address=20.20.20.1,8.8.8.8,192.168.17.2', dns)


class ReadinessTests(unittest.TestCase):
    def test_waits_for_empty_jobs_and_every_unit(self):
        guest = MagicMock()
        states = ['active'] * len(desktop.UNITS)
        guest.sh.side_effect = ['1 job', '', '\n'.join(states[:-1] + ['inactive']), '', '\n'.join(states)]
        with patch.object(desktop.time, 'sleep') as sleep:
            desktop.wait_services(guest)
        self.assertEqual(sleep.call_count, 2)
        self.assertIn(' '.join(desktop.UNITS), guest.sh.call_args.args[0])

    def test_xhost_and_both_sandbox_probes_required(self):
        acl = 'access control enabled, only authorized clients can connect\n' + '\n'.join(
            ['SI:localuser:bench-clipboard', 'SI:localuser:bench-osworld'])
        guest = MagicMock()
        for rules, rc, blocked, ok in [
                (acl, 0, [True, True], True), (acl + '\nSI:localuser:user', 0, [True, True], False),
                (acl.replace('enabled', 'disabled'), 0, [True, True], False),
                (acl, 0, [False, True], False), (acl, 0, [True, False], False),
                (acl, 125, [], False)]:
            with self.subTest(rules=rules, rc=rc, blocked=blocked):
                guest.sh.return_value = rules
                guest.execute.return_value = {'returncode': rc, 'output': json.dumps(blocked)}
                if ok:
                    desktop.verify_isolation(guest)
                    self.assertEqual(guest.execute.call_args.args[0][:4],
                                     ['sudo', '-n', '/usr/local/libexec/bench/bench-cmd-exec', '--'])
                else:
                    with self.assertRaises(RuntimeError):
                        desktop.verify_isolation(guest)

    def test_dashboard_sign_in_uses_bundle_and_assigned_port(self):
        guest = MagicMock()
        host = MagicMock()
        host.Guest.return_value = guest
        server = 'http://127.0.0.1:34567'
        pool = SimpleNamespace(gui=MagicMock(), POINTER_REST=(1400, 700), screen_ready=MagicMock(
            return_value={'ok': True, 'chrome': desktop.DASHBOARD}))
        with TemporaryDirectory() as tmp:
            bundle = Path(tmp)
            path = bundle / 'fixture-accounts/ws.json'
            path.parent.mkdir()
            credentials = {'passwords': {'jlee': 'fixture-password'}, 'user_password': 'desktop-password'}
            path.write_text(json.dumps(credentials))
            for signed_in in (True, False):
                with self.subTest(signed_in=signed_in):
                    host.reset_mock()
                    guest.sh.side_effect = [
                        desktop.DASHBOARD if signed_in else 'Acme Git - Login',
                        '1920 1080', '149.37 560.20']
                    with patch('shellorscreen.workstation.build.Guest', host.Guest), patch(
                            'shellorscreen.backends.OSWorldBackend', host.OSWorldBackend), patch.dict(
                            sys.modules, {'shellorscreen.workstation.selfhost': host,
                                                  'shellorscreen.workstation.pool_prepare': pool}), patch.object(
                            desktop, 'wait_services'), patch.object(desktop, 'verify_isolation'), patch.object(
                            desktop, 'clear_startup_ui', return_value=['Restore pages?']), patch.object(
                            desktop.time, 'monotonic', side_effect=[0, 0, 1, 121, 149]), patch.object(desktop.time, 'sleep'):
                        receipt = desktop.prepare_desktop(bundle, 34567, 'process')
                    host.wait_http.assert_called_once_with(server + '/screenshot', 'process', timeout=600)
                    host.OSWorldBackend.assert_called_once_with(WORKSTATION, slot=0, server_base=34567)
                    if signed_in:
                        host.sign_in_workstation.assert_not_called()
                    else:
                        host.sign_in_workstation.assert_called_once_with(
                            guest, credentials, host.OSWorldBackend.return_value)
                    self.assertEqual(receipt['sign_in_fallback_used'], not signed_in)
                    self.assertEqual(receipt['bubbles_dismissed'], ['Restore pages?'])
                    self.assertEqual(receipt['display_geometry'], [1920, 1080])
                    self.assertEqual(receipt['guest_uptime_seconds_before_save'], 149.37)
                    self.assertGreater(receipt['prepare_seconds'], 0)
                    guest.sh.assert_any_call("python -c 'import pyautogui; print(*pyautogui.size())'")
                    pool.gui.assert_called_with(server, 'moveTo(1400, 700)')

    def test_pool_waits_for_current_snapshot_completion(self):
        host_spec = importlib.util.spec_from_file_location('frozen_host', WORKSTATION / 'frozen-host.py')
        host = importlib.util.module_from_spec(host_spec)
        with patch.dict(sys.modules, {'shellorscreen.workstation.selfhost': MagicMock()}):
            host_spec.loader.exec_module(host)
        vm = MagicMock()
        vm.poll.return_value = None
        with TemporaryDirectory() as tmp:
            ready = Path(tmp) / 'qemu.json'
            def finish_save(_):
                host.wait_http.assert_not_called()
                ready.touch()
            with patch.object(host.time, 'sleep', side_effect=finish_save):
                host.wait_workstation(ready, 'http://guest', vm, 'desktop.log')
            host.wait_http.assert_called_once_with('http://guest/screenshot', vm, timeout=600)
            ready.unlink()
            vm.poll.return_value = 1
            with self.assertRaisesRegex(RuntimeError, 'desktop.log'):
                host.wait_workstation(ready, 'http://guest', vm, 'desktop.log')

    def test_dashboard_requires_sixty_continuous_quiet_seconds(self):
        def tree(disturbance):
            state = desktop.at.NAMESPACES['state']
            note = '<notification st:showing="true" st:visible="true"/>' if disturbance == 'banner' else ''
            title = '' if disturbance == 'no dashboard' else desktop.DASHBOARD
            role = 'dialog' if disturbance == 'Restore pages?' else 'alert'
            bubble = ''
            if disturbance in desktop.BUBBLES:
                bubble = f'<{role} name="{disturbance}"><label name="{disturbance}"/></{role}>'
            return ET.fromstring(f'<desktop-frame xmlns="urn:roles" xmlns:st="{state}">'
                                 f'<application name="Google Chrome"><frame name="{title}">{bubble}'
                                 '<label name="Restore pages?"/><document-web><alert name="Restore pages?"/>'
                                 '</document-web></frame></application><application name="gnome-shell">'
                                 f'{note}</application></desktop-frame>')

        for event in (None, *desktop.BUBBLES, 'banner', 'no dashboard'):
            with self.subTest(event=event):
                now = 0
                def sleep(seconds):
                    nonlocal now
                    now += seconds
                def read(server, *, deadline):
                    self.assertEqual(deadline, 240)
                    return tree(event if now == 59 else None)
                backend = MagicMock()
                clock = SimpleNamespace(monotonic=lambda: now, sleep=sleep)
                with patch.object(desktop, 'time', clock), patch.object(desktop.at, 'read', read), patch(
                        'shellorscreen.scenes.browser_app_access.dismiss_browser_alerts', return_value=True) as dismiss:
                    dismissed = desktop.clear_startup_ui(backend)
                self.assertEqual(now, 60 if event is None else 120)
                if event in desktop.BUBBLES:
                    self.assertEqual(dismissed, [event])
                    role = 'dialog' if event == 'Restore pages?' else 'alert'
                    dismiss.assert_called_once_with(backend, [event], roles=(role,),
                                                    button_names=('Close', 'Dismiss', 'Close dialog'))
                else:
                    self.assertEqual(dismissed, [])
                    dismiss.assert_not_called()

    def test_unhandled_native_popup_reports_controls(self):
        for role, title in [('alert', 'Restore pages?'), ('dialog', 'Different title')]:
            with self.subTest(role=role, title=title):
                tree = ET.fromstring(
                    f'<desktop-frame xmlns:s="{desktop.at.NAMESPACES["state"]}">'
                    f'<application name="Google Chrome"><frame name="{desktop.DASHBOARD}">'
                    f'<{role} s:visible="true" s:showing="true" name="{title}">'
                    f'<push-button name="Restore"/></{role}></frame></application></desktop-frame>')
                with patch.object(desktop.at, 'read', side_effect=[tree, tree]), patch.object(
                        desktop.time, 'sleep'), patch(
                        'shellorscreen.scenes.browser_app_access.dismiss_browser_alerts',
                        return_value=False) as dismiss, self.assertRaises(RuntimeError) as error:
                    desktop.clear_startup_ui(MagicMock())
                self.assertIn(repr((role, title, ['Restore'])), str(error.exception))
                if role == 'alert':
                    self.assertEqual(dismiss.call_args.kwargs['roles'], ('alert',))
                else:
                    dismiss.assert_not_called()

    def test_live_alert_action_uses_only_native_dismissal_controls(self):
        from shellorscreen.scenes.browser_app_access import dismiss_browser_alerts

        class Node(list):
            def __init__(self, role, name, *children):
                super().__init__(children)
                self.name = name
                self.getRoleName = lambda: role
                self.action = MagicMock()
                self.action.doAction.return_value = True

            def queryAction(self):
                return self.action

        for button in ('Close', 'Dismiss', 'Close dialog', 'Restore'):
            with self.subTest(button=button):
                native = Node('button', button)
                web = Node('push button', 'Close')
                chrome = Node('application', 'Google Chrome',
                              Node('document web', '', Node('dialog', 'Restore pages?', web)),
                              Node('dialog', 'Restore pages?', native))
                registry = SimpleNamespace(getDesktop=lambda _: [chrome])
                def execute_guest_script(command):
                    out = io.StringIO()
                    with patch.dict(sys.modules, pyatspi=SimpleNamespace(Registry=registry)), redirect_stdout(out):
                        exec(shlex.split(command)[2], {})
                    return out.getvalue()
                backend = MagicMock()
                backend.display_shell.side_effect = execute_guest_script
                closed = dismiss_browser_alerts(backend, ['Restore pages?'], roles=('dialog',),
                                                button_names=('Close', 'Dismiss', 'Close dialog'))
                self.assertEqual(closed, button != 'Restore')
                self.assertEqual(native.action.doAction.call_count, int(closed))
                web.action.doAction.assert_not_called()


class TeardownTests(unittest.TestCase):
    def test_timeout_escalates_and_preserves_boot_error(self):
        for second_wait in (0, subprocess.TimeoutExpired('unshare', 5)):
            child = MagicMock()
            child.poll.return_value = None
            child.wait.side_effect = [subprocess.TimeoutExpired('unshare', 15), second_wait]
            with patch.object(subprocess, 'Popen', return_value=child), redirect_stderr(io.StringIO()):
                with self.assertRaisesRegex(RuntimeError, 'display failed'), ExitStack() as stack:
                    boot.child(stack, ['unshare'])
                    raise RuntimeError('display failed')
            self.assertEqual(child.method_calls, [call.poll(), call.terminate(), call.wait(timeout=15),
                                                 call.kill(), call.wait(timeout=5)])

    def test_sigterm_closes_relay_listener(self):
        spec = importlib.util.spec_from_file_location('network', WORKSTATION / 'desktop-network.py')
        network = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(network)
        server = MagicMock()
        async def listen(handler, path):
            asyncio.get_running_loop().call_soon(os.kill, os.getpid(), signal.SIGTERM)
            return server
        with TemporaryDirectory() as tmp:
            ports = Path(tmp) / 'ports.json'
            ports.write_text('{}')
            args = SimpleNamespace(ports=ports, socket_dir=Path(tmp), inside=False,
                                   control_port=None, git_port=None, ssh_port=None)
            with patch.object(asyncio, 'start_unix_server', listen):
                asyncio.run(asyncio.wait_for(network.main(args), timeout=2))
        server.close.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
