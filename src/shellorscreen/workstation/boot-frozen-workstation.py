#!/usr/bin/env python3
"""Start the workstation in a private network with installation-local ports."""
import argparse
from contextlib import ExitStack
import fcntl
import hashlib
import json
import platform
from pathlib import Path
import signal
import subprocess
import sys
import time

from shellorscreen.workstation.qemu_launch_config import configuration
from shellorscreen.workstation.qemu_runtime import UnixQmp


# The running guest remembers this MAC for its 20.20.20.1 gateway.
SNAPSHOT_GATEWAY_MAC = '4a:0a:7a:c3:b2:df'


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def firmware_source(bundle):
    frozen = bundle / 'workstation/frozen'
    raw = frozen / 'uefi.vars'
    return (raw, 'raw') if raw.is_file() else (frozen / 'uefi.rom', 'qcow2')


def fingerprint(bundle, cpuinfo, kernel):
    fields = {'vendor_id', 'cpu family', 'model', 'model name', 'stepping', 'microcode', 'flags'}
    cpus = set()
    for section in cpuinfo.split('\n\n'):
        cpu = {}
        for line in section.splitlines():
            key, _, value = line.partition(':')
            key = key.strip()
            if key in fields:
                cpu[key] = ' '.join(sorted(value.split())) if key == 'flags' else value.strip()
        if cpu:
            cpus.add(json.dumps(cpu, sort_keys=True))
    images = []
    firmware, _ = firmware_source(bundle)
    disks = bundle / 'workstation/disks'
    for path in (disks / 'workstation.qcow2', disks / 'Ubuntu.qcow2', firmware):
        stat = path.stat()
        images.append((str(path.resolve()), stat.st_size, stat.st_mtime_ns))
    tools = bundle / 'qemu-tools'
    launcher = tools / 'qemu-system-x86_64'
    # The distribution may use a launcher script around a bundled ELF.
    binaries = {launcher, *tools.glob('usr/bin/qemu-system-x86_64*')}
    payload = [2, sorted(cpus), kernel, [(str(p), digest(p)) for p in sorted(binaries)], images]
    return hashlib.sha256(json.dumps(payload).encode()).hexdigest()


def prepare_slot(bundle, slot, marker, identity):
    slot.mkdir(parents=True, exist_ok=True)
    boot, flash = slot / 'boot.qcow2', slot / 'uefi.rom'
    if marker.is_file() and marker.read_bytes() == identity.encode() and boot.is_file() and flash.is_file():
        return False
    marker.unlink(missing_ok=True)
    marker.with_suffix('.receipt.json').unlink(missing_ok=True)
    boot.unlink(missing_ok=True)
    flash.unlink(missing_ok=True)
    print('Creating local workstation overlay and snapshot-free firmware', flush=True)
    tools = bundle / 'qemu-tools'
    img = [tools / 'qemu-img']
    if not img[0].is_file():
        library = tools / 'usr/lib/x86_64-linux-gnu'
        img = [library / 'ld-linux-x86-64.so.2', '--library-path', library, tools / 'usr/bin/qemu-img']
    base = bundle / 'workstation/disks/workstation.qcow2'
    source, fmt = firmware_source(bundle)
    subprocess.run([*img, 'create', '-f', 'qcow2', '-F', 'qcow2', '-b', base, boot], check=True)
    subprocess.run([*img, 'convert', '-f', fmt, '-O', 'qcow2', source, flash], check=True)
    return True


def atomic_write(path, data):
    pending = path.with_name(path.name + '.tmp')
    pending.write_text(data)
    pending.replace(path)


def initialize(mon, cold, prepare, marker, identity):
    if not cold:
        print('Restoring local ws-base', flush=True)
        error = mon.hmp('loadvm ws-base')
        if error.strip():
            marker.unlink(missing_ok=True)
            raise RuntimeError(error)
    mon.command('cont')
    if cold:
        receipt = prepare()
        print('Saving local ws-base', flush=True)
        started = time.monotonic()
        error = mon.hmp('savevm ws-base')
        if error.strip():
            raise RuntimeError(error)
        receipt['savevm_seconds'] = round(time.monotonic() - started, 3)
        receipt['fingerprint'] = identity
        atomic_write(marker.with_suffix('.receipt.json'), json.dumps(receipt, indent=2) + '\n')
        atomic_write(marker, identity)


def monitor(path, process):
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f'Workstation exited before QMP startup ({process.returncode})')
        try:
            return UnixQmp(path, timeout=900)
        except (FileNotFoundError, ConnectionRefusedError):
            time.sleep(.1)
    raise TimeoutError('Workstation did not expose QMP')


def child(stack, command, *, pass_fds=()):
    process = subprocess.Popen(command, pass_fds=pass_fds)
    def stop(exc_type, exc, traceback):
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired as error:
                    if exc_type is None:
                        raise
                    print(f'Child cleanup: {error}', file=sys.stderr, flush=True)
    stack.push(stop)
    return process


def boot(a):
    bundle, state = a.bundle.resolve(), a.state.resolve()
    control = state/'runtime'
    control.mkdir(parents=True,exist_ok=True)
    relay = [sys.executable,Path(__file__).with_name('desktop-network.py'),
             '--socket-dir',control,'--ports',a.service_state/'guest-ports.json',
             '--control-port',str(a.control_port),'--git-port',str(a.git_port)]
    if a.ssh_port:
        relay.extend(['--ssh-port',str(a.ssh_port)])
    if not a.inside:
        from shellorscreen.workstation.frozen_desktop import prepare_desktop
        marker = state / 'ws-base.fingerprint'
        identity = fingerprint(bundle, Path('/proc/cpuinfo').read_text(), platform.release())
        with ExitStack() as stack:
            # Keep the slot locked while the namespace still owns the disks,
            # including if its parent is killed during a slow save.
            lock = stack.enter_context((state / 'workstation.lock').open('a'))
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            cold = prepare_slot(bundle, state / 'slots/0', marker, identity)
            child(stack,relay)
            proc = child(stack,['unshare','--user','--map-root-user','--net','--pid','--fork',
                                '--kill-child=TERM',sys.executable,*sys.argv,'--inside'], pass_fds=(lock.fileno(),))
            qmp = control / 'vm0.qmp'
            with monitor(qmp, proc) as mon:
                initialize(mon, cold, lambda: prepare_desktop(bundle, a.control_port, proc),
                           marker, identity)
            atomic_write(state / 'qemu.json', json.dumps({'slots': {'0': {
                'server': f'http://127.0.0.1:{a.control_port}',
                'gitea_url': f'http://127.0.0.1:{a.git_port}',
                'ssh_port': a.ssh_port, 'qmp': str(qmp)}}}))
            return proc.wait()
    for argv in (['ip','link','set','lo','up'],['ip','tuntap','add','dev','sos0','mode','tap'],
                 ['ip','link','set','dev','sos0','address',SNAPSHOT_GATEWAY_MAC],
                 ['ip','addr','add','20.20.20.1/24','dev','sos0'],['ip','link','set','sos0','up'],
                 ['ip','addr','add','172.17.0.1/32','dev','lo'],['ip','addr','add','172.30.180.2/32','dev','lo'],
                 ['ip','addr','add','8.8.8.8/32','dev','lo'],['ip','addr','add','192.168.17.2/32','dev','lo']):
        subprocess.run(argv,check=True)
    with ExitStack() as stack:
        child(stack, dnsmasq_argv(bundle, control))
        child(stack, [*relay, '--inside'])
        return child(stack, qemu_argv(bundle, state, a.firmware_dir)).wait()


def dnsmasq_argv(bundle, control):
    toolroot=bundle/'qemu-tools'
    library=str(toolroot/'usr/lib/x86_64-linux-gnu')
    return [toolroot/'usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2','--library-path',library,toolroot/'usr/sbin/dnsmasq',
         # The restored resolver queries both its saved global DNS and its DHCP server.
         '--no-daemon','--conf-file=/dev/null','--interface=sos0','--bind-interfaces',
         '--listen-address=20.20.20.1,8.8.8.8,192.168.17.2','--no-hosts','--no-resolv',
         '--local=/#/','--address=/172.30.180.2.nip.io/172.30.180.2',
         '--dhcp-range=20.20.20.21,20.20.20.21,255.255.255.0,infinite',
         '--dhcp-host=02:DE:5E:9F:B5:D6,20.20.20.21','--dhcp-option=option:router,20.20.20.1',
         '--dhcp-option=option:dns-server,20.20.20.1','--dhcp-leasefile='+str(control/'dhcp.leases'),
         '--pid-file='+str(control/'dnsmasq.pid')]


def qemu_argv(bundle, state, firmware_dir):
    cfg=configuration(state,0,firmware_dir=firmware_dir,executable=str(bundle/'qemu-tools/qemu-system-x86_64'))
    argv=cfg['argv']
    argv[argv.index('-display')+1]='none'
    argv[argv.index('-serial')+1]='null'
    return argv


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('bundle','state','service-state'):
        parser.add_argument('--'+name,required=True,type=Path)
    parser.add_argument('--control-port',type=int,required=True)
    parser.add_argument('--git-port',type=int,required=True)
    parser.add_argument('--firmware-dir',type=Path)
    parser.add_argument('--ssh-port',type=int)
    parser.add_argument('--inside',action='store_true')
    signal.signal(signal.SIGTERM,lambda *_:sys.exit(0))
    sys.exit(boot(parser.parse_args()))
