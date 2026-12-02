"""Summarize the first valid local attempt for each manifest run."""
from collections import Counter
import json

from shellorscreen.scenes.saved_grading import write_json


def attempts(output, run_id):
    root = output/'runs'/run_id
    paths = [root, *sorted(root.parent.glob(run_id+'-attempt-*'))]
    return [p for p in paths if p.is_dir()]


def outcome(path):
    record = path/'run.json'
    raw = json.loads(record.read_bytes()) if record.exists() else {}
    pending = raw.get('stage') == 'grade' or raw.get('grading_status') == 'pending'
    if raw.get('stage') == 'extract_terminal' and not raw.get('invalid_reason'):
        pending = any((path/name).is_file() for name in ('terminal-state.json', 'grading-pending.json'))
    return dict(path=path, valid=raw.get('valid') is True, success=raw.get('success'),
                pending=pending and not raw.get('measurement_invalidated'),
                reason=raw.get('invalid_reason') or raw.get('grading_error') or 'Interrupted before completion')


def report(output, results, active=None):
    rows = []
    invalid = Counter()
    pending = 0
    for run_id, attempts_for_run in results.items():
        invalid.update(a['reason'] for a in attempts_for_run if not a['valid'] and not a['pending'])
        selected = next((a for a in attempts_for_run if a['valid']), None)
        if selected:
            rows.append((run_id, 'passed' if selected['success'] else 'failed', selected['path']))
        elif any(a['pending'] for a in attempts_for_run):
            pending += 1
            saved = next(a for a in attempts_for_run if a['pending'])
            rows.append((run_id, 'grading pending', saved['path']))
        elif attempts_for_run:
            rows.append((run_id, 'invalid', attempts_for_run[-1]['path']))
    counts = Counter(status for _, status, _ in rows)
    valid = counts['passed'] + counts['failed']
    summary = dict(requested=len(results), valid=valid, success=counts['passed'], failure=counts['failed'],
                   invalid_attempts=sum(invalid.values()), invalid_by_reason=dict(invalid),
                   grading_pending=pending, active_run=active, complete=valid == len(results))
    write_json(output/'summary.json', summary)
    lines = ['# ShellOrScreen evaluation', '', f"{valid}/{len(results)} valid runs, {counts['passed']} passed.", '']
    for run_id, status, path in rows:
        lines.append(f"- [{run_id}]({(path/'run.json').relative_to(output).as_posix()}) — {status}")
    (output/'report.md').write_text('\n'.join(lines)+'\n')
    return summary
