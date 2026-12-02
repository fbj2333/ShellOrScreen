#!/usr/bin/env python3
"""Start a local evaluator with the published workstation and application images."""
import argparse
from contextlib import ExitStack
import fcntl
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
import time

from shellorscreen.paths import ROOT, WORKSTATION
from shellorscreen.workstation.selfhost import save_json, service, wait_http


def port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0))
        return sock.getsockname()[1]


def wait_workstation(ready, guest_url, vm, log):
    deadline = time.monotonic() + 3600
    while not ready.exists():
        if vm.poll() is not None:
            raise RuntimeError(f'Workstation exited during initialization. See {log}')
        if time.monotonic() >= deadline:
            raise TimeoutError(f'Workstation initialization timed out. See {log}')
        time.sleep(1)
    wait_http(guest_url + '/screenshot', vm, timeout=600)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state',type=Path,required=True)
    parser.add_argument('--port',type=int,default=15420)
    args=parser.parse_args()
    state=args.state.resolve()
    state.mkdir(mode=0o700,parents=True,exist_ok=True)
    bundle=ROOT
    service_state=state/'services'
    project='sos-'+__import__('hashlib').sha256(str(state).encode()).hexdigest()[:12]
    with ExitStack() as stack:
        lock=stack.enter_context((state/'host.lock').open('a'))
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        subprocess.run([sys.executable,WORKSTATION/'restore-frozen-services.py','--bundle',bundle,'--state',service_state,'--project',project],check=True)
        creds=state/'credentials';creds.mkdir(mode=0o700,exist_ok=True)
        fixture_accounts=bundle/'fixture-accounts'
        path=fixture_accounts/'ws.json'
        os.environ['SOS_WORKSTATION_CREDENTIAL']=str(path)
        disk=state/'desktop';disk.mkdir(mode=0o700,exist_ok=True)
        config=state/'ports.json'
        if not config.exists():save_json(config,dict(guest=port(),git=port(),pool=port(),ssh=port()))
        ports=json.loads(config.read_text());guest_url=f"http://127.0.0.1:{ports['guest']}";pool_url=f"http://127.0.0.1:{ports['pool']}"
        env={**os.environ,'PYTHONPATH':os.pathsep.join([str(WORKSTATION.parents[1]),os.environ.get('PYTHONPATH','')]),'SNAPSHOT_LOCK':str(state/'snapshot.lock')}
        qemu=[sys.executable,WORKSTATION/'boot-frozen-workstation.py','--bundle',bundle,'--state',disk,'--service-state',service_state,'--control-port',str(ports['guest']),'--git-port',str(ports['git'])]
        if 'ssh' in ports:qemu+=['--ssh-port',str(ports['ssh'])]
        if share:=env.get('SOS_QEMU_FIRMWARE_DIR'):qemu+=['--firmware-dir',share]
        # Published atomically by this launch after loadvm or first-boot savevm.
        ready = disk / 'qemu.json'
        ready.unlink(missing_ok=True)
        print(f'Starting workstation. Initialization progress: {state / "desktop.log"}', flush=True)
        vm=stack.enter_context(service(qemu,state/'desktop.log',env))
        from shellorscreen.workstation.qemu_runtime import UnixQmp
        def shutdown_vm():
            try:
                with UnixQmp(disk/'runtime/vm0.qmp',timeout=5) as mon:mon.command('quit')
            except (OSError,ConnectionError):pass
        wait_workstation(ready, guest_url, vm, state/'desktop.log')
        stack.callback(shutdown_vm)
        boot=disk/'slots/0/boot.qcow2'
        proc=stack.enter_context(service([sys.executable,WORKSTATION/'bench_service.py','--resident-qemu',disk/'qemu.json','--workstation',boot,'--base',boot,'--storage-root',disk,'--port',str(ports['pool']),'--slots','0'],state/'pool.log',env))
        wait_http(pool_url+'/health',proc)
        fx=service_state/'fixtures'
        data={
            'SOS_WORKSTATION_CREDENTIAL':str(path),'SOS_RESIDENT_QEMU':str(disk/'qemu.json'),'SOS_FROZEN_GUEST_PORTS':str(service_state/'guest-ports.json'),
            'SOS_POOL_STORAGE':str(state/'records'),'SOS_CLEAN_STATE_ROOT':str(fx/'clean'),
            'SOS_SERVICE_INSTANCE_ROOT':str(state/'episodes'),'SOS_MAIL_RUNTIME':str(service_state/'mail-runtime.json'),
            'SOS_WEB_CA_CERT':str(service_state/'web-ca.crt'),'SOS_MAILHUB_SEED_CONTAINER':project+'-mailhub-backend-1',
            'SOS_TEAMCHAT_SEED_CONTAINER':project+'-teamchat-backend-1',
            'SOS_MOODLE_CONTAINER':project+'-moodle-1','SOS_WOOCOMMERCE_CONTAINER':project+'-shop-1',
            'SOS_WOOCOMMERCE_DB_CONTAINER':project+'-shop-db-1','SOS_NEXTCLOUD_CONTAINER':project+'-nextcloud-1',
            'SOS_IMMICH_CONTAINER':project+'-gallery-1','SOS_USER_TOOLS_ROOT':str(bundle/'user-tools'),
            'SOS_GALLERY_MEDIA':str(fx/'gallery/media'),
            'SOS_SYNC_TOOLS':str(fx/'sync'),'SOS_NAS_ROOT':str(fx/'gallery/nas'),'SOS_WIRELESS_ROOT':str(state/'wireless'),
            'SOS_NEXTCLOUD_CLIENT_ASSET':str(fx/'desktop-packages/nextcloud-debs.tar'),
            'SOS_OCTOPRINT_ASSETS':str(fx/'octoprint'),'SOS_TESSERACT_ROOT':str(fx/'ocr')}
        runtime=state/'runtime-env.json';save_json(runtime,data)
        server=state/'server.json';tokenfile=creds/'runner-token'
        if not tokenfile.exists():
            tokenfile.touch(mode=0o600);tokenfile.write_text(secrets.token_urlsafe(32))
        token=tokenfile.read_text().strip()
        server.touch(mode=0o600)
        save_json(server, {'port': args.port, 'pool_url': pool_url, 'runtime_env': str(runtime),
                           'calendar_credential': str(fixture_accounts/'calendar.json'), 'token': token})
        conn = state/'connection.json'
        url = f'http://127.0.0.1:{args.port}'
        save_json(conn, {'url': url, 'token_env': 'SHELLORSCREEN_ENV_TOKEN',
                         'token_file': str(tokenfile), 'ocr_root': data['SOS_TESSERACT_ROOT']})
        broker=stack.enter_context(service([sys.executable,'-m','shellorscreen.evaluator.server','--config',server],state/'evaluator.log',env))
        wait_http(url+'/health',broker,token=token)
        print(f'Evaluator ready. Connection file: {conn}',flush=True)
        broker.wait()


if __name__=='__main__':
    signal.signal(signal.SIGTERM,lambda *_:sys.exit(0))
    main()
