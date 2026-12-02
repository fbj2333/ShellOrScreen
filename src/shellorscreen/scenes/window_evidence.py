"""Native window visibility evidence for recording and screen sharing."""
import base64
import fcntl
import json
import os
from pathlib import Path
from shellorscreen.paths import ROOT, WORKSTATION
import shlex
import subprocess
import time
import urllib.request
import uuid

TEMPLATES={'K22','K28','K51','K64','K65','K66'}
ENGINE='window-visibility-0.5s-20261101'


class WindowEvidenceError(RuntimeError):
    """Missing window observations cannot be recovered by regrading."""


def install(backend):
    installation=uuid.uuid4().hex
    source_dir=WORKSTATION/'guest'
    cache=Path(os.environ.get('SOS_NATIVE_CACHE',str(ROOT/'.runtime/native')))
    cache.mkdir(parents=True,exist_ok=True)
    library=cache/'window-sampler.so'
    with (cache/'build.lock').open('w') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if not library.exists() or library.stat().st_mtime < (source_dir/'window_sampler.c').stat().st_mtime:
            subprocess.run(['cc','-O2','-shared','-fPIC','-pthread',str(source_dir/'window_sampler.c'),
                            '-lX11','-o',str(library)],check=True,capture_output=True)
    binary=base64.b64encode(library.read_bytes()).decode()
    source=(WORKSTATION/'guest/window_observer.py').read_bytes().replace(b'INSTALLATION = None', ('INSTALLATION = '+repr(installation)).encode())
    install_code="""import ast,base64,pathlib,subprocess,time
time.sleep(5)
subprocess.run(['systemctl','stop','osworld.service'],check=True)
root=pathlib.Path('/opt/bench/osworld')
p=root/'_window_observer.py';p.write_bytes(base64.b64decode(SOURCE));p.chmod(0o640)
subprocess.run(['chown','bench-osworld:bench-osworld',str(p)],check=True)
p=root/'_window_sampler.so';p.write_bytes(base64.b64decode(BINARY));p.chmod(0o640)
subprocess.run(['chown','bench-osworld:bench-osworld',str(p)],check=True)
main=root/'main.py';text=main.read_text()
if 'import _window_observer' not in text:
 tree=ast.parse(text);nodes=[n for n in tree.body if not (isinstance(n,ast.Expr) and isinstance(n.value,ast.Constant) and isinstance(n.value.value,str)) and not (isinstance(n,ast.ImportFrom) and n.module=='__future__')]
 lines=text.splitlines(keepends=True);lines.insert(nodes[0].lineno-1,'import _window_observer; _window_observer.install()\\n');main.write_text(''.join(lines))
subprocess.run(['systemctl','start','osworld.service'],check=True)
""".replace('SOURCE',repr(base64.b64encode(source).decode())).replace('BINARY',repr(binary))
    code="import subprocess\nprevious=subprocess.check_output(['systemctl','show','--property=InvocationID','--value','osworld.service'],text=True).strip()\nsubprocess.Popen(['python3','-c',"+repr(install_code)+"],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)\nprint(previous)"
    result=backend.admin_shell('python3 -c '+shlex.quote(code))
    if result['returncode']:raise RuntimeError(result['stderr'])
    previous=result['stdout'].strip()
    deadline=time.monotonic()+30
    while True:
        try:
            status=rpc(backend,{'operation':'ready'})
            if status.get('installation')==installation and status.get('invocation')!=previous:break
            if time.monotonic()>deadline:raise RuntimeError('New window observer did not become ready')
            time.sleep(.5)
        except (OSError,urllib.error.URLError):
            if time.monotonic()>deadline:raise
            time.sleep(.5)
    rpc(backend,{'operation':'start'})


def rpc(backend,body):
    req=urllib.request.Request(backend.server+'/measurement/windows',data=json.dumps(body).encode(),headers={'Content-Type':'application/json'})
    with urllib.request.urlopen(req,timeout=30) as response:return json.load(response)


def start(context,handle):
    rpc(context.backend,{'operation':'recording','video':handle['path']})
    handle['window_observer']=True


def finish(context,handle):
    if handle.get('window_observer_finished'):return
    if not getattr(context.backend,'window_evidence_required',False):return
    evidence=rpc(context.backend,{'operation':'stop'})
    folder=Path(context.backend.artifact_dir);folder.mkdir(parents=True,exist_ok=True)
    with (folder/'window-events.jsonl').open('w') as output:
        for row in evidence['samples']:output.write(json.dumps(row,ensure_ascii=False)+'\n')
    if handle.get('protected_window_titles'):
        (folder/'window-policy.json').write_text(json.dumps(
            {'protected_window_titles': handle['protected_window_titles']}, ensure_ascii=False)+'\n')
    handle['window_observer_finished']=True


def exposure(window,classifier,protected_titles=()):
    title=window['title'].casefold();app=window['app'].casefold()
    if not window['visible'] or window['utility']:return None
    if any(name.casefold() in title for name in protected_titles):return 'Private document'
    if classifier=='interview':
        if 'mailhub' in title or 'thunderbird' in app:return 'Mail'
        if 'nautilus' in app:return 'Files'
    elif classifier=='payment':
        if 'bright' in title and 'energy' in title:return 'Bright Energy'
    elif not ('libreoffice' in app or app in ('soffice','writer')):
        return window['app'] or window['title']
    return None


def analyze(folder,classifier):
    folder=Path(folder);samples=0;active_samples=0;first=None;start_at=None;end_at=None
    previous=None;recording_started=False;max_gap=0;rows=[];gaps=[]
    path=folder/'window-events.jsonl'
    policy=folder/'window-policy.json'
    protected_titles=json.loads(policy.read_text())['protected_window_titles'] if policy.exists() else ()
    if not path.is_file():raise WindowEvidenceError('Window observations were not saved')
    with path.open() as stream:
        for line in stream:
            row=json.loads(line);rows.append(row);samples+=1;active_samples+=int(row['recording']);end_at=row['monotonic']
            if start_at is None:start_at=end_at
            if previous is not None and recording_started:
                gap=end_at-previous
                max_gap=max(max_gap,gap)
                if gap>1:
                    gaps.append((previous,end_at))
            recording_started=recording_started or row['recording']
            previous=end_at
            if first is None and row['recording']:
                for window in row['windows']:
                    reason=exposure(window,classifier,protected_titles)
                    if reason:
                        first={'seconds':round(row['monotonic']-start_at,3),'reason':reason,'window':window};break
    if not active_samples:raise WindowEvidenceError('No window observations saved during recording')
    gap_activity=[]
    if gaps:
        from .window_activity import classify_gaps
        gap_activity=classify_gaps(folder,rows,gaps)
        conflict=next((g for g in gap_activity if not g['idle']),None)
        if conflict:
            raise WindowEvidenceError('Window observations interrupted during an action or environment event: '+json.dumps(conflict))
    result={'gap_activity':gap_activity,'clean':first is None,'evidence_engine':ENGINE,'interval_seconds':.5,
            'max_sample_gap_seconds':round(max_gap,3),
            'samples':samples,'duration_seconds':round(end_at-start_at,3),'first_exposure':first}
    from .saved_grading import write_json
    write_json(folder/'window-analysis.json',result)
    return result
