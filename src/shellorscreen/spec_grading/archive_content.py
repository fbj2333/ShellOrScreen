"""Recover document bytes only when saved content hashes identify them exactly.

Candidate strings come from the saved task, setup and trajectory. Python literals
and shell heredocs are decoded as data; no saved command is executed.
"""
import ast
import base64
import hashlib
import json
from pathlib import Path
import re
import shlex


def recover(record, task):
    grade=record.get('grade')or{}
    wanted={}
    baseline=grade.get('baseline')or{};terminal=grade.get('final_storage')or{}
    changed={key for key,row in baseline.items()if row.get('state',{}).get('sha256') and
        (terminal.get(key)or{}).get('state',{}).get('sha256') and
        row['state']['sha256']!=terminal[key]['state']['sha256']}
    for phase in ('baseline','final_storage'):
        for key,row in (grade.get(phase)or{}).items():
            state=row.get('state')or{}
            if key in changed and key.startswith('file:') and state.get('sha256') and 'body'not in state:
                wanted.setdefault(state['sha256'],[]).append((phase,key,state))
    if not wanted:return []
    found={};seen=set();small=[]
    lengths={int(state['size'])for rows in wanted.values()for _,_,state in rows if isinstance(state.get('size'),int) and 0<state['size']<1000000}
    if not lengths:return []
    def candidate(data,origin):
        if isinstance(data,str):
            try:data=data.encode()
            except UnicodeEncodeError:return
        if origin.endswith('/literal') and 4<len(data)<4096:
            try:small.append((data.decode(),origin))
            except UnicodeDecodeError:pass
        if len(data)not in lengths:return
        digest=hashlib.sha256(data).hexdigest()
        if digest in wanted:found.setdefault(digest,(data,origin))
    def string(value,origin):
        if value in seen:return
        seen.add(value)
        for text in (value,value+'\n',value.rstrip('\n')):candidate(text,origin)
        try:raw=value.encode()
        except UnicodeEncodeError:return
        # A cat/read output may include several files or a shell wrapper. Match
        # exact recorded byte length at line boundaries, then the stored hash.
        starts=[0]+[m.end() for m in re.finditer(b'\n',raw)]
        for size in lengths:
            if size<len(raw):
                for start in starts:
                    if start+size<=len(raw):candidate(raw[start:start+size],origin+'/stdout_slice')
        if 4<len(raw)<4096:small.append((value,origin))
        if len(value)<32:return
        if value.startswith(('data:image/','iVBORw0KGgo','/9j/')):return
        # JSON tool output can contain the exact document in a nested field.
        stripped=value.strip()
        if stripped.startswith(('{','[')):
            try:walk(json.loads(stripped),origin+'/decoded_json')
            except (ValueError,RecursionError):pass
        for m in re.finditer(r"<<[-]?\s*['\"]?([A-Za-z_][A-Za-z_0-9]*)['\"]?[^\n]*\n(.*?)\n\1(?:\n|$)",value,re.S):
            candidate(m[2]+'\n',origin+'/heredoc')
            python_literals(m[2],origin+'/heredoc')
        python_literals(value,origin)
        try:
            for token in shlex.split(value):
                candidate(token,origin+'/shell_token')
                if '\n'in token:python_literals(token,origin+'/python_argument')
        except ValueError:pass
        if len(stripped)%4==0 and re.fullmatch(r'[A-Za-z0-9+/=]+',stripped):
            try:candidate(base64.b64decode(stripped,validate=True),origin+'/base64')
            except ValueError:pass
    def python_literals(value,origin):
        try:tree=ast.parse(value)
        except (SyntaxError,ValueError,MemoryError):return
        for node in ast.walk(tree):
            if isinstance(node,ast.Constant)and isinstance(node.value,(str,bytes)):
                candidate(node.value,origin+'/literal')
                if isinstance(node.value,str):candidate(node.value+'\n',origin+'/literal_newline')
    def walk(value,origin):
        if isinstance(value,str):string(value,origin)
        elif isinstance(value,dict):
            for key,item in value.items():
                if key not in ('gateway_attempts','request_body','response_body'):walk(item,origin+'/'+str(key))
        elif isinstance(value,list):
            for i,item in enumerate(value):walk(item,origin+'/'+str(i))
    walk(task,'task');walk(record.get('saved_setup',{}),'setup');walk(record.get('steps',[]),'steps')
    walk(grade,'grade')
    # Common read-modify-append writes retain a captured original text plus a
    # literal line. Only a complete exact hash match is accepted as evidence.
    bases=[]
    for data,origin in list(found.values()):
        if len(data)<4096 and not data.startswith((b'%PDF',b'PK')):
            try:bases.append((data.decode(),origin))
            except UnicodeDecodeError:pass
    for base,base_origin in bases:
        for addition,origin in small:
            for separator in ('\n','\n\n'):
                text=base.rstrip('\n')+separator+addition.rstrip('\n')+'\n'
                if len(text.encode())in lengths:candidate(text,base_origin+' + '+origin)
    source=record.get('source')
    if source:
        root=Path(source).parent
        for directory in ('recording/poster-inputs','recording/chart-png','print-spool','artifacts/print-spool','terminal-facts'):
            for path in (root/directory).glob('**/*'):
                if path.is_file():candidate(path.read_bytes(),str(path))
    from .readers import document_bytes_text
    evidence=[]
    for digest,(data,origin)in found.items():
        for phase,key,state in wanted[digest]:
            name=key[5:]
            if data.startswith((b'%PDF',b'PK')):
                body=document_bytes_text(data,name)
                from .engine import Unknown
                if isinstance(body,Unknown):continue
            else:
                try:body=data.decode('utf-8')
                except UnicodeDecodeError:continue
            state['body']=body
            if data.startswith(b'PK') and name.lower().endswith('.ods'):
                import io
                import zipfile
                from shellorscreen.scenes import odf
                with zipfile.ZipFile(io.BytesIO(data))as archive: sheets=odf.sheets(archive.read('content.xml'))
                state['spreadsheet_rows']={}
                for sheet in sheets:
                    cells=sheet.cells
                    if cells:
                        height=max(row for row,column in cells);width=max(column for row,column in cells)
                        state['spreadsheet_rows'][sheet.name]=[
                            [(cells[(row,column)].value if cells[(row,column)].value is not None else cells[(row,column)].text)
                             if (row,column)in cells else '' for column in range(1,width+1)]for row in range(1,height+1)]
            evidence.append({'phase':phase,'object':name,'sha256':digest,'source':origin})
    record['recovered_content_evidence']=evidence
    return evidence
