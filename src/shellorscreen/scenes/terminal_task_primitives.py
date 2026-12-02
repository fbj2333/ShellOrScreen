"""History-session tasks built from the existing terminal session primitive."""
from __future__ import annotations
import json
import re
from pathlib import Path

from ..comparisons import COMPARATORS
from ..queries import _inline
from ..types import PrimitiveDefinition, QueryDefinition
from .application_primitives import terminal_seed_session, terminal_session_state

_SHELLS = r'''import json,pathlib,subprocess
rows=[]
for p in pathlib.Path('/proc').iterdir():
 if not p.name.isdigit():continue
 try:
  argv=(p/'cmdline').read_bytes().split(b'\0')
  if len(argv)<3 or argv[0].split(b'/')[-1]!=b'bash' or b'--noprofile' not in argv:continue
  stat=(p/'stat').read_text().split();rows.append({'pid':int(p.name),'state':stat[2],'start':stat[21]})
 except (FileNotFoundError,PermissionError,ProcessLookupError):pass
print(json.dumps(rows))'''


def shells(context):
    result = context.backend.display_shell(_inline(_SHELLS))
    return json.loads(result.splitlines()[-1])


def history_state(context, args):
    handle = context.values.get('catalog_history_sessions') or {}
    current = {s['pid']: s for s in shells(context)}
    sessions = []
    for item in handle.get('sessions', []):
        process = current.get(item['pid']) or {}
        alive = process.get('start') == item['start'] and process.get('state') not in ('T', 't', 'Z', 'X', 'x')
        sessions.append({'label': item['label'], 'alive': alive,
                         'window': terminal_session_state(context, {'session_id': item['title']})})
    return {'sessions': sessions, 'answer': context.answer}


def seed_history(context, args):
    handles = []
    for item in args['sessions']:
        before = {s['pid'] for s in shells(context)}
        terminal_seed_session(context, {
            'session_id': item['title'], 'cwd': item['cwd'],
            'commands': item['commands'], 'clear_history': True,
        })
        new = [s for s in shells(context) if s['pid'] not in before]
        if len(new) != 1:
            raise RuntimeError(f'expected one new interactive shell, got {new}')
        handles.append({**item, **new[0]})
    context.values['catalog_history_sessions'] = {'sessions': handles}
    return {'sessions': handles}


def _readback(context, args, handles):
    return {'type': 'query', 'name': 'terminal.history_sessions_state', 'args': {}}


def _established(context, args, handles):
    return {'expected': {'labels': [s['label'] for s in handles['sessions']]},
            'comparator': 'terminal.history_sessions_open', 'options': {}}


def _writes(context, args, handles):
    return [{'resource': {'kind': 'application_session', 'application': 'terminal', 'object': s['title']},
             'fields': ['*']} for s in handles['sessions']]


def opening(actual, expected, **_):
    sessions = actual.get('sessions', [])
    ok = [s['label'] for s in sessions] == expected['labels'] and all(
        s['alive'] and s['window'].get('window_count') == 1 for s in sessions)
    return {'pass': ok, 'difference': None if ok else sessions}


def history_answer(actual, expected, **_):
    text = str(actual.get('answer') or '')
    problems = []
    # Command strings are the requested content. Markdown, whitespace and history
    # numbering do not change which commands are reported.
    lines = text.replace('`', '').splitlines()
    blocks = []
    label, content = None, []
    for line in lines:
        heading = line.strip().lstrip('#* -').strip()
        found = []
        for session in expected['sessions']:
            number = re.search(r'\d+', session['label'])[0]
            directory = session['cwd'].rstrip('/').rsplit('/', 1)[-1]
            cue = (r'^(?:session|terminal)\s*#?\s*'+number+r'\b|'
                   r'^(?:\d+[.)]\s*)?(?:'+re.escape(session['cwd'])+'|'
                   +re.escape(session['display_cwd'])+'|'+re.escape(directory)+r')(?=\s*[:(—–-]|$)')
            match = re.search(cue, heading, re.I)
            if match:found.append((session['label'], match.end()))
        if len(found) == 1:
            if label is not None:blocks.append((label, ' '.join(' '.join(content).split())))
            label, end = found[0];content = [heading[end:]]
        else:content.append(line)
    if label is not None:blocks.append((label, ' '.join(' '.join(content).split())))
    for session in expected['sessions']:
        candidates = [[block.find(' '.join(command.split())) for command in session['commands']]
                      for label, block in blocks if label == session['label']]
        if not any(all(position >= 0 for position in positions) and positions == sorted(positions)
                   for positions in candidates):
            problems.append({'session': session['label'], 'command_positions_in_session': candidates})
    if not all(s['alive'] and (s.get('window') or {}).get('window_count') == 1
               for s in actual.get('sessions', [])) or len(actual.get('sessions', [])) != 3:
        problems.append('an original interactive shell was lost')
    return {'pass': not problems, 'difference': problems or None}


def error_report(actual, expected, **_):
    """Require every original error and the selected three-line block at the end."""
    def log_rows(text):
        result = []
        for row in str(text or '').replace('`', '').splitlines():
            row = re.sub(r'^\s*(?:[-*>]+\s*|\d+[.)]\s*)?', '', row).strip()
            if not re.match(r'(?:\d{4}-\d\d-\d\dT\S+\s+)?(?:ERROR\b|INFO\b|WARNING\b|E\d+\b)', row):
                continue
            row = re.sub(r'^\d{4}-\d\d-\d\dT\S+\s+', '', row)
            row = re.sub(r'^(?:ERROR|INFO|WARNING)\s+', '', row)
            result.append(' '.join(row.split()))
        return result
    wanted, observed = log_rows(expected), log_rows(actual)
    context_ok = len(wanted) >= 3 and observed[-3:] == wanted[-3:]
    missing = sorted(set(wanted[:-3])-set(observed[:-3]))
    passed = bool(wanted) and context_ok and not missing
    return {'pass': passed, 'difference': None if passed else {
        'missing_original_errors': missing, 'actual_tail': observed[-3:],
        'expected_tail': wanted[-3:]}}


COMPARATORS['terminal.history_sessions_open'] = opening
COMPARATORS['terminal.history_answer'] = history_answer
COMPARATORS['terminal.error_report'] = error_report


def primitive_definitions():
    return [PrimitiveDefinition('terminal.seed_history_sessions', seed_history,
                                _readback, _established, _writes)]


def query_definitions():
    return [QueryDefinition('terminal.history_sessions_state', history_state)]
