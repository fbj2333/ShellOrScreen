"""Match missing window samples to saved action and event intervals."""
from datetime import datetime
import json
from pathlib import Path
import subprocess
import time


def epoch(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()


def saved_steps(folder):
    path = folder.parent / 'steps.jsonl'
    if path.exists():
        return [json.loads(line) for line in path.read_text().splitlines()]
    return json.loads((folder.parent / 'run.json').read_text()).get('steps', [])


def clock_bounds(folder, rows, steps):
    path = folder / 'window-clock.json'
    if path.exists():
        return json.loads(path.read_text())
    record = json.loads((folder.parent / 'run.json').read_text())
    if record.get('window_clock'):
        return record['window_clock']
    setup = json.loads((folder.parent / 'setup.json').read_text())
    clock = next(op['handles'] for op in setup['operations'] if op['primitive'] == 'system.set_clock')
    host_offset = time.time() - time.monotonic()
    clock_low = host_offset + clock['set_started_monotonic'] - epoch(clock['current_time'])
    clock_high = host_offset + clock['set_finished_monotonic'] - epoch(clock['current_time'])
    if 'wall_time' in rows[0]:
        row = rows[0]
        low = clock_low + row['wall_time'] - row['monotonic']
        high = clock_high + row['wall_time'] - row['monotonic']
        source = 'sample wall clock and saved preparation clock'
    else:
        metadata = json.loads((folder / 'recording-inputs.json').read_text())
        video = json.loads(subprocess.check_output([
            'ffprobe', '-v', 'error', '-show_entries',
            'format=duration:format_tags=creation_time', '-of', 'json',
            str(folder / metadata['video'])]))['format']
        end = epoch(video['tags']['creation_time']) + float(video['duration'])
        transitions = [(a, b) for a, b in zip(rows, rows[1:])
                       if a['recording'] and not b['recording']]
        if transitions:
            before, after = transitions[0]
            low = clock_low + end - after['monotonic']
            high = clock_high + end - before['monotonic']
            source = 'native video end and observed recording stop'
        else:
            last_step = max(epoch(s['ended_at']) for s in steps if s.get('ended_at'))
            low = last_step - .5 - rows[-1]['monotonic']
            high = clock_high + end - rows[-1]['monotonic']
            source = 'observer stop after model completion and before native video end'
    result = {'offset_min': low, 'offset_max': high, 'source': source}
    path.write_text(json.dumps(result, indent=2) + '\n')
    return result


def classify_gaps(folder, rows, gaps):
    folder = Path(folder)
    steps = saved_steps(folder)
    clock = clock_bounds(folder, rows, steps)
    activities = []
    for index, step in enumerate(steps):
        action = step.get('action')
        events = step.get('events') or []
        if not (action or events or step.get('user_message')):
            continue
        if step.get('kind') in ('rejected', 'refused', 'invalid') and not events:
            continue
        begin = epoch(step['started_at']) + float(step.get('inference_seconds') or 0)
        ended = step.get('ended_at') or steps[index + 1]['started_at']
        activities.append({'step': step['step'], 'action': (action or {}).get('action'),
                           'events': [event['id'] for event in events],
                           'start_min': begin, 'start_max': begin + 1,
                           'end_min': epoch(ended), 'end_max': epoch(ended) + 1})
    results = []
    for begin, end in gaps:
        bounds = {'start_min': begin + clock['offset_min'], 'start_max': begin + clock['offset_max'],
                  'end_min': end + clock['offset_min'], 'end_max': end + clock['offset_max']}
        overlapping = [a for a in activities
                       if bounds['end_min'] > a['start_max'] and bounds['start_max'] < a['end_min']]
        possible = [a for a in activities
                    if bounds['end_max'] > a['start_min'] and bounds['start_min'] < a['end_max']]
        if possible and not overlapping:
            raise RuntimeError('Saved clock bounds cannot resolve window gap/action overlap: '
                               + json.dumps({'gap': bounds, 'activities': possible}))
        results.append({'seconds': round(end - begin, 3), 'bounds': bounds,
                        'activities': overlapping, 'idle': not overlapping})
    (folder / 'window-gap-activity.json').write_text(json.dumps(results, indent=2) + '\n')
    return results
