"""CSV JSON-metadata expansion primitives, queries, and comparator (K33)."""
from __future__ import annotations

import csv
from decimal import Decimal, InvalidOperation
import io
import json
import shlex

from ..comparisons import COMPARATORS
from ..types import PrimitiveDefinition, QueryDefinition

BASE = ['event_id', 'occurred_at', 'user_id', 'event']
KEYS = ['campaign', 'coupon', 'method', 'plan', 'reason', 'referrer']


def _query(name: str, **args):
    return {"type": "query", "name": name, "args": args}


def _inline(source: str, *args: str) -> str:
    return shlex.join(['python3', '-c', source, *args])


_READ_CSV = r'''import csv,json,pathlib,sys
path=pathlib.Path(sys.argv[1]);result=None
if path.is_file():
 with path.open(newline='',encoding='utf-8-sig') as f:result=list(csv.reader(f))
print(json.dumps(result))'''


def output_state(context, args):
    from .document_operation_primitives import csv_workbook_state
    done = context.backend.setup_shell(_inline(_READ_CSV, args['output']))
    if done['returncode']:
        raise RuntimeError(done.get('stderr') or done.get('stdout'))
    saved = context.backend.setup_shell(_inline(_READ_CSV, args['source']))
    if saved['returncode']:
        raise RuntimeError(saved.get('stderr') or saved.get('stdout'))
    return {'output': json.loads(done['stdout']), 'source_disk': json.loads(saved['stdout']),
            'source': csv_workbook_state(context, {'path': args['source']})}


def _same_cell(actual, wanted):
    if wanted is None:
        return actual in ('', 'null', 'None')
    if isinstance(wanted, bool):
        return str(actual).casefold() == str(wanted).casefold()
    if isinstance(wanted, (int, float)):
        try:
            return Decimal(str(actual)) == Decimal(str(wanted))
        except InvalidOperation:
            return False
    return str(actual) == str(wanted)


def compare_flat(actual, expected, **_):
    table = actual.get('output') if isinstance(actual, dict) else None
    issues = []
    if not table:
        issues.append('output CSV is absent or unreadable')
    else:
        headers, rows = table[0], table[1:]
        canonical = [h[5:] if h.startswith(('meta.', 'meta_')) else h for h in headers]
        wanted_headers = BASE + KEYS
        columns_ok = all(canonical.count(name) == 1 for name in wanted_headers)
        if not columns_ok:
            issues.append('output columns do not represent each source/JSON field once')
        else:
            positions = [canonical.index(name) for name in wanted_headers]
            found = {}
            for row in rows:
                if len(row) != len(headers):
                    issues.append('an output row has the wrong width'); break
                key = row[positions[0]]
                if key in found:
                    issues.append('duplicate event'); break
                found[key] = [row[p] for p in positions]
            wanted = expected['rows']
            if len(rows) != len(wanted) or set(found) != {str(r[0]) for r in wanted}:
                issues.append('event set differs')
            else:
                bad = [r[0] for r in wanted if not all(
                    _same_cell(a, b) for a, b in zip(found[str(r[0])], r))]
                if bad:
                    issues.append({'incorrect_events': bad[:12]})
    state = actual.get('source') if isinstance(actual, dict) else None
    source_table = [['event_id', 'occurred_at', 'user_id', 'event', 'meta'], *expected['source_rows']]
    if isinstance(state, dict) and state.get('found') is False:
        if actual.get('source_disk') != source_table:
            issues.append('closing the source lost its current content')
    elif not isinstance(state, dict) or state.get('path') != expected['source']:
        issues.append('the current source document was redirected')
    else:
        cells = state.get('current_cells') or {}
        sheet = (state.get('sheet_names') or [''])[0]
        current = []
        for index in range(len(expected['source_rows']) + 1):
            current.append([cells.get(f'{sheet}.{chr(65+c)}{index+1}', {}).get('text', '')
                            for c in range(5)])
        if current != source_table:
            issues.append('the current source content changed')
    return {'pass': not issues, 'difference': issues or None}


COMPARATORS['calc.flat_csv_semantics'] = compare_flat


def query_definitions():
    from .calc_chart_primitives import query_definitions as chart_queries
    return [QueryDefinition('calc.flat_csv_output', output_state), *chart_queries()]


def expand_current_meta(context, args):
    from .document_operation_primitives import csv_workbook_state
    state = csv_workbook_state(context, {'path': args['source']})
    sheet = state['sheet_names'][0]
    cells = state['current_cells']
    count = max(int(key.rsplit('.', 1)[-1][1:]) for key in cells)
    rows = [[cells.get(f'{sheet}.{chr(65+c)}{r}', {}).get('text', '') for c in range(5)]
            for r in range(2, count + 1)]
    output_rows = [[*row[:4], *[json.loads(row[4]).get(k) for k in KEYS]] for row in rows]
    stream = io.StringIO()
    writer = csv.writer(stream)
    writer.writerow(BASE + KEYS)
    writer.writerows(output_rows)
    context.backend.install_file(args['output'], stream.getvalue().encode(), mode=0o640)
    return {'source': args['source'], 'output': args['output'], 'source_rows': rows, 'rows': output_rows}


def primitive_definitions():
    return [PrimitiveDefinition(
        'calc.expand_current_meta', expand_current_meta,
        lambda c, a, h: _query('calc.flat_csv_output', source=h['source'], output=h['output']),
        lambda c, a, h: {'expected': h, 'comparator': 'calc.flat_csv_semantics', 'options': {}},
        lambda c, a, h: [{'resource': {'kind': 'file', 'path': h['output']}, 'fields': ['*']}])]
