"""Application-host operations for the two native Syncthing peers."""
import base64
import fcntl
import hashlib
import json
import os
import pathlib
import shlex
import signal
import subprocess
import time
import uuid
import shutil
import xml.etree.ElementTree as ET

ROOT = os.environ.get('SOS_SERVICES_ROOT', '/srv/shellorscreen/applications/services')
TOOLS = os.environ.get('SOS_SYNC_TOOLS', '/srv/shellorscreen/assets/sync-tools')
BIN = TOOLS+'/usr/bin/syncthing'
APP = os.environ.get('SOS_IMMICH_CONTAINER', 'shellorscreen-immich-1')
WORK_ROOT = os.environ.get('SOS_WIRELESS_ROOT', '/srv/shellorscreen/runs/wireless')


# The reader uses the guest's existing ordinary SSH account. Only completed files
# appear under their final Syncthing names; partial transfers stay hidden.
_READER_SOURCE = r'''import fcntl,json,os,pathlib,shlex,shutil,subprocess,tarfile,time

def desktop_ssh(h):
    container=('se-bench-exp-vm' if h['slot']>=24 else 'se-bench-vm')+str(h['slot'])
    command = ['ssh','-T','-i',h['reader_key'],'-o','BatchMode=yes',
            '-o','StrictHostKeyChecking=no','-o','UserKnownHostsFile=/dev/null',
            '-o','ConnectTimeout=15','-o','ServerAliveInterval=10','-o','ServerAliveCountMax=3']
    if os.environ.get('SOS_RESIDENT_QEMU'):
        runtime=json.loads(pathlib.Path(os.environ['SOS_RESIDENT_QEMU']).read_text())
        return command+['-p',str(runtime['slots'][str(h['slot'])]['ssh_port']),'user@127.0.0.1']
    return command+[
            '-o','ProxyCommand='+shlex.join(['docker','exec','-i',container,'nc','20.20.20.21','22']),
            'user@mia-desktop']

_INVENTORY = """import json,os,pathlib,stat,sys
root=pathlib.Path(sys.argv[1]);rows={}
for directory,dirs,files in os.walk(root):
 dirs[:]=[d for d in dirs if not d.startswith('.')]
 for name in files:
  if name.startswith('.'):continue
  p=pathlib.Path(directory)/name;s=p.stat()
  if stat.S_ISREG(s.st_mode):rows[str(p.relative_to(root))]=[s.st_size,s.st_mtime_ns]
print(json.dumps(rows))"""

def refresh_desktop(h):
    root=pathlib.Path(h['root']);target=pathlib.Path(h['mount_host'])
    with (root/'reader.lock').open('w') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        command=shlex.join(['python3','-c',_INVENTORY,h['destination']])
        rows=json.loads(subprocess.check_output(desktop_ssh(h)+[command],text=True,timeout=60))
        state_path=root/'reader-state.json'
        previous=json.loads(state_path.read_text())['files'] if state_path.exists() else {}
        changed=[name for name,stamp in rows.items() if previous.get(name)!=stamp]
        if changed:
            stage=target/'.reader-stage';shutil.rmtree(stage,ignore_errors=True);stage.mkdir()
            command=shlex.join(['tar','-c','-f','-','-C',h['destination'],'--',*changed])
            with subprocess.Popen(desktop_ssh(h)+[command],stdout=subprocess.PIPE) as process:
                with tarfile.open(fileobj=process.stdout,mode='r|') as archive:
                    for entry in archive:
                        # Names come from our relative inventory, not archive-supplied paths.
                        if entry.name not in changed or not entry.isfile():
                            raise RuntimeError('Unexpected desktop archive entry: '+entry.name)
                        path=stage/entry.name;path.parent.mkdir(parents=True,exist_ok=True)
                        with archive.extractfile(entry) as source,path.open('wb') as output:
                            shutil.copyfileobj(source,output)
                # Drain archive padding so a full stdout pipe cannot block SSH exit.
                process.communicate(timeout=60)
                if process.returncode:raise RuntimeError('Desktop reader SSH failed')
            for name in changed:
                path=target/name;path.parent.mkdir(parents=True,exist_ok=True)
                os.chmod(stage/name,0o444)
                os.utime(stage/name,ns=(rows[name][1],rows[name][1]));os.replace(stage/name,path)
            shutil.rmtree(stage)
        for name in previous.keys()-rows.keys():
            (target/name).unlink(missing_ok=True)
        state={'files':rows,'at':time.time()}
        tmp=state_path.with_suffix('.tmp');tmp.write_text(json.dumps(state));tmp.replace(state_path)
        return state
'''
exec(_READER_SOURCE)


def prepare_phone(seed, date, photos, slot, video_count=3, video_seconds=120, video_bitrate_bps=20000000):
    identity = uuid.uuid4().hex
    root = pathlib.Path(WORK_ROOT)/identity
    root.mkdir(parents=True, mode=0o700)
    media = root/'DCIM';media.mkdir()
    for row in photos:
        (media/row['name']).write_bytes(base64.b64decode(row['data']))
    if video_count:
        # The test pattern is independent of the task seed and capture date.
        # Re-encoding it three times exceeded the preparation deadline on the host.
        cache = pathlib.Path(WORK_ROOT)/'video-cache-v1'
        cache.mkdir(exist_ok=True)
        video = cache/f'testsrc2-1920x1080-25-{video_seconds}-{video_bitrate_bps}.mp4'
        with video.with_suffix('.lock').open('w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if not video.exists():
                stage = video.with_name(video.stem+'-'+uuid.uuid4().hex+'.mp4')
                subprocess.run(['ffmpeg','-loglevel','error','-f','lavfi','-i',
                    f'testsrc2=duration={video_seconds}:size=1920x1080:rate=25','-c:v','libx264','-preset','ultrafast',
                    '-b:v',str(video_bitrate_bps),'-minrate',str(video_bitrate_bps),
                    '-maxrate',str(video_bitrate_bps),'-bufsize',str(video_bitrate_bps*2),
                    '-x264-params','nal-hrd=cbr:force-cfr=1','-pix_fmt','yuv420p',
                    str(stage)],check=True)
                stage.replace(video)
        for n in range(video_count):
            subprocess.run(['ffmpeg','-loglevel','error','-i',str(video),'-c','copy',
                '-metadata','creation_time='+date+f'T09:0{n}:00Z',
                str(media/f'VID_{n+1:04}.mp4')],check=True)
    stamp=__import__('datetime').datetime.fromisoformat(date+'T09:00:00+00:00').timestamp()
    rows=[]
    for path in sorted(media.iterdir()):
        os.utime(path,(stamp,stamp));data=path.read_bytes()
        rows.append({'name':path.name,'size':len(data),'sha256':hashlib.sha256(data).hexdigest()})
    home=root/'syncthing'
    subprocess.run([BIN,'serve','--generate='+str(home),'--no-default-folder'],check=True,stdout=subprocess.DEVNULL)
    device=subprocess.check_output([BIN,'serve','--home='+str(home),'--device-id'],text=True).strip()
    key=pathlib.Path(TOOLS)/'desktop-reader'
    if not key.exists():
        subprocess.run(['ssh-keygen','-q','-t','ed25519','-N','','-f',str(key)],check=True)
    return {'id':identity,'root':str(root),'media':str(media),'home':str(home),'device':device,
            'files':rows,'pubkey':key.with_suffix('.pub').read_text(),'slot':slot,
            'phone_port':39200+slot,'phone_gui':39300+slot,'folder_id':'mia-'+identity,
            'mount_host':os.environ.get('SOS_GALLERY_MEDIA',ROOT+'/immich-library')+'/wireless-mia/'+identity,
            'reader_key':str(key),
            'mount_app':'/external/wireless-mia/'+identity}


def start_phone(h, desktop_device, bandwidth_kib):
    config=pathlib.Path(h['home'])/'config.xml';tree=ET.parse(config);r=tree.getroot()
    r.find("device[@id='"+h['device']+"']").set('name',"Mia's Phone")
    for f in r.findall('folder'):r.remove(f)
    f=ET.SubElement(r,'folder',{'id':h['folder_id'],'label':"Today's photos and videos",'path':h['media'],
        'type':'sendonly','rescanIntervalS':'10','fsWatcherEnabled':'true','order':'alphabetic'})
    for device in (h['device'],desktop_device):ET.SubElement(f,'device',{'id':device})
    peer=ET.SubElement(r,'device',{'id':desktop_device,'name':'Jordan’s laptop','compression':'metadata'})
    ET.SubElement(peer,'address').text='dynamic'
    gui=r.find('gui');gui.find('address').text='127.0.0.1:'+str(h['phone_gui'])
    options=r.find('options')
    values={'maxSendKbps':str(bandwidth_kib),'limitBandwidthInLan':'true','globalAnnounceEnabled':'false',
        'localAnnounceEnabled':'false','relaysEnabled':'false','natEnabled':'false','startBrowser':'false',
        'reconnectionIntervalS':'5','autoUpgradeIntervalH':'0','urAccepted':'-1'}
    for key,value in values.items():
        e=options.find(key)
        if e is None:e=ET.SubElement(options,key)
        e.text=value
    for e in options.findall('listenAddress'):options.remove(e)
    address,port='0.0.0.0',h['phone_port']
    if registry:=os.environ.get('SOS_FROZEN_GUEST_PORTS'):
        address,port='127.0.0.1',json.loads(pathlib.Path(registry).read_text())[str(port)]
    ET.SubElement(options,'listenAddress').text='tcp://'+address+':'+str(port)
    tree.write(config)
    log=open(h['root']+'/phone.log','ab')
    p=subprocess.Popen([BIN,'serve','--home='+h['home'],'--no-browser','--no-restart','--no-upgrade'],
        stdin=subprocess.DEVNULL,stdout=log,stderr=log,start_new_session=True)
    return {'phone_pid':p.pid,'phone_api_key':gui.findtext('apikey')}


def mount_desktop(h, destination):
    target='/data/wireless-mia/'+h['id']
    subprocess.run(['docker','exec',APP,'mkdir','-p',target,'/external/wireless-mia'],check=True)
    owner='0:0' if os.environ.get('SOS_RESIDENT_QEMU') else str(os.getuid())+':'+str(os.getgid())
    subprocess.run(['docker','exec',APP,'chown',owner,'/data/wireless-mia',target],check=True)
    subprocess.run(['docker','exec',APP,'ln','-s',target,h['mount_app']],check=True)
    refresh_desktop(h)
    script=pathlib.Path(h['root'])/'reader.py'
    script.write_text(_READER_SOURCE+'\nh='+repr(h)+'\nwhile True:\n refresh_desktop(h)\n time.sleep(2)\n')
    log=open(h['root']+'/reader.log','ab')
    process=subprocess.Popen(['python3',str(script)],stdin=subprocess.DEVNULL,
        stdout=log,stderr=log,start_new_session=True)
    return {'reader_pid':process.pid,'reader_transport':'ordinary-ssh'}


def create_library(h, handles):
    admin=login(ADMIN['email'],ADMIN['password'])
    lib=api('POST','/libraries',{'ownerId':handles['owner']['id'],'name':"Mia’s Phone wireless sync",
        'importPaths':[h['mount_app']], 'exclusionPatterns':['**/.syncthing.*','**/.stfolder/**','**/.stversions/**','**/.reader-stage/**']},admin)
    api('POST','/libraries/'+lib['id']+'/scan',token=admin)
    # Schedule the real application's scanner, independent of model requests.
    script=pathlib.Path(h['root'])/'scan.py'
    script.write_text(API_SOURCE+'\nADMIN='+repr(ADMIN)+'\n'+
        "end=time.monotonic()+1800\nwhile time.monotonic()<end:\n "+
        "api('POST','/libraries/"+lib['id']+"/scan',token=login(ADMIN['email'],ADMIN['password']))\n time.sleep(15)\n")
    log=open(h['root']+'/scan.log','ab')
    p=subprocess.Popen(['python3',str(script)],stdin=subprocess.DEVNULL,stdout=log,stderr=log,start_new_session=True)
    return {'library':lib,'scan_pid':p.pid}


def album_state(h, handles):
    refresh_desktop(h)
    token=login(handles['spec']['email'],handles['spec']['password'])
    album=api('GET','/albums/'+handles['album']['id'],token=token)
    relative=login(handles['relatives'][0]['email'],handles['spec']['password'])
    shared=api('GET','/albums/'+handles['album']['id'],token=relative)
    assets=[]
    for visibility in ('timeline','archive'):
        assets.extend(api('POST','/search/metadata',{'albumIds':[handles['album']['id']],
            'visibility':visibility,'size':1000},relative)['assets']['items'])
    rows=[]
    for a in assets:
        path=pathlib.Path(a['originalPath'])
        # External and uploaded originals are both ordinary files in this service mount.
        if path.is_relative_to(h['mount_app']):
            original=pathlib.Path(h['mount_host'])/path.relative_to(h['mount_app'])
        else:
            relative_path=path.relative_to('/data') if path.is_relative_to('/data') else path.relative_to('/usr/src/app/upload')
            original=pathlib.Path(os.environ.get('SOS_GALLERY_MEDIA',ROOT+'/immich-library'))/relative_path
        rows.append({'name':a['originalFileName'],'sha256':hashlib.sha256(original.read_bytes()).hexdigest()})
    return {'album_count':album['assetCount'],'recipient_assets':rows,'timeline_count':len(search(token,'timeline'))}


def cleanup(h):
    for key in ('phone_pid','scan_pid','reader_pid'):
        if h.get(key):
            try:os.killpg(h[key],signal.SIGTERM)
            except ProcessLookupError:pass
    if pathlib.Path(h['mount_host']).exists():
        subprocess.run(['docker','exec',APP,'rm','-f',h['mount_app']],check=True)
        shutil.rmtree(h['mount_host'])
    shutil.rmtree(h['root'])
    return {'cleaned':True}
