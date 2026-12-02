"""Serve one authenticated local workstation and its durable attempt directory."""
import argparse
import base64
import fcntl
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shlex
import threading
import time

from shellorscreen.paths import WORKSTATION
from shellorscreen.interpreter import load_task
from shellorscreen.scenes.saved_grading import write_json
from .config import frozen_tasks
from .transport import connection_reset


class Session:
    def __init__(self, broker, body):
        from shellorscreen.scenes.acceptance import CatalogueOSWorldBackend
        from shellorscreen.scenes.extensions import CatalogueInterpreter, catalogue_registries
        from shellorscreen.scenes.model_run import CatalogueMachine

        self.id = body['session']
        if not re.fullmatch('[a-f0-9]{32}', self.id):
            raise ValueError('Invalid session ID')
        self.pid = body['pid']
        self.root = Path(body['directory'])
        if not self.root.is_absolute() or not self.root.is_dir():
            raise ValueError('Expected an existing local attempt directory')
        self.runtime = broker.runtime
        self.task, package = load_task(frozen_tasks()[body['task']])
        self.backend = CatalogueOSWorldBackend(WORKSTATION, slot=0, pool_url=broker.pool_url)
        self.backend.server = self.runtime['server']
        self.backend.gitea_url = self.runtime['gitea_url']
        self.backend.artifact_dir = self.root / 'recording'
        self.backend.service_isolation = True
        self.backend.service_instance_id = self.id
        primitives, queries = catalogue_registries()
        self.interpreter = CatalogueInterpreter(self.task, package, self.backend, primitives=primitives, queries=queries)
        self.interpreter.context.events = {e['id']: 'not_triggered' for e in self.task['mid_episode_events']}
        self.machine = CatalogueMachine(self.backend.server,
            desktop_viewport=self.task['parameters']['values'].get('desktop_viewport'),
            run_shell_timeout_seconds=self.interpreter.execution_limits['run_shell_timeout_seconds'])
        self.lock = threading.Lock()
        self.responses = {}
        self.recording = None
        self.setup_done = self.collected = False
        self.collection_error = None
        self.lease = self.backend.lease(self.task['id'])
        self.lease.__enter__()
        self.active = True

    def record_start(self):
        from PIL import Image
        import io
        w,h=Image.open(io.BytesIO(self.machine.screenshot())).size
        directory='/var/lib/workstation-services/episode-recordings'
        video=directory+'/'+self.id+'.mp4'
        code="""import json,os,pathlib,subprocess,time
p=pathlib.Path(PATH);p.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
p.parent.chmod(0o700)
env={**os.environ,'DISPLAY':':0','XAUTHORITY':'/run/user/1000/gdm/Xauthority'}
log=p.with_suffix('.log').open('wb')
process=subprocess.Popen(['ffmpeg','-nostdin','-loglevel','error','-f','x11grab','-framerate','2','-video_size',SIZE,'-i',':0','-c:v','libx264','-preset','ultrafast','-crf','32','-threads','1',str(p)],stdin=subprocess.DEVNULL,stdout=log,stderr=log,env=env,start_new_session=True)
deadline=time.monotonic()+30
while True:
 if process.poll() is not None:
  raise RuntimeError('episode recorder exited before readiness: '+p.with_suffix('.log').read_text(errors='replace'))
 if p.exists() and p.stat().st_size>0:break
 if time.monotonic()>=deadline:
  process.terminate();process.wait(timeout=5)
  raise RuntimeError('episode recorder produced no file within 30 seconds: '+p.with_suffix('.log').read_text(errors='replace'))
 time.sleep(.1)
print(json.dumps({'pid':process.pid,'path':str(p)}))
""".replace('PATH',repr(video)).replace('SIZE',repr(f'{w}x{h}'))
        result=self.backend.admin_shell('python3 -c '+shlex.quote(code))
        if result['returncode']:raise RuntimeError(result['stderr'])
        self.recording=json.loads(result['stdout'].strip().splitlines()[-1])
    def record_end(self):
        if self.recording is None:return
        code="""import base64,os,pathlib,signal,time
try:os.kill(PID,signal.SIGINT)
except ProcessLookupError:pass
p=pathlib.Path(PATH)
for _ in range(100):
 try:
  state=pathlib.Path('/proc',str(PID),'stat').read_text().rsplit(')',1)[1].split()[0]
  if state=='Z':break
 except FileNotFoundError:break
 time.sleep(.1)
print(base64.b64encode(p.read_bytes()).decode())
p.unlink();p.with_suffix('.log').unlink(missing_ok=True)
""".replace('PID',str(self.recording['pid'])).replace('PATH',repr(self.recording['path']))
        result=self.backend.admin_shell('python3 -c '+shlex.quote(code),timeout=180)
        if result['returncode']:raise RuntimeError(result['stderr'])
        encoded=result['stdout'].strip()
        (self.root/'episode.mp4').write_bytes(base64.b64decode(encoded))
        self.recording=None

    def setup(self):
        i = self.interpreter
        try:
            setup = i.setup()
        except Exception:
            write_json(self.root/'setup.json', dict(complete=False, operations=i.setup_record,
                                                    parameters=i.context.parameters))
            raise
        self.setup_done = True
        write_json(self.root/'setup.json', setup)
        write_json(self.root/'baseline.json', i.baseline)
        self.record_start()
        return dict(restore=setup['restore'], operations=[
            {'primitive': row['primitive'], 'established': {'pass': row['established']['pass']}}
            for row in setup['operations']])

    def preserve_terminal(self, error):
        from shellorscreen.workstation.qemu_runtime import UnixQmp

        name = 'terminal-' + self.id
        with open(os.environ['SNAPSHOT_LOCK'], 'a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with UnixQmp(self.runtime['qmp']) as qmp:
                result = qmp.hmp('savevm ' + name)
                if result.strip():
                    raise RuntimeError('Terminal snapshot failed: ' + result.strip())
                disks = [row['inserted']['file'] for row in qmp.command('query-block') if row.get('inserted')]
        ctx = self.interpreter.context
        write_json(self.root/'terminal-context.json', dict(parameters=ctx.parameters, values=ctx.values,
                                                           events=ctx.events, answer=ctx.answer))
        write_json(self.root/'grading-pending.json', dict(snapshot=name, qmp=self.runtime['qmp'], disks=disks,
                   service_instance=getattr(self.backend, '_service_instance', None), error=str(error)))

    def collect(self, invalid=False):
        if self.collected:
            return
        i = self.interpreter
        try:
            write_json(self.root/'baseline.json', i.baseline)
            if self.setup_done and invalid:
                from shellorscreen.scenes.recording_primitives import finalize_recording
                from shellorscreen.scenes.interview_primitives import finalize_interview
                finalize_recording(i.context, analyze=False)
                finalize_interview(i.context, analyze=False)
                final = i._query({'type':'query', 'name':self.task['allowed_changes']['view'], 'args':{}})
                write_json(self.root/'final_storage.json', final)
            elif self.setup_done:
                i.collect_grade_inputs()
        except Exception as error:
            self.collection_error = str(error)
            self.preserve_terminal(error)
            if 'listener is unreachable' in str(error):
                raise
        finally:
            self.collected = True
            if self.collection_error is not None or invalid:
                try:
                    self.record_end()
                except Exception:
                    self.recording = None
            else:
                self.record_end()

    def release(self):
        if not self.active:
            return
        try:
            self.collect(invalid=True)
        finally:
            if self.collection_error is not None and not (self.root/'grading-pending.json').exists():
                self.preserve_terminal(self.collection_error)
            self.lease.__exit__(None, None, None)
            if getattr(self.backend, 'lease_release_error', None):
                raise RuntimeError(self.backend.lease_release_error)
            self.active = False
            if self.collection_error is None:
                from shellorscreen.scenes.service_instances import release
                release(self.backend)

    def operate(self, operation, args):
        i = self.interpreter
        if operation == 'release':
            return self.release()
        if not self.active:
            raise ValueError('The workstation lease has been released')
        if 'context' in args:
            ctx = args.pop('context')
            i.context.answer = ctx['answer']
            i.context.values['user_questions'] = ctx['user_questions']
        if operation == 'setup':
            setup = self.setup()
            return dict(setup=setup, step_budget=i.step_budget, parameters=i.context.parameters, events=i.context.events)
        if operation == 'replay':
            from .replay import reference_route
            return i.play_route(reference_route(self.task, args['route']))
        if operation == 'action_completed':
            i.action_completed(args['action'], args['step'])
            return i.context.events
        if operation == 'events':
            fired = i._check_events(**args)
            return dict(fired=fired, events=i.context.events, parameters=i.context.parameters if fired else None)
        if operation == 'message':
            from shellorscreen.scenes.material_delivery import record_user_message
            return record_user_message(i.context, args['action'], args['step'])
        if operation == 'material':
            from shellorscreen.scenes.model_run import material_action_snapshot
            return material_action_snapshot(i, self.task['parameters']['values']['template_id'])
        if operation == 'execute':
            return self.machine.execute(**args)
        if operation == 'screenshot':
            return base64.b64encode(self.machine.screenshot()).decode()
        if operation in ('collect', 'abort'):
            return self.collect(invalid=operation == 'abort')
        raise ValueError(f'Unknown workstation operation {operation!r}')

    def rpc(self, body):
        from shellorscreen.scenes.model_run import ModelEnvironmentFault

        request = body['request']
        if not re.fullmatch('[a-f0-9]{32}', request):
            raise ValueError('Invalid request ID')
        started = time.monotonic()
        with self.lock:
            if request not in self.responses:
                try:
                    result = {'result': self.operate(body['operation'], body['args'])}
                except Exception as error:
                    result = dict(error=f'{type(error).__name__}: {error}',
                                  environment_fault=isinstance(error, ModelEnvironmentFault) or connection_reset(error))
                self.responses[request] = result
            return {**self.responses[request], 'server_seconds': time.monotonic()-started}


class Broker:
    def __init__(self, config):
        self.token = config['token']
        self.pool_url = config['pool_url']
        self.runtime = json.loads(Path(os.environ['SOS_RESIDENT_QEMU']).read_text())['slots']['0']
        self.session = None
        self.lock = threading.Lock()

    def acquire(self, body):
        with self.lock:
            previous = self.session
            if previous and previous.id == body['session']:
                return {'session': previous.id}
            if previous and previous.active:
                try:
                    os.kill(previous.pid, 0)
                except ProcessLookupError:
                    with previous.lock:
                        previous.release()
                else:
                    raise BlockingIOError('The workstation is already leased')
            self.session = Session(self, body)
            return {'session': self.session.id}


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, value):
        data = json.dumps(value).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def authorized(self):
        if hmac.compare_digest(self.headers.get('Authorization', ''), 'Bearer '+self.server.broker.token):
            return True
        self.reply(401, {'error': 'Invalid workstation bearer token'})
        return False

    def do_GET(self):
        if self.authorized():
            if self.path == '/health':
                self.reply(200, {'ok': True})
            else:
                self.reply(404, {'error': 'Unknown endpoint'})

    def do_POST(self):
        if not self.authorized():
            return
        broker = self.server.broker
        try:
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            if self.path == '/acquire':
                result = broker.acquire(body)
            elif self.path == '/rpc':
                session = broker.session
                if not session or session.id != body['session']:
                    return self.reply(404, {'error': 'Unknown workstation session'})
                result = session.rpc(body)
            else:
                return self.reply(404, {'error': 'Unknown endpoint'})
        except BlockingIOError as error:
            return self.reply(409, {'error': str(error)})
        except (KeyError, ValueError, TypeError) as error:
            return self.reply(400, {'error': str(error)})
        except Exception as error:
            return self.reply(500, {'error': str(error)})
        self.reply(200, result)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', type=Path, required=True)
    args = parser.parse_args()
    config = json.loads(args.config.read_text())
    os.environ.update(json.loads(Path(config['runtime_env']).read_text()),
                      SOS_ENVIRONMENT_HOST_LOCAL='1', SOS_REMOTE_RUNTIME=config['runtime_env'],
                      SOS_CALENDAR_CREDENTIAL=config['calendar_credential'])
    with ThreadingHTTPServer(('127.0.0.1', config['port']), Handler) as server:
        server.broker = Broker(config)
        server.serve_forever()


if __name__ == '__main__':
    main()
