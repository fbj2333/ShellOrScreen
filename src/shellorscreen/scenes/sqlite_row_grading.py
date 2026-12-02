"""K10 row binding for DB Browser's actual result cells."""
from __future__ import annotations


def sqlite_connection_row(actual, expected, **_):
    cells = actual.get('table_cells') if isinstance(actual, dict) else None
    temporary = actual.get('temporary_objects') if isinstance(actual, dict) else None
    required = expected.get('cells') if isinstance(expected, dict) else None
    scope = expected.get('scope') if isinstance(expected, dict) else None
    cells = [str(value).strip() for value in cells] if isinstance(cells, list) else []
    wanted = [str(value).strip() for value in required] if isinstance(required, list) else []
    same_row = bool(wanted) and any(cells[start:start+len(wanted)] == wanted
                                   for start in range(len(cells)-len(wanted)+1))
    # The existing reference SQL returns one labelled, pipe-separated result cell.
    scopes = {'TEMP working copy': 'temp', 'MAIN working copy': 'main'}
    probe_rows = [value.split('|', 3) for value in cells if value.split('|', 1)[0] in scopes]
    probe_ok = any(scopes[row[0]] == scope and row[1:] == wanted for row in probe_rows)
    scope_ok = scope != 'temp' or 'temp.projects' in (temporary or [])
    passed = scope_ok and (same_row or probe_ok)
    return {'pass': passed, 'difference': None if passed else {
        'required_cells': required, 'table_cells': cells,
        'required_scope': scope, 'temporary_objects': temporary,
        'same_row': same_row, 'reference_probe_match': probe_ok}}
