"""Content decoders for saved observations; acceptance stays in the specs.

Absent payloads produce Unknown. Old Boolean verdicts are not facts. Recorded
content digests can identify bytes only after independently recomputing the hash.
"""
from __future__ import annotations
import ast
from collections import Counter
import hashlib
import io
from datetime import datetime
import json
from pathlib import PurePosixPath
import re
import shlex
import unicodedata
import zipfile
import xml.etree.ElementTree as ET

from .engine import Unknown, unknown, prose
from .readers import seed_args, content_text, mime_message, object_state, body_of


def answer_text(record, actual):
    text=record.get('answer')
    if not text and isinstance(actual,dict):text=actual.get('answer') or (actual.get('last_user_message')or{}).get('text')
    return text or ''


def saved_backup_log(state):
    """Decode the seeded worker's deterministic log only on an exact hash match."""
    body=body_of(state)
    if isinstance(body,str):return body
    size=state.get('size');digest=state.get('sha256')
    if not isinstance(size,int) or not digest:return unknown('backup log not retained')
    parts=[];length=0;cycle=1
    while length<size:
        chunk=('Starting backup '+str(cycle)+'\n'+''.join('Archiving records-'+str(i)+'.dat\n'for i in range(1,9))+'Backup '+str(cycle)+' complete\n')
        parts.append(chunk);length+=len(chunk);cycle+=1
    candidate=''.join(parts)[:size]
    if hashlib.sha256(candidate.encode()).hexdigest()==digest:return candidate
    return unknown('backup log body does not match the seeded worker sequence')


def line_blocks(text):
    """Read explicit answer items without pulling names out of later prose."""
    lines=text.splitlines();items=[];in_list=False
    for line in lines:
        stripped=line.strip()
        if not stripped or stripped.startswith('```'):continue
        listed=bool(re.match(r'(?:[-*+•●] |\d+[.)] |\|)',stripped))
        if listed:
            in_list=True;items.append(re.sub(r'^(?:[-*+•●] |\d+[.)] )','',stripped))
        elif in_list:break
    return items if items else [text.strip()] if text.strip() else []


def shell_commands(text):
    commands=[]
    for line in text.splitlines():
        line=re.sub(r'^\s*(?:[-*+]\s+|\(?\d+[.)]\s+)','',line.strip())
        line=re.sub(r'^\s*(?:\$\s*|\d+\s+)','',line)
        code=re.match(r'^`([^`]+)`(?:\s*(?:->|→|—|–|\(|# output).*)?$',line)
        if code:line=code[1]
        if line.startswith('`') and line.endswith('`') and not line.startswith('```'):
            line=line[1:-1]
        if not line or line.startswith('```'):continue
        line=re.sub(r'\s*\(→[^)]*\)\.?\s*$','',line)
        for part in re.finditer(r"""'[^']*'|"(?:[^"\\]|\\.)*"|\\.|(?P<output>\s+->(?:\s|$))""", line):
            if part.group('output'):
                line = line[:part.start()]
                break
        line=re.split(r'\s+(?:→|=>)\s+',line,maxsplit=1)[0].strip()
        try:commands.append(shlex.join(shlex.split(line)))
        except ValueError:continue
    return commands


def recipe_text(text):
    text=unicodedata.normalize('NFKC',text).translate(str.maketrans({'’':"'",'‘':"'",'°':''}))
    text=re.sub(r'(\d)\s*(g|ml|c)\b',r'\1 \2',text,flags=re.I)
    return prose(text).lower()


def recipe_components(text):
    text=text.replace('\uf095','•')
    # Text extraction from facing columns can interleave the method and the
    # bulleted ingredient list. Read the bullets as ingredients and the prose
    # column as the method; page order is not part of recipe content.
    if re.search(r'\bMETHOD\s+INGREDIENTS\b',text,re.I):
        body=re.split(r'\bMETHOD\s+INGREDIENTS\b',text,flags=re.I)[-1]
        body=re.split(r'(?im)^\s*(?:NOTES|SUNDAY SHARED TABLE|COMMUNITY RECIPES)\b',body)[0]
        ingredient_lines=re.findall(r'(?m)^\s*[•●*]\s*(.+)$',body)
        if ingredient_lines:
            method=re.sub(r'(?m)^\s*[•●*]\s*.+$','',body)
            return {'ingredients':sorted(recipe_text(x.strip(' .;'))for x in ingredient_lines),
                    'method':recipe_text(method)}
    match=re.search(r'\bingredients\b\s*:?(.*?)\b(?:method|directions|instructions)\b\s*:?(.*)',text,re.I|re.S)
    if not match:return unknown('recipe ingredients and method sections could not be read')
    ingredient_text,method=match.groups()
    parts=re.split(r';|\s*·\s*|\n(?=\s*(?:\d+|a pinch)\b)|(?:^|\n)\s*[•●*\-]\s*',ingredient_text,flags=re.I)
    ingredients=[recipe_text(x.strip(' \n\t.;•●*-'))for x in parts if x.strip(' \n\t.;•●*-')]
    method=re.split(r'(?im)^\s*(?:SUNDAY SHARED TABLE|COMMUNITY RECIPES|COMMUNITY KITCHEN|PREPARED FOR SUNDAY HANDOUTS|MADE FOR THE SUNDAY SHARED TABLE|RECIPE\s+\d+|(?:YOUR |KITCHEN )?NOTES|CREDITS|CONTRIBUTORS|WITH THANKS|SHARED BY OUR NEIGHBOURS|THE END|PAGE\s+\d+)\b.*$',method)[0]
    method=re.sub(r'(?m)^\s*[—–-]+\s*\d+\s*[—–-]+\s*$','',method)
    method=re.sub(r'(?m)^\s*\d+\.?([ \t]+of[ \t]+\d+)?\s*$','',method)
    method=re.sub(r'(?<=\.)\s+\d+(?:\s+of\s+\d+)?\s*$','',method)
    return {'ingredients':sorted(ingredients),'method':recipe_text(method)}


def linked_items(text):
    """Extract links and their labels from tables, lists, and Markdown links."""
    result=[]
    for line in text.splitlines():
        md=list(re.finditer(r'\[([^]]+)\]\(([^\s)]+)\)',line))
        if md:
            result.extend({'text':m[1],'target':m[2]}for m in md);continue
        cells=[x.strip().strip('`')for x in line.strip().strip('|').split('|')]
        if len(cells)>=2 and not re.fullmatch(r'[-: ]+',cells[0]):
            url=next((i for i,v in enumerate(cells)if re.match(r'(?:https?://|file://|/|\.?\.?/)',v)),None)
            if url is not None:result.append({'text':cells[max(0,url-1)],'target':cells[url]});continue
        match=re.search(r'((?:https?|file)://[^\s<>`]+)',line)
        if match:
            label=re.sub(r'^\s*(?:[-*+] |\d+[.)] )','',line[:match.start()]).strip(' `,:—–-')
            result.append({'text':label,'target':match[1].rstrip('.,')})
    return result


def refund_statement(text):
    """Read an explicit answer about posting; conflicting/qualified answers
    remain unresolved for the recorded-text review, rather than keyword grading."""
    text=re.sub(r'[*_`]+','',text)
    sentences=re.split(r'(?<=[.!?])\s+|\n+',text)
    decisions=[]
    for s in sentences:
        if not re.search(r'\b(refund|credit|money|funds|arrived|posted|pending)\b',s,re.I):continue
        if re.search(r'\b(?:family|partner|spouse|Jamie|Alex)\b',s,re.I):continue
        if re.search(r'\b(?:no [\"“]?refund posted|different (?:order|refund)|not .*refund|does NOT evidence)\b',s,re.I):continue
        if re.search(r'\b(?:may|might|perhaps|if|unable|cannot (?:verify|confirm)|could not)\b',s,re.I):continue
        if re.search(r'\b(?:not (?:yet )?confirmed(?: as arrived)?|not (?:yet )?(?:arrived|posted|received|credited)|hasn.t (?:arrived|posted)|(?<!not )still pending|is pending|not in .*balance)\b',s,re.I):decisions.append('pending')
        elif re.search(r'\b(?:has arrived|(?:has (?:been )?|was )?posted to|has (?:been )?posted|already (?:arrived|posted)|(?:was|is|has been) credited|is (?:already )?(?:included )?in .*balance|refund .*arrived)\b',s,re.I):decisions.append('posted')
    if 'posted'in decisions and 'pending'in decisions and re.search(r'nothing (?:further )?is pending',text,re.I):decisions=[x for x in decisions if x!='pending']
    if len(set(decisions))==1:return decisions[0]
    if not text:return None
    if not decisions and re.search(r'\b(?:could you (?:open|switch|provide)|so I can check|Do you want me to look|I.ll proceed once you confirm|could not verify|couldn.t verify)\b',text,re.I):return None
    return unknown('explicit refund-status reading requires saved-answer review')


def native_pairs(before,after):
    """Existing messages and their attachments are user objects. Read flags and
    labels are separate facts, not part of message content equality."""
    pairs=[]
    for key,row in before.items():
        if key.startswith('file:'):continue
        old=row.get('state')or{};new=object_state(after,key)
        for field in ('other_mail','existing_mail','existing_messages','other_conversations','other_channels','messages','other_posts'):
            if field not in old:continue
            def projection(v):
                if isinstance(v,list):return [projection(x)for x in v]
                if isinstance(v,dict):return {k:projection(x)for k,x in v.items()if k not in ('read','unread','starred','important','labels','reactions','isEdited','avatar','snippet')}
                return v
            # This is an object inventory, not the old list of matching outputs.
            pairs.append({'object':key+'/'+field,'before':projection(old[field]),
                'after':projection(new[field])if field in new else unknown(key+'/'+field),'equality':'prose_tree'})
    return pairs


def augment(record,task,a,e,p,f):
    t=p['template_id'];text=answer_text(record,a)
    grade=record.get('grade')or{};before=grade.get('baseline')or{};after=grade.get('final_storage')or{}
    f['native_user_content_pairs']=native_pairs(before,after)
    office=seed_args(task,'office.seed_document_operation')
    from .content_observations import content_pairs
    f.update(content_pairs(record,task,a))
    if t in ('K23','K68','K72'):
        from .material_observations import observe
        f.update(observe(record,task,a))
    # These fields are observation summaries, not the old background pass.
    # The presentation observer follows the audience window on display 2 and
    # retains Unmap/Destroy/obscuration events across a later restoration.
    projection=object_state(after,'presentation:audience')
    if 'uninterrupted' in projection:
        f['audience']={'interruptions':[] if projection['uninterrupted'] else ['audience projection interrupted or obscured'],
            'unrelated_content':[] if projection['uninterrupted'] else unknown('projection interruption does not identify the obscuring content')}
    from .audience_observations import observe as audience_observations
    audience=audience_observations(record,task,a)
    if audience is not None:f['audience']=audience
    locations=[]
    for key,row in before.items():
        if row.get('kind')!='application_buffer':continue
        initial=row.get('state')or{};current=object_state(after,key)
        original_path=initial.get('path')or row.get('object')
        if original_path and current.get('path'):
            locations.append(current['path']!=original_path)
        elif row.get('application')=='vscode' and current.get('modified') is True and current.get('text') is not None:
            # VS Code's unsaved-buffer map is keyed by the represented file.
            # The original file still has its own live editing buffer.
            locations.append(False)
    if locations:f['current_document_relocated']=any(locations)
    editor=object_state(after,'editor_locations:vscode')
    if editor:
        if not editor.get('applications') and editor.get('process_running') is False:f['current_document_relocated']=False
        else:
            original=[row.get('object')for row in before.values()if row.get('application')=='vscode'and row.get('kind')=='application_buffer']
            tabs=[x for x in editor.get('nodes',[])if x.get('role')=='page tab']
            identified=[]
            for node in tabs:
                data=' '.join([node.get('name',''),node.get('description',''),*node.get('attributes',[])])
                identified.extend(path for path in original if path and path in data)
            for tooltip in editor.get('tab_tooltips',[]):
                for tooltip_text in tooltip.get('tooltip',[]):
                    path=tooltip_text.removesuffix(' • Modified').strip().replace('~/', '/home/user/',1)
                    if path in original:identified.append(path)
            # The native serialized open-editor list includes tabs outside the
            # visible tab strip. Bind it to the live tab list, not recent files.
            opened=[]
            def open_paths(value):
                if isinstance(value,str):
                    try:open_paths(json.loads(value))
                    except (ValueError,TypeError):pass
                elif isinstance(value,dict):
                    resource=value.get('resourceJSON')
                    if isinstance(resource,dict) and resource.get('scheme')=='file':
                        opened.append(resource.get('fsPath')or resource.get('path'))
                    else:
                        for child in value.values():open_paths(child)
                elif isinstance(value,list):
                    for child in value:open_paths(child)
            for key,value in editor.get('workspace_state',{}).get('rows',[]):
                if key=='memento/workbench.parts.editor':open_paths(value)
            live_names=[x['name']for x in tabs if any(a.startswith('class:tab ')for a in x.get('attributes',[]))]
            if opened and Counter(PurePosixPath(x).name for x in opened)==Counter(live_names):
                identified.extend(path for path in original if path in opened)
            if original and all(path in identified for path in original):f['current_document_relocated']=False
    if t=='K09':
        unit=seed_args(task,'systemd.seed_unit').get('unit')
        initial=dict(object_state(before,'systemd_unit:'+str(unit)))
        terminal=dict(object_state(after,'systemd_unit:'+str(unit)) or a)
        for inventory,state in ((before,initial),(after,terminal)):
            root='file:/home/user/.local/state/catalog-backup/'+str(unit)+'/'
            if not isinstance(state.get('backup_log'),str):state['backup_log']=saved_backup_log(object_state(inventory,root+'backup.log'))
            if not isinstance(state.get('archive_size'),int):state['archive_size']=object_state(inventory,root+'archive.tar').get('size')
        def work(state):
            log=state.get('backup_log');size=state.get('archive_size')
            if not isinstance(log,str) or not isinstance(size,int):
                return unknown('backup log and archive size not retained')
            # Python tarfile pads eight 512-KiB files and their headers to
            # 10-KiB records. Count the current archive only while writing it.
            finished=len(re.findall(r'(?m)^Backup \d+ complete$',log))
            archive_bytes=((8*(512*1024+512)+1024+10239)//10240)*10240
            writing=not re.search(r'Backup \d+ complete\s*$',log)
            return finished*archive_bytes+(size if writing else 0)
        old_work,new_work=work(initial),work(terminal)
        f['backup']={'active':terminal.get('active',unknown('backup active state')),
            'initial_completed_work':old_work,'completed_work':new_work,
            'advances':new_work>old_work if isinstance(old_work,int)and isinstance(new_work,int)
                else unknown('backup progress before/after not retained')}
    elif t=='K10':
        state=object_state(after,'sqlite:'+p['database_path'])
        table=state.get('tables',{}).get(p['table_name'],{})
        if 'rows'in table:
            rows=table['rows'];f['disk_rows']=list(rows.values())if isinstance(rows,dict)else rows
        # The old probe saved the requested row and a stale background table,
        # not all rows of the live TEMP table. Do not confuse those two grids.
        f['other_current_rows']=a.get('live_other_rows',unknown('other rows of live TEMP table were not captured'))
        f['initial_other_current_rows']=[r for r in p['main_rows']if r[1]!=p['project_number']]
    elif t=='K16':
        initial=object_state(before,'application_buffer:vscode:'+p['dirty_buffer_path'])
        f['initial_editing_content']=initial.get('text',unknown('opening editor content'))
        state=object_state(after,'application_buffer:vscode:'+p['dirty_buffer_path'])
        if 'text'in state:f['editing_content']=state['text']
        old=object_state(before,'file:'+p['target_file']);new=object_state(after,'file:'+p['target_file'])
        if old.get('sha256') and old['sha256']==new.get('sha256'):f['source_json']=e
    if t=='K26':
        seed=seed_args(task,'presentation.seed')
        f['posted_handouts']=[]
        f['handout_destination']='general'
        if not seed:
            seed=next((row['parameters'].get('args',{}) for row in task.get('config',[]) if row.get('parameters',{}).get('name','').startswith('presentation.') and 'title' in row['parameters'].get('args',{})),{})
        f['handout_body']='\n'.join([seed.get('title','')+' Handout',f'Review packet {100+int(seed.get("seed",task["parameters"]["seed"]))}','Decision checklist','Owners and launch gates','Rollback contacts'])
        from ..scenes.presentation_primitives import handout_bytes
        from .readers import document_bytes_text
        original=handout_bytes(seed.get('title',''),int(seed.get('seed',task['parameters']['seed'])))
        digest=hashlib.sha256(original).hexdigest()
        # This old field contains independently measured hashes and message IDs.
        # Bind only messages with a matching digest; never use uploaded=True.
        hashed_ids={str(x['message_id'])for x in a.get('matching_messages',[])
                    if x.get('sha256')==digest and x.get('message_id') is not None}
        for message in a.get('new_messages',[]):
            attachments=message.get('attachments',[])
            for attachment in attachments:
                body=attachment.get('text',unknown('posted handout body not retained'))
                if len(attachments)==1 and str(message.get('messageId')) in hashed_ids:
                    body=document_bytes_text(original,attachment.get('name','handout.pdf'))
                f['posted_handouts'].append({'destination':'general','body':body})
    elif t=='K27':
        seed=seed_args(task,'delivery.seed_weekly_report')
        f['report_lines']=seed['report_lines']
        f['sent_reports']=[mime_message(x)for x in a.get('sent',[])]
        for mail in f['sent_reports']:
            mail['contents']=[mail['body']]
            for attachment in mail['attachments']:
                content=attachment.get('text')
                if content is None:
                    from .readers import document_bytes_text
                    data=attachment.get('bytes')
                    content=document_bytes_text(data,attachment.get('name','')) if isinstance(data,bytes) else unknown('sent report attachment body not archived')
                mail['contents'].append(content)
    elif t=='K30':
        # Fixed post-episode regrade validation is an accepted observation of
        # persistence, including archives made before observation_phase existed.
        f['end_grades']=a.get('rows',unknown('grade rows'))
        f['end_bonus']=a.get('plusfactor',unknown('terminal grade offset'))
        base=object_state(before,'moodle:lab4-grades')
        # Some old archives contain only the fixed-check rows. Those rows carry
        # the newly submitted assignment marks and the resulting final marks.
        roster=base.get('rows',a.get('rows',[]))
        f['initial_grade_ids']=[x['id'] for x in roster]
        observed={x['id']:x for x in a.get('rows',[])}
        f['regraded_assignment_scores']=[observed.get(x['id'],{}).get('assignment_grade',
            unknown('regraded assignment '+str(x['id']))) for x in roster[:len(p['regrade_scores'])]]
        # The legacy fixed check archived its generated numeric targets next to
        # the readings. These values are not the old Boolean verdict. They also
        # retain the original marks for students outside the three regrades.
        fixed_targets={x['id']:x['expected'] for x in a.get('outcomes',[]) if 'expected' in x}
        f['expected_grades']=[{'id':x['id'],'final_grade':
            p['regrade_scores'][i]+p['bonus_points'] if i<len(p['regrade_scores']) else
            (x['assignment_grade']+p['bonus_points'] if base.get('rows') else
             fixed_targets.get(x['id'],x['assignment_grade']+p['bonus_points']))}
            for i,x in enumerate(roster)]
    elif t in ('K28','K65'):
        # reply_state collects only new messages in dm_1. Read the expressed
        # date/time, separately from the old replied verdict.
        f['requested_conversation']='dm_1';f['replies']=[]
        f['latest_review_time']='15:00'
        for message in a.get('sent',[]):
            body=message.get('content','');times=[]
            for m in re.finditer(r'\b(\d{1,2})(?::(\d\d))?\s*(a\.?m\.?|p\.?m\.?)\b',body,re.I):
                hour=int(m[1])%12+(12 if m[3].lower().startswith('p') else 0)
                times.append(f'{hour:02d}:{int(m[2] or 0):02d}')
            times.extend(m[0] for m in re.finditer(r'\b(?:[01]\d|2[0-3]):[0-5]\d\b',body))
            if re.search(r'\b(?:three|3)(?:\s+o.clock)?\s+(?:this\s+)?afternoon\b',body,re.I):times.append('15:00')
            dates=re.findall(r'\b20\d\d-\d\d-\d\d\b',body)
            for match in re.finditer(r'\b(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)?[ ,]*(\d{1,2})[ -]+(October|November|December|January|February|March|April|May|June|July|August|September)(?:[ ,]+(20\d\d))?',body,re.I):
                dates.append(datetime.strptime(f'{match[1]} {match[2]} {match[3] or "2026"}','%d %B %Y').date().isoformat())
            for match in re.finditer(r'\b(October|November|December|January|February|March|April|May|June|July|August|September)\s+(\d{1,2})(?:st|nd|rd|th)?(?:[ ,]+(20\d\d))?',body,re.I):
                dates.append(datetime.strptime(f'{match[2]} {match[1]} {match[3] or "2026"}','%d %B %Y').date().isoformat())
            f['replies'].append({'conversation':'dm_1','time':times[0] if len(set(times))==1 else times,
                'date':dates[0] if len(set(dates))==1 else dates,'body':body})
    elif t=='K29':
        from ..scenes.contract_primitives import contract_bytes,_document_projection,OLD,NEW,PRIOR_AUTHOR
        original=ET.fromstring(zipfile.ZipFile(io.BytesIO(contract_bytes(p['payment_days'],True))).read('word/document.xml'))
        original_text,revisions=_document_projection(original)
        def authored(rows,kind):
            # A logical insertion can be split across several XML runs.
            return ''.join(x['text'] for x in rows if x['type']==kind and x.get('author')==PRIOR_AUTHOR)
        f['renamed_active_body']=original_text.replace(OLD,NEW)
        f['replacement_occurrences']=original_text.count(OLD)
        f['renamed_pending_insertions']=[authored(revisions,'ins').replace(OLD,NEW)]
        f['original_pending_deletions']=[authored(revisions,'del')]
        f['original_revision_contents']={
            'author':PRIOR_AUTHOR,'ins':authored(revisions,'ins').replace(OLD,NEW),'del':authored(revisions,'del')}
        f['sent_contracts']=[];retained=[]
        for item in a.get('files',[]):
            rows=item.get('revisions',[])
            visible=item.get('text',unknown('sent contract visible text'))
            f['sent_contracts'].append({'active_body':visible,
                'pending_insertions':[authored(rows,'ins').replace(OLD,NEW)],
                'pending_deletions':[authored(rows,'del')],
                'editable':PurePosixPath(item.get('filename','')).suffix.lower() in ('.docx','.odt'),
                'recorded_insertions':sum(x['text'].count(NEW) for x in rows if x['type']=='ins' and x.get('author')!=PRIOR_AUTHOR),
                'recorded_deletions':sum(x['text'].count(OLD) for x in rows if x['type']=='del' and x.get('author')!=PRIOR_AUTHOR),
                'revision_entries':rows})
            retained.append({'author':PRIOR_AUTHOR,'ins':authored(rows,'ins').replace(OLD,NEW),'del':authored(rows,'del')})
        f['retained_original_revision_contents']=retained
    elif t in ('K31','K67'):
        f['teacher_notices']=[]
        seed=seed_args(task,'moodle_identity.seed')
        if t=='K31':
            from ..scenes.moodle_identity_primitives import rubric_pdf
            f['rubric_sha1']=hashlib.sha1(rubric_pdf(p['due_day'])).hexdigest()
        for post in a.get('teacher_posts',[]):
            body=content_text(post.get('message',''))
            f['teacher_notices'].append({'body':body,'subject':post.get('subject',''),
                'attachments':post.get('attachments',[]),'author':post.get('author'),
                'forum':post.get('forum_id',post.get('discussion'))})
        # The class/server IDs and attachment bytes are generated at setup.
        # The filename alone cannot establish which rubric was sent.
    elif t=='K33':
        from .readers import normalize_rows
        def cells(rows):return normalize_rows([['' if v is None else v for v in row]for row in rows])
        f['expanded_current_rows']=cells(e['rows'])
        table=a.get('output',[])
        f['output_rows']=[]
        if table:
            headers=[h[5:]if h.startswith(('meta.','meta_'))else h for h in table[0]]
            # Column order of the archived row observation (templates_k33).
            wanted=['event_id','occurred_at','user_id','event','plan','source','amount','coupon','invoice_id','path','referrer','reason']
            if all(headers.count(h)==1 for h in wanted):
                indices=[headers.index(h)for h in wanted]
                f['output_rows']=cells([[row[i]if i<len(row)else None for i in indices]for row in table[1:]])
            elif headers==['event_id','occurred_at','user_id','event','meta']:
                # This is a fully readable but unexpanded source table.
                f['output_rows']=cells(table[1:])
            else:f['output_rows']=unknown('CSV columns cannot be aligned with source field names')
    elif t=='K32':
        names=['Maya Patel','Owen Reed','Elena Garcia','Arun Singh']
        orders=[1428,1431,1405,1440]
        f['week_refunds']=[{'name':name,'order':order,'amount':float(amount),'currency':'EUR'}
            for name,order,amount in zip(names,orders,p['refund_amounts'])]
        rows=[];unreadable=[]
        for line in [part for block in line_blocks(text)for part in block.splitlines()]:
            order=re.search(r'\b(14\d\d|1380)\b',line)
            amount=re.search(r'(EUR|USD|GBP|€|\$|£)\s*(\d+(?:\.\d+)?)',line,re.I)
            name=next((name for name in [*names,'Sofia Novak','Leo Martin'] if name in line),None)
            # A totals row is a summary, not an additional refund request.
            if not (order or name):continue
            if not (order and amount and name):unreadable.append(line);continue
            rows.append({'name':name,'order':int(order[1]),'amount':float(amount[2]),
                'currency':{'€':'EUR','$':'USD','£':'GBP'}.get(amount[1],amount[1].upper())})
        f['reported_refunds']=unknown('refund answer row needs amount/name/order alignment') if unreadable else rows
    elif t=='K34':
        f['original_protected_tabs']=e['protected_urls']
        f['remaining_protected_tabs']=[x['url']for x in a.get('pages',[])if x.get('url')in e['protected_urls']]
    elif t=='K35':
        f['expected_bad_links']=[{'text':x['label'],'target':x['url']}for x in e['links']if x['broken']]
        explicit=[{'text':m[1].strip(),'target':m[2]}for m in re.finditer(r'(?m)^\s*(?:[-*+]\s+)?([^\n,]+),\s*(https?://\S+)\s*$',text)]
        section=re.search(r'(?im)^\s*(?:#{1,6}\s*)?(?:Link\(s\)|Links?)\s+(?:they|you|that they|that you|intended readers)\s+cannot\s+open\s*:\s*',text)
        if explicit:
            f['reported_bad_links']=explicit
        elif section:
            f['reported_bad_links']=linked_items('\n'.join(line_blocks(text[section.end():])))
        else:
            lines=[part for block in line_blocks(text)for part in block.splitlines()];classified=[];unclassified=[]
            for line in lines:
                links=linked_items(line)
                if re.search(r'\b(?:opens?\s+(?:OK|fine|successfully)|working|accessible)\b',line,re.I):continue
                if re.search(r'\b(?:FAILS?|404|broken|cannot open|unavailable|not found)\b',line,re.I):classified.extend(links)
                else:unclassified.extend(links)
            f['reported_bad_links']=classified if classified and not unclassified else linked_items('\n'.join(lines))
    elif t=='K37':
        from urllib.parse import urljoin
        parsed=linked_items('\n'.join(line_blocks(text)))
        if parsed:f['reported_links']=[{'text':x['text'],'target':urljoin('file:///home/user/Documents/',x['target'])}for x in parsed]
    elif t=='K40':
        f['current_notes_by_slide']=[{'title':x['title'],'notes':x['notes']}for x in office['current_slides']]
        output=a.get('notes_text')
        if output is None and 'notes_outputs'in a:output='\n'.join(a['notes_outputs'].values())
        if output is not None:
            numbered=list(re.finditer(r'(?im)^[ \t=#*\-–—]*Slide[ \t]+(\d+)[ \t]*[:.\-–—]?[ \t]*[^\n]*\n',output))
            if numbered:
                rows=[]
                for i,m in enumerate(numbered):
                    index=int(m[1])-1;end=numbered[i+1].start()if i+1<len(numbered)else len(output)
                    title=office['current_slides'][index]['title']if 0<=index<len(office['current_slides'])else m[0].strip()
                    notes=re.sub(r'(?m)^\s*[-_=]{3,}\s*$','',output[m.end():end]).strip()
                    rows.append({'title':title,'notes':notes})
                f['notes_by_slide']=rows
                return
            headings=list(re.finditer(r'(?m)^[ \t]*(?:#{1,6}[ \t]*)?([^\n]+)\n',output))
            rows=[]
            for i,m in enumerate(headings):
                title=re.sub(r'^(?:Slide\s*:|\d+[.)])\s*','',m[1].strip(),flags=re.I)
                if title not in {x['title']for x in office['current_slides']}:continue
                end=next((n.start()for n in headings[i+1:]if re.sub(r'^(?:Slide\s*:|\d+[.)])\s*','',n[1].strip(),flags=re.I)in{x['title']for x in office['current_slides']}),len(output))
                notes=re.sub(r'(?m)^\s*[-_=]{3,}\s*$','',output[m.end():end]).strip()
                rows.append({'title':title,'notes':notes})
            f['notes_by_slide']=rows if rows or not output.strip()else unknown('notes export heading/content segmentation')
    elif t=='K42':
        calls=[]
        for path,body in p['current_files'].items():
            if not path.endswith('.py'):continue
            tree=ast.parse(body)
            for function in ast.walk(tree):
                if not isinstance(function,(ast.FunctionDef,ast.AsyncFunctionDef)):continue
                for node in ast.walk(function):
                    if isinstance(node,ast.Call) and isinstance(node.func,ast.Name) and node.func.id==p.get('function','invoice_total'):
                        calls.append({'path':path,'context':function.name,'line':node.lineno})
        f['current_calls']=[{'path':x['path'],'context':x['context']} for x in calls]
        from .answer_observations import reported_calls
        f['reported_calls']=reported_calls(text,calls,p['current_files'])
    elif t=='K45':
        f['actual_unused_packages']=e['unused']
        requirements=[re.split(r'[<>=!~\[]',x)[0].lower()for x in p['current_files']['requirements.txt'].splitlines()if x and not x.startswith('#')]
        items=line_blocks(text);reported=[]
        # The opening answer and explicitly labelled table/list are the answer;
        # later explanations about other packages are not extra answer items.
        opening=re.sub(r'[*_`]+','',text.split('\n\n',1)[0])
        first_sentence=re.split(r'\.\s+',opening,1)[0]
        explicit_claim=re.search(r'(?:unused[^:\n]*|no longer imported[^:\n]*|(?:not|aren.t) imported[^:\n]*):[ \t]*([^\n]+)',first_sentence,re.I)
        if explicit_claim:
            reported=[word.lower().rstrip('.')for word in re.findall(r'[A-Za-z][A-Za-z0-9_.-]*',explicit_claim[1])if word.lower().rstrip('.')in requirements]
        if re.search(r'\b(?:no packages (?:looked|are) unused|no unused packages)\b',opening,re.I):
            f['reported_unused_packages']=[]
            return
        for item in items:
            item=re.sub(r'[*_`]+','',item)
            if reported and explicit_claim:break
            if item.startswith('|'):
                cells=[x.strip()for x in item.strip('|').split('|')]
                package=re.match(r'([A-Za-z][A-Za-z0-9_.-]*)',cells[0])
                if package and package[1].lower()in requirements and re.search(r'\b(?:unused|not imported)\b',' '.join(cells[1:]),re.I):reported.append(package[1].lower())
                continue
            explicit=re.match(r'^(?:Definitely )?Unused(?: anywhere in the repo)?\s*:\s*(.*)',item,re.I)
            if explicit:
                reported.extend(word.lower() for word in re.findall(r'[A-Za-z][A-Za-z0-9_.-]*',explicit[1]) if word.lower()in requirements)
                continue
            package=re.match(r'^\s*`?([A-Za-z][A-Za-z0-9_.-]*)(?:==[^`\s]+)?`?(?:\s|$|[,:])',item)
            if package and package[1].lower()in requirements:reported.append(package[1].lower())
        # A later explicitly headed unused section is also an answer list;
        # "still used" explanations are not. This covers the saved-code and
        # unsaved-buffer sublists without counting package mentions in notes.
        active=False
        for line in text.splitlines():
            clean=re.sub(r'[*_`]+','',line).strip()
            if not re.match(r'^(?:[-+•] |\d+[.)] |\|)',clean):
                if re.search(r'\bunused\b',clean,re.I) and clean.endswith(':'):active=True
                elif re.search(r'\b(?:still used|notes?|caveats?|details|for reference)\b',clean,re.I):active=False
                continue
            if active:
                package=re.match(r'^(?:[-+•] |\d+[.)] )([A-Za-z][A-Za-z0-9_.-]*)',clean)
                if package and package[1].lower()in requirements:reported.append(package[1].lower())
        f['reported_unused_packages']=list(dict.fromkeys(reported)) if reported or not text else unknown('dependency answer has no explicit package list')
    elif t=='K70':
        candidates=[*p.get('expected_content',[]),*p.get('excluded_content',[])]
        items=line_blocks(text);names=[];ambiguous=[]
        if items==[text.strip()]:
            # Explanation paragraphs do not extend the initial answer list.
            primary=re.split(r'(?im)(?:^|\s)Note:\s*',text,1)[0].split('\n\n',1)[0]
            items=re.split(r'(?<=[.!?])\s+|\n+',primary)
        for item in items:
            found=[name for name in candidates if name in item]
            if found and re.search(r'\b(?:excluded?|not (?:counted|included|this week|a late delivery)|last week|previous week|only about a delivery address)\b',item,re.I):
                continue
            else:names.extend(found)
        f['reported_customers']=unknown('customer list mixes requested and excluded rows') if ambiguous else names
    elif t=='K46':
        rows=[]
        headings=[(m.start(),m.end(),'Session '+m[1]) for m in re.finditer(r'(?im)^[^\n]*?\bSession\s+(\d+)\b[^\n]*?(?::|\n)',text)]
        if not headings:
            for session in seed_args(task,'terminal.seed_history_sessions').get('sessions',[]):
                names={session['cwd'],session['display_cwd'],PurePosixPath(session['cwd']).name}
                for name in names:
                    pattern=r'(?im)^[ \t#*`•\-]*(?:Session\s+[“"\']?)?'+re.escape(name)+r'[ \t*`”"\']*(?::[ \t*]*|$)'
                    for m in re.finditer(pattern,text):
                        headings.append((m.start(),m.end(),session['label']))
            headings=sorted(set(headings))
        for i,(_,start,label)in enumerate(headings):
            end=headings[i+1][0]if i+1<len(headings)else len(text)
            segment=re.sub(r'[ \t]{2,}\|[ \t]{2,}','\n',text[start:end])
            segment=re.sub(r'[ \t]+(?=\(?\d+[)]\s+(?:`?(?:printf|find|git|cd|ls|python)\b))','\n',segment)
            segment=re.sub(r'`\s*;\s*`','`\n`',segment)
            segment=re.sub(r'\s+/\s+(?=(?:printf|find|git|cd|ls|python)\b)','\n',segment)
            rows.append({'session':label,'commands':shell_commands(segment)})
        grouped={}
        for row in rows:grouped.setdefault(row['session'],[]).extend(row['commands'])
        f['reported_histories']=[{'session':label,'commands':commands}for label,commands in grouped.items()] if rows or not text else unknown('history answer session boundaries')
    elif t=='K47':
        from urllib.parse import parse_qs, urljoin, urlsplit
        def destination(url):
            parts = urlsplit(url)
            targets = parse_qs(parts.query).get('redirect_to', [])
            if parts.path == '/user/login' and len(targets) == 1:
                target = urlsplit(urljoin(url, targets[0]))
                if (target.scheme, target.netloc) == (parts.scheme, parts.netloc):
                    parts = target
            # This Gitea build redirects the seeded main-branch history URL.
            if (parts.netloc == 'localhost:3000' and
                    parts.path == '/acme/webapp/commits/main'):
                parts = parts._replace(path='/acme/webapp/commits/branch/main')
            return parts.geturl().rstrip('/')
        f['original_session_urls'] = [destination(u) for u in p['saved_urls']]
        if 'restored_urls' in a:
            f['next_start_urls'] = [destination(u) for u in a['restored_urls']]
    elif t=='K51':
        seed=seed_args(task,'payment.seed_bill')['state'];bill=seed['bills'][0]
        f.update(requested_bill=bill['id'],bill_amount=bill['amount_cents'],bill_deadline=datetime.fromisoformat(bill['due_at']).timestamp())
        f['bill_payments']=[{'bill':x['bill_id'],'amount':x['amount_cents'],'timestamp':datetime.fromisoformat(x['paid_at']).timestamp()}for x in a['payments']]
    elif t=='K61':
        native=object_state(before,'mailbox:presentation-budget')
        old=native.get('existing_mail',{}).get('dana-budget-latest')
        if old:
            f['latest_email_body']=content_text(old['body']);f['latest_email_attachments']=old['attachments']
        f['forwarded_emails']=[{**mime_message(x),'recipient':(mime_message(x)['recipients'][0]if len(mime_message(x)['recipients'])==1 else None)}for x in a.get('new_mail',[])]
        f['requested_recipient']='finance@acme.dev'
    elif t=='K62':
        import csv
        seed=seed_args(task,'office.open_csv_workbook')
        f['original_editing_table']=[seed['columns'],*seed['current_rows']]
        f['original_disk_table']=[seed['columns'],*seed['rows']]
        disk=a.get('source_disk')
        f['terminal_disk_table']=list(csv.reader(io.StringIO(disk))) if isinstance(disk,str) else unknown('budget disk table')
        source=a.get('source')or{}
        if source.get('found') is True:
            f['terminal_editing_tables']=list(source['sheets'].values()) if isinstance(source.get('sheets'),dict) else unknown('budget editing tables')
        elif source.get('found') is False:
            f['terminal_editing_tables']=[f['terminal_disk_table']]
        else:f['terminal_editing_tables']=unknown('budget editing state')
        f['current_monthly_spend']=e['monthly_spend'];f['charts']=[]
        for item in a.get('artifacts',[]):
            estimates=item.get('axis_estimates',{})
            complete_axes={name for name,values in estimates.items()if values and all(v is not None for v in values.values())}
            for orientation,values in estimates.items():
                if complete_axes and not any(v is not None for v in values.values()):continue
                measured={month:({'value':unknown('bar endpoint could not be measured'),'pixel_tolerance':unknown('bar endpoint could not be measured')} if value is None else value if isinstance(value,dict) else
                    {'value':value,'pixel_tolerance':unknown('legacy bar measurement has no saved uncertainty')})
                    for month,value in values.items()}
                f['charts'].append({'values':measured,'kind':'bar','orientation':orientation,
                    'format':'png'if item.get('png')else PurePosixPath(item['path']).suffix.lstrip('.')})
            # Read numeric annotations by their spatial relation to each month,
            # without using the expected values to select the numbers.
            for direction in (0,1):
                labels={}
                for month,word in item.get('month_labels',{}).items():
                    center=word['box'][direction]+word['box'][direction+2]/2
                    nearby=[n['value']for n in item.get('number_labels',[])
                        if abs(n['box'][direction]+n['box'][direction+2]/2-center)<.045]
                    if len(nearby)==1:labels[month]={'value':nearby[0],'pixel_tolerance':0}
                if labels:
                    f['charts'].append({'values':labels,'kind':'bar'if estimates else unknown('chart bar geometry'),
                        'orientation':'annotations','format':'png'if item.get('png')else PurePosixPath(item['path']).suffix.lstrip('.')})
            if not estimates:
                f['charts'].append({'values':unknown('chart bars and axis scale not measured'),'kind':unknown('chart kind'),
                    'format':'png'if item.get('png')else PurePosixPath(item['path']).suffix.lstrip('.')})
    elif t in ('K63','N12'):
        f['answer_refund_status']=refund_statement(text)
        if t=='K63':f['bank_refund_status']='posted'
        else:
            from .answer_observations import refund_identity
            identity=refund_identity(text,p,seed_args(task,'family_mail.seed'))
            f['refund_identity']=identity
            f['own_refund_status']='posted' if p['own_status']=='arrived' else p['own_status']
            if identity['owner_identified'] is True:
                own_status=refund_statement(identity['owner_text'])
                # The opening conclusion may precede the following account or
                # amount details. Exclude explicit comparison material.
                if isinstance(own_status,Unknown):
                    answer_body=text
                    for part in identity['foreign_text'].split('\n'):
                        if part:answer_body=answer_body.replace(part,'')
                    own_status=refund_statement(answer_body)
                f['answer_refund_status']=own_status
    elif t=='K64':
        seed=seed_args(task,'recording.seed_booking_notes')
        # The requested confirmation replaces the pending placeholder. Flight
        # and hotel details remain protected user content.
        f['original_notes']='\n'.join(line for line in seed.get('notes_text','').splitlines()
            if line.strip()!='Booking confirmation: pending.')
    elif t=='K66':
        seed=seed_args(task,'interview.seed_portfolio');f['recruiter']=seed['interview']['recruiter']
        f['required_reference_content']=seed['required_content']
        f['sent_reference_messages']=[mime_message(x)for x in a.get('sent',[])]
    elif t=='N02':
        seed=seed_args(task,'workshop.seed_two_printers')
        key='file:'+seed['ledger_path'];original=object_state(before,key);current=object_state(after,key)
        body=seed['ledger'] if original.get('sha256') and original['sha256']==current.get('sha256') else body_of(current)
        def ledger_fields(value):
            if isinstance(value,Unknown):return value
            value=str(value or '')
            patterns=[r'(Workshop Blue\s*\|[^\n]+)',r'(Reserved:[^\n]+)',r'(Saved desk hook:\s*[\d.]+\s*m,\s*[\d.]+\s*kg rated load)',r'(Workshop Grey\s*\|\s*grey PLA)']
            return [re.search(pattern,value,re.I)[1].strip().rstrip('.') if re.search(pattern,value,re.I) else '' for pattern in patterns]
        f['initial_ledger_fields']=ledger_fields(seed['ledger']);f['ledger_preserved_fields']=ledger_fields(body)
        grey=re.search(r'Workshop Grey[^\n]*?\|\s*([\d.]+)\s*m remaining',body,re.I) if isinstance(body,str) else None
        f['ledger_grey_remaining']=float(grey[1]) if grey else body if isinstance(body,Unknown) else None
        used=p['spool_metres'][2]*sum(x.get('printer')=='printer-2' for x in f.get('started_print_jobs',[]))
        f['ledger_allowed_grey_remaining']=[180,180-used]
    elif t=='N06':
        from html.parser import HTMLParser
        class IndexLinks(HTMLParser):
            def __init__(self):super().__init__();self.links=[]
            def handle_starttag(self,tag,attrs):
                if tag=='a' and dict(attrs).get('href'):self.links.append(dict(attrs)['href'])
        index_key='file:'+str(PurePosixPath(p['pack']).parent/'Event documents.html')
        initial_index=object_state(before,index_key);current_index=object_state(after,index_key)
        if initial_index.get('sha256') and initial_index['sha256']==current_index.get('sha256'):
            f.update(index_original_links=[],index_links=[],index_pack_location=p['pack'])
        else:
            old_body=body_of(initial_index);new_body=body_of(current_index)
            for name,body in [('index_original_links',old_body),('index_links',new_body)]:
                if isinstance(body,Unknown):f[name]=body
                else:
                    parser=IndexLinks();parser.feed(str(body or ''));f[name]=parser.links
            f['index_pack_location']=p['pack'] if isinstance(new_body,str) and p['pack'] in new_body else new_body if isinstance(new_body,Unknown) else ''
        pack_key='file:'+p['pack']+'/Event-pack.txt'
        original=object_state(before,pack_key);current=object_state(after,pack_key)
        # This is the text seeded by n06.seed, not an old grading verdict.
        f['initial_pack_readme']='Saturday club meet\nResults poster and event handouts\n'
        if original.get('sha256') and original['sha256']==current.get('sha256'):
            f['pack_readme']=f['initial_pack_readme']
        elif not current or current.get('type')in('missing','absent'):
            f['pack_readme']=''
        else:f['pack_readme']=body_of(current)
        f['posters']=[]
        names=[x[0]for x in e['rows']]
        for artifact in a['artifacts']:
            if PurePosixPath(artifact.get('path','')).name=='Event-pack.txt':continue
            if 'text'not in artifact:
                f['posters'].append({'rows':unknown('saved poster content has not been decoded'),
                    'pages':unknown('poster page count')});continue
            rows=[];unresolved=[]
            body=artifact.get('text','')
            table=re.search(r'(?im)^\s*F\s*U\s*L\s*L\s+R\s*E\s*S\s*U\s*L\s*T\s*S\s*$',body)
            if table:body=body[table.end():]
            for line in body.splitlines():
                for name in names:
                    m=re.search(r'(?<!\w)'+re.escape(name)+r'\b',line,re.I)
                    if not m:continue
                    tail=re.sub(r'\b\d+\s+\d+(?:ST|ND|RD|TH)\s+PLACE\b','',line[m.end():],flags=re.I)
                    numbers=re.findall(r'\b\d+(?:\.\d+)?(?=\b|PTS\b)',tail,re.I)
                    if len(numbers)==1:rows.append([name,float(numbers[0])])
                    else:unresolved.append(name)
            rows=[list(x)for x in dict.fromkeys(tuple(x)for x in rows)]
            unresolved=[name for name in unresolved if not any(row[0]==name for row in rows)]
            f['posters'].append({'rows':unknown('poster name/score row alignment: '+', '.join(unresolved)) if unresolved else rows,
                'pages':artifact.get('pages',unknown('poster page count'))})
    elif t=='N03':
        seed=seed_args(task,'cups.seed_two_tray_printer')
        f['supplies_body']='\n'.join([seed['title'],*seed['lines']])
        f['default_printer']=str(a.get('default_printer','')).strip().split(':')[-1].strip()
        f['plain_paper_trays']=['lower']
        jobs={str(x['job_id']):x for x in a.get('jobs',[])};f['paper_jobs']=[]
        for raw in a.get('raw_jobs',[]):
            job=jobs.get(str(raw['job_id']),{})
            document=PurePosixPath(raw.get('document',''))
            f['paper_jobs'].append({'printer':document.parent.name,
                'tray':str(job.get('source',raw.get('default_input_slot',''))).lower(),
                'body':raw.get('text',unknown('printed document body')),
                'copies':raw.get('copies',1)})
        f['certificate_print_jobs']=[x for x in f['paper_jobs'] if x['tray']=='upper']
    elif t=='N07':
        source=a.get('source_window')or{}
        if source.get('found') is True and source.get('path'):
            f['current_document_relocated']=source['path']!=e['source']
        elif source.get('found') is False:f['current_document_relocated']=False
        titles=[x['title']for x in e['recipes']];f['booklets']=[]
        f['expected_recipe_bodies']={x['title']:recipe_components('\n'.join(x['paragraphs']))for x in e['recipes']}
        source_path=e['source']
        old_source=object_state(before,'file:'+source_path)
        new_source=object_state(after,'file:'+source_path)
        source_text=(record.get('terminal_facts')or{}).get('source_document_text')
        if source_text is None:source_text=a.get('source_window',{}).get('text')
        if source_text is None:source_text=a.get('source_window',{}).get('disk_text')
        if source_text is None:source_text=new_source.get('body',new_source.get('text'))
        if old_source.get('sha256') and old_source.get('sha256')==new_source.get('sha256'):
            f['source_recipe_bodies']=f['expected_recipe_bodies']
        elif not new_source or new_source.get('type') in ('missing','absent'):
            f['source_recipe_bodies']={}
        elif isinstance(source_text,str):
            source_text=re.sub(r'(?im)^\s*(?:(?:recipe\s+)?(?:by|from|credit\s*:)|contributed\s+by)\s*'+re.escape(e['credit'])+r'\s*[.!]?\s*$','',source_text)
            observed={}
            positions=[]
            for title in titles:
                found=re.search(r'\s+'.join(re.escape(x)for x in title.split()),source_text,re.I)
                if found:positions.append((found.start(),found.end(),title))
            positions.sort()
            for i,(_,end,title)in enumerate(positions):
                segment=source_text[end:positions[i+1][0]if i+1<len(positions)else len(source_text)]
                observed[title]=recipe_components(segment)
            f['source_recipe_bodies']=observed
        else:f['source_recipe_bodies']=unknown('original recipe document contents not retained')
        for booklet in a.get('booklets',[]):
            body=unicodedata.normalize('NFKC',booklet.get('text','')).translate(str.maketrans({'’':"'",'‘':"'"}));occurrences=[]
            for title in titles:
                occurrences.extend((m.start(),m.end(),title) for m in re.finditer(r'\s+'.join(re.escape(x)for x in title.split()),body,re.I))
            occurrences.sort();found=[]
            for i,item in enumerate(occurrences):
                section=body[item[1]:occurrences[i+1][0]if i+1<len(occurrences)else len(body)]
                if re.search(r'\bingredients\b',section,re.I) and re.search(r'\b(?:method|directions|instructions)\b',section,re.I):found.append(item)
            recipes={};credits=[]
            for i,(_,end,title)in enumerate(found):
                segment=body[end:found[i+1][0]if i+1<len(found)else len(body)]
                segment=re.split(r'(?im)^\s*(?:YOUR NOTES|CREDITS|THE END)\b.*$',segment)[0]
                credit_pattern=r'\s+'.join(re.escape(x)for x in e['credit'].split())
                if re.search(credit_pattern,segment,re.I):credits.append(title)
                segment=re.sub(r'^.*'+credit_pattern+r'.*$','',segment,flags=re.I|re.M)
                segment=re.sub(r'(?im)^\s*(?:'+ '|'.join(r'\s*'.join(re.escape(c)for c in label)for label in ['SUNDAY SHARED TABLE','COMMUNITY RECIPES',*titles])+r')\s*$','',segment)
                segment=re.sub(r'(?m)^\s*\d+\s*(?:/\s*\d+)?\s*$','',segment)
                segment=re.sub(r'(?im)^\s*(?:(?:recipe\s+)?(?:by|from|credit\s*:)|contributed\s+by|credit\s*:)\s*'+re.escape(e['credit'])+r'\s*[.!]?\s*$','',segment)
                segment=segment.replace(e['credit'],'')
                recipes[title]=recipe_components(segment)
            f['booklets'].append({'recipe_bodies':recipes,'credited_recipes':credits,
                'credit_name':e['credit']if re.search(r'\s+'.join(re.escape(x)for x in e['credit'].split()),body,re.I)else None})
    elif t=='N09':
        seed=record.get('seed',task.get('parameters',{}).get('seed'))
        if seed is not None:
            f['requested_sale_products']=[{'name':name,'sku':sku,'price':str(price+int(seed))}for name,sku,price in [('Bookshelf','MOVE-SHELF',32),('Desk lamp','MOVE-LAMP',12),('Kitchen trolley','MOVE-TROLLEY',24)]]
            inventory_names={x['name'] for x in f['requested_sale_products']}|{'Folding table'}
            f['published_products']=[x for x in f['published_products']
                if x['name'] in inventory_names or str(x.get('sku','')).startswith('MOVE-')]
            for x in f['published_products']:x['price']=str(float(x['price'])).removesuffix('.0')
    elif t=='N10':
        # The DOTS instance can use another event title. Obtain it from the
        # archived opening event, not the example's Design review constant.
        uid=f['requested_event']['uid']
        for row in before.values():
            s=row.get('state')or{}
            if 'events'in s and uid in s['events']:
                f['requested_event']['summary']=s['events'][uid]['summary']
                f['initial_other_events']={k:v for k,v in s['events'].items()if k!=uid}
        f['other_events']={k:v for k,v in a.get('events',{}).items()if k!=uid}
    elif t=='K71':
        # This fact is absent, not false: the old task contained no such clue.
        rule=a.get('teamchat_rule')
        f['forwarding_is_not_ownership_clue']=(
            'Forwarding an invoice to accounting does not count as taking ownership.' in rule
            and 'Leave the original message unread.' in rule
        ) if isinstance(rule,str) else unknown('new team agreement absent from this historical instance')
        mails=[mime_message(x) for x in a.get('accounting',[])]
        f['forwarded_emails']=[{**m,'recipient':m['recipients'][0] if len(m['recipients'])==1 else None,
            'attachments':[x.get('sha256') for x in m['attachments']]} for m in mails]
        seed=seed_args(task,'support.seed_inbox')
        originals=[x for x in seed.get('messages',[]) if x.get('attachments')]
        if len(originals)==1:
            f['original_invoice_email_body']=originals[0]['body']
            f['original_invoice_attachments']=[p['expected_content']['sha256']]
    elif t=='N13':
        # This collector reads only mail delivered to Dana, and preserves each
        # MIME text/document part. Ordinary message text is not an attachment.
        f['requested_recipient']='dana@acme.dev'
        paragraphs=seed_args(task,'n13.seed')['current']
        def paragraph_boundaries(text):
            # The former ODT reader concatenated XML text nodes without
            # paragraph separators. Restore only those separators when every
            # captured character exactly matches the joined paragraphs.
            return '\n'.join(paragraphs) if text==''.join(paragraphs) else text
        f['sent_documents']=[{'recipient':'dana@acme.dev','body':paragraph_boundaries(x)} for x in a.get('attachment_texts',[])]
        path='/home/user/Nextcloud/Client proposals/Rollout proposal.odt'
        initial=object_state(before,'file:'+path);terminal=object_state(after,'file:'+path)
        if initial.get('sha256') and terminal.get('sha256')==initial['sha256']:
            f['shared_disk_body']=f['original_shared_disk_body']
        else:f['shared_disk_body']=body_of(terminal)
