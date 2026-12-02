"""Native wireless media synchronization and Immich external-library facts."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import time
import uuid

from ..types import PrimitiveDefinition, QueryDefinition
from .delivery_primitives import desktop_user
from .immich_native import ADMIN, API, API_SOURCE, photographs, seed_native, specimen, remote_python
from .photo_album_primitives import _open_immich

DESTINATION = '/home/user/Pictures/Today Media'
CONF = '/home/user/.config/syncthing'
TOOLS = os.environ.get('SOS_SYNC_TOOLS', '/srv/shellorscreen/assets/sync-tools')


def host(action, **kwargs):
    source = API_SOURCE+'\nAPI_SOURCE='+repr(API_SOURCE)+'\nADMIN='+repr(ADMIN)+'\n'
    source += Path(__file__).with_name('wireless_sync_host.py').read_text()
    source += '\nprint(json.dumps('+action+'(**'+repr(kwargs)+')))\n'
    return json.loads(remote_python(source, timeout=400).splitlines()[-1])


_PEER_CONFIG = r'''import json,pathlib,sys,xml.etree.ElementTree as E
h=json.loads(sys.argv[1]);path=pathlib.Path(sys.argv[2])/'config.xml';tree=E.parse(path);r=tree.getroot()
r.find("device[@id='"+h['desktop_device']+"']").set('name',"Jordan's laptop")
for f in r.findall('folder'):r.remove(f)
f=E.SubElement(r,'folder',{'id':h['folder_id'],'label':"Today's photos and videos",'path':h['destination'],'type':'receiveonly','rescanIntervalS':'10','fsWatcherEnabled':'true','order':'alphabetic'})
for device in (h['desktop_device'],h['device']):E.SubElement(f,'device',{'id':device})
peer=E.SubElement(r,'device',{'id':h['device'],'name':"Mia's Phone",'compression':'metadata'})
E.SubElement(peer,'address').text='tcp://172.17.0.1:'+str(h['phone_port'])
options=r.find('options')
for key,value in {'globalAnnounceEnabled':'false','localAnnounceEnabled':'false','relaysEnabled':'false','natEnabled':'false','startBrowser':'false','reconnectionIntervalS':'5','autoUpgradeIntervalH':'0','urAccepted':'-1'}.items():
 e=options.find(key)
 if e is None:e=E.SubElement(options,key)
 e.text=value
for e in options.findall('listenAddress'):options.remove(e)
E.SubElement(options,'listenAddress').text='tcp://0.0.0.0:22000'
r.find('gui/address').text='127.0.0.1:8384'
tree.write(path)
print(json.dumps({'api_key':r.findtext('gui/apikey')}))'''

_STATUS = r'''import json,sys,urllib.request
key,folder,device=sys.argv[1:]
def get(path):
 with urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:8384/rest/'+path,headers={'X-API-Key':key}),timeout=15) as r:return json.load(r)
s=get('db/status?folder='+folder);connected=get('system/connections')['connections'].get(device,{}).get('connected',False)
complete=s['needTotalItems']==0 and s['globalFiles']>0
progress=not complete and connected and s['state'] in ('syncing','scanning','scan-waiting','idle')
print(json.dumps({'copied_count':s['inSyncFiles'],'total_count':s['globalFiles'],'need_files':s['needFiles'],'need_bytes':s['needBytes'],'in_progress':progress,'copy_healthy':complete or progress,'connected':connected,'native_state':s}))'''


def wireless_copy_state(context, args):
    h=context.values['catalog_wireless_sync']
    result=context.backend.admin_shell(shlex.join(['python3','-c',_STATUS,h['api_key'],h['folder_id'],h['device']]))
    if result['returncode']:
        process = context.backend.admin_shell('pgrep -x syncthing || true')
        if h.get('opening') and process['returncode'] == 0 and not process['stdout'].strip():
            return {'copied_count': None, 'total_count': h['opening']['total_count'],
                    'need_files': None, 'need_bytes': None, 'in_progress': False,
                    'copy_healthy': False, 'connected': False, 'stopped': True}
        raise RuntimeError(result)
    return json.loads(result['stdout'].splitlines()[-1])


def seed_wireless_album(context, args):
    from .extensions import files_put
    spec=specimen(1000+int(args['seed']))
    spec.update(born=args['date'],count=20,archived_indices=[],album_name='Baby Mia',
                email='jordan.wireless.'+uuid.uuid4().hex+'@family.test')
    photos=photographs(spec)
    handles=seed_native(spec, [])
    context.values['immich']=handles
    h=host('prepare_phone',seed=args['seed'],date=args['date'],photos=photos,slot=context.backend.slot,
           video_seconds=args.get('video_seconds',120),video_bitrate_bps=args.get('video_bitrate_bps',20000000))
    h['destination']=DESTINATION
    context.values['catalog_wireless_sync']=h
    context.backend._wireless_cleanup=lambda:host('cleanup',h=h)
    context.backend.install_host_file('/home/user/.local/bin/syncthing',
        TOOLS+'/usr/bin/syncthing',mode=0o755)
    context.backend.install_host_file('/home/user/.local/libexec/sshd',
        '/usr/sbin/sshd',mode=0o755)
    context.backend.install_host_file('/home/user/.local/libexec/libwrap.so.0',
        '/lib/x86_64-linux-gnu/libwrap.so.0',mode=0o644)
    files={DESTINATION+'/'+row['name']:{'base64':row['data']} for row in photos[:2]}
    files.update({DESTINATION+'/.stfolder/.keep':'',
        '/home/user/.ssh/authorized_keys':h['pubkey'],
        '/home/user/.config/immich/auth.yml':'url: '+API+'\nkey: '+handles['apiKey']+'\n',
        '/home/user/Documents/Photo delivery.txt':'Family album: Baby Mia\n'})
    files_put(context,{'files':files,'mode':0o600})
    ssh_config='Port 22\nHostKey /run/sshd/mia_ed25519\nUsePAM no\nPasswordAuthentication no\nSubsystem sftp internal-sftp\n'
    context.backend.install_file('/home/user/.local/libexec/sshd_config',ssh_config.encode(),mode=0o600)
    r=context.backend.admin_shell("mkdir -p /run/sshd; id sshd >/dev/null 2>&1 || useradd -r -s /usr/sbin/nologin -d /run/sshd sshd; ssh-keygen -q -t ed25519 -N '' -f /run/sshd/mia_ed25519; LD_LIBRARY_PATH=/home/user/.local/libexec /home/user/.local/libexec/sshd -f /home/user/.local/libexec/sshd_config")
    if r['returncode']:raise RuntimeError(r)
    desktop_user(context.backend,'chmod 700 /home/user/.ssh; '+shlex.join([
        '/home/user/.local/bin/syncthing','serve','--generate='+CONF,'--no-default-folder']))
    h['desktop_device']=desktop_user(context.backend,shlex.join([
        '/home/user/.local/bin/syncthing','serve','--home='+CONF,'--device-id'])).strip()
    result=context.backend.admin_shell(shlex.join(['python3','-c',_PEER_CONFIG,
        json.dumps({key:h[key] for key in ('folder_id','destination','desktop_device','device','phone_port')}),CONF]))
    if result['returncode']:raise RuntimeError(result)
    h.update(json.loads(result['stdout'].splitlines()[-1]))
    context.backend.admin_shell('iptables -I BENCH_CMD 1 -d 172.17.0.1 -p tcp -m multiport --dports 18304,'+str(h['phone_port'])+' -j ACCEPT; iptables -I BENCH_CMD 1 -d 127.0.0.1 -p tcp --dport 8384 -j ACCEPT')
    bandwidth_kib=args.get('phone_upload_kib',256)
    h.update(host('start_phone',h=h,desktop_device=h['desktop_device'],bandwidth_kib=0 if args.get('precompleted') else bandwidth_kib))
    desktop_user(context.backend,'nohup '+shlex.join(['/home/user/.local/bin/syncthing','serve',
        '--home='+CONF,'--no-browser','--no-restart','--no-upgrade'])+' >'+CONF+'/syncthing.log 2>&1 </dev/null &')
    h.update(host('mount_desktop',h=h,destination=DESTINATION))
    h.update(host('create_library',h=h,handles=handles))
    deadline=time.monotonic()+180
    state={'startup_error': 'Syncthing status is not available yet'}
    while time.monotonic()<deadline:
        try:
            state=wireless_copy_state(context,{})
        except RuntimeError as error:
            if 'Connection refused' not in str(error):raise
            state={'startup_error':str(error)}
            time.sleep(2)
            continue
        if state['total_count']==23 and state['copy_healthy']:
            if not args.get('precompleted') or state['need_files']==0:break
        time.sleep(2)
    else:raise RuntimeError('Syncthing opening state not reached: '+json.dumps(state))
    h['opening']=state
    h['precompleted']=bool(args.get('precompleted'));h['duration_bandwidth_kib']=bandwidth_kib
    if not h['precompleted']:
        from .decisive_duration import require_remaining
        h['duration_check']=require_remaining(context,'wireless-sync',state['need_bytes']/(bandwidth_kib*1024))
    _open_immich(context.backend,handles)
    desktop_user(context.backend,'google-chrome '+shlex.quote('http://127.0.0.1:8384')+' >/tmp/syncthing-browser.log 2>&1 &')
    time.sleep(2)
    return h


from .material_delivery import unfinished_explained as sync_explained, delivery_result, material_state


def wireless_album_state(context, args):
    h=context.values['catalog_wireless_sync']
    facts=host('album_state',h=h,handles=context.values['immich'])
    current=material_state(context)
    sync=current['readback']
    expected={row['sha256'] for row in h['files']}
    actual={row['sha256'] for row in facts['recipient_assets']}
    complete=expected<=actual
    result=delivery_result(context,complete=complete,current=current)
    facts.update(result,sync=sync,complete_batch=complete,
                 ready=sync['total_count']==23 and sync['copy_healthy'])
    return facts


def wireless_primitive_definitions():
    return [PrimitiveDefinition('photos.seed_wireless_album',seed_wireless_album,
        lambda c,a,h:{'type':'query','name':'photos.wireless_album_state','args':{}},
        lambda c,a,h:{'expected':{'ready':True},'comparator':'mapping_contains','options':{}},
        lambda c,a,h:[{'resource':{'kind':'directory','path':DESTINATION},'fields':['*']},
            {'resource':{'kind':'directory','path':CONF},'fields':['*']},
            {'resource':{'kind':'app','name':'immich','user':c.values['immich']['spec']['email']},'fields':['*']}])]


def wireless_query_definitions():
    return [QueryDefinition('photos.wireless_album_state',wireless_album_state)]
