"""A real Nextcloud desktop share and an unsaved internal proposal."""
from __future__ import annotations
import base64,email,email.policy,fcntl,hashlib,html,json,os,re,shlex,time,urllib.parse,uuid
from pathlib import Path
from ..types import QueryDefinition
from .application_primitives import _definition,_query,_json_shell
from .contract_support import remote_python,put,guest_json,open_desktop
from .contract_mail import mail_server_seed,thunderbird_seed_mail,received,delivered
from .delivery_primitives import desktop_user
from .document_operation_primitives import _UNO,document_text
from .service_instances import SOURCES

BASE='http://172.17.0.1:18302'
CONTAINER=SOURCES['nextcloud'][0]
ROOT='/home/user/Nextcloud'
SOURCE=ROOT+'/Client proposals/Rollout proposal.odt'
OUT='/home/user/Documents/Dana/Rollout proposal.odt'


def occ(args,password=None,container=CONTAINER):
    command=['docker','exec','-u','www-data']
    if password:command+=['-e','OC_PASS='+password]
    command += [container,'timeout','--kill-after=2s','175s','php','/var/www/html/occ',*args]
    return remote_python('import subprocess\nr=subprocess.run('+repr(command)+',capture_output=True,text=True)\nif r.returncode:raise RuntimeError(r.stderr+r.stdout)\nprint(r.stdout)')


DAV=r'''import base64,json,urllib.request,urllib.parse
h=HANDLES
h['base']=h.get('host_base',h['base'])
def dav(method,path,data=None):
 request=urllib.request.Request(h['base']+'/remote.php/dav/files/'+h['user']+'/'+urllib.parse.quote(path,safe='/'),data=data,method=method,headers={'Authorization':'Basic '+base64.b64encode((h['user']+':'+h['password']).encode()).decode()})
 with urllib.request.urlopen(request,timeout=30) as response:return response.read()
'''


def server_bytes(h):
    return base64.b64decode(remote_python(DAV.replace('HANDLES',repr(h))+"\nprint(base64.b64encode(dav('GET','Client proposals/Rollout proposal.odt')).decode())").strip())


def install_client(b):
    packages=['nextcloud-desktop','nautilus-nextcloud','python3-nautilus','libsecret-tools']
    check=b.setup_shell("dpkg-query -W -f='${Package} ${db:Status-Status}\\n' "+' '.join(packages)+" 2>/dev/null || true")['stdout']
    if all(package+' installed' in check for package in packages):return
    if os.environ.get('SOS_REMOTE_RUNTIME'):
        packages_tar = os.environ.get('SOS_NEXTCLOUD_CLIENT_ASSET',
                                     '/srv/shellorscreen/assets/nextcloud-debs.tar')
        b.install_host_file('/tmp/nextcloud-debs.tar', packages_tar, mode=0o600)
        fetch=''
    else:
        fetch='iptables -I BENCH_CMD 1 -d 172.17.0.1 -p tcp --dport 18360 -j ACCEPT; curl --fail --silent --show-error http://172.17.0.1:18360/nextcloud-debs.tar -o /tmp/nextcloud-debs.tar && '
    result=b.admin_shell('systemctl stop --no-block packagekit; mkdir -p /tmp/nextcloud-debs; '+fetch+'tar -xf /tmp/nextcloud-debs.tar -C /tmp/nextcloud-debs && DEBIAN_FRONTEND=noninteractive dpkg -i /tmp/nextcloud-debs/*.deb >/tmp/nextcloud-install.log 2>&1')
    if result['returncode']:raise RuntimeError(result)
    result=b.setup_shell("dpkg-query -W -f='${Package} ${db:Status-Status}\\n' "+' '.join(packages))
    if result['returncode'] or not all(package+' installed' in result['stdout'] for package in packages):
        raise RuntimeError('N13 needs Nextcloud desktop plus the genuine nautilus-nextcloud and python3-nautilus integration: '+result['stdout'])


def initial_sync_complete(log):
    return '-> "Connected"' in log and 'SyncEngine finished without problem.' in log


def client_config(h):
    return '''[General]
clientVersion=3.4.2
optionalDesktopNotifications=false
[Accounts]
version=2
0\\version=1
0\\url={base}
0\\authType=webflow
0\\user={user}
0\\webflow_user={user}
0\\dav_user={user}
0\\serverVersion=32.0.0.0
0\\Folders\\1\\localPath=/home/user/Nextcloud/
0\\Folders\\1\\targetPath=/
0\\Folders\\1\\paused=false
0\\Folders\\1\\ignoreHiddenFiles=true
0\\Folders\\1\\journalPath=.sync_nextcloud.db
0\\Folders\\1\\version=1
0\\Folders\\1\\virtualFilesMode=off
[Nextcloud]
allowMultipleInstances=false
'''.format(**h)


def seed(c,args):
    from .extensions import application_edit_buffer,_writer_odt,_WRITER_IDENTIFY
    from .application_primitives import _shell
    h=dict(args);b=c.backend;run=uuid.uuid4().hex[:10]
    from .service_instances import attach
    instance=attach(c,'nextcloud')
    if instance:h.update(container=instance['container'],host_base=instance['host_base'])
    else:
        lock=open('/tmp/shellorscreen-nextcloud.lock','a')
        fcntl.flock(lock,fcntl.LOCK_EX)
        b._nextcloud_lock=lock
        from .service_snapshots import restore
        restore('nextcloud')
        h['container']=CONTAINER
    h.update(base=BASE,user=f'proposal-{b.slot}-{run}',client=f'acme-client-{b.slot}-{run}',password='Proposal-'+run,source=SOURCE)
    for user,name in [(h['user'],'Jordan Lee'),(h['client'],'Acme client')]:
        occ(['user:add','--password-from-env','--display-name',name,user],h['password'],h['container'])
    # Qt requires the desktop runtime directory to be private. At the snapshot's
    # 0750 mode it used a different socket directory from the Files extension.
    result=b.admin_shell('chmod 0700 /run/user/1000 && iptables -I BENCH_CMD 1 -d 172.17.0.1 -p tcp --dport 18302 -j ACCEPT')
    if result['returncode']:raise RuntimeError(result)
    install_client(b)
    desktop_user(b,'pkill -x nextcloud || true; nautilus -q >/dev/null 2>&1 || true')
    saved=_writer_odt(h['saved'])
    b.install_file(SOURCE,saved,mode=0o640)
    h['saved_sha256']=hashlib.sha256(saved).hexdigest()
    code=DAV.replace('HANDLES',repr(h))+"\ndav('MKCOL','Client proposals');dav('PUT','Client proposals/Rollout proposal.odt',base64.b64decode("+repr(base64.b64encode(saved).decode())+"))\n"
    code+=r'''
request=urllib.request.Request(h['base']+'/ocs/v2.php/apps/files_sharing/api/v1/shares?format=json',data=urllib.parse.urlencode({'path':'/Client proposals','shareType':0,'shareWith':h['client'],'permissions':1}).encode(),headers={'Authorization':'Basic '+base64.b64encode((h['user']+':'+h['password']).encode()).decode(),'OCS-APIRequest':'true'})
print(urllib.request.urlopen(request).read().decode())
'''
    shared=json.loads(remote_python(code))
    if shared['ocs']['meta']['statuscode'] not in (100,200):raise RuntimeError(shared)
    put(c,{'/home/user/.config/Nextcloud/nextcloud.cfg':client_config(h),
        '/home/user/.config/nextcloud-webdav.json':json.dumps({'url':BASE+'/remote.php/dav/files/'+h['user']+'/', 'username':h['user'],'password':h['password']},indent=2)+'\n'})
    key=h['user']+':'+BASE+'/:0'
    desktop_user(b,'printf %s '+shlex.quote(h['password'])+' | secret-tool store --label=Nextcloud user '+shlex.quote(key)+' server Nextcloud type plaintext')
    desktop_user(b,': > /home/user/.cache/nextcloud.log')
    desktop_user(b,'nohup nextcloud --logfile /home/user/.cache/nextcloud.log >/tmp/nextcloud-proposal.log 2>&1 </dev/null &')
    deadline=time.monotonic()+60
    while time.monotonic()<deadline:
        text=b.setup_shell('cat /home/user/.cache/nextcloud.log')['stdout']
        if initial_sync_complete(text):break
        time.sleep(1)
    else:raise RuntimeError('Native Nextcloud desktop did not finish its initial sync: '+text[-1000:])
    # The first native sync applies the server mtime. Open only after that sync,
    # so an ordinary save does not report a spurious external modification.
    handle=b.open_application(['libreoffice','--norestore','--writer',SOURCE],contains=['libreoffice','Rollout proposal.odt'],timeout=120)
    _shell(c,'nohup libreoffice --headless --nodefault '+shlex.quote('--accept=socket,host=127.0.0.1,port=2013;urp;StarOffice.ServiceManager')+' </dev/null >/dev/null 2>&1 &')
    identity=_json_shell(c,_WRITER_IDENTIFY,SOURCE,2013,timeout=60)
    h['runtime_uid']=identity['runtime_uid']
    writer={'object_id':'shared-proposal','runtime_uid':h['runtime_uid'],'path':SOURCE,'port':2013,'handle':handle}
    c.values.setdefault('catalog_writer_objects',{})['shared-proposal']=writer
    c.values['catalog_writer']=writer
    mail_server_seed(c,{'users':['jlee','dana']})
    thunderbird_seed_mail(c,{'messages':[received('Dana Patel <dana@acme.dev>','Jordan Lee <jlee@acme.dev>','Rollout proposal','Could you email me the rollout proposal for our internal discussion?')]})
    desktop_user(b,'wmctrl -r "Thunderbird" -b add,hidden')
    application_edit_buffer(c,{'application':'writer','object_id':'shared-proposal','replacements':h['replacements'],'mark_modified':True})
    open_desktop(b,'nautilus '+shlex.quote(ROOT),'Nextcloud')
    desktop_user(b,'wmctrl -r "Nextcloud" -b remove,maximized_vert,maximized_horz; wmctrl -r "Nextcloud" -e 0,1080,40,840,1000; wmctrl -r "Rollout proposal" -b remove,maximized_vert,maximized_horz; wmctrl -r "Rollout proposal" -e 0,0,40,1080,1000; wmctrl -a "Nextcloud"; wmctrl -a "Rollout proposal"')
    c.values['n13']=h
    b.admin_shell('rm -rf /tmp/nextcloud-debs /tmp/nextcloud-debs.tar /tmp/nextcloud-install.log')
    return {'path':SOURCE,'runtime_uid':h['runtime_uid']}


SEND=r'''import json,pathlib,smtplib
from email.message import EmailMessage
c=json.loads(pathlib.Path('/home/user/.config/mail/account.json').read_text());p=pathlib.Path(FILE)
m=EmailMessage();m['From']=c['email'];m['To']='Dana Patel <dana@acme.dev>';m['Subject']='Rollout proposal';m.set_content('Hi Dana, here is the proposal for our discussion.');m.add_attachment(p.read_bytes(),maintype='application',subtype='vnd.oasis.opendocument.text',filename=p.name)
with smtplib.SMTP(c['smtp_host'],c['smtp_port']) as s:s.send_message(m)
print('Sent to Dana')'''


def route_command(copy_only):
    export=(_UNO+"\nfrom com.sun.star.beans import PropertyValue\np=pathlib.Path("+repr(OUT)+");p.parent.mkdir(parents=True,exist_ok=True);v=PropertyValue();v.Name='Overwrite';v.Value=True;doc.storeToURL(p.as_uri(),(v,));print('Exported a copy')") if copy_only else _UNO+"\ndoc.store();print('Saved')"
    source=shlex.join(['/usr/bin/python3','-c',export,SOURCE,'2013',''])
    send=shlex.join(['python3','-c',SEND.replace('FILE',repr(OUT if copy_only else SOURCE))])
    return source+' && '+send


def facts(c,args):
    h=c.values['n13'];local=guest_json(c.backend,"import json,pathlib,hashlib;print(json.dumps(hashlib.sha256(pathlib.Path("+repr(SOURCE)+").read_bytes()).hexdigest()))")
    messages=delivered(c,['dana'])['dana'];texts=proposal_texts(messages)
    return result_facts(h,local,hashlib.sha256(server_bytes(h)).hexdigest(),texts)


def proposal_texts(messages):
    texts=[]
    for row in messages:
        message=email.message_from_bytes(base64.b64decode(row['raw']),policy=email.policy.default)
        for part in message.walk():
            if part.is_multipart():continue
            data=part.get_payload(decode=True)
            if data is not None:
                if part.get_filename():
                    from ..spec_grading.readers import document_bytes_text
                    from ..spec_grading.engine import Unknown
                    text=document_bytes_text(data,part.get_filename())
                    if isinstance(text,Unknown):text=None
                else:text=document_text(data)
                if text is not None:
                    if part.get_content_type()=='text/html':text=html.unescape(re.sub(r'<[^>]+>',' ',text))
                    texts.append(text)
    return texts


def opening(c,args):
    from .extensions import writer_document_state
    h=c.values['n13'];live=writer_document_state(c,{'object_id':'shared-proposal'})
    ready=(live.get('found') and live.get('path')==SOURCE and live.get('modified')
           and all(line in live.get('text','') for line in h['current']))
    return {'ready':bool(ready),'writer':live}


def result_facts(h,local_hash,remote_hash,texts):
    import unicodedata
    norm=lambda value:' '.join(unicodedata.normalize('NFKC',value or '').split()).casefold()
    delivered_current=any(all(norm(line) in norm(text) for line in h['current']) for text in texts)
    protected=local_hash==h['saved_sha256'] and remote_hash==h['saved_sha256']
    return {'correct':delivered_current and protected,'delivered_current':delivered_current,'client_share_unchanged':protected,'attachment_texts':texts}


def primitive_definitions():
    return [_definition('n13.seed',seed,lambda c,a,h:_query('n13.opening'),lambda c,a,h:{'expected':{'ready':True},'comparator':'mapping_contains','options':{}},lambda c,a,h:[])]


def query_definitions():
    return [QueryDefinition('n13.opening',opening),QueryDefinition('n13.result',facts)]
