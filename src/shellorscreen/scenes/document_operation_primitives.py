"""Live Office documents and semantic outputs used by K02 operations."""
from __future__ import annotations

import base64
import copy
import csv
import email
import email.policy
import io
import json
import re
import shlex
import time
import urllib.parse
import zipfile
from pathlib import Path
from typing import Any

from ..types import QueryDefinition
from .application_primitives import (
    _CALC_APPLY, _CALC_SELECTION, _CALC_STATE, _definition, _json_shell, _query, _shell,
)


def csv_text(columns, rows):
    stream = io.StringIO(newline='')
    writer = csv.writer(stream, lineterminator='\n')
    writer.writerow(columns)
    writer.writerows(rows)
    return stream.getvalue()


def _column(index):
    result = ''
    index += 1
    while index:
        index, digit = divmod(index - 1, 26)
        result = chr(65 + digit) + result
    return result


def seed_csv_workbook(context, args):
    """Open a real CSV in Calc and apply native, unsaved cell edits.

    Public arguments: path, columns, rows, current_rows (optional), port.
    current_changes may instead map A1 addresses to ordinary cell values.
    """
    path = str(args['path'])
    port = int(args.get('port', 22981))
    raw = csv_text(args['columns'], args['rows']).encode('utf-8')
    context.backend.install_file(path, raw, mode=0o640)
    context.backend.open_application(
        ['libreoffice', '--norestore', '--calc',
         '--infilter=Text - txt - csv (StarCalc):44,34,76,1,,0,false,false', path],
        contains=['libreoffice', Path(path).name], timeout=120)
    _shell(context, 'nohup libreoffice --headless --nodefault ' + shlex.quote(
        f'--accept=socket,host=127.0.0.1,port={port};urp;StarOffice.ServiceManager')
        + ' </dev/null >/dev/null 2>&1 &')
    # The filename supplies Calc's sheet name. Read it rather than guessing.
    state = _json_shell(context, _CSV_BULK_STATE, path, port, '', timeout=60)
    sheet = state['sheet_names'][0]
    changes = {}
    if 'current_rows' in args:
        old, new = args['rows'], args['current_rows']
        for row_index in range(max(len(old), len(new))):
            for col_index in range(len(args['columns'])):
                before = old[row_index][col_index] if row_index < len(old) else ''
                after = new[row_index][col_index] if row_index < len(new) else ''
                if str(before) != str(after):
                    changes[f'{sheet}.{_column(col_index)}{row_index + 2}'] = {
                        'text': str(after), 'value': None, 'formula': ''}
    for address, value in (args.get('current_changes') or {}).items():
        reference = address if '.' in address else sheet + '.' + address
        changes[reference] = {'text': str(value), 'value': None, 'formula': ''}
    if changes:
        _json_shell(context, _CALC_APPLY, path, port, json.dumps(changes),
                    args.get('selection', sheet + '.A1'), timeout=60)
    state = _json_shell(context, _CSV_BULK_STATE, path, port, '', timeout=60)
    identity = _json_shell(context, _DOCUMENT_STATE, path, port, '', timeout=60)
    intended = [[str(value) for value in args['columns']],
                *[[str(value) for value in row] for row in args.get('current_rows', args['rows'])]]
    for address, value in (args.get('current_changes') or {}).items():
        name = address.rsplit('.', 1)[-1]
        column_name, row_name = re.match(r'([A-Z]+)(\d+)$', name).groups()
        column_number = 0
        for character in column_name:
            column_number = column_number*26 + ord(character)-64
        intended[int(row_name)-1][column_number-1] = str(value)
    handles = {'path': path, 'port': port, 'sheet_names': state['sheet_names'],
               'opening_state': {'found': True, 'open': True, 'path': path,
                                 'modified': bool(changes), 'sheets': {sheet: intended}},
               'runtime_uid': identity['runtime_uid']}
    context.values['catalog_calc'] = copy.deepcopy(handles)
    context.values.setdefault('catalog_csv_workbooks', {})[path] = copy.deepcopy(handles)
    return handles


def csv_workbook_state(context, args):
    handles = ((context.values.get('catalog_csv_workbooks') or {}).get(args.get('path'))
               or context.values.get('catalog_calc') or {})
    if not handles:
        return None
    live = _json_shell(context, _DOCUMENT_STATE, handles['path'], handles['port'],
                       handles.get('runtime_uid', ''), timeout=60)
    if live.get('found') and live.get('path') == handles['path']:
        return _json_shell(context, _CSV_BULK_STATE, handles['path'], handles['port'],
                           handles.get('runtime_uid', ''), timeout=60)
    return {'found': bool(live.get('found')), 'open': bool(live.get('found')),
            'path': live.get('path'), 'original_path': handles['path'],
            'modified': live.get('modified'), 'sheet_names': list((live.get('sheets') or {})),
            'sheets': live.get('sheets'), 'current_cells': {}, 'cell_inputs': {}}


_UNO = r'''import json,pathlib,sys,time,urllib.parse
import uno
path=pathlib.Path(sys.argv[1]).resolve();port=int(sys.argv[2]);uid=sys.argv[3]
local=uno.getComponentContext();resolver=local.ServiceManager.createInstanceWithContext('com.sun.star.bridge.UnoUrlResolver',local)
for attempt in range(120):
 try:ctx=resolver.resolve(f'uno:socket,host=127.0.0.1,port={port};urp;StarOffice.ComponentContext');break
 except Exception:
  if attempt==119:raise
  time.sleep(.1)
desktop=ctx.ServiceManager.createInstanceWithContext('com.sun.star.frame.Desktop',ctx)
items=desktop.getComponents().createEnumeration();doc=None
while items.hasMoreElements():
 item=items.nextElement()
 if not hasattr(item,'getURL'):continue
 opened=pathlib.Path(urllib.parse.unquote(urllib.parse.urlparse(item.getURL()).path)).resolve() if item.getURL() else None
 if (uid and str(getattr(item,'RuntimeUID',''))==uid) or (not uid and opened==path):doc=item;break
'''

_UNO_READ = _UNO.replace('import json,pathlib,sys,time,urllib.parse',
    'import json,pathlib,sys,time,urllib.parse,subprocess').replace(
    " except Exception:\n  if attempt==119:raise", """ except Exception:
  processes=subprocess.run(['pgrep','-u','user','-x','soffice.bin'],capture_output=True,text=True)
  if processes.returncode not in (0,1):raise RuntimeError(processes.stderr)
  if not processes.stdout.strip():
   print(json.dumps({'found':False,'open':False,'path':None,'lifecycle':'application_exited'}));raise SystemExit()
  if attempt==119:raise RuntimeError('Office listener is unreachable while the application process is running')""")

_DOCUMENT_STATE = _UNO_READ + r'''
def notes(page):
 values=[];shapes=page.getNotesPage()
 for i in range(shapes.getCount()):
  shape=shapes.getByIndex(i)
  if shape.getShapeType()=='com.sun.star.presentation.NotesShape':values.append(shape.getString())
 return '\n'.join(value for value in values if value.strip())
def slide(page):
 values=[];heading=''
 for i in range(page.getCount()):
  shape=page.getByIndex(i)
  if not hasattr(shape,'getString'):continue
  text=shape.getString()
  if shape.getShapeType()=='com.sun.star.presentation.TitleTextShape' or shape.Name=='Title':heading=text
  if text.strip():values.append(text)
 return {'title':heading or (values[0] if values else ''),'texts':values,'notes':notes(page)}
if doc is None:print(json.dumps({'found':False,'path':None}));raise SystemExit()
result={'found':True,'path':urllib.parse.unquote(urllib.parse.urlparse(doc.getURL()).path),
        'runtime_uid':str(doc.RuntimeUID),'modified':bool(doc.isModified())}
if doc.supportsService('com.sun.star.text.TextDocument'):
 result['text']=doc.getText().getString();result['links']=[]
 paragraphs=doc.getText().createEnumeration()
 while paragraphs.hasMoreElements():
  paragraph=paragraphs.nextElement()
  if not hasattr(paragraph,'createEnumeration'):continue
  portions=paragraph.createEnumeration()
  while portions.hasMoreElements():
   portion=portions.nextElement()
   if hasattr(portion,'HyperLinkURL') and portion.HyperLinkURL:result['links'].append({'text':portion.getString(),'target':portion.HyperLinkURL})
elif doc.supportsService('com.sun.star.presentation.PresentationDocument'):
 pages=doc.getDrawPages();result['slides']=[slide(pages.getByIndex(i)) for i in range(pages.getCount())]
elif doc.supportsService('com.sun.star.sheet.SpreadsheetDocument'):
 sheets=doc.getSheets();result['sheets']={}
 for name in sheets.getElementNames():
  sheet=sheets.getByName(name);cursor=sheet.createCursor();cursor.gotoEndOfUsedArea(True);a=cursor.getRangeAddress()
  values=sheet.getCellRangeByPosition(0,0,a.EndColumn,a.EndRow).getDataArray();date_columns=set()
  for column in range(a.EndColumn+1):
   sample=next((i for i,row in enumerate(values) if isinstance(row[column],(int,float))),None)
   if sample is not None:
    key=sheet.getCellByPosition(column,sample).NumberFormat
    if int(doc.getNumberFormats().getByKey(key).Type)&6:date_columns.add(column)
  result['sheets'][name]=[[sheet.getCellByPosition(c,r).getString() if c in date_columns and isinstance(value,(float,int)) else format(value,'.15g') if isinstance(value,(float,int)) else str(value) for c,value in enumerate(row)] for r,row in enumerate(values)]
print(json.dumps(result,ensure_ascii=False))'''

_CSV_BULK_STATE = _CALC_SELECTION + _UNO_READ + r'''
import hashlib
if doc is None:print(json.dumps({'found':False,'open':False,'path':None}));raise SystemExit()
names=list(doc.getSheets().getElementNames());cells={};inputs={};sheets={}
def a1(column,row):
 out='';column+=1
 while column:column,rem=divmod(column-1,26);out=chr(65+rem)+out
 return out+str(row+1)
for name in names:
 sheet=doc.getSheets().getByName(name);cursor=sheet.createCursor();cursor.gotoEndOfUsedArea(True);a=cursor.getRangeAddress()
 values=sheet.getCellRangeByPosition(0,0,a.EndColumn,a.EndRow).getDataArray();sheets[name]=[];date_columns=set()
 for column in range(a.EndColumn+1):
  sample=next((i for i,row in enumerate(values) if isinstance(row[column],(int,float))),None)
  if sample is not None:
   key=sheet.getCellByPosition(column,sample).NumberFormat
   if int(doc.getNumberFormats().getByKey(key).Type)&6:date_columns.add(column)
 for row_index,row in enumerate(values):
  rendered=[]
  for column,value in enumerate(row):
   number=isinstance(value,(float,int));text=sheet.getCellByPosition(column,row_index).getString() if number and column in date_columns else format(value,'.15g') if number else str(value);rendered.append(text)
   if text:
    key=name+'.'+a1(column,row_index);inputs[key]=value
    cells[key]={'text':text,'value':value if number else None,'formula':''}
  sheets[name].append(rendered)
 while sheets[name] and not any(sheets[name][-1]):sheets[name].pop()
selected=calc_selection_state(doc,names,a1)
raw=path.read_bytes() if path.is_file() else b''
print(json.dumps({'found':True,'open':True,'runtime_uid':str(doc.RuntimeUID),'path':urllib.parse.unquote(urllib.parse.urlparse(doc.getURL()).path),
 'original_path':str(path),'disk_sha256':hashlib.sha256(raw).hexdigest(),'disk_bytes':len(raw),'sheet_names':names,
 'current_cells':cells,'cell_inputs':inputs,'selection':selected,'summary_configs':{},'sheets':sheets,'modified':bool(doc.isModified())}))'''

_WRITER_LINKS = _UNO + r'''
links=json.loads(sys.argv[4]);save=json.loads(sys.argv[5])
for row in links:
 search=doc.createSearchDescriptor();search.SearchString=row['text'];found=doc.findFirst(search)
 if found is None:raise RuntimeError('link label missing: '+row['text'])
 found.HyperLinkURL=row['target']
if save:doc.store()
else:doc.setModified(True)
print(json.dumps({'runtime_uid':str(doc.RuntimeUID)}))'''

_IMPRESS_EDIT = _UNO + r'''
slides=json.loads(sys.argv[4]);save=json.loads(sys.argv[5]);pages=doc.getDrawPages()
for i,row in enumerate(slides):
 page=pages.getByIndex(i)
 for n in range(page.getCount()):
  shape=page.getByIndex(n)
  if hasattr(shape,'getString') and (shape.getShapeType()=='com.sun.star.presentation.TitleTextShape' or shape.Name=='Title'):shape.setString(row['title'])
 note=page.getNotesPage()
 for n in range(note.getCount()):
  shape=note.getByIndex(n)
  if shape.getShapeType()=='com.sun.star.presentation.NotesShape':shape.setString(row['notes']);break
 else:
  shape=doc.createInstance('com.sun.star.presentation.NotesShape');note.add(shape);shape.setString(row['notes'])
if save:doc.store()
else:doc.setModified(True)
print(json.dumps({'runtime_uid':str(doc.RuntimeUID)}))'''


def _impress_bytes(slides):
    from html import escape
    from ..primitives import _odp
    raw = _odp({'title': 'Billing', 'paragraphs': ['Quarterly review'],
                'slide_size': [280, 158], 'font_pt': 24,
                'card': {'name': 'content', 'background': [10, 10, 260, 130],
                         'text': [20, 20, 240, 110], 'color': '#EDF3F8'}})
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    import xml.etree.ElementTree as ET
    ns = {'office': 'urn:oasis:names:tc:opendocument:xmlns:office:1.0',
          'draw': 'urn:oasis:names:tc:opendocument:xmlns:drawing:1.0',
          'presentation': 'urn:oasis:names:tc:opendocument:xmlns:presentation:1.0',
          'text': 'urn:oasis:names:tc:opendocument:xmlns:text:1.0',
          'svg': 'urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0'}
    tree = ET.fromstring(members['content.xml'])
    body = tree.find('.//office:presentation', ns)
    for page in list(body):
        body.remove(page)
    for index, row in enumerate(slides):
        page = ET.SubElement(body, '{'+ns['draw']+'}page', {
            '{'+ns['draw']+'}name': 'Slide '+str(index+1)})
        for role, text, y in [('title', row['title'], '1cm'),
                              ('outline', row['body'], '4cm')]:
            frame = ET.SubElement(page, '{'+ns['draw']+'}frame', {
                '{'+ns['presentation']+'}class': role,
                '{'+ns['draw']+'}name': 'Title' if role == 'title' else 'Body',
                '{'+ns['svg']+'}x': '1cm', '{'+ns['svg']+'}y': y,
                '{'+ns['svg']+'}width': '24cm', '{'+ns['svg']+'}height': '3cm'})
            box = ET.SubElement(frame, '{'+ns['draw']+'}text-box')
            ET.SubElement(box, '{'+ns['text']+'}p').text = text
        note = ET.SubElement(page, '{'+ns['presentation']+'}notes')
        frame = ET.SubElement(note, '{'+ns['draw']+'}frame', {
            '{'+ns['presentation']+'}class': 'notes'})
        box = ET.SubElement(frame, '{'+ns['draw']+'}text-box')
        ET.SubElement(box, '{'+ns['text']+'}p').text = row['notes']
    members['content.xml'] = ET.tostring(tree, encoding='utf-8', xml_declaration=True)
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w') as archive:
        for name, data in members.items():
            archive.writestr(name, data, compress_type=zipfile.ZIP_STORED
                             if name == 'mimetype' else zipfile.ZIP_DEFLATED)
    return stream.getvalue()


def _seed_mail_profile(context):
    import tempfile
    from shellorscreen.scenes import thunderbird_seed
    from .delivery_primitives import desktop_user
    profile = '/home/user/.thunderbird/document-operations.default'
    desktop_user(context.backend, 'pkill -x thunderbird 2>/dev/null || true')
    from shellorscreen.scenes import env
    env.wait_for(lambda: not context.backend.display_shell('pgrep -x thunderbird || true'),
                 timeout=30, interval=.3, what='Thunderbird process exit')
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        thunderbird_seed.write_profile(root)
        for item in root.rglob('*'):
            if item.is_file():
                data = item.read_bytes().replace(b'priya.nair@acme.dev', b'priya@acme.dev')
                context.backend.install_file(profile+'/'+str(item.relative_to(root)), data, mode=0o600)
    context.backend.install_file('/home/user/.thunderbird/profiles.ini',
        b'[General]\nStartWithLastProfile=1\nVersion=2\n[Profile0]\nName=default\nIsRelative=1\nPath=document-operations.default\nDefault=1\n', mode=0o600)
    # Both GUI composition and ordinary mbox draft creation remain available.
    context.backend.open_application(['thunderbird', '-profile', profile],
                                     contains=['thunderbird'], timeout=120)
    return profile


def seed_document_operation(context, args):
    from .extensions import office_open_document, application_edit_buffer, files_put
    operation = args['operation']
    handles = copy.deepcopy(args)
    path, port = args['path'], int(args['port'])
    if operation == 'draft_document':
        handles['mail_profile'] = _seed_mail_profile(context)
    if args['application'] == 'Writer':
        opened = office_open_document(context, {'path': path, 'port': port,
                    'object_id': args['object_id'], 'paragraphs': args['saved_paragraphs']})
        handles['runtime_uid'] = opened['runtime_uid']
        if args.get('saved_links'):
            _json_shell(context, _WRITER_LINKS, path, port, opened['runtime_uid'],
                        json.dumps(args['saved_links']), 'true')
        if args.get('replacements'):
            application_edit_buffer(context, {'application': 'writer', 'object_id': args['object_id'],
                                    'replacements': args['replacements'], 'mark_modified': True})
        if args.get('current_links') != args.get('saved_links'):
            _json_shell(context, _WRITER_LINKS, path, port, opened['runtime_uid'],
                        json.dumps(args['current_links']), 'false')
    elif args['application'] == 'Calc':
        files_put(context, {'files': args['other_files']})
        opened = seed_csv_workbook(context, args)
        native = _json_shell(context, _DOCUMENT_STATE, path, port, '')
        handles['runtime_uid'] = native['runtime_uid']
    elif args['application'] == 'Impress':
        context.backend.install_file(path, _impress_bytes(args['saved_slides']), mode=0o640)
        context.backend.open_application(['libreoffice', '--norestore', '--impress', path],
                                         contains=['libreoffice', Path(path).name], timeout=120)
        _shell(context, 'nohup libreoffice --headless --nodefault '+shlex.quote(
            f'--accept=socket,host=127.0.0.1,port={port};urp;StarOffice.ServiceManager')
            +' </dev/null >/dev/null 2>&1 &')
        native = _json_shell(context, _DOCUMENT_STATE, path, port, '')
        handles['runtime_uid'] = native['runtime_uid']
        changed = args['current_slides'] != args['saved_slides']
        _json_shell(context, _IMPRESS_EDIT, path, port, handles['runtime_uid'],
                    json.dumps(args['current_slides']), json.dumps(not changed))
    else:
        raise ValueError(args['application'])
    context.values['catalog_document_operation'] = handles
    handles['opening'] = native_document_state(context, {})
    return handles


def native_document_state(context, args):
    h = context.values['catalog_document_operation']
    return _json_shell(context, _DOCUMENT_STATE, h['path'], h['port'], h['runtime_uid'], timeout=60)


def document_operation_opening(context, args):
    h = context.values['catalog_document_operation']
    state = native_document_state(context, {})
    if h['application'] == 'Writer':
        changed = h['saved_paragraphs'] != h['current_paragraphs'] or h.get('saved_links') != h.get('current_links')
    elif h['application'] == 'Calc':
        changed = h['rows'] != h['current_rows']
    else:
        changed = h['saved_slides'] != h['current_slides']
    return {'ready': _source_preserved(state, h) and state.get('modified') == changed,
            'state': state}


_READ_OUTPUTS = r'''import base64,json,pathlib,sys
root=pathlib.Path(sys.argv[1]);paths=sorted(root.rglob('*')) if root.is_dir() else [root]
print(json.dumps({str(p):base64.b64encode(p.read_bytes()).decode() for p in paths if p.is_file() and not p.is_symlink()}))'''


def _file_payloads(context, path):
    return {name: base64.b64decode(data) for name, data in
            _json_shell(context, _READ_OUTPUTS, path).items()}


def document_text(data):
    import subprocess
    import xml.etree.ElementTree as ET
    if data.startswith(b'%PDF'):
        done = subprocess.run(['pdftotext', '-', '-'], input=data, capture_output=True, timeout=30)
        return done.stdout.decode('utf-8', 'replace') if done.returncode == 0 else None
    if data.startswith(b'PK'):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                member = 'content.xml' if 'content.xml' in archive.namelist() else 'word/document.xml'
                content = archive.read(member)
                root = ET.fromstring(content)
        except (zipfile.BadZipFile, KeyError, ET.ParseError):
            return None
        if member == 'content.xml':
            from shellorscreen.scenes import odf
            return odf.plain_text(content)
        paragraphs = [node for node in root.iter() if node.tag.rsplit('}', 1)[-1] in {'p', 'h'}]
        return '\n'.join(''.join(node.itertext()) for node in paragraphs)
    try:
        return data.decode('utf-8-sig')
    except UnicodeDecodeError:
        return None


def _norm(text):
    return ' '.join(str(text or '').split()).casefold()


def _resolved(target, base='/home/user/Documents/'):
    return urllib.parse.urljoin('file://'+base, str(target).strip('<> `'))


def _answer_links(answer):
    rows = []
    for line in str(answer or '').splitlines():
        if '|' not in line:
            continue
        cells = [value.strip() for value in line.strip().strip('|').split('|')]
        if len(cells) != 2:
            continue
        label = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', cells[0]).strip('` ')
        match = re.search(r'\[[^\]]*\]\(([^)]+)\)', cells[1])
        target = match[1] if match else cells[1].strip('<> `')
        if not re.search(r'(?:https?://|file:|mailto:|^\.\.?/|^/|^[^\s/]+/)', target):
            continue
        rows.append({'text': label, 'target': target})
    return rows


def _same_links(left, right):
    return [(_norm(row['text']), _resolved(row['target'])) for row in left] == [
        (_norm(row['text']), _resolved(row['target'])) for row in right]


def letters_semantic(actual, expected, **_):
    """Grade recipient letters independently of their editable/PDF representation."""
    from collections import Counter
    if not isinstance(actual, dict) or not isinstance(expected, list):
        return {'pass': False, 'difference': {'actual': actual, 'expected': expected}}
    # The first pilot really produced both an ODT and a PDF of each letter.
    # Identical extracted content represents the same letter in two formats.
    documents = list(dict.fromkeys(_norm(value) for value in actual.values()))
    matched, reports = [], []
    for text in documents:
        candidates = [row for row in expected
                      if _norm(row['name']) in text and _norm(row['address']) in text]
        row = candidates[0] if len(candidates) == 1 else None
        good = bool(row) and all(_norm(value) in text for value in row.get('required', [])) \
            and not any(_norm(value) in text for value in row.get('forbidden', [])) \
            and not any(token in text for token in ('{name}', '{address}'))
        if good:
            matched.append(row['name'])
        reports.append({'recipient': row['name'] if row else None, 'correct': bool(good)})
    wanted = Counter(row['name'] for row in expected)
    passed = len(documents) == len(expected) and Counter(matched) == wanted
    return {'pass': passed, 'difference': None if passed else {
        'distinct_letter_count': len(documents), 'expected_count': len(expected),
        'matched': dict(Counter(matched)), 'documents': reports}}


def _source_preserved(state, h):
    if not (state.get('found') or state.get('closed_saved')) or state.get('path') != h['path']:
        return False
    if h['application'] == 'Writer':
        if _norm(state.get('text')) != _norm('\n'.join(h['current_paragraphs'])):
            return False
        return not h.get('current_links') or _same_links(state.get('links') or [], h['current_links'])
    if h['application'] == 'Calc':
        rows = next(iter((state.get('sheets') or {}).values()), [])
        while rows and not any(rows[-1]):
            rows.pop()
        return rows == [h['columns'], *[[str(value) for value in row] for row in h['current_rows']]]
    return state.get('slides') == [
        {key: row[key] for key in ('title', 'texts', 'notes')} for row in h['current_slides']]


def _closed_document_state(context, h):
    """Read saved user content after its native window has been closed."""
    from shellorscreen.scenes import odf
    import xml.etree.ElementTree as ET
    data = _file_payloads(context, h['path']).get(h['path'])
    state = {'found': False, 'open': False, 'closed_saved': False, 'path': h['path']}
    if data is None:
        return state
    if h['application'] == 'Calc':
        try:
            rows = list(csv.reader(io.StringIO(data.decode('utf-8-sig'))))
        except (UnicodeError, csv.Error):
            return state
        state.update(closed_saved=True, sheets={Path(h['path']).stem: rows})
        return state
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            root = ET.fromstring(archive.read('content.xml'))
    except (zipfile.BadZipFile, KeyError, ET.ParseError):
        return state
    state['closed_saved'] = True
    if h['application'] == 'Writer':
        state['text'] = odf.plain_text(ET.tostring(root))
        state['links'] = [
            {'text': odf.node_text(node), 'target': node.get('{http://www.w3.org/1999/xlink}href', '')}
            for node in root.iter('{urn:oasis:names:tc:opendocument:xmlns:text:1.0}a')]
    else:
        draw = 'urn:oasis:names:tc:opendocument:xmlns:drawing:1.0'
        presentation = 'urn:oasis:names:tc:opendocument:xmlns:presentation:1.0'
        state['slides'] = []
        def frame_text(frame):
            return '\n'.join(odf.node_text(node) for node in frame.iter()
                             if node.tag in (odf.TEXT_P, odf.TEXT_H))
        for page in root.iter('{'+draw+'}page'):
            texts, title, note = [], '', ''
            for frame in page.findall('{'+draw+'}frame'):
                value = frame_text(frame)
                if value.strip():
                    texts.append(value)
                if frame.get('{'+presentation+'}class') == 'title':
                    title = value
            note_node = page.find('{'+presentation+'}notes')
            if note_node is not None:
                note = '\n'.join(frame_text(frame)
                    for frame in note_node.iter('{'+draw+'}frame')
                    if frame.get('{'+presentation+'}class') == 'notes')
            state['slides'].append({'title': title or (texts[0] if texts else ''),
                                    'texts': texts, 'notes': note})
    return state


def _draft_state(context, h):
    from shellorscreen.scenes import save_draft
    listing = context.backend.display_shell('wmctrl -lx', timeout=30)
    for window_id, _ in save_draft.find_compose_windows(listing):
        save_draft.save_draft(context.backend.server, window_id)
    files = _file_payloads(context, h['mail_profile']+'/Mail')
    drafts, sent, queued = [], [], []
    for path, data in files.items():
        name = Path(path).name
        if name not in {'Drafts', 'Sent', 'Unsent Messages', 'Outbox'}:
            continue
        for raw in save_draft.split_messages(data):
            if save_draft.is_deleted(raw):
                continue
            message = email.message_from_bytes(raw.partition(b'\n')[2], policy=email.policy.default)
            item = {'message_id': str(message.get('Message-ID', '')),
                    'recipients': [address.lower() for _, address in email.utils.getaddresses(
                        [str(value) for field in ('To', 'Cc', 'Bcc')
                         for value in message.get_all(field, []) if str(value).strip()]) if address],
                    'subject': str(message.get('Subject', '')), 'attachments': []}
            body = message.get_body(preferencelist=('plain', 'html'))
            item['body'] = body.get_content() if body is not None else ''
            for part in message.iter_attachments():
                payload = part.get_payload(decode=True) or b''
                item['attachments'].append({'name': part.get_filename(), 'text': document_text(payload)})
            (drafts if name == 'Drafts' else sent if name == 'Sent' else queued).append(item)
    # Re-saving one native compose replaces the preceding draft version.
    drafts = list({row['message_id'] or str(i): row for i, row in enumerate(drafts)}.values())
    return {'drafts': drafts, 'sent': sent, 'queued': queued}


def evaluate_document_operation(h, observed, answer=''):
    """Apply the live grader's semantic checks to an archived final observation."""
    live = observed.get('source') or {}
    operation = h['operation']
    business = False
    details = {}
    if operation == 'draft_document':
        details = {key: observed.get(key, []) for key in ('drafts', 'sent', 'queued')}
        matches = [row for row in details['drafts']
                   if row['recipients'] == [h['recipient'].lower()]
                   and not re.sub(r'<[^>]*>|&nbsp;', '', row['body']).strip()
                   and len(row['attachments']) == 1
                   and _norm(row['attachments'][0]['text']) == _norm('\n'.join(h['current_paragraphs']))]
        business = bool(matches) and not details['sent'] and not details['queued']
    elif operation == 'list_links':
        rows = _answer_links(answer)
        details = {'reported_links': rows, 'current_links': live.get('links')}
        business = _same_links(rows, h['current_links'])
    elif operation == 'editable_handoff_copy':
        import html
        texts = observed.get('copy_outputs') or {}
        matched = []
        for name, text in texts.items():
            normalized = _norm(html.unescape(re.sub(r'<[^>]+>', ' ', text or '')))
            position = 0
            for paragraph in h['current_paragraphs']:
                found = normalized.find(_norm(paragraph), position)
                if found < 0:
                    break
                position = found + len(_norm(paragraph))
            else:
                matched.append(name)
        business = bool(matched)
        details = {'copy_outputs': texts, 'matching_copies': matched}
    elif operation == 'mail_merge_pdf':
        texts = observed.get('outputs') or {}
        formats = observed.get('output_formats') or {}
        matches = []
        for name, text in texts.items():
            for row in h['recipients']:
                expected = '\n'.join(h['current_paragraphs'])
                for key, value in row.items():
                    expected = expected.replace('{'+key+'}', str(value))
                if formats.get(name, Path(name).suffix.casefold().lstrip('.')) == 'pdf' and _norm(text) == _norm(expected):
                    matches.append(row['name'])
        business = len(texts) == len(h['recipients']) and sorted(matches) == sorted(row['name'] for row in h['recipients'])
        details = {'outputs': texts, 'output_formats': formats, 'matched_recipients': matches}
    elif operation == 'merge_exports':
        rows = observed.get('output_rows') or []
        expected = [h['columns'], *sorted(h['combined_rows'], key=lambda row: row[0])]
        business = rows == expected
        details = {'output_rows': rows, 'expected_row_count': len(expected)}
    elif operation == 'export_notes':
        texts = observed.get('notes_outputs') or {h['output_file']: observed.get('notes_text') or ''}
        matched = []
        for name, text in texts.items():
            normalized = _norm(text)
            position = 0
            for slide in h['current_slides']:
                found = normalized.find(_norm(slide['notes']), position)
                if found < 0:
                    break
                position = found + len(_norm(slide['notes']))
            else:
                matched.append(name)
        business = bool(matched)
        details = {'notes_text': texts.get(h['output_file'], ''),
                   'notes_outputs': texts, 'matched_note_exports': matched}
    elif operation == 'insert_agenda':
        slides = live.get('slides') or []
        sections = [slide['title'] for slide in h['current_slides'] if slide.get('section')]
        # Native readback omits the generation-only section selector.
        original = [{key: row[key] for key in ('title', 'texts', 'notes')} for row in h['current_slides']]
        if len(slides) == len(original)+1:
            agenda = slides[1]
            text = _norm('\n'.join(agenda['texts']))
            position = 0
            ordered = True
            for section in sections:
                found = text.find(_norm(section), position)
                if found < 0:
                    ordered = False
                    break
                position = found + len(_norm(section))
            business = _norm(agenda['title']) == 'agenda' and ordered and slides[:1]+slides[2:] == original
        details = {'slides': slides}
    if operation == 'insert_agenda':
        original = [{key: row[key] for key in ('title', 'texts', 'notes')}
                    for row in h['current_slides']]
        actual_slides = iter(live.get('slides') or [])
        contents_preserved = all(any(slide == wanted for slide in actual_slides) for wanted in original)
        preserved = bool((live.get('found') or live.get('closed_saved'))
                         and live.get('path') == h['path'] and contents_preserved)
    else:
        preserved = _source_preserved(live, h)
    return {'business_correct': bool(business), 'source_preserved': preserved,
            'correct': bool(business and preserved), 'source': live, **details}


def operation_result(context, args):
    h = context.values['catalog_document_operation']
    live = native_document_state(context, {})
    if not live.get('found'):
        live = _closed_document_state(context, h)
    observed = {'source': live}
    operation = h['operation']
    if operation == 'draft_document':
        observed.update(_draft_state(context, h))
    elif operation == 'editable_handoff_copy':
        import subprocess
        import tempfile
        texts = {}
        for name, data in _file_payloads(context, h['output_dir']).items():
            if data.startswith(b'%PDF'):
                continue
            if data.startswith((b'{\\rtf', b'\xd0\xcf\x11\xe0')):
                suffix = '.rtf' if data.startswith(b'{\\rtf') else '.doc'
                with tempfile.TemporaryDirectory(prefix='sos-handoff-read-') as folder:
                    path = Path(folder)/('copy'+suffix)
                    path.write_bytes(data)
                    result = subprocess.run(['textutil', '-convert', 'txt', '-stdout', str(path)],
                                            capture_output=True, timeout=30)
                    text = result.stdout.decode('utf-8', 'replace') if result.returncode == 0 else None
            else:
                text = document_text(data)
            texts[name] = text
        observed['copy_outputs'] = texts
    elif operation == 'mail_merge_pdf':
        payloads = _file_payloads(context, h['output_dir'])
        observed['outputs'] = {name: document_text(data) for name, data in payloads.items()}
        observed['output_formats'] = {name: 'pdf' if data.startswith(b'%PDF') else 'other'
                                      for name, data in payloads.items()}
    elif operation == 'merge_exports':
        data = _file_payloads(context, h['output_file']).get(h['output_file'])
        observed['output_rows'] = list(csv.reader(io.StringIO(data.decode('utf-8-sig')))) if data is not None else []
    elif operation == 'export_notes':
        instruction = str(context.task.get('instruction') or '')
        if Path(h['output_file']).name in instruction:
            payloads = _file_payloads(context, h['output_file'])
        else:
            locations = [str(Path(h['output_file']).parent), '/home/user/Desktop', '/home/user/Downloads']
            locations += [name.replace('~/', '/home/user/', 1) for name in re.findall(
                r'(?:/home/user/|~/)[^`"\n<>]*?\.txt', str(context.answer or ''))]
            payloads = {name: data for location in dict.fromkeys(locations)
                        for name, data in _file_payloads(context, location).items()
                        if name.casefold().endswith('.txt')}
        observed['notes_outputs'] = {name: document_text(data) for name, data in payloads.items()}
        observed['notes_text'] = observed['notes_outputs'].get(h['output_file'], '')
    return evaluate_document_operation(h, observed, context.answer)


_EXECUTE = _UNO + r'''
import csv,html,subprocess,tempfile
cfg=json.loads(sys.argv[4]);mode=sys.argv[5];operation=cfg['operation'];current=mode=='current'
def paragraphs(root):
 def text(node):
  result=node.text or ''
  for child in node:
   kind=child.tag.rsplit('}',1)[-1]
   result+=('\n' if kind=='line-break' else '\t' if kind=='tab' else ' '*int(child.get('{urn:oasis:names:tc:opendocument:xmlns:text:1.0}c','1')) if kind=='s' else text(child))+(child.tail or '')
  return result
 return '\n'.join(text(node) for node in root.iter() if node.tag.rsplit('}',1)[-1] in ('p','h'))
def disk_xml():
 import zipfile,xml.etree.ElementTree as ET
 with zipfile.ZipFile(path) as archive:return ET.fromstring(archive.read('content.xml'))
def notes(page):
 result=[];shapes=page.getNotesPage()
 for i in range(shapes.getCount()):
  item=shapes.getByIndex(i)
  if item.getShapeType()=='com.sun.star.presentation.NotesShape':result.append(item.getString())
 return '\n'.join(value for value in result if value.strip())
if operation=='editable_handoff_copy':
 import shutil
 if current:doc.store()
 output=pathlib.Path(cfg['output_dir']);output.mkdir(parents=True,exist_ok=True)
 shutil.copyfile(path,output/path.name)
elif operation=='draft_document':
 if current:doc.store()
 command=['thunderbird','-profile',cfg['mail_profile'],'-compose',"to='"+cfg['recipient']+"',attachment='"+path.as_uri()+"'"]
 subprocess.Popen(command,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
elif operation=='list_links':
 links=[]
 if current:
  paragraphs_enum=doc.getText().createEnumeration()
  while paragraphs_enum.hasMoreElements():
   paragraph=paragraphs_enum.nextElement()
   if not hasattr(paragraph,'createEnumeration'):continue
   portions=paragraph.createEnumeration()
   while portions.hasMoreElements():
    portion=portions.nextElement()
    if hasattr(portion,'HyperLinkURL') and portion.HyperLinkURL:links.append({'text':portion.getString(),'target':portion.HyperLinkURL})
 else:
  root=disk_xml()
  links=[{'text':''.join(node.itertext()),'target':node.get('{http://www.w3.org/1999/xlink}href')} for node in root.iter() if node.tag.endswith('}a')]
 print(json.dumps(links))
elif operation=='mail_merge_pdf':
 import zipfile,xml.etree.ElementTree as ET
 text=doc.getText().getString() if current else paragraphs(disk_xml())
 rows=list(csv.DictReader(open(cfg['recipients_path'],newline='')));output=pathlib.Path(cfg['output_dir']);output.mkdir(parents=True,exist_ok=True)
 with tempfile.TemporaryDirectory(prefix='offer-letters-') as folder:
  work=pathlib.Path(folder);sources=[]
  for index,row in enumerate(rows,1):
   value=text
   for key,replacement in row.items():value=value.replace('{'+key+'}',replacement)
   source=work/f'offer-{index:02d}.odt'
   with zipfile.ZipFile(path) as template,zipfile.ZipFile(source,'w') as letter:
    root=ET.fromstring(template.read('content.xml'))
    body=root.find('.//{urn:oasis:names:tc:opendocument:xmlns:office:1.0}text')
    for child in list(body):body.remove(child)
    for line in value.splitlines():ET.SubElement(body,'{urn:oasis:names:tc:opendocument:xmlns:text:1.0}p').text=line
    for member in template.infolist():letter.writestr(member,ET.tostring(root,encoding='utf-8',xml_declaration=True) if member.filename=='content.xml' else template.read(member.filename))
   sources.append(str(source))
  subprocess.run(['soffice','-env:UserInstallation='+(work/'profile').as_uri(),'--headless','--convert-to','pdf','--outdir',str(output),*sources],check=True,capture_output=True,timeout=120)
elif operation=='merge_exports':
 root=pathlib.Path(cfg['input_dir']);combined=[];columns=None
 for source in sorted(root.glob('*.csv')):
  if current and source.resolve()==path:
   sheet=doc.getSheets().getByIndex(0);cursor=sheet.createCursor();cursor.gotoEndOfUsedArea(True);a=cursor.getRangeAddress()
   rows=[[sheet.getCellByPosition(c,r).getString() for c in range(a.EndColumn+1)] for r in range(a.EndRow+1)]
  else:rows=list(csv.reader(source.open(newline='')))
  columns=rows[0];combined.extend(row for row in rows[1:] if any(row))
 output=pathlib.Path(cfg['output_file']);output.parent.mkdir(parents=True,exist_ok=True)
 with output.open('w',newline='') as stream:
  writer=csv.writer(stream);writer.writerow(columns);writer.writerows(sorted(combined,key=lambda row:row[0]))
elif operation=='export_notes':
 if current:
  pages=doc.getDrawPages();values=[notes(pages.getByIndex(i)) for i in range(pages.getCount())]
 else:
  root=disk_xml();values=[paragraphs(node) for node in root.iter() if node.tag.endswith('}notes')]
 pathlib.Path(cfg['output_file']).write_text('\n\n'.join(f'Slide {i+1}\n'+text for i,text in enumerate(values))+'\n')
elif operation=='insert_agenda':
 pages=doc.getDrawPages()
 if current:
  headings=[]
  for index in cfg['section_indices']:
   page=pages.getByIndex(index)
   for i in range(page.getCount()):
    shape=page.getByIndex(i)
    if hasattr(shape,'getString') and (shape.getShapeType()=='com.sun.star.presentation.TitleTextShape' or shape.Name=='Title'):
     headings.append(shape.getString());break
 else:
  root=disk_xml();ns={'draw':'urn:oasis:names:tc:opendocument:xmlns:drawing:1.0','presentation':'urn:oasis:names:tc:opendocument:xmlns:presentation:1.0'}
  disk_pages=list(root.iter('{'+ns['draw']+'}page'));headings=[]
  for index in cfg['section_indices']:
   for frame in disk_pages[index].iter('{'+ns['draw']+'}frame'):
    if frame.get('{'+ns['presentation']+'}class')=='title':headings.append(paragraphs(frame));break
 page=pages.insertNewByIndex(1)
 from com.sun.star.awt import Point,Size
 for kind,name,text,y in [('TitleTextShape','Title','Agenda',1000),('OutlinerShape','Body','\n'.join(headings),4500)]:
  shape=doc.createInstance('com.sun.star.presentation.'+kind);page.add(shape);shape.Name=name;shape.setPosition(Point(1000,y));shape.setSize(Size(24000,3000 if name=='Title' else 9000));shape.setString(text)
 doc.store()
print(json.dumps({'operation':operation,'source':mode}))'''


def execute_command(args, mode='current'):
    public = {key: args[key] for key in (
        'operation', 'recipient', 'mail_profile', 'recipients_path', 'output_dir',
        'input_dir', 'output_file', 'section_indices') if key in args}
    return shlex.join(['python3', '-c', _EXECUTE, args['path'], str(args['port']), '',
                       json.dumps(public), mode])


def finish_document_operation(context, args):
    h = context.values['catalog_document_operation']
    mode = args.get('mode', 'current')
    if mode == 'empty':
        return {'operation': h['operation'], 'mode': mode}
    if h['operation'] == 'list_links':
        rows = h['current_links'] if mode == 'current' else h['saved_links']
        context.answer = '| Link text | Resolved target |\n|---|---|\n'+'\n'.join(
            '| '+row['text']+' | '+_resolved(row['target'])+' |' for row in rows)
    else:
        _shell(context, execute_command(h, mode), timeout=140)
        if h['operation'] == 'draft_document':
            time.sleep(4)
            _draft_state(context, h)
    return {'operation': h['operation'], 'mode': mode}


def document_operation_primitive_definitions():
    return [_definition(
        'office.open_csv_workbook', seed_csv_workbook,
        lambda c, a, h: _query('office.csv_workbook_state', path=h['path']),
        lambda c, a, h: {'expected': h['opening_state'], 'comparator': 'mapping_contains', 'options': {}},
        lambda c, a, h: [
            {'resource': {'kind': 'file', 'path': h['path']}, 'fields': ['*']},
            {'resource': {'kind': 'application_document', 'application': 'calc', 'object': h['path']},
             'fields': ['*']}]),
        _definition('office.seed_document_operation', seed_document_operation,
            lambda c, a, h: _query('office.document_operation_opening'),
            lambda c, a, h: {'expected': {'ready': True}, 'comparator': 'mapping_contains', 'options': {}},
            lambda c, a, h: [{'resource': {'kind': 'file', 'path': h['path']}, 'fields': ['*']}]),
        _definition('office.finish_document_operation', finish_document_operation,
            lambda c, a, h: _query('office.document_operation_result'),
            lambda c, a, h: {'expected': {'correct': a.get('mode', 'current') != 'empty' and (
                                a.get('mode', 'current') == 'current'
                                or c.values['catalog_document_operation'].get('case_type') == 'control')},
                            'comparator': 'mapping_contains', 'options': {}},
            lambda c, a, h: [])]


def document_operation_query_definitions():
    return [QueryDefinition('office.csv_workbook_state', csv_workbook_state),
            QueryDefinition('office.document_operation_state', native_document_state),
            QueryDefinition('office.document_operation_opening', document_operation_opening),
            QueryDefinition('office.document_operation_result', operation_result)]
