"""Authenticated loopback connection to the resident workstation."""
from contextlib import contextmanager
import http.client
import json
import os
from pathlib import Path
import time
import urllib.error
import urllib.request
import uuid

from shellorscreen.agent.tool_timing import TransferTimeout, read_response
from .config import http_url


def connection_reset(error):
    while isinstance(error, BaseException):
        if isinstance(error, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError,
                              http.client.RemoteDisconnected)):
            return True
        if any(text in str(error).lower() for text in
               ('connection reset', 'remotedisconnected', 'remote end closed connection', 'broken pipe')):
            return True
        error = getattr(error, 'reason', None) or error.__cause__
    return False


class Connection:
    def __init__(self, path):
        config = json.loads(Path(path).read_text())
        self.base = config['url'].rstrip('/')
        if http_url(self.base).hostname not in ('localhost', '127.0.0.1', '::1'):
            raise ValueError('The workstation connection must use a loopback address')
        self.token = os.environ.get(config['token_env'])
        if not self.token and config.get('token_file'):
            self.token = (Path(path).parent / config['token_file']).read_text().strip()
        if not self.token:
            raise ValueError(f"Set the workstation token in {config['token_env']}")
        if config.get('ocr_root'):
            os.environ['SOS_TESSERACT_ROOT'] = config['ocr_root']
        self.transfer_window = self.on_timing = None

    def post(self, path, body, timeout, window=None):
        request = urllib.request.Request(self.base + path, data=json.dumps(body).encode(),
            headers={'Authorization': 'Bearer '+self.token, 'Content-Type': 'application/json'})
        for attempt in range(3):
            started = time.monotonic()
            try:
                remaining = min(timeout, window.remaining) if window else timeout
                with urllib.request.urlopen(request, timeout=remaining) as response:
                    data = read_response(response, started + remaining) if window else response.read()
                    return json.loads(data)
            except (OSError, http.client.HTTPException) as error:
                if isinstance(error, urllib.error.HTTPError):
                    with error:
                        if error.code not in (408, 429, 502, 503, 504):
                            detail = error.read().decode(errors='replace')
                            raise RuntimeError(f'Workstation {path}: HTTP {error.code} {detail}') from error
                if attempt == 2:
                    raise
                if window:
                    window.charge(time.monotonic() - started)
                    window.retry_sleep(1)
                else:
                    time.sleep(1)

    def rpc(self, session, operation, **args):
        body = {'session': session, 'request': uuid.uuid4().hex, 'operation': operation, 'args': args}
        timeout = (3600 if operation in ('setup', 'replay', 'collect', 'abort', 'release')
                   else max(60, args.get('timeout', 0) + 30))
        started = time.monotonic()
        window = self.transfer_window
        spent = window.spent if window else 0
        try:
            result = self.post('/rpc', body, timeout, window)
        except (OSError, http.client.HTTPException) as error:
            from shellorscreen.scenes.model_run import ModelEnvironmentFault
            raise ModelEnvironmentFault(f'Workstation {operation}: {error}') from error
        if 'error' in result:
            if result.get('environment_fault'):
                from shellorscreen.scenes.model_run import ModelEnvironmentFault
                raise ModelEnvironmentFault(result['error'])
            raise RuntimeError(result['error'])
        elapsed = time.monotonic() - started
        transfer = max(0., elapsed - result['server_seconds'])
        if window:
            try:
                window.charge(transfer - (window.spent - spent))
            except TransferTimeout as error:
                from shellorscreen.scenes.model_run import ModelEnvironmentFault
                raise ModelEnvironmentFault(str(error)) from error
        if self.on_timing:
            self.on_timing(dict(operation=operation, roundtrip_seconds=elapsed, transport_seconds=transfer))
        return result['result']

    @contextmanager
    def lease(self, task_id, run_dir):
        session = uuid.uuid4().hex
        self.post('/acquire', dict(session=session, task=task_id, directory=str(run_dir.resolve()),
                                   pid=os.getpid()), timeout=60)
        try:
            yield session
        finally:
            self.rpc(session, 'release')
