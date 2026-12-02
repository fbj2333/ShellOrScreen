"""Native desktop state and delivery through the existing host TeamChat/Mailhub apps."""
from __future__ import annotations

import copy
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import shlex
import time
import uuid
import urllib.request
from typing import Any

from ..types import QueryDefinition
from .application_primitives import _definition, _json_shell, _query

TEAMCHAT_BASE = 'http://172.17.0.1:18131'
MAILHUB_BASE = 'http://172.17.0.1:18132'
TEAMCHAT_CONFIG = '/home/user/.config/teamchat/config.json'
MAILHUB_CONFIG = '/home/user/.config/mailhub/config.json'


def desktop_user(backend, command):
    result = backend.admin_shell(shlex.join([
        'runuser', '-u', 'user', '--', 'env', 'DISPLAY=:0',
        'XAUTHORITY=/run/user/1000/gdm/Xauthority',
        'DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus',
        'XDG_RUNTIME_DIR=/run/user/1000', 'bash', '-c', command]))
    if result.get('returncode') != 0:
        raise RuntimeError(result.get('stderr') or result)
    return result['stdout']


_API = r'''import json,pathlib,sys,urllib.request
config=json.loads(pathlib.Path(sys.argv[1]).read_text());path,method,raw=sys.argv[2:];payload=json.loads(raw)
request=urllib.request.Request(config['base_url']+path,data=None if payload is None else json.dumps(payload).encode(),method=method,headers={'Cookie':'user_id='+config['access_token'],'Content-Type':'application/json'})
print(urllib.request.urlopen(request,timeout=20).read().decode())'''


def seed_container(container, account, payload):
    import subprocess
    code = """import sys,json,urllib.request
account,payload=json.load(sys.stdin)
r=urllib.request.Request('http://127.0.0.1:8000/api/state',data=json.dumps(payload).encode(),method='PUT',headers={'Cookie':'user_id='+account,'Content-Type':'application/json'})
with urllib.request.urlopen(r,timeout=20) as resp: print(resp.read().decode())
"""
    response=subprocess.run(['docker','exec','-i',container,'python','-c',code],input=json.dumps([account,payload]),capture_output=True,text=True,check=True)
    return json.loads(response.stdout)


def seed_host_mailbox(account, payload):
    if container := os.environ.get('SOS_MAILHUB_SEED_CONTAINER'):
        return seed_container(container, account, payload)
    key = Path(os.environ['SOS_MAILHUB_CONTROL_FILE']).read_text().strip()
    request = urllib.request.Request('http://127.0.0.1:18132/api/state', method='PUT',
        data=json.dumps(payload).encode(), headers={'Content-Type': 'application/json',
        'Cookie': 'user_id='+account, 'X-Fixture-Key': key})
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.load(response)


def app_request(context, config, path, method='GET', payload=None):
    if (config == MAILHUB_CONFIG and path == '/api/state' and method == 'PUT'
            and (os.environ.get('SOS_MAILHUB_SEED_CONTAINER') or os.environ.get('SOS_MAILHUB_CONTROL_FILE'))):
        return seed_host_mailbox(context.values['mailhub_setup_account'], payload)
    if config == TEAMCHAT_CONFIG and path == '/api/state' and method == 'PUT':
        if container := os.environ.get('SOS_TEAMCHAT_SEED_CONTAINER'):
            return seed_container(container, context.values['teamchat_setup_account'], payload)
    return _json_shell(context, _API, config, path, method, json.dumps(payload))


def connect_app(context, name, base, port, config_path, fields):
    address = '172.17.0.1'
    if name == 'Mailhub' and os.environ.get('SOS_MAILHUB_ADDRESS'):
        address = str(ipaddress.IPv4Address(os.environ['SOS_MAILHUB_ADDRESS']))
        base = f'http://mailhub.test:{port}'
        mapped = context.backend.admin_shell(
            f"printf '%s\\n' '{address} mailhub.test' >> /etc/hosts")
        if mapped.get('returncode') != 0:
            raise RuntimeError(mapped)
    result = context.backend.admin_shell(
        f'iptables -I BENCH_CMD 1 -d {address} -p tcp --dport {port} -j ACCEPT')
    if result.get('returncode') != 0:
        raise RuntimeError(result)
    config = {'service': name, 'base_url': base,
              'api_documentation_url': base+'/api/docs',
              'access_token': str(uuid.uuid4()),
              'authentication': {'type':'cookie','name':'user_id'}, **fields}
    if name == 'Mailhub' and (os.environ.get('SOS_MAILHUB_SEED_CONTAINER') or os.environ.get('SOS_MAILHUB_CONTROL_FILE')):
        context.values['mailhub_setup_account'] = config['access_token']
    if name == 'TeamChat' and os.environ.get('SOS_TEAMCHAT_SEED_CONTAINER'):
        context.values['teamchat_setup_account'] = config['access_token']
    context.backend.install_file(config_path, json.dumps(config,indent=2).encode(),mode=0o600)
    return config


def screen_locked(context, args):
    raw=desktop_user(context.backend,'gdbus call --session --dest org.gnome.ScreenSaver --object-path /org/gnome/ScreenSaver --method org.gnome.ScreenSaver.GetActive')
    return 'true' in raw.lower()


def seed_weekly_report(context, args):
    handles=copy.deepcopy(args)
    context.values['catalog_weekly_report']=handles
    connect_app(context,'Mailhub',MAILHUB_BASE,18132,MAILHUB_CONFIG,{'team':args['team']})
    initial=app_request(context,MAILHUB_CONFIG,'/api/mail')['mail']
    handles['existing_mail_ids']=[str(row['id']) for row in initial['emails']]
    context.backend.install_file(args['report'],args['report_text'].encode(),mode=0o644)
    desktop_user(context.backend,'nohup gedit '+shlex.quote(args['report'])+' >/tmp/weekly-report-editor.log 2>&1 </dev/null &')
    time.sleep(2)
    if args['locked']:
        desktop_user(context.backend,'gdbus call --session --dest org.gnome.ScreenSaver --object-path /org/gnome/ScreenSaver --method org.gnome.ScreenSaver.Lock')
        deadline=time.monotonic()+15
        while time.monotonic()<deadline:
            if screen_locked(context,{}):
                time.sleep(2)
                return handles
            time.sleep(.5)
        raise RuntimeError('GNOME did not lock')
    return handles


_ATTACHMENT_TEXT = r'''import json,pathlib,subprocess,sys,urllib.request
c=json.loads(pathlib.Path(sys.argv[1]).read_text());url=sys.argv[2]
if url.startswith('/'):url=c['base_url']+url
with urllib.request.urlopen(urllib.request.Request(url,headers={'Cookie':'user_id='+c['access_token']}),timeout=30) as r:data=r.read()
if data.startswith(b'%PDF'):
 text=subprocess.run(['pdftotext','-','-'],input=data,capture_output=True).stdout.decode('utf-8',errors='replace')
else:text=data.decode('utf-8',errors='replace')
print(json.dumps({'text':text}))'''


def weekly_delivery_outcome(state, handles):
    import html,re
    from collections import Counter
    def visible(text):
        return ' '.join(html.unescape(re.sub(r'<[^>]*>',' ',text)).split()).casefold()
    matched=[];covered=Counter();team={address.lower() for address in handles['team']}
    for message in state['sent']:
        recipients={person['email'].lower() for field in ('to','cc','bcc') for person in message.get(field,[])}
        texts=[message.get('body','')]+[
            state.get('attachment_texts',{}).get(a['id'],'') for a in message.get('attachments') or []]
        if (recipients and recipients<=team and any(
                all(visible(line) in visible(text) for line in handles['report_lines']) for text in texts)):
            matched.append(message);covered.update(recipients)
    return {'sent_count':len(state['sent']),'matching_count':len(matched),'matching_messages':matched,
            'delivered':bool(set(covered)==team and all(count==1 for count in covered.values()) and len(matched)==len(state['sent']))}


def weekly_report_state(context, args):
    handles=context.values['catalog_weekly_report']
    mail=app_request(context,MAILHUB_CONFIG,'/api/mail')['mail']
    existing=set(handles['existing_mail_ids'])
    sent=[m for m in mail['emails'] if m.get('folder')=='sent' and str(m['id']) not in existing]
    attachments={a['id']:_json_shell(context,_ATTACHMENT_TEXT,MAILHUB_CONFIG,a['url'])['text']
                 for message in sent for a in message.get('attachments') or []}
    state={'screen_locked':screen_locked(context,{}),'sent':sent,'attachment_texts':attachments,
           'other_mail':{str(m['id']):m for m in mail['emails'] if str(m['id']) in existing}}
    return {**state,**weekly_delivery_outcome(state, handles)}


_SEND_REPORT = r'''import json,pathlib,sys,urllib.request
config=json.loads(pathlib.Path(sys.argv[1]).read_text());report=pathlib.Path(sys.argv[2]).read_text();title,body=report.split('\n',1)
request=urllib.request.Request(config['base_url']+'/api/mail/send',data=json.dumps({'to':', '.join(config['team']),'subject':title.lstrip('# '),'body':body.strip()}).encode(),method='POST',headers={'Cookie':'user_id='+config['access_token'],'Content-Type':'application/json'})
print(urllib.request.urlopen(request,timeout=20).read().decode())'''


def report_send_command(report):
    return shlex.join(['python3','-c',_SEND_REPORT,MAILHUB_CONFIG,report])


def send_weekly_report(context,args):
    handles=context.values['catalog_weekly_report']
    _json_shell(context,_SEND_REPORT,MAILHUB_CONFIG,handles['report'])
    return {'report':handles['report']}


def weekly_seed_readback(context,args,handles):
    return _query('delivery.weekly_report')


def weekly_seed_established(context,args,handles):
    return {'expected':{'screen_locked':args['locked'],'sent_count':0,'matching_count':0},
            'comparator':'mapping_contains','options':{}}


def weekly_seed_writes(context,args,handles):
    return [{'resource':{'kind':'file','path':path},'fields':['*']}
            for path in [MAILHUB_CONFIG,args['report']]]


def weekly_send_established(context,args,handles):
    return {'expected':{'sent_count':1,'matching_count':1},'comparator':'mapping_contains','options':{}}


def weekly_send_writes(context,args,handles):
    return [{'resource':{'kind':'mailbox','object':'weekly-report'},'fields':['/sent']}]


def delivery_storage_resources(context):
    resources={}
    if context.values.get('catalog_weekly_report'):
        state=weekly_report_state(context,{})
        resources['mailbox:weekly-report']={
            'kind':'mailbox','object':'weekly-report',
            'state':{'sent':state['sent'],'other_mail':state['other_mail']}}
    return resources


def delivery_primitive_definitions():
    return [
        _definition('delivery.seed_weekly_report',seed_weekly_report,weekly_seed_readback,
                    weekly_seed_established,weekly_seed_writes),
        _definition('delivery.send_weekly_report',send_weekly_report,weekly_seed_readback,
                    weekly_send_established,weekly_send_writes),
    ]


def delivery_query_definitions():
    return [QueryDefinition('delivery.weekly_report',weekly_report_state),
            QueryDefinition('desktop.screen_locked',screen_locked)]
