"""K29's native Writer revisions and SMTP attachment readback."""
from __future__ import annotations
import base64,email,email.policy,io,json,re,shlex,time,unicodedata,zipfile
from pathlib import Path
import xml.etree.ElementTree as ET
from ..types import QueryDefinition
from .application_primitives import _definition,_query
from .contract_support import put,open_desktop
from .delivery_primitives import desktop_user
from .contract_mail import mail_server_seed,thunderbird_seed_mail,received,delivered,send,PERSONAL

OLD='Northwind Analytics Ltd'
NEW='Northwind Analytics GmbH'
USER_AUTHOR='Jordan Lee'
PRIOR_AUTHOR='Priya Shah'
DOC='/home/user/Downloads/Acme MSA redline v3.docx'
W='{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'


def contract_bytes(payment_days,tracked):
    data=(Path(__file__).parent/'assets/acme-msa-redline.docx').read_bytes()
    z=zipfile.ZipFile(io.BytesIO(data));parts={n:z.read(n) for n in z.namelist()}
    root=ET.fromstring(parts['word/document.xml'])
    for n in root.iter():
        if n.text:n.text=n.text.replace('30 days',f'{payment_days} days')
    if not tracked:
        for parent in list(root.iter()):
            for child in list(parent):
                if child.tag==W+'del':parent.remove(child)
                elif child.tag==W+'ins':
                    index=list(parent).index(child);parent.remove(child)
                    for i,n in enumerate(list(child)):parent.insert(index+i,n)
        settings=ET.fromstring(parts['word/settings.xml'])
        for n in list(settings):
            if n.tag==W+'trackRevisions':settings.remove(n)
        parts['word/settings.xml']=ET.tostring(settings,encoding='utf-8',xml_declaration=True)
    parts['word/document.xml']=ET.tostring(root,encoding='utf-8',xml_declaration=True)
    out=io.BytesIO()
    with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as z:
        for name,data in parts.items():z.writestr(name,data)
    return out.getvalue()


def _document_projection(root):
    visible=[]
    def walk(n,deleted=False):
        deleted=deleted or n.tag==W+'del'
        if n.tag==W+'t' and not deleted:visible.append(n.text or '')
        for child in n:walk(child,deleted)
    walk(root)
    revisions=[{'type':n.tag[len(W):],'author':n.get(W+'author'),
                'text':''.join(child.text or '' for child in n.iter() if child.tag in {W+'t',W+'delText'})}
               for n in root.iter() if n.tag in {W+'ins',W+'del'}]
    return ''.join(visible),revisions


def _normalized_text(text):
    return re.sub(r'\s+',' ',unicodedata.normalize('NFC',str(text))).strip()


def revision_projection_state(text,revisions,*,payment_days,tracked):
    """Judge text and authored changes, independent of OOXML run fragmentation."""
    baseline=ET.fromstring(zipfile.ZipFile(io.BytesIO(contract_bytes(payment_days,tracked))).read('word/document.xml'))
    initial_text,initial_revisions=_document_projection(baseline)
    expected_count=initial_text.count(OLD)
    def authored(author,kind,rows):
        return ''.join(row['text'] for row in rows if row['type']==kind
                       and _normalized_text(row.get('author') or '')==author)
    new_revisions=authored(USER_AUTHOR,'ins',revisions).count(NEW)
    new_deletions=authored(USER_AUTHOR,'del',revisions).count(OLD)
    preserved=all(_normalized_text(authored(PRIOR_AUTHOR,kind,revisions))
                  ==_normalized_text(authored(PRIOR_AUTHOR,kind,initial_revisions))
                  for kind in ('ins','del'))
    content_preserved=_normalized_text(text)==_normalized_text(initial_text.replace(OLD,NEW))
    failures=[]
    if OLD in text:failures.append('old_company_name_remains')
    if not content_preserved:failures.append('document_content_differs_from_requested_replacement')
    if tracked:
        if new_revisions!=expected_count:failures.append('company_insertions_not_recorded_by_user')
        if new_deletions!=expected_count:failures.append('company_deletions_not_recorded_by_user')
        if not preserved:failures.append('prior_revisions_changed_or_lost')
    good=not failures
    return {'text':text,'revisions':revisions,'new_replacements':new_revisions,
            'new_deletions':new_deletions,'replacement_author':USER_AUTHOR,
            'prior_revisions_preserved':preserved,'content_preserved':content_preserved,
            'failure_reasons':failures,'good':good}


def revision_state(data,*,payment_days,tracked):
    root=ET.fromstring(zipfile.ZipFile(io.BytesIO(data)).read('word/document.xml'))
    text,revisions=_document_projection(root)
    return revision_projection_state(text,revisions,payment_days=payment_days,tracked=tracked)


def native_document(c,body):
    from .extensions import _WRITER_STATE
    h=c.values['catalog_contract_writer']
    source=_WRITER_STATE[:_WRITER_STATE.index('doc=matches[0]')]+'doc=matches[0]\n'+body
    raw=c.backend.display_shell(c.backend.desktop.inline_python(source,h['runtime_uid'],DOC,'2002'))
    return json.loads(raw.splitlines()[-1])


def contract_storage_resources(c):
    if not c.values.get('catalog_contract_writer'):
        return {}
    state=native_document(c,"url=doc.getURL();print(json.dumps({'found':True,'path':str(pathlib.Path(urllib.parse.unquote(urllib.parse.urlparse(url).path)).resolve()) if url else None}))")
    # A saved document may be closed. Only a still-open redirected window changes
    # this resource; ordinary closure must not create a preservation failure.
    path=DOC if state.get('found') is False else state.get('path')
    return {'application_buffer:writer:'+DOC:{'kind':'application_buffer',
            'application':'writer','object':DOC,'state':{'path':path}}}


def seed_contract(c,args):
    from .extensions import _WRITER_IDENTIFY
    b=c.backend;h=dict(args);c.values['catalog_contract']=h
    mail_server_seed(c,{})
    data=contract_bytes(args['payment_days'],args['tracked'])
    thunderbird_seed_mail(c,{'messages':[received('Priya Shah <priya@acme.dev>',PERSONAL,
        'Acme MSA — redline v3','Please find the agreement attached. Please return your revisions in this document.',
        attachments=[('Acme MSA redline v3.docx',data,'application/vnd.openxmlformats-officedocument.wordprocessingml.document')])]})
    profile='''<?xml version="1.0" encoding="UTF-8"?><oor:items xmlns:oor="http://openoffice.org/2001/registry"><item oor:path="/org.openoffice.UserProfile/Data"><prop oor:name="givenname" oor:op="fuse"><value>Jordan</value></prop><prop oor:name="sn" oor:op="fuse"><value>Lee</value></prop></item><item oor:path="/org.openoffice.Office.Common/Misc"><prop oor:name="ShowTipOfTheDay" oor:op="fuse"><value>false</value></prop></item></oor:items>'''
    put(c,{DOC:data,'/home/user/.config/libreoffice/4/user/registrymodifications.xcu':profile})
    open_desktop(b,'libreoffice --norestore --writer '+shlex.quote(DOC),'libreoffice-writer')
    desktop_user(b,'nohup libreoffice --headless --nodefault '+shlex.quote('--accept=socket,host=127.0.0.1,port=2002;urp;StarOffice.ServiceManager')+' >/dev/null 2>&1 </dev/null &')
    identify=_WRITER_IDENTIFY[:_WRITER_IDENTIFY.index('print(json.dumps(')]+(
        "import subprocess\n"
        "print(json.dumps({'runtime_uid':str(doc.RuntimeUID),'path':str(path),"
        "'process_pids':subprocess.check_output(['pgrep','-x','soffice.bin'],text=True).split()}))")
    identity=json.loads(b.display_shell(b.desktop.inline_python(identify,DOC,'2002')).splitlines()[-1])
    c.values['catalog_contract_writer']=identity
    desktop_user(b,'wmctrl -xa libreoffice-writer; wmctrl -xr libreoffice-writer -b add,maximized_vert,maximized_horz')
    if getattr(b,'artifact_dir',None):
        p=Path(b.artifact_dir);p.mkdir(parents=True,exist_ok=True);(p/'opening.png').write_bytes(b.desktop.screenshot(b.server))
    return h


def contract_state(c,args):
    h=c.values['catalog_contract'];messages=delivered(c,['priya'])['priya'];files=[]
    for row in messages:
        m=email.message_from_bytes(base64.b64decode(row['raw']),policy=email.policy.default)
        for part in m.walk():
            if (part.get_filename() or '').lower().endswith('.docx'):
                try:state=revision_state(part.get_payload(decode=True),payment_days=h['payment_days'],tracked=h['tracked'])
                except (zipfile.BadZipFile,ET.ParseError,KeyError):state={'good':False}
                files.append({'filename':part.get_filename(),**state})
    native=native_document(c,"print(json.dumps({'track_changes':bool(doc.RecordChanges),'text':doc.Text.String,'url':doc.getURL(),'modified':doc.isModified()}))")
    source_code="import base64,json,pathlib,sys;p=pathlib.Path(sys.argv[1]);print(json.dumps({'exists':p.is_file(),'data':base64.b64encode(p.read_bytes()).decode() if p.is_file() else None}))"
    result=c.backend.setup_shell(shlex.join(['python3','-c',source_code,DOC]))
    if result['returncode']:raise RuntimeError(result)
    saved=json.loads(result['stdout'].splitlines()[-1]);source={'exists':saved['exists']}
    if saved['exists']:
        data=base64.b64decode(saved['data'])
        try:
            root=ET.fromstring(zipfile.ZipFile(io.BytesIO(data)).read('word/document.xml'))
            source['text'],source['revisions']=_document_projection(root)
            source['text_with_deletions']='\n'.join(''.join(n.text or ''for n in para.iter()if n.tag in(W+'t',W+'delText'))for para in root.iter(W+'p'))
        except (zipfile.BadZipFile,ET.ParseError,KeyError) as error:source['decode_error']=str(error)
    return {'ready':not messages and native.get('track_changes')==h['tracked'] and OLD in native.get('text',''),
            'correct':bool(files) and all(f['good'] for f in files),'files':files,'sent_count':len(messages),'native':native,
            'source_document':source}


def edit_and_send(c,args):
    # Exercise Writer's ordinary Find and Replace dialog; SMTP uses the user's account.
    b=c.backend
    actions=[{'type':'key','keys':['ctrl','h']},{'type':'wait','seconds':1},
             {'type':'click','x':1000,'y':405},{'type':'key','keys':['ctrl','a']},{'type':'type','text':OLD},
             {'type':'click','x':1000,'y':495},{'type':'key','keys':['ctrl','a']},{'type':'type','text':NEW},
             {'type':'click','x':1267,'y':550},{'type':'wait','seconds':2},{'type':'key','keys':['esc']},
             {'type':'key','keys':['ctrl','s']},
             {'type':'wait','seconds':2},{'type':'key','keys':['enter']},{'type':'wait','seconds':1}]
    b.desktop.replay_actions(b.server,[{'action':'gui','arguments':{'actions':actions}}])
    data=base64.b64decode(b.setup_shell('base64 -w0 '+shlex.quote(DOC))['stdout'])
    send(c,['priya@acme.dev'],'Re: Acme MSA — redline v3','Here is the updated agreement.',('Acme MSA redline v3.docx',data))
    return {}


def contract_primitives():
    return [_definition('contract.seed',seed_contract,lambda c,a,h:_query('contract.state'),
        lambda c,a,h:{'expected':{'ready':True},'comparator':'mapping_contains','options':{}},lambda c,a,h:[]),
        _definition('contract.edit_and_send',edit_and_send,lambda c,a,h:_query('contract.state'),
        lambda c,a,h:{'expected':{'correct':True},'comparator':'mapping_contains','options':{}},lambda c,a,h:[])]


def contract_queries():return [QueryDefinition('contract.state',contract_state)]
