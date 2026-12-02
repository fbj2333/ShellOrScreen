#!/usr/bin/env python3
"""Restore the pinned containers and provision private deployment credentials."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import socket
import subprocess
import sys

from shellorscreen.benchmark_time import BENCHMARK_NOW

# The first port is visible to the task. Administrative APIs stay on host loopback.
SERVICES = {
    'web-gateway': [(443,443)], 'moodle': [(18300,80)], 'shop': [(18301,80)], 'nextcloud': [(18302,80)],
    'gallery': [(18304,2283)], 'calendar': [(18130,5232)],
    'mailhub-frontend': [(18132,80)], 'teamchat-frontend': [(18131,80)], 'formcraft-frontend': [(18133,80)],
    'mail': [(28000,3025),(28100,3143),(None,8080)],
    'support-mail': [(29000,3025),(29100,3143),(None,8080)],
}
def restore(bundle, state, project):
    roles = json.loads((bundle/'services/image-roles.json').read_text())
    for archive in ('service-images.tar','application-images.tar','mailhub-frontend.image.tar','gateway.image.tar'):
        subprocess.run(['docker','image','load','--input',bundle/archive],check=True, stdout=subprocess.DEVNULL)
    fixtures=state/'fixtures'
    fixtures.mkdir(exist_ok=True)
    def fixture_shell(command, **kwargs):
        return subprocess.run(['docker','run','--rm','-i','--pull','never','--network','none','--entrypoint','sh',
                               '-v',f'{fixtures}:/fixtures',roles['shop'],'-ec',command], check=True,**kwargs)
    if not (state/'fixtures.ready').exists():
        with (bundle/'frozen-fixtures.tar').open('rb') as data:fixture_shell('tar -xpf - -C /fixtures',stdin=data)
        (state/'fixtures.ready').touch()
    access=state/'guest-access.json'
    services={name:{'ports':[{'host_ip':'127.0.0.1','target':port,'protocol':'tcp'} for _,port in ports],
                    'networks':{'default':{},'guest_access':{}}} for name,ports in SERVICES.items()}
    services['gallery-db']={'healthcheck':{'test':['CMD-SHELL','pg_isready -h 127.0.0.1 -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"'],'interval':'2s','timeout':'3s','retries':90}}
    services['gallery']['depends_on']={'gallery-db':{'condition':'service_healthy'},'gallery-redis':{'condition':'service_started'}}
    access.write_text(json.dumps({'services':services,'networks':{'guest_access':{}}}))
    compose=['docker','compose','-p',project,'-f',str(bundle/'services/compose.json'),'-f',str(access)]
    certificates=state/'web-certificates'
    certificates.mkdir(mode=0o700,exist_ok=True)
    if not (certificates/'root.crt').exists():
        recipe=json.loads((bundle/'services/compose.json').read_text())
        signer=recipe['services']['mailhub-backend']['image']
        with Path(__file__).with_name('web-certificate.py').open('rb') as script:
            signed=subprocess.run(['docker','run','--rm','-i','--pull','never','--network','none',
                                   '--log-driver','none','--entrypoint','python3',signer,'-',BENCHMARK_NOW],
                                  stdin=script,stdout=subprocess.PIPE,check=True)
        material=json.loads(signed.stdout)
        for name in ('server.key','server.crt','root.crt'):
            file=certificates/name
            file.touch(mode=0o600)
            file.write_text(material[name])
    (state/'web-ca.crt').write_bytes((certificates/'root.crt').read_bytes())
    env={**os.environ,'SOS_SERVICE_FIXTURES':str(fixtures),'SOS_WEB_CERTIFICATES':str(certificates)}
    def run(*args, **kw):
        return subprocess.run([*compose,*args],env=env,**kw)
    run('up','-d','--pull','never','--wait','gallery-db','gallery-redis',check=True)
    if not (state/'gallery.ready').exists():
        with (bundle/'gallery.pg').open('rb') as gallery:
            run('exec','-T','gallery-db','sh','-ec',
                'pg_restore --single-transaction --exit-on-error --no-owner -U "$POSTGRES_USER" -d "$POSTGRES_DB"',
                stdin=gallery,check=True)
        (state/'gallery.ready').touch()
    run('up','-d','--pull','never',check=True)
    ports={};mail={}
    for name, bindings in SERVICES.items():
        for guest,port in bindings:
            result=run('port',name,str(port),capture_output=True,text=True,check=True).stdout.strip()
            address,host=result.rsplit(':',1)
            if address!='127.0.0.1':raise ValueError(f'Unexpected binding for {name}')
            if guest is not None:ports[guest]=int(host)
            else:mail['sos-nine-mail-0' if name=='mail' else 'sos-second-support-0']={'api':'http://'+result}
    # These two application listeners start only when their task requests them.
    for visible in (18440,39200):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0))
            ports[visible]=sock.getsockname()[1]
    (state/'guest-ports.json').write_text(json.dumps(ports))
    (state/'mail-runtime.json').write_text(json.dumps(mail))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle',required=True,type=Path)
    parser.add_argument('--state',required=True,type=Path)
    parser.add_argument('--project',default='shellorscreen')
    args=parser.parse_args()
    state=args.state.resolve()
    state.mkdir(mode=0o700,parents=True,exist_ok=True)
    with (state/'.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        restore(args.bundle.resolve(),state,args.project)
