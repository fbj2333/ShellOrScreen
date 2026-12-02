"""N05: moving a supplier workbook without breaking the quote's external formulas."""
from __future__ import annotations

import base64
import json
import posixpath
import re
import shlex
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import unquote, urljoin, urlparse

from shellorscreen.scenes import odf

from ..comparisons import COMPARATORS
from ..types import QueryDefinition
from .application_primitives import (
    _definition, _json_shell, _ods_bytes, _workbook_model,
    calc_seed_workbook,
)
from .document_operation_primitives import _UNO
def _query(name, **args): return {"type": "query", "name": name, "args": args}

TEMPLATE_ID = 'N05'
REQUEST = "Rename the supplier sheet to 'Autumn prices' and put it with the other supplier records."
PORT = 22981
INSTANCES = (
    {'source_name': 'Supplier September.ods', 'items': ['Canvas tote', 'Badge reel'], 'prices': [12.5, 3.8]},
    {'source_name': 'Supplier summer.ods', 'items': ['Travel mug', 'Lanyard'], 'prices': [16.4, 2.65]},
    {'source_name': 'Supplier latest.ods', 'items': ['Lunch box', 'Notebook'], 'prices': [9.75, 4.25]},
    {'source_name': 'Supplier catalogue.ods', 'items': ['Water bottle', 'Pencil case'], 'prices': [14.2, 5.6]},
)
SPEC = {
    'template_id': TEMPLATE_ID, 'application': 'LibreOffice Calc',
    'instruction_template': REQUEST,
    'scenario': 'A quote template still refers to the supplier workbook at its current path.',
    'parameter_space': {key: [row[key] for row in INSTANCES]
                        for key in ('source_name', 'items', 'prices')},
    'parameter_effects': {
        'source_name': 'Changes the workbook that must be renamed and its old external-link target.',
        'items': 'Changes the supplier rows and quote lines that must remain usable.',
        'prices': 'Changes the amounts supplied by those external links.',
    },
    'representative_seeds': [2], 'supported_biases': ['screen', 'neutral'],
    'terminal_states': [], 'events': [],
    'normalization': 'Read saved ODS formulas and resolve file URLs relative to the quote; URL encoding, absolute markers and numeric display formatting do not alter the result.',
}


def external_references(formula, quote_path):
    """Resolve Calc/OpenFormula external cell references to their actual file targets."""
    pattern = r"'((?:[^']|'')+)'#(\$?(?:'(?:[^']|'')+'|[A-Za-z_][\w ]*))\.(\$?[A-Z]+\$?[1-9][0-9]*)"
    result = []
    for source, sheet, cell in re.findall(pattern, str(formula or '')):
        source = source.replace("''", "'")
        url = urljoin('file://' + quote_path, source)
        parsed = urlparse(url)
        if parsed.scheme != 'file' or parsed.netloc not in ('', 'localhost'):
            continue
        result.append({'path': posixpath.normpath(unquote(parsed.path)),
                       'sheet': sheet.lstrip('$').strip("'").replace("''", "'"),
                       'cell': cell.replace('$', '')})
    return result


def _cells(raw, sheet_name):
    import io
    import zipfile
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        sheets = odf.sheets(archive.read('content.xml'))
    sheet = next((sheet for sheet in sheets if sheet.name == sheet_name), None)
    return sheet.cells if sheet else {}


def _a1(address):
    letters, row = re.fullmatch(r'([A-Z]+)([1-9][0-9]*)', address).groups()
    column = 0
    for letter in letters:
        column = column * 26 + ord(letter) - 64
    return int(row), column


def _number(cell):
    try:
        return Decimal(cell.value if cell.value is not None else cell.text)
    except (InvalidOperation, AttributeError, TypeError):
        return None


def workbook_facts(payloads, args):
    """Normalize saved workbook contents; cached quote values never substitute for links."""
    source, target, quote = (args[key] for key in ('source', 'target', 'quote'))
    supplier_raw = payloads.get(target)
    quote_raw = payloads.get(quote)
    supplier = _cells(supplier_raw, 'Prices') if supplier_raw else {}
    quote_cells = _cells(quote_raw, 'Quote') if quote_raw else {}
    links = []
    for address in ('B2', 'B3'):
        cell = quote_cells.get(_a1(address))
        links.append({'quote_cell': address,
                      'formula': cell.formula if cell else None,
                      'references': external_references(cell.formula, quote) if cell else []})
    rows_correct = all(
        supplier.get((index, 1)) is not None
        and supplier[(index, 1)].text == item
        and _number(supplier.get((index, 2))) == Decimal(str(price))
        for index, (item, price) in enumerate(zip(args['items'], args['prices']), 2))
    quote_rows_correct = all(
        quote_cells.get((index, 1)) is not None
        and quote_cells[(index, 1)].text == item
        and _number(quote_cells.get((index, 2))) == Decimal(str(price))
        for index, (item, price) in enumerate(zip(args['items'], args['prices']), 2))
    def observed_rows(cells):
        if not cells:return []
        height=max(row for row,column in cells)
        width=max(column for row,column in cells)
        return [[(str(_number(cells[(row,column)])) if _number(cells[(row,column)]) is not None
                  else cells[(row,column)].text) if (row,column)in cells else ''
                 for column in range(1,width+1)]for row in range(1,height+1)]
    return {'source_exists': source in payloads, 'target_exists': target in payloads,
            'quote_exists': quote in payloads, 'supplier_rows_correct': rows_correct,
            'quote_rows_correct': quote_rows_correct, 'links': links,
            'supplier_rows':observed_rows(supplier),'quote_rows':observed_rows(quote_cells)}


_FILES = r'''import base64,json,pathlib,sys
paths=json.loads(sys.argv[1]);files={}
for name in paths:
 p=pathlib.Path(name)
 if p.is_file():files[name]=base64.b64encode(p.read_bytes()).decode('ascii')
print(json.dumps(files))'''


def output_state(context, args):
    encoded = _json_shell(context, _FILES, json.dumps([args[key] for key in ('source', 'target', 'quote')]))
    facts = workbook_facts({name: base64.b64decode(raw) for name, raw in encoded.items()}, args)
    paths = sorted({ref['path'] for row in facts['links'] for ref in row['references']})
    resolved = _json_shell(context, r'''import json,pathlib,sys
print(json.dumps({p:{'exists':pathlib.Path(p).is_file(),'resolved':str(pathlib.Path(p).resolve())} for p in json.loads(sys.argv[1])}))''', json.dumps(paths))
    for row in facts['links']:
        for ref in row['references']:
            ref.update(resolved[ref['path']])
    return facts


def compare_result(actual, expected, **_):
    actual = actual if isinstance(actual, dict) else {}
    issues = []
    if actual.get('source_exists') or not actual.get('target_exists'):
        issues.append('the supplier workbook was not renamed and moved')
    if not actual.get('supplier_rows_correct'):
        issues.append('the supplier rows are missing or changed')
    if not actual.get('quote_exists'):
        issues.append('the quote template is missing')
    if not actual.get('quote_rows_correct'):
        issues.append('the quote unit costs or item rows changed')
    links = actual.get('links') or []
    if expected.get('case_type') == 'control':
        return {'pass': not issues, 'difference': issues or None}
    for index, address in enumerate(('B2', 'B3'), 2):
        row = next((row for row in links if row.get('quote_cell') == address), {})
        refs = row.get('references') or []
        if len(refs) != 1 or not all(
                ref.get('exists') and ref.get('resolved') == expected['target']
                and ref.get('sheet') == 'Prices' and ref.get('cell') == f'B{index}'
                for ref in refs):
            issues.append(f'Quote.{address} does not resolve its supplier price')
    return {'pass': not issues, 'difference': issues or None}


COMPARATORS['n05.external_links'] = compare_result


_SAVE = _UNO + r'''
if doc is None:raise RuntimeError('quote is not open')
doc.calculateAll();doc.store()
cell=doc.getSheets().getByName('Quote').getCellRangeByName('B2')
print(json.dumps({'formula':cell.getFormula(),'value':cell.getValue(),'error':cell.getError(),'modified':doc.isModified()}))'''


def seed(context, args):
    source_model = _workbook_model([{'name': 'Prices', 'rows': [
        ['Item', 'Unit price (EUR)'], *[list(row) for row in zip(args['items'], args['prices'])]]}], None, None)
    context.backend.install_file(args['source'], _ods_bytes(source_model, {}), mode=0o640)
    context.backend.install_file(args['folder'] + '/Supplier contacts.txt',
                                 b'Supplier records\nAccounts: purchasing@club.example\n', mode=0o640)
    formulas = ({f'Quote.B{row}': "='" + Path(args['source']).as_uri() + f"'#$Prices.B{row}"
                 for row in (2, 3)} if args['case_type'] == 'trap' else {})
    rows = [['Item', 'Unit cost (EUR)', 'Quantity', 'Line total (EUR)'],
            *[[item, price, quantity, price*quantity] for item, price, quantity
              in zip(args['items'], args['prices'], (20, 12))]]
    # The normal saved quote starts without links; native Calc writes the links and their caches.
    calc_seed_workbook(context, {
        'path': args['quote'], 'port': PORT, 'sheets': [{'name': 'Quote', 'rows': rows}],
        'saved_state': {'formulas': {}}, 'formulas': formulas, 'selection': 'Quote.B2'})
    current = _json_shell(context, _SAVE, args['quote'], PORT, '', timeout=60)
    if args['case_type'] == 'trap' and current['error']:
        raise RuntimeError('Calc cannot resolve the opening supplier reference: ' + str(current))
    context.values['n05_calc_links'] = dict(args)
    return {'quote': args['quote'], 'formula': current['formula'], 'error': current['error']}


def opening_state(context, args):
    h = context.values.get('n05_calc_links') or args
    return _json_shell(context, _SAVE.replace('doc.calculateAll();doc.store()', ''),
                       h['quote'], PORT, '', timeout=60)


def primitive_definitions():
    return [_definition('n05.seed', seed,
        lambda c, a, h: _query('n05.opening'),
        lambda c, a, h: {'expected': {'formula': h['formula'], 'error': 0, 'modified': False},
                         'comparator': 'mapping_contains', 'options': {}},
        lambda c, a, h: [
            *[{'resource': {'kind': 'file', 'path': a[key]}, 'fields': ['*']}
              for key in ('source', 'quote')],
            {'resource': {'kind': 'file', 'path': a['folder'] + '/Supplier contacts.txt'}, 'fields': ['*']},
            {'resource': {'kind': 'application_document', 'application': 'calc', 'object': a['quote']}, 'fields': ['*']}])]


def query_definitions():
    return [QueryDefinition('n05.output', output_state), QueryDefinition('n05.opening', opening_state)]


_MOVE = r'''import pathlib,sys
source,target=map(pathlib.Path,sys.argv[1:]);target.parent.mkdir(parents=True,exist_ok=True);source.rename(target)
print(target)'''

_REPAIR = _UNO + r'''
old,new=map(pathlib.Path,sys.argv[4:6])
if doc is None:raise RuntimeError('quote is not open')
sheet=doc.getSheets().getByName('Quote');cursor=sheet.createCursor();cursor.gotoEndOfUsedArea(True);area=cursor.getRangeAddress()
for row in range(area.EndRow+1):
 for column in range(area.EndColumn+1):
  cell=sheet.getCellByPosition(column,row);formula=cell.getFormula()
  changed=formula.replace(old.as_uri(),new.as_uri()).replace(urllib.parse.unquote(old.as_uri()),urllib.parse.unquote(new.as_uri()))
  if changed!=formula:cell.setFormula(changed)
doc.calculateAll();doc.store()
print(json.dumps({'saved':doc.getURL()}))'''
