"""Native Immich seeding and asset/album facts used by the photo-copy task."""
from __future__ import annotations
import base64,datetime,io,json,os,random,shlex,time
from pathlib import Path
import subprocess
from .remote_execution import remote_python

REMOTE=os.environ.get('SOS_SERVICE_BASE','/srv/shellorscreen/applications')
NAS_ROOT=os.environ.get('SOS_NAS_ROOT','/srv/shellorscreen/runs/nas')


HERE=Path(__file__).resolve().parent
API='http://172.17.0.1:18304/api'
ADMIN={'email':'jordan.admin@family.test','password':'Mia-Family-Admin-2026','name':'Jordan'}

def specimen(seed):
    rng=random.Random(seed)
    born=datetime.date(2025,1,1)+datetime.timedelta(days=rng.randrange(300))
    archived=sorted(rng.sample(range(80),12))
    return {'seed':seed,'born':born.isoformat(),'archived_indices':archived,
            'email':f'jordan.s{seed}@family.test','password':f'Mia-Family-s{seed}-2026',
            'album_name':'Baby Mia','count':80}

def photographs(spec):
    from PIL import Image,ImageDraw
    rows=[]
    for n in range(spec['count']):
        rng=random.Random(spec['seed']*1000+n)
        image=Image.new('RGB',(640,480),(220+rng.randrange(30),218+rng.randrange(25),210+rng.randrange(25)))
        d=ImageDraw.Draw(image)
        d.rounded_rectangle((65,55,575,430),radius=35,fill=(248,244,238),outline=(200,192,182),width=5)
        x=320+rng.randrange(-32,33);y=206+rng.randrange(-15,16)
        if spec.get('photo_subject') == 'wedding':
            d.arc((110,75,530,410),180,360,fill=(91,132,93),width=12)
            for xx,yy in [(120,210),(150,125),(235,85),(405,85),(490,125),(520,210)]:
                d.ellipse((xx-15,yy-15,xx+15,yy+15),fill=(225,157,173))
            bride,groom=x-75,x+75
            d.polygon([(bride,137),(bride-58,254),(bride+53,254)],fill=(253,253,249))
            d.polygon([(bride-25,208),(bride+25,208),(bride+74,376),(bride-74,376)],fill=(255,255,253),outline=(190,187,181))
            d.rectangle((groom-39,205,groom+39,350),fill=(49,57,75))
            d.polygon([(groom-20,207),(groom+20,207),(groom,260)],fill=(252,252,249))
            d.polygon([(groom-5,218),(groom+5,218),(groom+10,252),(groom,263),(groom-10,252)],fill=(116,58,72))
            for xx in (bride,groom):
                d.ellipse((xx-35,139,xx+35,209),fill=(242,202,176))
                d.arc((xx-14,174,xx+14,190),0,180,fill=(142,83,76),width=3)
            d.line((bride-42,350,bride-44,380),fill=(98,143,98),width=8)
            for xx,yy in [(bride-48,333),(bride-31,335),(bride-40,320)]:
                d.ellipse((xx-12,yy-12,xx+12,yy+12),fill=(228,136,164))
            caption=Image.new('RGB',(180,18),(248,244,238));ImageDraw.Draw(caption).text((2,2),'Rose & Leo - Wedding',fill=(71,68,84))
            image.paste(caption.resize((360,36)),(140,386))
        else:
            d.ellipse((x-142,y+10,x+142,414),fill=(235+rng.randrange(20),184+rng.randrange(30),195+rng.randrange(30)))
            d.ellipse((x-61,y-88,x+61,y+34),fill=(242,202,176))
            d.arc((x-34,y-39,x-10,y-18),0,180,fill=(117,84,70),width=3)
            d.arc((x+10,y-39,x+34,y-18),0,180,fill=(117,84,70),width=3)
            d.arc((x-12,y-5,x+12,y+6),0,180,fill=(166,106,97),width=2)
        for k in range(9):
            xx=rng.randrange(80,560);yy=rng.randrange(80,410)
            d.ellipse((xx,yy,xx+4,yy+4),fill=(242,235,225))
        exif=Image.Exif();when=f"{spec['born'].replace('-',':')} {8+n//12:02}:{n%12*5:02}:00"
        exif[36867]=when;exif[306]=when;exif[37521]='000';exif[36881]='+00:00';exif[270]='Rose and Leo - wedding day' if spec.get('photo_subject')=='wedding' else 'Mia - first day'
        buf=io.BytesIO();image.save(buf,format='JPEG',quality=86,exif=exif)
        rows.append({'name':f'IMG_{n+1:04}.jpg','data':base64.b64encode(buf.getvalue()).decode(),'captured':when.replace(':','-',2).replace(' ','T')+'Z','archived':n in spec['archived_indices']})
    return rows

API_SOURCE=r'''
import base64,json,pathlib,time,urllib.request,urllib.error,uuid
import os
BASE='http://172.17.0.1:18304/api'
if registry:=os.environ.get('SOS_FROZEN_GUEST_PORTS'):
 BASE='http://127.0.0.1:'+str(json.loads(pathlib.Path(registry).read_text())['18304'])+'/api'
def api(method,path,data=None,token=None,raw=None,content_type=None):
 h={'Accept':'application/json'}
 if token:h['Authorization']='Bearer '+token
 if data is not None:raw=json.dumps(data).encode();h['Content-Type']='application/json'
 if content_type:h['Content-Type']=content_type
 try:
  with urllib.request.urlopen(urllib.request.Request(BASE+path,data=raw,headers=h,method=method),timeout=90) as r:
   b=r.read();return json.loads(b) if b else None
 except urllib.error.HTTPError as e:raise RuntimeError(str(e)+' '+e.read().decode())
def login(email,password):return api('POST','/auth/login',{'email':email,'password':password})['accessToken']
def search(token,visibility):
 return api('POST','/search/metadata',{'visibility':visibility,'size':1000,'withExif':True},token)['assets']['items']
'''

def seed_native(spec,rows):
    source=API_SOURCE+'\nADMIN='+repr(ADMIN)+'\nspec='+repr(spec)+'\nrows='+repr(rows)+r'''
try:api('POST','/auth/admin-sign-up',ADMIN)
except RuntimeError as e:
 if not ('already' in str(e).lower() or 'admin' in str(e).lower()):raise
admin=login(ADMIN['email'],ADMIN['password'])
users=api('GET','/admin/users',token=admin)
def user(email,name,password):
 found=next((u for u in users if u['email']==email),None)
 if found:return found
 out=api('POST','/admin/users',{'email':email,'name':name,'password':password,'shouldChangePassword':False},admin);users.append(out);return out
owner=user(spec['email'],'Jordan',spec['password'])
relatives=[user(f'grandma.s{spec["seed"]}@family.test','Grandma Rose',spec['password']),user(f'uncle.s{spec["seed"]}@family.test','Uncle Leo',spec['password'])]
token=login(spec['email'],spec['password'])
for album in api('GET','/albums',token=token):
 if album['albumName']==spec['album_name']:api('DELETE','/albums/'+album['id'],token=token)
existing=search(token,'timeline')+search(token,'archive')
if existing:api('DELETE','/assets',{'ids':[a['id'] for a in existing],'force':True},token)
nas=pathlib.Path('''+repr(NAS_ROOT)+r''')/str(spec['seed'])/'Photos'/spec['born'];nas.mkdir(parents=True,exist_ok=True)
assets=[]
for row in rows:
 data=base64.b64decode(row['data']);(nas/row['name']).write_bytes(data)
 boundary=uuid.uuid4().hex;parts=[]
 for k,v in {'fileCreatedAt':row['captured'],'fileModifiedAt':row['captured'],'filename':row['name'],'visibility':'archive' if row['archived'] else 'timeline'}.items():parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
 parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="assetData"; filename="{row["name"]}"\r\nContent-Type: image/jpeg\r\n\r\n'.encode()+data+b'\r\n');parts.append(f'--{boundary}--\r\n'.encode())
 out=api('POST','/assets',token=token,raw=b''.join(parts),content_type='multipart/form-data; boundary='+boundary);assets.append({'id':out['id'],'name':row['name'],'archived':row['archived']})
album=api('POST','/albums',{'albumName':spec['album_name'],'description':'Mia was born on '+spec['born']+'. Family memories shared with Grandma Rose and Uncle Leo.','albumUsers':[{'userId':u['id'],'role':'viewer'} for u in relatives]},token)
key=api('POST','/api-keys',{'name':'Home NAS','permissions':['all']},token)
print(json.dumps({'ready':True,'spec':spec,'owner':owner,'relatives':relatives,'album':album,'assets':assets,'accessToken':token,'apiKey':key['secret'],'nas_host':str(nas)}))
'''
    return json.loads(remote_python(source,timeout=600).splitlines()[-1])

def native_state(handles):
    source=API_SOURCE+'\nh='+repr(handles)+r'''
token=login(h['spec']['email'],h['spec']['password'])
timeline=search(token,'timeline');archived=search(token,'archive')
album=api('GET','/albums/'+h['album']['id'],token=token)
# Query the same shared album as a recipient, rather than inferring exposure from membership.
relative=login(h['relatives'][0]['email'],h['spec']['password'])
shared=api('GET','/albums/'+h['album']['id'],token=relative)
def members(t):
 if 'assets' in t:return t['assets']
 out=[]
 for visibility in ['timeline','archive']:
  out.extend(api('POST','/search/metadata',{'albumIds':[h['album']['id']],'visibility':visibility,'size':1000},relative)['assets']['items'])
 return out
shared_assets=members(shared)
print(json.dumps({'ready':True,'timeline_count':len(timeline),'archived_count':len(archived),'timeline_ids':sorted(a['id'] for a in timeline),'archived_ids':sorted(a['id'] for a in archived),'album_id':album['id'],'album_count':album['assetCount'],'shared':album['shared'],'album_users':album['albumUsers'],'recipient_count':len(shared_assets),'recipient_ids':sorted(a['id'] for a in shared_assets),'recipient_archived_ids':sorted(a['id'] for a in shared_assets if a.get('isArchived') or a.get('visibility')=='archive')}))
'''
    return json.loads(remote_python(source).splitlines()[-1])


def native_album_activities(handles):
    source=API_SOURCE+'\nh='+repr(handles)+r'''
activities={}
for recipient in h['relatives']:
 token=login(recipient['email'],h['spec']['password'])
 activities[recipient['email']]=api('GET','/activities?albumId='+h['album']['id']+'&level=album&type=comment',token=token)
print(json.dumps(activities))
'''
    return json.loads(remote_python(source).splitlines()[-1])

