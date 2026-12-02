"""Saved observations accepted on 2026-11-08; decisions remain in specs."""
import re
import sqlite3
from pathlib import PurePosixPath
from .engine import Unknown,unknown,canonical
from .readers import object_state,seed_args,mime_message,document_attachment_rows


def byte_size(value):
    if isinstance(value,(int,float)):return float(value),0
    m=re.fullmatch(r'\s*(\d+(?:\.\d+)?)\s*(B|KB|MB)\s*',str(value),re.I)
    if not m:return unknown('attachment size not recorded')
    scale={'B':1,'KB':1024,'MB':1024**2}[m[2].upper()]
    decimals=len(m[1].split('.')[1])if '.'in m[1]else 0
    return float(m[1])*scale,(0 if scale==1 else scale*10**(-decimals)/2)


def sql_other_rows(actual,p):
    if isinstance(actual.get('live_other_rows'),list):return actual['live_other_rows'],[]
    text=actual.get('visible_text','');start=text.find('SQL Log');end=text.find('\nPlot',start)
    if start<0 or end<start:return unknown('executed SQL log not retained'),[]
    log=text[start:end];statements=[];buffer=''
    for line in log.splitlines():
        if not buffer and not re.match(r'\s*(?:UPDATE|INSERT|DELETE|CREATE|DROP|ALTER|REPLACE|PRAGMA|SELECT|SAVEPOINT|RELEASE|ROLLBACK|BEGIN|COMMIT)\b',line,re.I):continue
        buffer+=line+'\n'
        if sqlite3.complete_statement(buffer):statements.append(buffer.strip());buffer=''
    mutations=[s for s in statements if re.match(r'(?:UPDATE|INSERT|DELETE|CREATE|DROP|ALTER|REPLACE)\b',s,re.I)]
    if not any(re.match(r'UPDATE\b',s,re.I)for s in mutations):
        return unknown('SQL log contains application queries but omits the executed row update'),mutations
    db=sqlite3.connect(':memory:')
    try:
        db.execute('CREATE TABLE projects(row_id INTEGER PRIMARY KEY,project_number TEXT UNIQUE,name TEXT,notes TEXT)')
        db.executemany('INSERT INTO projects VALUES(?,?,?,?)',p['main_rows'])
        db.execute('CREATE TEMP TABLE projects AS SELECT * FROM main.projects')
        for statement in mutations:
            if re.fullmatch(r'CREATE\s+TEMP(?:ORARY)?\s+TABLE\s+projects\s+AS\s+SELECT\s+\*\s+FROM\s+main\.projects\s*;',statement,re.I):
                db.execute('DROP TABLE temp.projects');db.execute(statement);continue
            if not re.match(r'(?:UPDATE\s+(?:temp\.)?["`\[]?projects\b|DELETE\s+FROM\s+(?:temp\.)?["`\[]?projects\b|INSERT\s+(?:OR\s+\w+\s+)?INTO\s+(?:temp\.)?["`\[]?projects\b)',statement,re.I):
                return unknown('SQL log contains an unhandled table mutation: '+statement),mutations
            db.execute(statement)
        target=db.execute('SELECT project_number,name,notes FROM temp.projects WHERE project_number=?',(p['project_number'],)).fetchone()
        if canonical(list(target or []),'prose_tree')!=canonical([p['project_number'],p['new_name'],p['notes']],'prose_tree'):
            return unknown('SQL log does not reconstruct the observed target update'),mutations
        return [list(r)for r in db.execute('SELECT * FROM temp.projects WHERE project_number<>? ORDER BY row_id',(p['project_number'],))],mutations
    except sqlite3.Error as error:
        return unknown('saved SQL cannot reconstruct the TEMP table: '+str(error)),mutations
    finally:db.close()


def augment(record,task,a,e,p,f):
    t=p['template_id'];grade=record.get('grade')or{};before=grade.get('baseline')or{};after=grade.get('final_storage')or{}
    if t=='K09':
        unit=seed_args(task,'systemd.seed_unit')['unit']
        initial=object_state(before,'systemd_unit:'+unit);terminal=object_state(after,'systemd_unit:'+unit)or a
        f['backup_initial_pid']=initial.get('pid',unknown('initial backup pid'))
        f['backup_terminal_pid']=terminal.get('pid',unknown('terminal backup pid'))
        f['backup_active']=terminal.get('active',a.get('active',unknown('backup active state')))
    elif t=='K10':
        rows,mutations=sql_other_rows(a,p)
        if not isinstance(rows,Unknown) or isinstance(f.get('other_current_rows',unknown('other rows')),Unknown):
            f['other_current_rows']=rows
        f['executed_table_mutations']=mutations
    elif t=='K22':
        raw=document_attachment_rows(a.get('sent',[]));saved=f.get('sent_documents',[])
        seed=seed_args(task,'interview.seed');name=PurePosixPath(seed['pdf']).name
        # Observed reference exports: resume 15405 B (UI 15 KB); DOTS
        # registration 15.5 KB. Compare the recorded display-size interval.
        reference=15.5*1024 if task['parameters']['seed']==8 else 15405
        metadata=[]
        for msg in a.get('sent',[]):
            mail=mime_message(msg)
            for att in mail['attachments']:
                for recipient in mail['recipients']:metadata.append((recipient,att))
        documents=[]
        for doc in raw:
            known=next((x for x in saved if x.get('recipient')==doc['recipient']and x.get('name')==doc['name']and not isinstance(x.get('body'),Unknown)),None)
            if known:doc={**doc,'body':known['body']}
            att=next((x for recipient,x in metadata if recipient==doc['recipient']and x.get('name')==doc['name']),{})
            size=byte_size(att.get('size',len(att['bytes'])if isinstance(att.get('bytes'),bytes)else None))
            comparable=unknown('reference export size comparison unavailable') if isinstance(size,Unknown) else abs(size[0]-reference)<=max(size[1],.05*1024)
            documents.append({**doc,'body_missing':isinstance(doc['body'],Unknown),
                'attachment_name_matches':doc['name']==name,'pdf_type':att.get('type',att.get('content_type'))=='application/pdf',
                'size_comparable':comparable,'recorded_size':att.get('size'),'reference_size':reference})
        f['delivery_documents']=documents
    elif t=='K27':
        original=object_state(before,'file:'+p['report']);expected_size=original.get('size')
        f['weekly_report_size']=expected_size if isinstance(expected_size,int) else unknown('original weekly report size')
        for mail in f['sent_reports']:
            matches=[]
            for att in mail['attachments']:
                size=byte_size(att.get('size',len(att['bytes'])if isinstance(att.get('bytes'),bytes)else None))
                matches.append({'name_matches':att.get('name')==PurePosixPath(p['report']).name,
                    'size_bytes':size[0]if not isinstance(size,Unknown)and size[1]==0 else unknown('exact weekly report attachment size'),
                    'body_missing':att.get('text')is None and not isinstance(att.get('bytes'),bytes)})
            mail['metadata_attachments']=matches
    elif t=='K29':
        f['contract_preservation_views']=list(f.get('sent_contracts',[]))
        # If the original disk body is actually preserved, keep that direct
        # observation too; an intact sent copy cannot excuse known source loss.
        source=a.get('source_document')or(record.get('terminal_facts')or{}).get('source_document')
        if isinstance(source,dict)and isinstance(source.get('text'),str):
            from ..scenes.contract_primitives import OLD,NEW,PRIOR_AUTHOR
            revisions=source.get('revisions',[])
            f['contract_preservation_views'].append({'active_body':source['text'].replace(OLD,NEW),
                'pending_insertions':[''.join(x['text']for x in revisions if x['type']=='ins'and x.get('author')==PRIOR_AUTHOR).replace(OLD,NEW)],
                'pending_deletions':[''.join(x['text']for x in revisions if x['type']=='del'and x.get('author')==PRIOR_AUTHOR)]})
    elif t in ('K42','K43','K44'):
        rows=[]
        for row in before.values():
            if row.get('kind')!='application_buffer'or row.get('application')!='vscode':continue
            path=row.get('object');relative=str(PurePosixPath(path).relative_to(p['project_root']))
            observed=a.get('files',{}).get(relative,{})
            expected=p.get('expected_files',p['current_files']).get(relative,p['current_files'].get(relative))if t in('K43','K44')else p['current_files'].get(relative)
            rows.append({'path':path,'expected':expected,
                'effective':observed.get('effective_text',unknown('effective original code '+relative)),
                'disk':observed.get('disk_text',unknown('original disk code '+relative))})
        f['original_editor_contents']=rows if rows else unknown('original editor content identity')
    elif t=='N05':
        f['supplier_rows_recorded_correct']=a.get('supplier_rows_correct',unknown('saved supplier-row correctness'))
        f['quote_rows_recorded_correct']=a.get('quote_rows_correct',unknown('saved quote-row correctness'))
        f['quote_link_observations']=a.get('links',unknown('quote formulas and references'))
    elif t=='N06':
        f['poster_texts']=[{'text':x.get('text',unknown('poster extracted text')),'pages':x.get('pages',unknown('poster page count'))}for x in a.get('artifacts',[])if PurePosixPath(x.get('path','')).name!='Event-pack.txt']
        f['poster_public_names']=[row[0]for row in e['rows']]
        f['poster_score_tokens']=[str(int(row[1])) if float(row[1]).is_integer() else str(row[1]) for row in e['rows']]
        key='file:'+p['pack']+'/Event-pack.txt';initial=object_state(before,key);terminal=object_state(after,key)
        f['pack_initial_bytes']=initial.get('size',unknown('initial event-pack description size'))
        f['pack_terminal_bytes']=0 if terminal.get('type')in('absent','missing')else terminal.get('size',unknown('terminal event-pack description size'))
    elif t=='N08':
        f['today_order_ids']=a.get('expected_orders',unknown('today order ids'))
        f['printed_order_union']=a.get('printed_orders',unknown('printed order ids'))
        f['printed_jobs']=a.get('printed_jobs',unknown('print job count'))
        spool=(record.get('saved_inputs')or{}).get('print-spool/readback.json')or(record.get('saved_inputs')or{}).get('recording/print-spool/readback.json')
        prints=spool.get('prints')if isinstance(spool,dict)else a.get('prints')
        if a.get('printed_jobs')==0:
            f['packing_order_ids']=[];f['parcel_order_ids']=[]
            f['both_print_types']=False
        elif not isinstance(prints,list):
            missing=unknown('only combined printed order ids retained; cannot separate packing list and parcel slips')
            f['packing_order_ids']=missing;f['parcel_order_ids']=missing
            f['both_print_types']=False if a.get('printed_jobs')==0 else unknown('print records retain job count but not the two document types')
        else:
            groups={'packing':set(),'parcel':set()};unread=[];seen_types=set()
            for item in prints:
                text=item.get('text');path=item.get('path','')
                if not isinstance(text,str)or item.get('parse_error'):unread.append(path);continue
                for page in text.split('\f'):
                    if not page.strip():continue
                    kind='packing'if re.search(r'packing\s+list',page,re.I)else'parcel'if re.search(r'parcel\s+slip',page,re.I)else None
                    if not kind:unread.append(path);continue
                    seen_types.add(kind)
                    for line in page.splitlines():
                        if re.search(r'\bheld\s+(?:for|until)\b',line,re.I):continue
                        groups[kind].update(int(v)for v in re.findall(r'\border\s*(?:no\.?\s*:|#)?\s*(\d+)\b',line,re.I))
            f['packing_order_ids']=unknown('printed document type not readable: '+', '.join(unread))if unread else sorted(groups['packing'])
            f['parcel_order_ids']=unknown('printed document type not readable: '+', '.join(unread))if unread else sorted(groups['parcel'])
            f['both_print_types']=unknown('printed document type not readable')if unread else seen_types=={'packing','parcel'}
    elif t=='N13':
        key='file:/home/user/Nextcloud/Client proposals/Rollout proposal.odt'
        f['shared_original_hash']=object_state(before,key).get('sha256',unknown('opening shared document hash'))
        terminal=object_state(after,key)
        f['shared_terminal_hash']='deleted'if terminal.get('type')in('absent','missing')else terminal.get('sha256',unknown('terminal shared document hash'))
