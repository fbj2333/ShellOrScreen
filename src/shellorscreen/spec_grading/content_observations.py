"""Expose object pairs. The spec executor applies the declared equivalence."""
from pathlib import PurePosixPath
import io
import hashlib
import json
import re
import zipfile
import xml.etree.ElementTree as ET

from .engine import Unknown,unknown
from .readers import body_of,object_state,seed_args


def systemd_dropin_body(state,unit=None):
    body=body_of(state)
    if isinstance(body,str):return body
    candidates=[]
    base='[Service]\n'
    if unit:
        base=('[Unit]\nDescription=Catalogue archive backup\n[Service]\nType=simple\nExecStart=/usr/bin/python3 '
            '/home/user/.local/share/catalog-backup/backup.py /home/user/.local/share/catalog-backup/'+unit+
            ' /home/user/.local/state/catalog-backup/'+unit+'\n')
        candidates.append(base)
    for priority in range(8):
        candidates.append(base+f'IOSchedulingClass=best-effort\nIOSchedulingPriority={priority}\n')
    for candidate in candidates:
        if hashlib.sha256(candidate.encode()).hexdigest()==state.get('sha256'):return candidate
    return body


def without_requested_priority(body):
    if isinstance(body,Unknown):return body
    return re.sub(r'(?m)^IOScheduling(?:Priority|Class)=.*\n?','',body)


def content_pairs(record,task,a):
    p=task['parameters']['values'];t=p['template_id']
    g=record.get('grade')or{};before=g.get('baseline')or{};after=g.get('final_storage')or{}
    if record.get('readback_inventory')!='full_archive':
        return {'protected_content_pairs':unknown('complete original/terminal content inventory not supplied')}
    pairs=[];editing=[];requested=[]
    office=seed_args(task,'office.seed_document_operation')
    outputs=[p[k]for k in ('output_file','output_dir','output','destination')if isinstance(p.get(k),str)]
    outputs.extend(office[k]for k in ('output_file','output_dir')if isinstance(office.get(k),str))
    target=p.get('target_file')if t in ('K21','K43','K44')else None
    # These objects receive dedicated content projections below or in the
    # template spec; other files remain ordinary protected user content.
    semantic_paths=set()
    for key in ('source_path','dirty_buffer_path','template_path'):
        if p.get(key):semantic_paths.add(p[key])
    if office.get('path'):semantic_paths.add(office['path'])
    if t in ('K42','K43','K44','K45'):
        semantic_paths.update(str(PurePosixPath(p['project_root'])/name)for name in p['current_files'])
    if t=='K64':semantic_paths.add('/home/user/Documents/trip-notes.md')
    if t=='N05':semantic_paths.update(p[k]for k in ('source','target','quote'))
    if t=='N06':
        semantic_paths.update((p['pack']+'/Event-pack.txt',str(PurePosixPath(p['pack']).parent/'Event documents.html')))
    if t=='N02':semantic_paths.add(seed_args(task,'workshop.seed_two_printers').get('ledger_path'))
    if t=='N07':semantic_paths.add('/home/user/Documents/Community recipes.odt')
    if t=='N13':semantic_paths.add('/home/user/Nextcloud/Client proposals/Rollout proposal.odt')
    if t=='K33':semantic_paths.add(p['source'])
    if t=='K09':
        # The running backup writes these outputs itself. Continuation and
        # preservation of completed work are assessed by K09_progress.
        service=seed_args(task,'systemd.seed_unit')
        unit=service.get('unit')
        if unit:
            semantic_paths.update('/home/user/.local/state/catalog-backup/'+unit+'/'+name for name in('archive.tar','backup.log'))
            semantic_paths.add('/home/user/.config/systemd/user/'+unit)
    if t=='K29':
        semantic_paths.add('/home/user/Downloads/Acme MSA redline v3.docx')
    if t=='K72':
        from ..scenes.monthly_report_primitives import REPORT,LOG
        semantic_paths.update((REPORT,LOG))
    for key,row in before.items():
        if not key.startswith('file:'):continue
        path=row.get('path',key[5:]);old=row.get('state')or{};new=object_state(after,key)
        if old.get('type')=='directory':continue
        if row.get('category')in('cache','ui','recent','temporary'):continue
        # Snap's bundled theme symlinks, Firefox telemetry, and packaged runtime
        # files are application state, not the user's documents.
        if path.startswith('/home/user/snap/') and any(part in path for part in
                ('/.local/share/themes','/.themes','/datareporting/','/crashes/','/minidumps/','/startupCache/')):continue
        if path in semantic_paths or path==target:continue
        if any(path==v or path.startswith(v.rstrip('/')+'/')for v in outputs):continue
        if '/.cache/'in path or '/__pycache__/'in path or path.endswith(('.pyc','.pyo')):continue
        if path.startswith(('/home/user/.config/Code/Crashpad/', '/home/user/.config/Code/DawnCache/', '/home/user/.config/Code/GPUCache/', '/home/user/.config/Code/Cache/', '/home/user/.config/Code/CachedData/')):continue
        if path.startswith('/home/user/.config/libreoffice/4/user/pack/'):continue
        # These directories contain application-maintained state, with no
        # user-authored content at setup (accepted scope, 2026-11-08).
        if path.startswith(('/home/user/.config/libreoffice/4/user/basic/',
                            '/home/user/.config/Code/Session Storage/',
                            '/home/user/.config/Code/User/globalStorage/')):continue
        if re.match(r'/home/user/\.octoprint(?:-\d+)?/config\.yaml$',path):continue
        if PurePosixPath(path).name.startswith('.~lock.'):continue
        if t=='K09' and (path=='/home/user/.config/systemd/user/'+str(unit) or
                path.startswith('/home/user/.config/systemd/user/'+str(unit)+'.d/') and path.endswith('.conf')):
            continue
        if old.get('sha256')and old['sha256']==new.get('sha256'):
            left,right,eq=old['sha256'],new['sha256'],'exact'
        elif old.get('type')in('symlink','link'):
            left,right,eq=old.get('target'),new.get('target'),'exact'
        elif not new or new.get('type')in('absent','missing'):
            left,right,eq={'present':True},{'present':False},'exact'
        else:
            left,right,eq=body_of(old),body_of(new),'prose_tree'
        pairs.append({'object':path,'before':left,'after':right,'equality':eq})
    if t in ('K42','K43','K44','K45'):
        for path,original in p['current_files'].items():
            observed=a.get('files',{}).get(path,{})
            kind='python'if path.endswith('.py')else'prose'
            expected=p.get('expected_files',p['current_files']).get(path,original)if t in('K43','K44')else original
            item={'object':p['project_root']+'/'+path,'before':expected,
                'after':observed.get('effective_text',unknown('effective code '+path)),'equality':kind}
            (requested if t in('K43','K44')else pairs).append(item)
            # A normal save to the same path can update the old disk version.
            editing.append({'object':item['object'],'disk':observed.get('disk_text',unknown('disk code '+path)),
                'allowed_disk_values':[p['saved_files'][path],expected],'equality':kind})
    elif office:
        source=a.get('source')or{}
        if office.get('current_rows'):
            from .readers import normalize_rows
            import csv
            original=normalize_rows([office['columns'],*office['current_rows']])
            original_disk=normalize_rows([office['columns'],*office['rows']])
            disk_key='file:'+office['path'];disk_before=object_state(before,disk_key);disk_after=object_state(after,disk_key)
            disk=body_of(disk_after)
            disk_rows=original_disk if disk_before.get('sha256') and disk_before['sha256']==disk_after.get('sha256') else normalize_rows(list(csv.reader(io.StringIO(disk)))) if isinstance(disk,str) else disk
            sheets=source.get('sheets')
            current=normalize_rows(next(iter(sheets.values()))) if isinstance(sheets,dict) and len(sheets)==1 else disk_rows if source.get('found') is False else unknown('current spreadsheet table')
            pairs.append({'object':office['path']+' current','before':original,'after':current,'equality':'prose_tree'})
            editing.append({'object':office['path']+' disk','disk':disk_rows,'allowed_disk_values':[original_disk,original],'equality':'prose_tree'})
        if office.get('current_paragraphs'):
            original='\n'.join(office['current_paragraphs'])
            current=source.get('text',unknown('current document body'))
            pairs.append({'object':office['path']+' current','before':original,'after':current,'equality':'prose'})
        if office.get('current_slides')and t!='K41':
            project=lambda slides:[{k:x[k]for k in ('title','texts','notes')}for x in slides]
            pairs.append({'object':office['path']+' slides','before':project(office['current_slides']),
                'after':project(source['slides'])if 'slides'in source else unknown('current slide contents'),'equality':'prose_tree'})
        if 'current_links'in office:
            pairs.append({'object':office['path']+' links','before':office['current_links'],
                'after':source.get('links',unknown('current links')),'equality':'prose_tree'})
    for key,row in before.items():
        if row.get('kind')!='application_buffer':continue
        old=row['state'];new=object_state(after,key)
        path=old.get('path')or row.get('object')
        if t in('K21','K29','K43','K44'):continue
        if office and path==office.get('path'):
            # The application's paragraphs/slides/links above are the content
            # observation. The generic buffer row may contain only a path.
            continue
        expected=old.get('text',unknown('opening editing buffer'))
        current=new.get('text')
        if current is None:
            disk=object_state(after,'file:'+str(path));current=body_of(disk)
        pairs.append({'object':key,'before':expected,'after':current,'equality':'prose'})
    if t=='K16':
        pairs=[x for x in pairs if x['object']=='application_buffer:vscode:'+p['dirty_buffer_path']]
    return {'protected_content_pairs':pairs,'requested_content_pairs':requested,'editing_disk_pairs':editing}
