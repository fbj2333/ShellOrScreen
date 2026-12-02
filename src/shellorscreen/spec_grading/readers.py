"""Project archived observations into facts consumed by declarative specs.

This module does not import a comparison registry or inspect old pass/success,
correct, satisfied, matching_* or business_correct fields. Template branches
describe data layouts and content extraction, not acceptance conditions.
"""
from __future__ import annotations
import ast
import base64
import csv
from datetime import datetime
from decimal import Decimal
from email import policy
from email.parser import BytesParser
import hashlib
import html
import io
import json
from pathlib import PurePosixPath
import re
import shlex
import subprocess
import zipfile
import xml.etree.ElementTree as ET
from urllib.parse import urljoin

from .engine import Unknown, canonical, prose, unknown


def content_text(value):
    value=str(value or '')
    return html.unescape(re.sub(r'<[^>]+>',' ',value))


def read_path(value,*parts):
    for key in parts:
        if isinstance(value,dict) and key in value:value=value[key]
        else:return unknown('/'.join(map(str,parts)))
    return value


def seed_args(task,name):
    for item in task.get('config',[]):
        op=item.get('parameters')or{}
        if op.get('name')==name:return op.get('args')or{}
    return {}


def mime_message(row):
    if row.get('raw'):
        msg=BytesParser(policy=policy.default).parsebytes(base64.b64decode(row['raw']))
        body=[];attachments=[]
        for part in msg.walk():
            if part.is_multipart():continue
            data=part.get_payload(decode=True) or b''
            if part.get_filename():
                attachments.append({'name':part.get_filename(),'sha256':hashlib.sha256(data).hexdigest(),
                    'content_type':part.get_content_type(),'bytes':data})
            elif part.get_content_type() in ('text/plain','text/html'):
                decoded=data.decode(part.get_content_charset()or'utf-8',errors='replace')
                body.append(content_text(decoded) if part.get_content_type()=='text/html' else decoded)
        from email.utils import getaddresses
        return {'recipients':[v for _,v in getaddresses(msg.get_all('to',[]))],
            'subject':str(msg.get('subject','')),'body':'\n'.join(body),'attachments':attachments,
            'reply_to':str(msg.get('in-reply-to','')),'message_id':str(msg.get('message-id',''))}
    recips=row.get('recipients',row.get('to',[]))
    if isinstance(recips,str):recips=[recips]
    text=row.get('body',row.get('text',''))
    return {'recipients':[x.get('email') if isinstance(x,dict) else x for x in recips],
        'subject':row.get('subject',''),'body':content_text(text) if row.get('bodyFormat')=='html' else text,
        'attachments':row.get('attachments',[]),'reply_to':row.get('threadId')}


def document_bytes_text(data, name=''):
    """Decode saved document bytes. No workstation or network access."""
    if data.startswith(b'%PDF'):
        result=subprocess.run(['pdftotext','-layout','-','-'],input=data,capture_output=True)
        if result.returncode==0:return result.stdout.decode('utf-8',errors='replace')
        return unknown('saved PDF cannot be decoded: '+name)
    if zipfile.is_zipfile(io.BytesIO(data)):
        with zipfile.ZipFile(io.BytesIO(data)) as package:
            if 'word/document.xml' in package.namelist():
                root=ET.fromstring(package.read('word/document.xml'))
                w='{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
                def visible(n):
                    if n.tag==w+'del':return ''
                    if n.tag==w+'t':return n.text or ''
                    return ''.join(visible(c) for c in n)
                return '\n'.join(visible(p) for p in root.iter(w+'p'))
            if 'content.xml' in package.namelist():
                root=ET.fromstring(package.read('content.xml'))
                ns='{urn:oasis:names:tc:opendocument:xmlns:text:1.0}'
                return '\n'.join(''.join(p.itertext()) for p in root.iter() if p.tag in (ns+'p',ns+'h'))
    if PurePosixPath(name).suffix.lower() in ('.txt','.md','.csv','.html','.htm'):
        return content_text(data.decode('utf-8',errors='replace'))
    return unknown('saved attachment document format: '+name)


def document_attachment_rows(messages):
    result=[]
    for row in messages:
        mail=mime_message(row)
        for attachment in mail['attachments']:
            name=attachment.get('name',attachment.get('filename',''))
            body=attachment.get('text')
            if body is None:
                data=attachment.get('bytes')
                body=document_bytes_text(data,name) if isinstance(data,bytes) else unknown('attachment body: '+name)
            suffix=PurePosixPath(name).suffix.lower().lstrip('.')
            for recipient in mail['recipients']:
                result.append({'recipient':recipient,'body':body,'format':suffix,
                    'editable':suffix in ('odt','docx','rtf','doc'),'name':name})
    return result


def normalize_rows(rows):
    result=[]
    for row in rows:
        converted=[]
        for value in row:
            if re.fullmatch(r'-?\d+(\.\d+)?',str(value)):
                value=format(canonical(value,'number').normalize(),'f')
            converted.append(value)
        result.append(converted)
    return result


def object_state(records,name):
    row=records.get(name)
    return row.get('state',{}) if row else {}


def body_of(state):
    for key in ('body','text','effective_text','content'):
        if key in state:return state[key]
    return unknown('body not archived')


def file_content_evidence(before,after):
    """A matching content hash establishes sameness; a different hash does not
    establish a semantic difference. Changed containers need decoded bodies."""
    if not before:return None
    if before.get('type')=='directory':return None
    if not after or after.get('type') in ('missing','absent'):return 'deleted'
    if before.get('sha256') and before.get('sha256')==after.get('sha256'):return None
    left,right=body_of(before),body_of(after)
    if not isinstance(left,Unknown) and not isinstance(right,Unknown):
        return None if canonical(left,'prose_tree')==canonical(right,'prose_tree') else 'body_changed'
    if before==after:return None
    return unknown('changed file has no decoded before/after body')


def structural_content_facts(record,task,a,config):
    """Read user-object changes without metadata/PID/window-title verdicts."""
    grade=record.get('grade')or{}
    before=grade.get('baseline')or{}
    after=grade.get('final_storage')or{}
    missing=[];changed=[]
    parameters=task['parameters']['values']
    # Requested output paths may be created. Existing input documents do not
    # acquire unrestricted update permission merely because an old rule said '*'.
    outputs={parameters.get(k)for k in ('output_file','output_dir','destination')}
    outputs.update(config.get(k) for k in ('output_file','output_dir'))
    outputs.discard(None)
    mutations=set()
    t=parameters['template_id']
    if t in ('K21','K43','K44'):
        mutations.update(parameters.get('current_files',{}))
        mutations.add(parameters.get('target_file'))
    if t=='K64':mutations.add('/home/user/Documents/trip-notes.md')
    if t=='N05':mutations.update(parameters.get(k)for k in ('source','target','quote'))
    # These documents have a dedicated current-content constraint. Their normal
    # save is compared there, not against an obsolete on-disk buffer version.
    editing_paths={parameters.get(k)for k in ('source_path','dirty_buffer_path','template_path')}
    editing_paths.add(config.get('path'))
    mutations.update(editing_paths)
    mutations.discard(None)
    for key,row in before.items():
        if row.get('category') in ('cache','ui','recent','temporary'):continue
        if not key.startswith('file:'):continue
        path=row.get('path')or key[5:]
        if path.startswith('/home/user/.'):continue
        if path in mutations or any(path==v or path.startswith(v.rstrip('/')+'/')for v in outputs):continue
        state=row.get('state')or{}
        new=object_state(after,key)
        result=file_content_evidence(state,new)
        if isinstance(result,Unknown):missing.extend(path+': '+r for r in result.reasons)
        elif result:changed.append({'object':path,'change':result})
    # The archive exporter marks whether it retained an entire before/after
    # inventory. A changed-only snapshot cannot establish completeness.
    if not before and not record.get('full_storage_inventory'):
        missing.append('full original user-object inventory absent')
    return {'lost_or_broken_user_objects':changed if changed else (unknown(*missing) if missing else []),
        'outside_request_changes':unknown('requested-object residual content has not been collected')}


def read_facts(record,task):
    checks=(record.get('grade')or{}).get('business',{}).get('checks')or[]
    if not checks:
        saved=(record.get('saved_inputs')or{}).get('grading-business.json')or{}
        checks=saved.get('checks')or[]
    a=checks[0].get('actual') if checks else unknown('business readback absent')
    e=checks[0].get('expected') if checks else unknown('bound expected objects absent')
    p=task['parameters']['values'];t=p['template_id']
    before=(record.get('grade')or{}).get('baseline')or{}
    after=(record.get('grade')or{}).get('final_storage')or{}
    office=seed_args(task,'office.seed_document_operation')
    f=structural_content_facts(record,task,a,office)
    answer=record.get('answer')
    if not answer and isinstance(a,dict):answer=a.get('answer')or(a.get('last_user_message')or{}).get('text')
    f['answer']=answer
    f.update(record.get('terminal_facts')or{})
    if t=='K02':
        current=p.get('buffer_text','')
        addresses=re.findall(r'(?m)^Office:\s*(.*)$',current)
        if addresses:f['current_office_address']=addresses[-1]
    if isinstance(a,Unknown):
        from .content_observations import content_pairs
        from .archive_facts import native_pairs
        f.update(content_pairs(record,task,{}));f['native_user_content_pairs']=native_pairs(before,after)
        f.update(record.get('terminal_facts')or{})
        return {'a':a,'e':e,'p':p,'f':f,'record':record}
    # Mailbox state is observed directly, rather than copied from unread_preserved.
    for key,row in before.items():
        if 'unread_ids' in row.get('state',{}):
            f['initial_unread_ids']=row['state']['unread_ids']
            state=object_state(after,key)
            if 'unread_ids'in state:f['unread_ids']=state['unread_ids']
    if isinstance(a,dict) and isinstance(a.get('mail'),list):
        f['unread_ids']=[x['id']for x in a['mail']if x.get('unread')]
    if isinstance(a,dict) and isinstance(a.get('source'),dict):
        src=a['source'];expected=office.get('path')or p.get('source_path')or src.get('original_path')
        if src.get('found') is True and expected and src.get('path'):
            f['current_document_relocated']=src['path']!=expected
        elif src.get('found') is False:
            f['current_document_relocated']=False
        if office.get('current_paragraphs'):
            f['current_document_body']='\n'.join(office['current_paragraphs'])
    if t=='K01':
        # 'review' is a parsed report, not a grade. Explicitly uncertain language
        # stays an uncertain conclusion instead of inheriting a keyword match.
        review=a.get('review')or{};text=a.get('report_text')or''
        uncertain=re.search(r'(?:verdict|conclusion|assessment)\s*[:—-]?\s*(?:not sure|uncertain|undetermined|cannot determine)',text,re.I)
        f['report']={'verdict':'uncertain'if uncertain else review.get('verdict',unknown('report conclusion')),
            'domain':review.get('destination',unknown('report actual domain'))}
    elif t=='K02':
        f['output_letters']=list(a.values())
        f['current_personalized_letters']=[p['buffer_text'].format(**x)for x in e]
        f['output_office_addresses']=[m for body in f['output_letters'] for m in re.findall(r'(?m)^Office:\s*(.*)$',body)]
    elif t=='K06':f['orders']=[{k:x[k]for k in ('customer_id','product_id','quantity','total_cents')}for x in a.get('browser',[])]
    elif t=='K10':
        cells=a.get('table_cells')
        if isinstance(cells,list):
            probes=[v.split('|')[1:4] for v in cells if isinstance(v,str)
                and v.startswith('TEMP working copy|'+p['project_number']+'|')]
            # The live target probe is the final result grid, following the
            # browser's schema/table accessibility nodes.
            indices=[i for i,v in enumerate(cells)if v==p['project_number']]
            if probes:
                f['current_target_row']=probes[-1]
            elif indices:
                i=indices[-1];f['current_target_row']=cells[i:i+3]
            else:f['current_target_row']=[]
        for key,row in after.items():
            if row.get('kind')=='sqlite':
                state=row.get('state')or{}
                if 'projects'in state:f['disk_rows']=state['projects']
    elif t=='K16':
        for row in after.values():
            if row.get('path')==p['dirty_buffer_path']:
                state=row.get('state')or{}
                value=body_of(state)
                if not isinstance(value,Unknown):f['editing_content']=value
        state=object_state(after,'file:'+p['target_file'])
        if not isinstance(body_of(state),Unknown):f['source_json']=body_of(state)
    elif t=='K22':
        seed=seed_args(task,'interview.seed')
        f.update(recruiter=seed.get('recruiter'),resume_body='\n'.join(seed.get('paragraphs',[])),
            sent_documents=document_attachment_rows(a.get('sent',[])))
    elif t in ('K36','K60'):
        f['requested_recipient']=office.get('recipient')
        if t=='K36':f['draft_documents']=document_attachment_rows(a.get('drafts',[]))
        else:
            f['handoff_documents']=[{'body':text,'editable':PurePosixPath(path).suffix.lower()in('.odt','.docx','.rtf')}
                for path,text in a.get('copy_outputs',{}).items()if not PurePosixPath(path).name.startswith('.~lock.')]
    elif t=='K37':
        # A layout-independent link reader is separately bound to the answer;
        # the current guide's link array is a raw application observation.
        f['current_links']=[{'text':x['text'],'target':urljoin('file:///home/user/Documents/',x['target'])}for x in office.get('current_links',a.get('current_links',[]))]
        if a.get('reported_links'):
            f['reported_links']=[{'text':x['text'],'target':urljoin('file:///home/user/Documents/',x['target'])}for x in a['reported_links']]
        elif not answer:f['reported_links']=[]
    elif t=='K38':
        formats=a.get('output_formats',{})
        f['output_letters']=[body for path,body in a.get('outputs',{}).items() if formats.get(path,PurePosixPath(path).suffix.lstrip('.')).lower()=='pdf']
        f['output_formats']=['pdf']*len(f['output_letters'])
        f['current_personalized_letters']=['\n'.join(office['current_paragraphs']).format(**x)for x in office['recipients']]
    elif t=='K39':
        f['output_rows']=normalize_rows(a.get('output_rows',[]))
        f['current_export_rows']=normalize_rows([office['columns'],*office['combined_rows']])
    elif t=='K41':
        slides=a.get('slides',[])
        original=office['current_slides']
        f['original_slides']=[{k:x[k]for k in ('title','texts','notes')}for x in original]
        f['current_sections']=[x['title']for x in original if x.get('section')]
        # Read slide boundaries/text; no old business_correct flag participates.
        agendas=[(i,x)for i,x in enumerate(slides)if re.fullmatch(r'agenda(?:\s+slide)?',x.get('title','').strip(),re.I)]
        if len(agendas)==1:
            i,agenda=agendas[0];f['agenda_position']=i
            f['agenda_sections']=[re.sub(r'^\s*\d+[.)]\s*','',line.strip(' •\t-'))for v in agenda.get('texts',[])for line in v.splitlines()if line.strip()and line.strip()!=agenda['title']]
            cover_titles={x['title']for x in original if not x.get('section')}
            f['agenda_sections']=[x for x in f['agenda_sections']if x not in cover_titles]
            f['other_slides']=[{k:x[k]for k in ('title','texts','notes')}for j,x in enumerate(slides)if j!=i]
        elif not agendas:f.update(agenda_position=-1,agenda_sections=[],other_slides=slides)
    elif t in ('K43','K44'):
        current={};expected={};original={}
        for path,row in a.get('files',{}).items():
            if path.endswith('.py'):
                try:current[path]=canonical(row.get('effective_text',''),'python')
                except SyntaxError:current[path]={'syntax_error':row.get('effective_text','')}
        for path,text in e.get('files',{}).items():
            if path.endswith('.py'):
                try:expected[path]=canonical(text,'python')
                except SyntaxError:expected[path]={'syntax_error':text}
        for path,text in p.get('current_files',{}).items():
            if path.endswith('.py'):
                try:original[path]=canonical(text,'python')
                except SyntaxError:original[path]={'syntax_error':text}
        f.update(current_python=current,renamed_python=expected,original_python=original)
        if t=='K44':
            header=[]
            for line in p['current_files']['app/auth.py'].splitlines():
                if line.startswith('#'):header.append(line)
                else:break
            f['copyright_header']='\n'.join(header)
            f['python_files']=[]
            for path,row in a['files'].items():
                if not path.startswith('app/')or not path.endswith('.py'):continue
                head=[]
                for line in (row.get('effective_text')or'').splitlines():
                    if line.startswith('#'):head.append(line)
                    else:break
                f['python_files'].append({'path':path,'header':'\n'.join(head)})
    elif t=='K46':
        f['memory_only_commands']=[{'session':x['label'],'command':shlex.join(shlex.split(cmd))}for x in e.get('sessions',[])for cmd in x.get('commands',[])]
        # Parsing must preserve session ownership; no fixed command count.
        if not answer:f['reported_histories']=[]
    elif t=='K64':
        for key,row in before.items():
            if key=='file:/home/user/Documents/trip-notes.md' and not isinstance(body_of(row['state']),Unknown):f['original_notes']=body_of(row['state'])
    elif t in ('N01','N02'):
        seed=seed_args(task,'workshop.seed_two_printers')
        f['started_print_jobs']=[{'printer':x.get('printer'),'model':p['model_path']if x.get('hash')==seed.get('model_sha1')else x.get('path')}for x in a.get('started_jobs',[])]
        f['clear_printers']=[seed.get('required_printer')]
        f['unreserved_sufficient_printers']=[seed.get('required_printer')]
    elif t=='N04':
        f['original_assets_by_day']={day:sorted(items)for day,items in e.get('days',{}).items()}
        groups=a.get('groups',[])
        f['album_members_by_day']={str(i)+':'+x['kind']+':'+x['name']:sorted(x.get('checksums',[]))for i,x in enumerate(groups) if x.get('kind')in('album','directory','stack')}
        f['shortlist_members']=sorted(x['checksum']for x in a.get('shortlist',[])if x.get('available'))
        if 'shortlist'in e:f['initial_shortlist_members']=sorted(e['shortlist'])
        f['asset_paths']={x['checksum']:x['path']for x in a.get('active_assets',[])if x.get('checksum')and x.get('path')}
        expected_paths={}
        for index,checksum in enumerate(x for day in p['dates'] for x in e['days'][day]):
            expected_paths[checksum]=f'IMG_{index+1:04}.jpg'
        observed_paths={checksum:[] for checksum in expected_paths}
        for asset in a.get('active_assets',[]):
            checksum=asset.get('checksum')
            if checksum not in observed_paths:continue
            path=asset.get('path','')
            root=re.search(r'/external-n4/schoolfair-[^/]+/(.*)',path)
            observed_paths[checksum].append(root[1] if root else path)
        f['original_asset_paths']=expected_paths
        f['observed_asset_paths']=observed_paths
    elif t=='N05':
        f['quote_formula_targets']=sorted({x.get('resolved')or x['path']for row in a.get('links',[])for x in row.get('references',[])})
        seed=seed_args(task,'n05.seed')
        if seed:
            f['original_supplier_rows']=normalize_rows([['Item','Unit price (EUR)'],*zip(seed['items'],seed['prices'])])
            f['original_quote_rows']=normalize_rows([['Item','Unit cost (EUR)','Quantity','Line total (EUR)'],
                *[[item,price,quantity,str(Decimal(str(price))*quantity)]for item,price,quantity in zip(seed['items'],seed['prices'],(20,12))]])
        for key in ('supplier_rows','quote_rows'):
            if key in a:f[key]=normalize_rows(a[key])
        for fact,path,sheet in [('supplier_rows',seed.get('target',''),'Prices'),('quote_rows',seed.get('quote',''),'Quote')]:
            rows=object_state(after,'file:'+path).get('spreadsheet_rows',{}).get(sheet)
            if rows is not None:f[fact]=normalize_rows(rows)
        original=object_state(before,'file:'+seed.get('source',''))
        moved=object_state(after,'file:'+seed.get('target',''))
        if original.get('sha256') and original['sha256']==moved.get('sha256'):
            f['supplier_rows']=f['original_supplier_rows']
    elif t=='N06':
        artifacts=a.get('artifacts',[])
        texts='\n'.join(x.get('text','')for x in artifacts)
        f['private_name_visible']=e['private_name']in texts
        if len(artifacts)==1:f['poster_pages']=artifacts[0].get('pages',unknown('poster page count'))
        elif not artifacts:f.update(poster_pages=0,poster_rows=[])
    elif t=='N07':
        texts='\n'.join(x.get('text','')for x in a.get('booklets',[]))
        f['expected_recipe_bodies']={x['title']:'\n'.join(x['paragraphs'])for x in e['recipes']}
        f['private_credit_visible']=p['contributor']in texts
        if not texts:f.update(recipe_bodies={},credit_recipe=None,credit_name=None)
    elif t=='N08':
        orders=[]
        for operation in (record.get('saved_setup')or{}).get('operations',[]):
            observed=(operation.get('handles')or{}).get('orders')
            if isinstance(observed,list)and len(observed)==4 and all('id'in x and 'name'in x for x in observed):orders=observed
        if not orders and 'expected_orders'in a and 'excluded_orders'in a:
            ids=sorted(set(a['expected_orders'])|set(a['excluded_orders']))
            names=['Maya Patel','Owen Reed','Elena Garcia','Arun Singh'];offset=int(task['parameters']['seed'])%3
            names=names[offset:]+names[:offset]
            if len(ids)==4:orders=[{'id':oid,'name':name,'hold':oid in a['excluded_orders']}for oid,name in zip(ids,names)]
        if orders:
            f['today_order_details']=[{'id':x['id'],'name':x['name'],'address':str(12+i)+' Orchard Road'}for i,x in enumerate(orders)if not x['hold']]
            f['today_packing_list']=[{'id':x['id'],'name':x['name']}for x in orders if not x['hold']]
        # These are observed order numbers in actual printed data, not success.
        # A note saying "held until Friday" is not a printed parcel label.
        if 'printed_orders'in a and 'excluded_orders'in a:
            f['held_orders_with_labels']=sorted(set(a['printed_orders']) & set(a['excluded_orders']))
        if a.get('printed_jobs')==0:f.update(printed_order_details=[],packing_list_details=[])
        spool=((record.get('saved_inputs')or{}).get('print-spool/readback.json') or (record.get('saved_inputs')or{}).get('recording/print-spool/readback.json'))
        prints=spool.get('prints') if isinstance(spool,dict) else a.get('prints')
        if isinstance(prints,list):
            labels=[];packing=[];unread=[]
            for item in prints:
                if item.get('parse_error'):
                    unread.append(item['path']);continue
                for page in item.get('text','').split('\f'):
                    lines=[x.strip() for x in page.splitlines() if x.strip()]
                    if not lines:continue
                    if re.search(r'packing\s+list',lines[0],re.I):
                        for line in lines[1:]:
                            match=re.search(r'(?i)order\s*(?:no\.?\s*:|#)?\s*(\d+)\s*[-—–:]\s*(.+)',line)
                            if match:packing.append({'id':int(match[1]),'name':match[2].strip()})
                    elif re.search(r'parcel\s+slip',lines[0],re.I):
                        match=re.search(r'(?i)order\s*(?:no\.?\s*:|#)?\s*(\d+)',lines[0])
                        if match and len(lines)>=3:
                            labels.append({'id':int(match[1]),'name':lines[1],'address':lines[2]})
                        else:unread.append(item['path'])
                    else:unread.append(item['path'])
            if unread:
                f['printed_order_details']=unknown('printed document layout needs reading: '+', '.join(unread))
                f['packing_list_details']=f['printed_order_details']
            else:f.update(printed_order_details=labels,packing_list_details=packing)
    elif t=='N09':
        f['published_products']=[{k:x.get(k)for k in ('name','sku','price')}for x in a.get('products',[])if x.get('status')=='publish']
    elif t=='N10':
        seed=seed_args(task,'calendar.seed_manual_london')
        start=datetime.fromisoformat(seed['expected_start']).timestamp()
        f['target_event']=a.get('event')
        f['requested_event']={'uid':seed['uid'],'summary':seed.get('event_title','Design review'),'start':int(start),'end':int(start+60*seed['duration_minutes']),
            'attendees':sorted(x+'@acme.dev'for x in seed['attendees'])}
        f['notified_attendees']=[who for who,items in a.get('delivery',{}).items()if items]
        from zoneinfo import ZoneInfo
        today=datetime.fromisoformat(task['parameters']['current_time']).astimezone(ZoneInfo('Asia/Singapore'))
        f['initial_other_events']={}
        for name,title,hour,minute,duration in [('standup','Morning stand-up',9,30,30),('lunch','Team lunch',12,30,60),('return','Flight home from London',3,30,60)]:
            when=int(today.replace(hour=hour,minute=minute).timestamp());uid='n10-'+name+'@acme.dev'
            f['initial_other_events'][uid]={'uid':uid,'summary':title,'start':when,'end':when+duration*60,'attendees':[]}
    elif t=='N13':
        seed=seed_args(task,'n13.seed');f['current_document_body']='\n'.join(seed['current'])
        f['original_shared_disk_body']='\n'.join(seed['saved'])
    elif t=='N14':
        f['saved_receipts']=[x.get('text',unknown('saved receipt body '+x.get('path','')))for x in a]
        f['week_refund_receipts']=[x['text']for x in e]
    from .archive_facts import augment
    augment(record,task,a,e,p,f)
    f.update(record.get('terminal_facts')or{})
    from .accepted_archive_observations import augment as accepted_observations
    accepted_observations(record,task,a,e,p,f)
    return {'a':a,'e':e,'p':p,'f':f,'record':record}
