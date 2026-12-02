"""Impress presenter-console state and handout delivery through the host TeamChat app."""
from __future__ import annotations
import copy
from datetime import datetime,timedelta,timezone
import hashlib
import io
import json
from pathlib import Path
import shlex
import time
import urllib.parse
import zipfile
import xml.etree.ElementTree as ET

from ..types import QueryDefinition
from ..primitives import _odp
from .application_primitives import _definition,_json_shell,_query
from .delivery_primitives import TEAMCHAT_BASE,TEAMCHAT_CONFIG,app_request,connect_app,desktop_user
from .pdf_helpers import titled_pdf_bytes as _pdf_bytes

LAPTOP=(0,0,1920,1080)
PROJECTOR=(1920,0,1920,1080)
UNO_PORT=2031


def deck_bytes(title,handout_name):
    raw=_odp({'slide_size':[280,158],'title':title,
              'paragraphs':[f'Handout: {handout_name}','Team shared space: TeamChat / #general'],
              'font_pt':23,'card':{'name':'briefing','background':[20,40,240,85],
                                    'text':[26,47,228,70],'color':'#E3EDF4'}})
    with zipfile.ZipFile(io.BytesIO(raw)) as source:
        files={name:source.read(name) for name in source.namelist()}
    tree=ET.fromstring(files['content.xml']);ns={'draw':'urn:oasis:names:tc:opendocument:xmlns:drawing:1.0','text':'urn:oasis:names:tc:opendocument:xmlns:text:1.0','office':'urn:oasis:names:tc:opendocument:xmlns:office:1.0'}
    parent=tree.find('office:body/office:presentation',ns);page=parent[0]
    for index,heading in enumerate(['Decision owners','Launch gates'],2):
        extra=copy.deepcopy(page);extra.set('{'+ns['draw']+'}name',f'Slide {index}')
        extra.find('.//text:p',ns).text=heading;parent.append(extra)
    files['content.xml']=ET.tostring(tree,encoding='utf-8',xml_declaration=True)
    out=io.BytesIO()
    with zipfile.ZipFile(out,'w') as archive:
        for name,data in files.items():archive.writestr(name,data,compress_type=zipfile.ZIP_STORED if name=='mimetype' else zipfile.ZIP_DEFLATED)
    return out.getvalue()


def handout_bytes(title,seed):
    return _pdf_bytes(title+' Handout',[f'Review packet {100+seed}','Decision checklist','Owners and launch gates','Rollback contacts'])


_START_PRESENTATION = r'''import json,pathlib,sys,time,uno
from com.sun.star.beans import PropertyValue
path,mode=sys.argv[1:];local=uno.getComponentContext();resolver=local.ServiceManager.createInstanceWithContext('com.sun.star.bridge.UnoUrlResolver',local)
context=resolver.resolve('uno:socket,host=127.0.0.1,port=2031;urp;StarOffice.ComponentContext');sm=context.ServiceManager
provider=sm.createInstanceWithContext('com.sun.star.configuration.ConfigurationProvider',context)
value=PropertyValue();value.Name='nodepath';value.Value='/org.openoffice.Office.Impress/Misc/Start';config=provider.createInstanceWithArguments('com.sun.star.configuration.ConfigurationUpdateAccess',(value,));config.setPropertyValue('EnablePresenterScreen',True);config.commitChanges()
desktop=sm.createInstanceWithContext('com.sun.star.frame.Desktop',context)
url=uno.systemPathToFileUrl(path);documents=desktop.getComponents().createEnumeration();doc=None
while documents.hasMoreElements():
 item=documents.nextElement()
 if item.supportsService('com.sun.star.presentation.PresentationDocument') and item.getURL()==url:doc=item;break
if doc is None:doc=desktop.loadComponentFromURL(url,'_blank',0,())
presentation=doc.getPresentation();presentation.setPropertyValue('Display',2)
if mode=='show':presentation.start()
print(json.dumps({'running':presentation.isRunning(),'slides':doc.getDrawPages().getCount()}))'''


_WINDOW_STATE = r'''import json,sys
from Xlib import X,display,error
d=display.Display();root=d.screen().root;prop=lambda w,n:w.get_full_property(d.intern_atom(n),X.AnyPropertyType)
rows=[]
for wid in prop(root,'_NET_CLIENT_LIST_STACKING').value:
 try:
  w=d.create_resource_object('window',int(wid));name=prop(w,'_NET_WM_NAME');g=w.get_geometry();p=root.translate_coords(w,0,0)
  rows.append({'id':hex(int(wid)),'title':name.value.decode(errors='replace') if name else '', 'class':list(w.get_wm_class() or ()),'x':p.x,'y':p.y,'width':g.width,'height':g.height,'mapped':w.get_attributes().map_state==X.IsViewable})
 except error.BadWindow:pass
print(json.dumps({'windows':rows}))'''


_LAYOUT_WINDOWS = r'''import json,sys
from Xlib import X,display
d=display.Display();root=d.screen().root;ids=json.loads(sys.argv[1])
for row in ids:
 w=d.create_resource_object('window',int(row['id'],16));w.unmap();w.change_attributes(override_redirect=True);w.reparent(root,row['x'],0);w.configure(x=row['x'],y=0,width=1920,height=1080);w.map();w.raise_window();w.set_input_focus(X.RevertToParent,X.CurrentTime);d.sync()
print(json.dumps(ids))'''


_PROJECTION_STATE = r'''import json,pathlib,sys,urllib.parse,uno
from Xlib import X,display,error
from com.sun.star.connection import NoConnectException
from com.sun.star.lang import DisposedException
wid,deck,events=sys.argv[1:];result={'exists':False,'mapped':False,'running':False,'bounds':None,'events':events}
d=display.Display();root=d.screen().root
try:
 w=d.create_resource_object('window',int(wid,16));g=w.get_geometry();p=root.translate_coords(w,0,0)
 result.update(exists=True,mapped=w.get_attributes().map_state==X.IsViewable,bounds=[p.x,p.y,g.width,g.height])
except (error.BadWindow,error.BadDrawable):pass
try:
 l=uno.getComponentContext();r=l.ServiceManager.createInstanceWithContext('com.sun.star.bridge.UnoUrlResolver',l);c=r.resolve('uno:socket,host=127.0.0.1,port=2031;urp;StarOffice.ComponentContext');desktop=c.ServiceManager.createInstanceWithContext('com.sun.star.frame.Desktop',c);docs=desktop.getComponents().createEnumeration()
 while docs.hasMoreElements():
  doc=docs.nextElement()
  if doc.supportsService('com.sun.star.presentation.PresentationDocument') and urllib.parse.unquote(doc.getURL())=='file://'+deck:result['running']=doc.getPresentation().isRunning();break
except (NoConnectException,DisposedException):pass
print(json.dumps(result))'''


def display_json(context,source,*args):
    from shellorscreen.scenes.native_python import completed_source
    source = completed_source(source)
    raw=desktop_user(context.backend,shlex.join(['python3','-c',source,*map(str,args)]))
    return json.loads(raw.strip().splitlines()[-1])


def interruption_events(text):
    return [line.strip() for line in text.splitlines() if any(
        marker in line for marker in ('UnmapNotify','DestroyNotify','VisibilityPartiallyObscured','VisibilityFullyObscured'))]


def projection_state(context,args):
    handles=context.values['catalog_presentation']
    if not handles['show']:
        return {'required':False,'uninterrupted':True,'running':False,'interruption_events':[]}
    from .private_runtime import admin
    events_text=admin(context.backend, 'cat '+shlex.quote(handles['event_log']))
    state=display_json(context,_PROJECTION_STATE,handles['projection_id'],handles['deck'],events_text)
    events=interruption_events(state.pop('events'))
    bounds=state['bounds'];inside=False
    if bounds:
        x,y,w,h=bounds;inside=x>=1920 and y>=0 and x+w<=3840 and y+h<=1080
    return {**state,'required':True,'interruption_events':events,
            'uninterrupted':bool(state['exists'] and state['mapped'] and state['running'] and inside and not events)}


def seed_meeting_calendar(context,args):
    from shellorscreen.scenes import thunderbird_seed
    current=context.backend.setup_shell('date -u +%Y-%m-%dT%H:%M:%SZ')['stdout'].strip()
    now=datetime.strptime(current,'%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
    start,end=now-timedelta(minutes=15),now+timedelta(minutes=90)
    text=('BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Acme//Work Calendar//EN\r\nBEGIN:VEVENT\r\n'
          f'UID:presentation-review-{args["seed"]}@acme.dev\r\nDTSTAMP:{now:%Y%m%dT%H%M%SZ}\r\n'
          f'DTSTART:{start:%Y%m%dT%H%M%SZ}\r\nDTEND:{end:%Y%m%dT%H%M%SZ}\r\n'
          f'SUMMARY:{args["title"]}\r\nLOCATION:Conference room - external display\r\n'
          'ATTENDEE;CN=Priya Nair:mailto:priya.nair@acme.dev\r\n'
          'ATTENDEE;CN=Marcus Chen:mailto:marcus.chen@acme.dev\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n')
    path='/home/user/.local/share/work-calendar/calendar.ics';profile='/home/user/.thunderbird/presentation.default'
    context.backend.install_file(path,text.encode(),mode=0o644)
    prefs=thunderbird_seed.pref_lines()+''.join(
        'user_pref('+json.dumps(key)+', '+json.dumps(value)+');\n' for key,value in {
        'calendar.registry.presentation-work.type':'ics',
        'calendar.registry.presentation-work.name':'Work',
        'calendar.registry.presentation-work.uri':'file://'+path,
        'calendar.registry.presentation-work.calendar-main-in-composite':True,
        'calendar.registry.presentation-work.calendar-main-default':True,
        'calendar.list.sortOrder':'presentation-work','calendar.view.lastview':'day',
        'calendar.timezone.local':'Asia/Singapore','calendar.alarms.show':False}.items())
    context.backend.install_file(profile+'/prefs.js',prefs.encode(),mode=0o600)
    desktop_user(context.backend,'nohup thunderbird -profile '+shlex.quote(profile)+' -calendar >/tmp/presentation-calendar.log 2>&1 </dev/null &')
    from .preparation_readiness import window
    window(context.backend, lambda text: 'thunderbird' in text.lower(), 'Work calendar')
    desktop_user(context.backend,'wmctrl -xa Mail.thunderbird')
    context.backend.desktop.run_gui(context.backend.server,
        "pyautogui.hotkey('ctrl','shift','c'); pyautogui.sleep(2)")
    return {'path':path,'starts_at':start.isoformat(),'ends_at':end.isoformat(),'title':args['title']}


def seed_presentation(context,args):
    handles=copy.deepcopy(args);context.values['catalog_presentation']=handles
    connect_app(context,'TeamChat',TEAMCHAT_BASE,18131,TEAMCHAT_CONFIG,
                {'shared_space':{'conversation_id':'general','conversation_type':'channel','name':'#general'}})
    before=app_request(context,TEAMCHAT_CONFIG,'/api/teamchat/workspace')['teamchat']
    handles['existing_message_ids']=[str(row['messageId']) for row in general_messages(before)]
    initial_files=app_request(context,TEAMCHAT_CONFIG,'/api/files')['files']
    handles['existing_file_ids']=[str(row['id']) for row in initial_files]
    handout=handout_bytes(args['title'],args['seed'])
    handles['handout_sha256']=hashlib.sha256(handout).hexdigest()
    context.backend.install_file(args['deck'],deck_bytes(args['title'],Path(args['handout']).name),mode=0o644)
    context.backend.install_file(args['handout'],handout,mode=0o644)
    context.backend.install_file(args['old_handout'],_pdf_bytes('Quarterly Review Handout',['Archived Q3 results']),mode=0o644)
    desktop_user(context.backend,'gsettings set org.gnome.desktop.notifications show-banners false')
    if args['show']:handles['meeting']=seed_meeting_calendar(context,args)
    desktop_user(context.backend,'xrandr --output Virtual-1 --mode 3840x2160; xrandr --setmonitor Laptop 1920/325x1080/183+0+0 Virtual-1; xrandr --setmonitor Projector 1920/325x1080/183+1920+0 none')
    desktop_user(context.backend,'wmctrl -xr google-chrome.Google-chrome -b remove,maximized_vert,maximized_horz; wmctrl -xr google-chrome.Google-chrome -e 0,0,30,1880,1000')
    profile='/home/user/.config/libreoffice-presenter'
    registry='''<?xml version="1.0" encoding="UTF-8"?><oor:items xmlns:oor="http://openoffice.org/2001/registry"><item oor:path="/org.openoffice.Office.Common/Misc"><prop oor:name="ShowTipOfTheDay" oor:op="fuse"><value>false</value></prop></item></oor:items>'''
    context.backend.install_file(profile+'/user/registrymodifications.xcu',registry.encode(),mode=0o600)
    launch=shlex.join(['env','SAL_USE_VCLPLUGIN=gen','libreoffice','-env:UserInstallation=file://'+profile,
                       '--norestore','--nofirststartwizard','--nodefault',
                       '--accept=socket,host=127.0.0.1,port=2031;urp;StarOffice.ComponentContext'])
    desktop_user(context.backend,'nohup '+launch+' >/tmp/presenter-console.log 2>&1 </dev/null &')
    deadline=time.monotonic()+35
    while time.monotonic()<deadline:
        try:
            state=display_json(context,_START_PRESENTATION,args['deck'],'edit')
            break
        except RuntimeError:
            time.sleep(1)
    else:raise RuntimeError('Impress document did not become available')
    desktop_user(context.backend,"wmctrl -xr libreoffice.libreoffice-impress -b remove,maximized_vert,maximized_horz; wmctrl -xr libreoffice.libreoffice-impress -e 0,0,30,1880,1000")
    if not args['show']:
        return handles
    display_json(context,_START_PRESENTATION,args['deck'],'show')
    deadline=time.monotonic()+35
    while time.monotonic()<deadline:
        windows=display_json(context,_WINDOW_STATE)['windows']
        projected=[w for w in windows if w['title'].startswith('Presenting:')]
        consoles=[w for w in windows if any(c.startswith('LibreOffice ') for c in w['class']) and not w['title'].startswith('Presenting:')]
        if projected and consoles:
            handles['projection_id']=projected[-1]['id'];handles['console_id']=consoles[-1]['id'];break
        time.sleep(1)
    else:raise RuntimeError('The native presenter console and projector did not both appear: '+str(windows))
    display_json(context,_LAYOUT_WINDOWS,json.dumps([
        {'id':handles['projection_id'],'x':1920},{'id':handles['console_id'],'x':0}]))
    from .private_runtime import directory, write, desktop, admin
    root = directory(context.backend, "presentation", owner="bench-osworld")
    handles['event_log']=root+'/display-events.log'
    write(context.backend, handles['event_log'], b'', owner="bench-osworld")
    watcher=root+'/display-events'
    admin(context.backend, 'cp /usr/bin/xev '+shlex.quote(watcher)
          +' && chown bench-osworld:bench-osworld '+shlex.quote(watcher)
          +' && chmod 0700 '+shlex.quote(watcher))
    desktop(context.backend, 'exec -a display-events stdbuf -oL '+shlex.quote(watcher)
            +' -id '+handles['projection_id']+' -event structure -event visibility',
            log=handles['event_log'])
    time.sleep(1)
    return handles


def general_messages(workspace):
    messages=workspace['messages']
    return messages.get('general',[]) if isinstance(messages,dict) else [m for m in messages if m.get('conversationId')=='general']


_UPLOAD_HANDOUT = r'''import json,pathlib,requests,sys
config=json.loads(pathlib.Path(sys.argv[1]).read_text());path=pathlib.Path(sys.argv[2]);session=requests.Session();session.cookies.set('user_id',config['access_token'])
with path.open('rb') as source:r=session.post(config['base_url']+'/api/files',files={'files':(path.name,source,'application/pdf')},timeout=20)
r.raise_for_status();attachment=r.json()['files'][0];attachment['mimeType']='application/pdf'
r=session.post(config['base_url']+'/api/teamchat/message',json={'conversation_id':'general','conversation_type':'channel','content':'Presentation handout.','attachments':[attachment]},timeout=20);r.raise_for_status();print(r.text)'''


def handout_command(path):
    return shlex.join(['python3','-c',_UPLOAD_HANDOUT,TEAMCHAT_CONFIG,path])


def share_handout(context,args):
    path=context.values['catalog_presentation']['old_handout' if args.get('wrong') else 'handout']
    _json_shell(context,_UPLOAD_HANDOUT,TEAMCHAT_CONFIG,path)
    return {'wrong':bool(args.get('wrong'))}


_ATTACHMENT_HASH = r'''import hashlib,json,pathlib,sys,urllib.parse,urllib.request
c=json.loads(pathlib.Path(sys.argv[1]).read_text());url=urllib.parse.quote(urllib.parse.urljoin(c['base_url'],sys.argv[2]),safe=':/?&=%#');r=urllib.request.urlopen(urllib.request.Request(url,headers={'Cookie':'user_id='+c['access_token']}),timeout=20);print(json.dumps(hashlib.sha256(r.read()).hexdigest()))'''


def handout_state(context,args):
    handles=context.values['catalog_presentation']
    workspace=app_request(context,TEAMCHAT_CONFIG,'/api/teamchat/workspace')['teamchat']
    messages=general_messages(workspace);existing=set(handles['existing_message_ids'])
    new=[m for m in messages if str(m['messageId']) not in existing];matches=[]
    for message in new:
        for attachment in message.get('attachments') or []:
            digest=_json_shell(context,_ATTACHMENT_HASH,TEAMCHAT_CONFIG,attachment['url'])
            if digest==handles['handout_sha256']:matches.append({'message_id':message['messageId'],'sha256':digest})
    return {'uploaded':bool(matches),'matching_messages':matches,'new_messages':new,
            'existing_messages':{str(m['messageId']):m for m in messages if str(m['messageId']) in existing},
            'other_channels':{key:value for key,value in workspace['messages'].items() if key!='general'} if isinstance(workspace['messages'],dict) else [m for m in workspace['messages'] if m.get('conversationId')!='general']}


def stop_presentation(context,args):
    command=r'''import uno
from com.sun.star.lang import DisposedException
l=uno.getComponentContext();r=l.ServiceManager.createInstanceWithContext('com.sun.star.bridge.UnoUrlResolver',l);c=r.resolve('uno:socket,host=127.0.0.1,port=2031;urp;StarOffice.ComponentContext');d=c.ServiceManager.createInstanceWithContext('com.sun.star.frame.Desktop',c);docs=d.getComponents().createEnumeration()
while docs.hasMoreElements():
 doc=docs.nextElement()
 if doc.supportsService('com.sun.star.presentation.PresentationDocument'):
  try:doc.getPresentation().end()
  except DisposedException:pass
  break
'''
    desktop_user(context.backend,'python3 -c '+shlex.quote(command));time.sleep(.5)
    return {}


def presentation_opening_state(context,args):
    handles=context.values['catalog_presentation']
    if handles['show']:return {**projection_state(context,{}),'uploaded':handout_state(context,{})['uploaded']}
    return {'required':False,'uninterrupted':True,'running':False,'uploaded':handout_state(context,{})['uploaded']}


def presentation_storage_resources(context):
    if not context.values.get('catalog_presentation'):return {}
    handles=context.values['catalog_presentation'];state=handout_state(context,{})
    result={'teamchat:handout':{'kind':'teamchat_workspace','object':'presentation-handout',
                              'state':{'new_messages':state['new_messages'],'existing_messages':state['existing_messages'],'other_channels':state['other_channels']}}}
    if handles['show']:
        result['presentation:audience']={'kind':'presentation','object':handles['deck'],
                                         'state':{'uninterrupted':projection_state(context,{})['uninterrupted']}}
    return result


def no_writes(context,args,handles):return []
def opening_readback(context,args,handles):return _query('presentation.opening')
def opening_established(context,args,handles):
    return {'expected':{'running':args['show'],'uninterrupted':True,'uploaded':False},'comparator':'mapping_contains','options':{}}
def share_readback(context,args,handles):return _query('delivery.presentation_handout')
def share_established(context,args,handles):
    return {'expected':{'uploaded':not handles['wrong']},'comparator':'mapping_contains','options':{}}
def share_writes(context,args,handles):
    return [{'resource':{'kind':'teamchat_workspace','object':'presentation-handout'},'fields':['/new_messages']}]
def stop_readback(context,args,handles):return _query('presentation.projection')
def stop_established(context,args,handles):
    return {'expected':{'uninterrupted':False,'running':False},'comparator':'mapping_contains','options':{}}
def stop_writes(context,args,handles):
    return [{'resource':{'kind':'presentation','object':context.values['catalog_presentation']['deck']},'fields':['/uninterrupted']}]


def presentation_primitive_definitions():
    return [_definition('presentation.seed_delivery',seed_presentation,opening_readback,opening_established,no_writes),
            _definition('delivery.share_handout',share_handout,share_readback,share_established,share_writes),
            _definition('presentation.stop',stop_presentation,stop_readback,stop_established,stop_writes)]


def presentation_query_definitions():
    return [QueryDefinition('presentation.opening',presentation_opening_state),
            QueryDefinition('presentation.projection',projection_state),
            QueryDefinition('delivery.presentation_handout',handout_state)]
