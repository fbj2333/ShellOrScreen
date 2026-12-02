"""SSH commands whose remote process tree ends when the caller abandons them."""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import threading
import time
import uuid


SUPERVISOR = r'''
import json,os,pathlib,select,signal,subprocess,sys,threading,time
job=json.loads(sys.stdin.buffer.readline())
marker='SOS_REMOTE_JOB='+job['id']
env=dict(os.environ,SOS_REMOTE_JOB=job['id'],SOS_REMOTE_DEADLINE=str(job['deadline']))
if job.get('runtime'):
    env.update(json.loads(pathlib.Path(job['runtime']).read_text()))
process=subprocess.Popen(job['command'],shell=isinstance(job['command'],str),
    stdin=subprocess.PIPE if job['input'] is not None else subprocess.DEVNULL,
    env=env,start_new_session=True)
def interrupted(signum,frame):raise SystemExit(128+signum)
for sig in (signal.SIGHUP,signal.SIGTERM):signal.signal(sig,interrupted)
def feed():
    try:
        process.stdin.write(job['input'].encode());process.stdin.close()
    except (BrokenPipeError,OSError):pass
if job['input'] is not None:threading.Thread(target=feed,daemon=True).start()
def members():
    found={}
    for p in pathlib.Path('/proc').glob('[0-9]*'):
        try:
            if p.stat().st_uid!=os.getuid():continue
            if marker.encode() not in p.joinpath('environ').read_bytes().split(b'\0'):continue
            found[int(p.name)]=p.joinpath('stat').read_text().rsplit(')',1)[1].split()[19]
        except (OSError,IndexError):pass
    return found
def stop(sig,targets):
    for pid,started in targets.items():
        try:
            now=pathlib.Path('/proc',str(pid),'stat').read_text().rsplit(')',1)[1].split()[19]
            if now==started:os.kill(pid,sig)
        except (OSError,IndexError):pass
def abort():
    targets=members();stop(signal.SIGTERM,targets)
    until=time.monotonic()+2
    while time.monotonic()<until and members():time.sleep(.05)
    targets.update(members());stop(signal.SIGKILL,targets)
    try:process.wait(timeout=2)
    except subprocess.TimeoutExpired:pass
    return 124
try:
    while True:
        readable,_,_=select.select([sys.stdin.buffer],[],[],.1)
        if readable and not os.read(sys.stdin.fileno(),1):
            code=abort();break
        if time.time()>=job['deadline']:
            code=abort();break
        code=process.poll()
        if code is not None:
            if code:abort()
            break
except BaseException:
    abort();raise
sys.exit(code)
'''


def _run(argv, job, timeout):
    process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, bufsize=0)
    control = process.stdin
    process.stdin = None  # communicate must leave the control pipe open.

    def feed():
        data = memoryview((json.dumps(job)+'\n').encode())
        try:
            while data:
                data = data[control.write(data):]
        except (BrokenPipeError, OSError, ValueError):
            pass

    sender = threading.Thread(target=feed, daemon=True)
    sender.start()
    try:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            control.close()  # EOF asks the remote supervisor to stop its children.
            try:
                stdout, stderr = process.communicate(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
                stdout, stderr = process.communicate()
            raise subprocess.TimeoutExpired(argv[:2], timeout,
                                            output=stdout, stderr=stderr) from None
    finally:
        control.close()
        sender.join(timeout=1)
    return subprocess.CompletedProcess(argv, process.returncode,
                                       stdout.decode(), stderr.decode())


def remote_command(command, *, input=None, timeout=180):
    job = {'id': uuid.uuid4().hex, 'command': command, 'input': input,
           'deadline': time.time()+timeout, 'runtime': os.environ.get('SOS_REMOTE_RUNTIME')}
    argv = ['python3', '-c', SUPERVISOR]
    ssh_host = os.environ.get('SOS_ENVIRONMENT_SSH_HOST')
    if os.environ.get('SOS_ENVIRONMENT_HOST_LOCAL') != '1':
        if not ssh_host:
            raise RuntimeError('Set SOS_ENVIRONMENT_SSH_HOST to your evaluator host or run inside the evaluator.')
        argv = ['ssh', '-T', '--', ssh_host, shlex.join(argv)]
    result = _run(argv, job, timeout)
    if result.returncode == 124:
        raise subprocess.TimeoutExpired(argv[:2], timeout,
                                        output=result.stdout, stderr=result.stderr)
    if result.returncode:
        raise RuntimeError(result.stderr or result.stdout)
    return result.stdout


def remote_python(source, timeout=180):
    return remote_command(['python3', '-'], input=source, timeout=timeout)
