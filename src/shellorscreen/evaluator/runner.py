"""Run a manifest sequentially on the local workstation."""
import fcntl
import json
from pathlib import Path

from shellorscreen.paths import ROOT
from shellorscreen.interpreter import load_task
from shellorscreen.scenes import model_run
from shellorscreen.scenes.saved_grading import write_json
from .config import frozen_tasks, load_model
from .environment import LocalEnvironment
from .grading import grade_attempt
from .report import attempts, outcome, report
from .transport import Connection


def load_manifest(path):
    jobs = json.loads(Path(path).read_text())['runs']
    if not jobs:
        raise ValueError('The manifest contains no runs')
    seen = set()
    for job in jobs:
        run_id, condition = job['run_id'], job['condition']
        if condition not in ('free', 'informed', 'advised') or not run_id.endswith('-'+condition):
            raise ValueError(f'Invalid manifest run ID or condition: {run_id!r}, {condition!r}')
        if run_id in seen:
            raise ValueError(f'Duplicate manifest run ID: {run_id}')
        seen.add(run_id)
        task_id = run_id.removesuffix('-'+condition)
        path = (ROOT / job['task']).resolve()
        if frozen_tasks().get(task_id) != path:
            raise ValueError(f'{run_id}: task path does not match the frozen task index: {path}')
        task, _ = load_task(path)
        if task['id'] != task_id:
            raise ValueError(f'{path}: expected task ID {task_id}')
        model_run.condition_advice(task, condition)
    return jobs


def run(args):
    jobs = load_manifest(args.manifest)
    output = args.output.expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)
    with (output/'.runner.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError(f'Another evaluation is using {output}') from None
        cfg, profile = load_model(args.model)
        model_file = output/'model.json'
        if model_file.exists():
            previous = json.loads(model_file.read_text())
            if previous['model'] != cfg['model'] or previous['api_type'] != cfg['api_type']:
                raise ValueError(f'{output} contains results for another model')
        write_json(model_file, cfg)
        write_json(output/'manifest.json', {'runs': jobs})
        results = {j['run_id']: [outcome(p) for p in attempts(output, j['run_id'])] for j in jobs}
        report(output, results)
        environment = LocalEnvironment(Connection(args.connection))
        for job in jobs:
            run_id = job['run_id']
            saved = results[run_id]
            if any(a['valid'] for a in saved):
                continue
            pending = next((a for a in reversed(saved) if a['pending']), None)
            report(output, results, active=run_id)
            try:
                if pending:
                    path = pending['path']
                    grade_attempt(path)
                    pending.update(outcome(path))
                else:
                    path = output/'runs'/run_id
                    number = len(saved) + 1
                    while path.exists():
                        path = path.with_name(f'{run_id}-attempt-{number:03d}')
                        number += 1
                    print(f'Running {run_id}', flush=True)
                    try:
                        record = model_run.run(ROOT/job['task'], condition=job['condition'], slot=0,
                            run_dir=path, model_alias=profile['alias'],
                            profile=profile, environment=environment)
                    finally:
                        if path.exists():
                            saved.append(outcome(path))
                    if record.get('valid') is False:
                        raise RuntimeError(f"{run_id}: {record['invalid_reason']}")
            finally:
                report(output, results)
        summary = json.loads((output/'summary.json').read_text())
        print(f"{summary['valid']}/{len(jobs)} valid, {summary['success']} passed, "
              f"{summary['grading_pending']} pending grading. {output/'summary.json'}", flush=True)
        return 0 if summary['complete'] else 2
