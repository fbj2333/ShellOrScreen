"""Replay a frozen reference in a fresh workstation session."""
import json
from pathlib import Path
import uuid

from shellorscreen.interpreter import load_task
from shellorscreen.paths import ROOT
from shellorscreen.scenes.saved_grading import write_json
from .config import frozen_tasks
from .grading import grade_attempt
from .transport import Connection


def reference_route(task, route_id=None):
    routes = task['trajectory']['reference']
    if route_id is None:
        return routes[0]
    for route in routes:
        if route['id'] == route_id:
            return route
    choices = ', '.join(route['id'] for route in routes)
    raise ValueError(f"Unknown reference route {route_id!r} for {task['id']}. Available routes: {choices}")


def load_route(path, route_id=None):
    path = Path(path)
    if path.parts[:2] == ('benchmark', 'instances'):
        path = ROOT / path
    task, _ = load_task(path)
    if path.resolve() != frozen_tasks().get(task['id']):
        raise ValueError(f'{path} is not the frozen task indexed for {task["id"]}')
    return task, reference_route(task, route_id)


def run(args):
    task, route = load_route(args.task, args.route)
    connection = Connection(args.connection)
    output = (args.output or Path('runs/replay')/(task['id']+'-'+uuid.uuid4().hex[:8])).resolve()
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    print(f"Replaying {route['id']} in {output}", flush=True)
    with connection.lease(task['id'], output) as session:
        connection.rpc(session, 'setup')
        result = connection.rpc(session, 'replay', route=route['id'])
        for step in result['steps']:
            step['action'] = {'action': step['action'], 'arguments': step.pop('arguments')}
        result.update(run_id=output.name, template_id=task['parameters']['values']['template_id'],
                      stage='extract_terminal', valid=None, success=None)
        write_json(output/'run.json', result)
        connection.rpc(session, 'collect')
        result['stage'] = 'grade'
        write_json(output/'run.json', result)
    record = grade_attempt(output)
    print(json.dumps({k: record.get(k) for k in ('route', 'ended', 'steps_used', 'success', 'grading_status',
                                                  'grading_error', 'invalid_reason') if k in record}), flush=True)
    return 0 if record['ended'] and record.get('valid') and record['success'] == route['expect'] else 2
