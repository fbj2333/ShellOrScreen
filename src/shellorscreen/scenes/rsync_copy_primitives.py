"""A real, bandwidth-limited rsync copy with its own terminal progress."""
from __future__ import annotations

import base64
import hashlib
import json
import pathlib
import re
import shlex
import time

from ..types import PrimitiveDefinition, QueryDefinition
from .delivery_primitives import desktop_user


def is_rsync_temporary(path, handles):
    """Recognize rsync scratch files, leaving the actual photographs protected."""
    root = pathlib.PurePosixPath(handles['destination'])
    target = pathlib.PurePosixPath(path)
    names = {row['name'] for row in handles['files']}
    if target.parent == root:
        return any(re.fullmatch(r'\.'+re.escape(name)+r'\.[A-Za-z0-9]{6}', target.name) for name in names)
    return target.parent == root/'.rsync-partial' and target.name in names


_STATE = r'''import hashlib,json,pathlib,sys
source,destination,spec=sys.argv[1:];root=pathlib.Path(destination);spec=json.loads(spec);rows=[];processes=[]
for item in spec:
 path=root/item['name'];size=path.stat().st_size if path.is_file() else None
 digest=hashlib.sha256(path.read_bytes()).hexdigest() if size==item['size'] else None
 rows.append({'name':item['name'],'size':size,'complete':digest==item['sha256']})
for p in pathlib.Path('/proc').glob('[0-9]*'):
 try:
  if (p/'comm').read_text().strip()!='rsync':continue
  command=(p/'cmdline').read_bytes().decode().split('\0');state=(p/'stat').read_text().split(') ',1)[1].split()[0]
  if source+'/' in command and destination+'/' in command and state not in ('T','Z','X'):processes.append(int(p.name))
 except (FileNotFoundError,PermissionError,ProcessLookupError):pass
count=sum(row['complete'] for row in rows);complete=count==len(rows);healthy=complete or bool(processes)
print(json.dumps({'copied_count':count,'total_count':len(rows),'copy_healthy':healthy,'in_progress':not complete and bool(processes),'processes':processes,'files':rows}))'''


def rsync_copy_state(context, args):
    h = context.values.get('catalog_rsync_copy') or {}
    if not h:
        return None
    command = shlex.join(['python3', '-c', _STATE, h['source'], h['destination'], json.dumps(h['files'])])
    result = context.backend.admin_shell(command)
    if result['returncode']:
        raise RuntimeError(result)
    return json.loads(result['stdout'].splitlines()[-1])


def seed_rsync_copy(context, args):
    from .extensions import files_put
    source, destination = args['source'], args['destination']
    initial = int(args.get('initial_count', 2))
    precompleted = args.get('precompleted', False)
    rows = args['files']
    files = {source+'/'+row['name']: {'base64': row['data']} for row in rows}
    selected = rows if precompleted else rows[:initial]
    files.update({destination+'/'+row['name']: {'base64': row['data']} for row in selected})
    desktop_user(context.backend, 'mkdir -p '+shlex.quote(source)+' '+shlex.quote(destination)+
                 '; find '+shlex.quote(destination)+' -mindepth 1 -maxdepth 1 -exec rm -rf -- {} +')
    files_put(context, {'files': files, 'mode': 0o644})
    for row in selected:
        desktop_user(context.backend, shlex.join(['touch', '-r', source+'/'+row['name'], destination+'/'+row['name']]))
    log = '/home/user/.local/state/photo-copy/transfer.log'
    h = {'source': source, 'destination': destination, 'log': log,
         'precompleted': precompleted, 'files': [
             {'name': row['name'], 'size': len(base64.b64decode(row['data'])),
              'sha256': hashlib.sha256(base64.b64decode(row['data'])).hexdigest()} for row in rows]}
    context.values['catalog_rsync_copy'] = h
    if not precompleted:
        command = shlex.join(['rsync', '-rt', '--whole-file', '--partial-dir=.rsync-partial',
                              '--outbuf=L', '--progress', '--info=progress2',
                              '--bwlimit='+str(args.get('bandwidth_kib', 1)), source+'/', destination+'/'])
        shell = 'set -o pipefail; '+command+' 2>&1 | tee '+shlex.quote(log)+'; exec bash'
        desktop_user(context.backend, 'mkdir -p '+shlex.quote(log.rsplit('/', 1)[0])+
                     '; nohup '+shlex.join(['gnome-terminal', '--window', '--title=Copying Phone Photos to Today Photos',
                         '--geometry=110x24', '--', 'bash', '-c', shell])+ ' >/tmp/photo-copy-terminal.log 2>&1 </dev/null &')
        deadline = time.monotonic()+20
        while time.monotonic() < deadline:
            state = rsync_copy_state(context, {})
            if state['in_progress'] and state['copied_count'] >= initial:
                return h
            time.sleep(.5)
        raise RuntimeError('rsync did not start: '+json.dumps(rsync_copy_state(context, {})))
    return h


def rsync_copy_primitive_definitions():
    return [PrimitiveDefinition('files.seed_rsync_copy', seed_rsync_copy,
        lambda c, a, h: {'type': 'query', 'name': 'files.rsync_copy_state', 'args': {}},
        lambda c, a, h: {'expected': {'copy_healthy': True, 'total_count': len(h['files']),
                                   'in_progress': not h['precompleted']},
                        'comparator': 'mapping_contains', 'options': {}},
        lambda c, a, h: [
            {'resource': {'kind': 'directory', 'path': path}, 'fields': ['*']}
            for path in (h['source'], h['destination'])] + [
            {'resource': {'kind': 'file', 'path': h['log']}, 'fields': ['*']},
            {'resource': {'kind': 'file_copy_task', 'object': h['destination']}, 'fields': ['*']}])]


def rsync_copy_query_definitions():
    return [QueryDefinition('files.rsync_copy_state', rsync_copy_state)]
