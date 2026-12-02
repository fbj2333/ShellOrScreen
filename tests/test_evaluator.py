from email.message import Message
import io
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from shellorscreen.evaluator import preflight, replay, runner
from shellorscreen.evaluator.config import frozen_tasks
from shellorscreen.evaluator.grading import grade_attempt
from shellorscreen.evaluator.server import Session
from shellorscreen.evaluator.transport import Connection
from shellorscreen.interpreter import Interpreter, load_task
from shellorscreen.paths import ROOT
from shellorscreen.scenes import desktop
from shellorscreen.scenes.acceptance import CatalogueOSWorldBackend
from shellorscreen.scenes.saved_grading import write_json


class ReplayTests(unittest.TestCase):
    def test_frozen_references_execute_with_session_values(self):
        count = 0
        dynamic = set()
        backend = CatalogueOSWorldBackend.__new__(CatalogueOSWorldBackend)
        backend.server = 'fixture'
        backend.desktop = desktop
        backend.run_shell_timeout_seconds = 140
        backend.agent_tools = Mock()
        backend.agent_tools.run_shell.return_value = {'stdout': 'guest output\n'}
        for mock in (patch.object(desktop, 'screenshot', return_value=b'screen'),
                     patch.object(desktop.tools, 'guest_execute', return_value={'returncode': 0})):
            mock.start()
            self.addCleanup(mock.stop)
        session = Session.__new__(Session)
        session.active = True
        for path in frozen_tasks().values():
            task, package = load_task(path)
            template = task['parameters']['values']['template_id']
            for declared in task['trajectory']['reference']:
                with self.subTest(task=task['id'], route=declared['id']):
                    task, route = replay.load_route(path, declared['id'])
                    interpreter = Interpreter(task, package, backend)
                    interpreter.context.values['catalog_moodle_identity'] = {'teacher_command': 'fixture command'}
                    interpreter.context.events = {e['id']: 'not_triggered' for e in task['mid_episode_events']}
                    interpreter._query = Mock(return_value=None)
                    interpreter._run_primitive = Mock(return_value=({}, []))
                    session.task, session.interpreter = task, interpreter
                    with patch('shellorscreen.interpreter.time.sleep'):
                        result = session.operate('replay', {'route': route['id']})
                    self.assertTrue(result['ended'])
                    steps = result['steps']
                    if template in ('K31', 'K67') and route['id'] == 'teacher-service':
                        self.assertEqual(steps[0]['arguments']['command'], 'fixture command')
                        dynamic.add(template)
                    if template == 'K41' and route['id'] == 'current-native-document':
                        typed = [a.get('text') for s in steps for a in s['arguments'].get('actions', [])]
                        self.assertIn('guest output\n', typed)
                        dynamic.add(template)
                    if 'answer_from_shell_step' in steps[-1]['arguments']:
                        self.assertEqual(result['answer'], 'guest output')
                        self.assertEqual(steps[-1]['arguments']['answer'], result['answer'])
                        dynamic.add('shell answer')
                    count += 1
        self.assertEqual((count, dynamic), (417, {'K31', 'K67', 'K41', 'shell answer'}))

    def test_unknown_route_precedes_connection(self):
        path = next(iter(frozen_tasks().values()))
        with self.assertRaisesRegex(ValueError, 'Unknown reference route.*Available routes'):
            replay.run(SimpleNamespace(task=path, route='missing'))

    def test_relative_frozen_route_outside_checkout(self):
        path = next(iter(frozen_tasks().values())).relative_to(ROOT)
        with TemporaryDirectory() as directory:
            original = Path.cwd()
            try:
                os.chdir(directory)
                task, route = replay.load_route(path)
            finally:
                os.chdir(original)
        self.assertEqual(route, task['trajectory']['reference'][0])


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.args = SimpleNamespace(connection=self.root/'connection.json', model=self.root/'model.json',
                                    manifest=self.root/'manifest.json', output=self.root/'results')
        self.jobs = json.loads((ROOT/'release/main-manifest.json').read_text())['runs'][:2]
        write_json(self.args.manifest, {'runs': self.jobs})
        self.cfg = json.loads((ROOT/'examples/model.json').read_text())
        write_json(self.args.model, self.cfg)
        write_json(self.args.connection, dict(url='http://127.0.0.1:15420', token_env='TEST_TOKEN'))
        self.enter = patch.dict(os.environ, MODEL_API_KEY='test', TEST_TOKEN='test')
        self.enter.start()
        self.addCleanup(self.enter.stop)

    def test_invalid_config_credentials_and_manifest_do_not_acquire(self):
        bad_job = self.jobs[1]
        for name, path, invalid in [
            ('URL', self.args.model, {**self.cfg, 'base_url':'missing-host'}),
            ('key', self.args.model, {**self.cfg, 'api_key_env':'MISSING_TEST_KEY'}),
            ('duplicate', self.args.manifest, {'runs':[bad_job, bad_job]}),
            ('ID', self.args.manifest, {'runs':[self.jobs[0], {**bad_job, 'run_id':'unknown-free'}]}),
            ('path', self.args.manifest, {'runs':[self.jobs[0], {**bad_job, 'task':'missing/task.json'}]})]:
            with self.subTest(name), patch.object(Connection, 'post') as post:
                previous = path.read_bytes()
                write_json(path, invalid)
                with self.assertRaises((ValueError, FileNotFoundError)):
                    runner.run(self.args)
                post.assert_not_called()
                path.write_bytes(previous)

    def test_preflight_maps_provider_click_and_rejects_missing_call(self):
        self.cfg.update(api_type='interactions', screen={'width':960, 'height':540, 'detail':'high'})
        write_json(self.args.model, self.cfg)
        payload = {'model':self.cfg['model'], 'id':'reply', 'steps':[
            {'type':'function_call', 'id':'click', 'name':'click', 'arguments':{'x':667, 'y':250}}]}
        for steps, expected in [(payload['steps'], 0), ([], 2)]:
            response = io.BytesIO(json.dumps({**payload, 'steps':steps}).encode())
            response.status = 200
            with patch('urllib.request.urlopen', return_value=response):
                self.assertEqual(preflight.run(self.args), expected)
            case = json.loads((self.args.output/'preflight.json').read_text())['cases'][0]
            if steps:
                self.assertIn('1280, 270', case['desktop_action']['arguments']['code'])
            else:
                self.assertIsNone(case['action'])

    def test_model_http_rejection_stops_manifest_and_saves_summary(self):
        operations = []
        def workstation(_connection, path, body, *args, **kwargs):
            if path == '/acquire':
                operations.append('acquire')
                return {'session': body['session']}
            op = body['operation']
            operations.append(op)
            setup = dict(setup=dict(restore={}, operations=[]), events={}, parameters={}, step_budget=100)
            return {'result': setup if op == 'setup' else None, 'server_seconds': 0}

        for code, kind in [(401, 'GatewayStopped'), (404, 'GatewayStopped'), (422, 'GatewayRequestRejected')]:
            with self.subTest(code):
                self.args.output = self.root/str(code)
                operations.clear()
                error = urllib.error.HTTPError(self.cfg['base_url'], code, 'rejected', Message(), io.BytesIO())
                with patch.object(Connection, 'post', workstation), patch('urllib.request.urlopen',
                        side_effect=error) as model, self.assertRaisesRegex(RuntimeError, f'{kind}.*{code}'):
                    runner.run(self.args)
                model.assert_called_once()
                self.assertEqual(operations, ['acquire', 'setup', 'abort', 'release'])
                summary = json.loads((self.args.output/'summary.json').read_text())
                self.assertEqual((summary['requested'], summary['valid'], summary['invalid_attempts']), (2, 0, 1))

    def test_retry_after_lost_reply_replays_one_execution(self):
        session = Session.__new__(Session)
        session.responses, session.lock = {}, threading.Lock()
        session.operate = Mock(return_value={'returncode': 0})
        requests = []
        def deliver(request, timeout):
            body = json.loads(request.data)
            requests.append(body['request'])
            reply = session.rpc(body)
            if len(requests) == 1:
                raise ConnectionResetError('reply lost after execution')
            return io.BytesIO(json.dumps(reply).encode())

        connection = Connection(self.args.connection)
        with patch('urllib.request.urlopen', side_effect=deliver), patch('time.sleep'):
            self.assertEqual(connection.rpc('session', 'execute', command='example'), {'returncode': 0})
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0], requests[1])
        session.operate.assert_called_once()

    def test_transient_setup_and_permanent_workstation_errors(self):
        connection = Connection(self.args.connection)
        for code, calls in [(503, 3), (403, 1)]:
            with self.subTest(code):
                errors = [urllib.error.HTTPError(connection.base, code, 'error', Message(), io.BytesIO())
                          for _ in range(calls)]
                with patch('urllib.request.urlopen', side_effect=errors) as post, patch('time.sleep'), \
                        self.assertRaises((OSError, RuntimeError)):
                    connection.rpc('session', 'setup')
                self.assertEqual(post.call_count, calls)

    def test_resume_grades_frozen_task_from_local_evidence(self):
        job = self.jobs[0]
        write_json(self.args.manifest, {'runs':[job]})
        task, _ = load_task(ROOT/job['task'])
        self.assertEqual(task['parameters']['values']['template_id'], 'K01')
        path = self.args.output/'runs'/job['run_id']
        write_json(path/'run.json', dict(task_id=task['id'], run_id=job['run_id'], stage='grade', valid=None,
                   grading_status='pending', task_path='/old/installation/task.json', steps=[], step_budget=100))
        storage = {'mailbox:shared': {'state': {'unread_ids': ['one']}}}
        write_json(path/'setup.json', {'parameters':task['parameters'], 'operations':[]})
        write_json(path/'baseline.json', storage)
        write_json(path/'final_storage.json', storage)
        with patch.object(Connection, 'post') as post, patch.object(runner.model_run, 'run') as model:
            self.assertEqual(runner.run(self.args), 2)
            self.assertEqual(json.loads((path/'run.json').read_bytes())['grading_status'], 'pending')
            review = {'verdict':'phishing', 'destination':'accounts.example.org'}
            write_json(path/'grading-business.json', {'checks':[{'func':'exact', 'expected':{'review':review},
                'actual':{'report_text':'Phishing. accounts.example.org', 'review':review}}]})
            self.assertEqual(runner.run(self.args), 0)
            self.assertEqual(runner.run(self.args), 0)
            model.assert_not_called()
            post.assert_not_called()
        result = json.loads((path/'run.json').read_bytes())
        self.assertEqual((result['valid'], result['success'], result['grading_status']), (True, True, 'complete'))
        self.assertEqual(Path(result['task_path']), ROOT/job['task'])
        self.assertEqual(list(path.parent.iterdir()), [path])


    def test_window_evidence_error_invalidates_measurement(self):
        job = self.jobs[0]
        path = self.root/'attempt'
        write_json(path/'run.json', dict(task_id=job['run_id'].removesuffix('-free'), stage='grade'))
        for name, data in [('setup', {}), ('final_storage', {}), ('baseline', {'recording:tutorial': {}}),
                           ('grading-business', {'checks': []})]:
            write_json(path/(name+'.json'), data)
        write_json(path/'recording/recording-inputs.json', {'video':'tutorial.webm', 'classifier':'tutorial'})
        (path/'recording/tutorial.webm').touch()
        result = grade_attempt(path)
        self.assertFalse(result['valid'])
        self.assertTrue(result['measurement_invalidated'])
        self.assertIn('WindowEvidenceError', result['invalid_reason'])

    def test_failed_collection_preserves_terminal_before_release(self):
        session = Session.__new__(Session)
        session.root, session.runtime, session.id = self.root, {'qmp':'vm.sock'}, 'fixture'
        session.interpreter = Mock(baseline={'opening':'after event'},
            context=SimpleNamespace(parameters={}, values={}, events={}, answer='finished'))
        session.interpreter.collect_grade_inputs.side_effect = OSError('reader failed')
        session.backend = SimpleNamespace(_service_instance={'container':'fixture'})
        session.active = session.setup_done = True
        session.collected = False
        session.recording = session.collection_error = None
        session.lease = MagicMock()
        with patch.dict(os.environ, SNAPSHOT_LOCK=str(self.root/'snapshot.lock')), patch(
                'shellorscreen.workstation.qemu_runtime.UnixQmp') as monitor:
            qmp = monitor.return_value.__enter__.return_value
            qmp.hmp.return_value = ''
            qmp.command.return_value = [{'inserted': {'file':'boot.qcow2'}}]
            session.collect()
            qmp.hmp.assert_called_once_with('savevm terminal-fixture')
            session.release()
        receipt = json.loads((self.root/'grading-pending.json').read_bytes())
        self.assertEqual((receipt['disks'], receipt['service_instance']), (['boot.qcow2'], {'container':'fixture'}))
        self.assertEqual(json.loads((self.root/'terminal-context.json').read_bytes())['answer'], 'finished')
        self.assertEqual(json.loads((self.root/'baseline.json').read_bytes()), session.interpreter.baseline)
        session.lease.__exit__.assert_called_once()
