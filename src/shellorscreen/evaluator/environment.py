"""Model-loop adapter for a leased workstation on this host."""
import base64
import contextlib
import time
from types import SimpleNamespace

from shellorscreen.scenes.model_run import CatalogueMachine


class LocalEnvironment:
    def __init__(self, connection):
        self.connection = connection

    def rpc(self, operation, **args):
        return self.connection.rpc(self.session, operation, **args)

    def open(self, task, package, run_dir):
        env = self

        class Backend:
            server = env.connection.base

            @contextlib.contextmanager
            def lease(self, run):
                with env.connection.lease(task['id'], run_dir) as env.session:
                    yield {'lease': env.session}
                self.lease_released_at = time.time()

        backend = Backend()

        class Machine(CatalogueMachine):
            def begin_tool(self):
                super().begin_tool()
                env.connection.transfer_window = self.transfer_window
                env.connection.on_timing = self.tool_timings.append

            def end_tool(self):
                super().end_tool()
                env.connection.transfer_window = None
                env.connection.on_timing = None

            def guest_execute(self, command, *, shell, timeout, attempts):
                return env.rpc('execute', command=command, shell=shell, timeout=timeout)

            def screenshot(self):
                return base64.b64decode(env.rpc('screenshot'))

        machine = Machine(backend.server, run_shell_timeout_seconds=task['parameters'].get(
            'execution_limits', {}).get('run_shell_timeout_seconds', 140))

        class Interpreter:
            def __init__(self):
                self.task = task
                self.context = SimpleNamespace(answer=None, events={}, values={}, parameters=task['parameters'])

            def local_context(self):
                return dict(answer=self.context.answer, user_questions=self.context.values.get('user_questions', []))

            def setup(self):
                result = env.rpc('setup')
                self.step_budget = result['step_budget']
                self.context.parameters = result['parameters']
                self.context.events = result['events']
                return result['setup']

            def action_completed(self, action, step):
                self.context.events = env.rpc('action_completed', action=action, step=step, context=self.local_context())

            def _check_events(self, **args):
                result = env.rpc('events', **args, context=self.local_context())
                self.context.events = result['events']
                if result['parameters'] is not None:
                    self.context.parameters = result['parameters']
                return result['fired']

            def collect_grade_inputs(self):
                env.rpc('collect', context=self.local_context())

            def capture_terminal_storage(self):
                env.rpc('abort', context=self.local_context())

            def material_snapshot(self):
                return env.rpc('material')

            def record_user_message(self, context, action, step):
                return env.rpc('message', action=action, step=step)

        return backend, machine, Interpreter()
