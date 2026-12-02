from __future__ import annotations
import base64,email,email.policy,email.utils,json,mailbox,re,shlex,time,uuid
from datetime import datetime,timezone
from email.message import EmailMessage
from pathlib import Path
from shellorscreen.scenes import thunderbird_seed
from .mail_container_lifecycle import host_imap
from .contract_support import *
PROFILE='/home/user/.thunderbird/nine.default'
LOCAL=PROFILE+'/Mail/Local Folders/'
PERSONAL='jlee@acme.dev'

def mail_server_seed(c,args):
    from .mail_container_lifecycle import prepare
    b=c.backend;slot=b.slot;password='nine-'+uuid.uuid4().hex[:16]
    users=args.get('users',['jlee','priya'])
    creds={u:password+'-'+u for u in users};smtp=28000+slot;imap=28100+slot
    name='sos-nine-mail-'+str(slot)
    prepare(name,creds)
    r=b.admin_shell(f'iptables -I BENCH_CMD 1 -d 172.17.0.1 -p tcp -m multiport --dports {smtp},{imap} -j ACCEPT');assert r['returncode']==0,r
    h={'name':name,'host':'172.17.0.1','smtp':smtp,'imap':imap,'credentials':creds}
    c.values['mail_server']=h
    put(c,{'/home/user/.config/mail/account.json':json.dumps({'name':'Jordan Lee','email':PERSONAL,'smtp_host':h['host'],'smtp_port':smtp,'imap_host':h['host'],'imap_port':imap,'username':'jlee','password':creds['jlee']},indent=2)},mode=0o600)
    return {'host':h['host'],'smtp':smtp,'imap':imap}

def delivered(c,users):
    h=host_imap(c.values['mail_server']);items={u:h['credentials'][u] for u in users}
    source='import imaplib,email,email.policy,json,base64\nh='+repr(h['host'])+'\np='+repr(h['imap'])+'\ncreds='+repr(items)+'\nout={}\n'
    source+="for u,pw in creds.items():\n m=imaplib.IMAP4(h,p);m.login(u,pw);m.select('INBOX');ids=m.search(None,'ALL')[1][0].split();rows=[]\n for i in ids:\n  raw=m.fetch(i,'(RFC822)')[1][0][1];msg=email.message_from_bytes(raw,policy=email.policy.default);rows.append({'from':str(msg.get('From','')),'to':str(msg.get('To','')),'subject':str(msg.get('Subject','')),'raw':base64.b64encode(raw).decode(),'text':'\\n'.join(x.get_content() for x in msg.walk() if x.get_content_maintype()=='text')})\n out[u]=rows;m.logout()\nprint(json.dumps(out))"
    return json.loads(remote_python(source))

def clear_mail(c):
    h=host_imap(c.values['mail_server']);source='import imaplib\n'
    source+='for u,p in '+repr(h['credentials'])+".items():\n m=imaplib.IMAP4("+repr(h['host'])+','+str(h['imap'])+");m.login(u,p);m.select('INBOX');m.store('1:*','+FLAGS','\\\\Deleted');m.expunge();m.logout()"
    remote_python(source)

def send(c,to,subject,body,attachment=None):
    b=c.backend
    # This uses the user's normal SMTP settings and a standard SMTP client.
    source="import json,pathlib,smtplib,base64\nfrom email.message import EmailMessage\nc=json.loads(pathlib.Path('/home/user/.config/mail/account.json').read_text());m=EmailMessage();m['From']='Jordan Lee <'+c['email']+'>';m['To']="+repr(', '.join(to))+";m['Subject']="+repr(subject)+";m.set_content("+repr(body)+")\n"
    if attachment:
        name,data=attachment;source+="m.add_attachment(base64.b64decode("+repr(base64.b64encode(data).decode())+"),maintype='application',subtype='octet-stream',filename="+repr(name)+")\n"
    source+="s=smtplib.SMTP(c['smtp_host'],c['smtp_port']);s.send_message(m);s.quit();print('SMTP delivered')"
    return b.setup_shell('python3 -c '+shlex.quote(source))

def received(sender,to,subject,body,headers=None,attachments=(),message_id=None):
    m=EmailMessage();m['From']=sender;m['To']=to;m['Subject']=subject;m['Date']=email.utils.format_datetime(datetime.now(timezone.utc));m['Message-ID']=message_id or '<'+uuid.uuid4().hex+'@acme.dev>'
    for k,v in (headers or {}).items():m[k]=v
    m.set_content(body)
    for filename,data,typ in attachments:
        major,minor=typ.split('/',1);m.add_attachment(data,maintype=major,subtype=minor,filename=filename)
    return m

def mbox_bytes(messages,outbox=False):
    data=b''
    for m in messages:
        head=b'From - Tue Oct 20 12:00:00 2026\nX-Mozilla-Status: 0001\nX-Mozilla-Status2: 00000000\n'
        if outbox:head+=b'X-Identity-Key: id1\nFCC: mailbox://nobody@Local%20Folders/Sent\n'
        data+=head+m.as_bytes(policy=email.policy.default)+b'\n'
    return data

def thunderbird_seed_mail(c,args):
    b=c.backend;h=c.values['mail_server']
    desktop_user(b,'pkill -x thunderbird 2>/dev/null || true')
    from shellorscreen.scenes import env
    env.wait_for(lambda:not b.display_shell('pgrep -x thunderbird || true'),timeout=30,interval=.3,what='Thunderbird process exit')
    extra={'mail.smtp.defaultserver':'smtp1','mail.smtpserver.smtp1.hostname':h['host'],'mail.smtpserver.smtp1.port':h['smtp'],'mail.smtpserver.smtp1.authMethod':1,'mail.smtpserver.smtp1.socketType':0,'mail.smtpserver.smtp1.try_ssl':0,'mail.smtpserver.smtp1.username':'','mail.default_sendlater_uri':'mailbox://nobody@Local%20Folders/Unsent%20Messages','offline.send.unsent_messages':0,'mail.offline.send.unsent_messages':0,'mail.warn_on_send_accel_key':False,'mailnews.sendInBackground':False,'mailnews.message_display.disable_remote_image':True}
    extra.update(args.get('prefs',{}))
    prefs=thunderbird_seed.pref_lines()+''.join('user_pref('+json.dumps(k)+','+json.dumps(v)+');\n' for k,v in extra.items())
    files={PROFILE+'/prefs.js':prefs,'/home/user/.thunderbird/profiles.ini':'[General]\nStartWithLastProfile=1\nVersion=2\n[Profile0]\nName=default\nIsRelative=1\nPath=nine.default\nDefault=1\n',PROFILE+'/Mail/mail.acme.dev/Inbox':mbox_bytes(args.get('messages',[]))}
    for folder in ['Sent','Trash','Drafts','Unsent Messages']:files[LOCAL+folder]=mbox_bytes(args.get('outbox',[]) if folder=='Unsent Messages' else [],outbox=folder=='Unsent Messages')
    put(c,files,mode=0o600)
    put(c,{'/home/user/.config/mail/account.json':json.dumps({'name':'Jordan Lee','email':PERSONAL,'smtp_host':h['host'],'smtp_port':h['smtp'],'imap_host':h['host'],'imap_port':h['imap'],'username':'jlee','password':h['credentials']['jlee']},indent=2)},mode=0o600)
    b.setup_shell('find '+shlex.quote(PROFILE)+" -name '*.msf' -delete")
    open_desktop(b,'/usr/bin/thunderbird -profile '+shlex.quote(PROFILE)+' -mail','Mail.thunderbird')
    b.display_shell('wmctrl -xa Mail.thunderbird; wmctrl -xr Mail.thunderbird -b add,maximized_vert,maximized_horz')
    time.sleep(2)
    return {'profile':PROFILE,'messages':len(args.get('messages',[])),'outbox':len(args.get('outbox',[]))}

def mail_profile_state(c,args):
    return guest_json(c.backend,"import json,pathlib,mailbox\nroot=pathlib.Path("+repr(LOCAL)+");out={}\nfor name in ['Sent','Unsent Messages','Drafts']:\n p=root/name;rows=[]\n if p.exists():\n  for m in mailbox.mbox(p):\n   flags=int(m.get('X-Mozilla-Status','0'),16)\n   if flags&8:continue\n   rows.append({'id':m.get('Message-ID'),'to':m.get('To'),'subject':m.get('Subject'),'body':str(m.get_payload())})\n out[name]=rows\nprint(json.dumps(out))")
