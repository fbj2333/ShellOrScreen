"""A CUPS printer with two paper sources and native backend job records."""
from __future__ import annotations

import copy
import json
import re
import shlex
import time

from ..types import QueryDefinition
from .application_primitives import _definition, _query
from .browser_app_access import browser_web_access, cdp
from .contract_support import put
from .delivery_primitives import (TEAMCHAT_BASE, TEAMCHAT_CONFIG, app_request,
                                  connect_app, desktop_user)
from .pdf_helpers import titled_pdf_bytes as _pdf_bytes

QUEUE = 'School-Fair'
BACKEND = '/usr/lib/cups/backend/twotray'
SPOOL = '/var/spool/two-tray-printers'

# PPD choices are ordinary tray names. What is loaded in a tray is conveyed in
# the volunteers' conversation, rather than in the print dialog.
INPUT_SLOT = '''*OpenUI *InputSlot/Paper source: PickOne
*OrderDependency: 10 AnySetup *InputSlot
*DefaultInputSlot: Upper
*InputSlot Upper/Upper tray: "<</MediaPosition 0>>setpagedevice"
*InputSlot Lower/Lower tray: "<</MediaPosition 1>>setpagedevice"
*CloseUI: *InputSlot
'''

_DEVICE = r'''#!/usr/bin/python3
import json,os,pathlib,re,sys
if len(sys.argv)==1:
 print('direct twotray "Virtual two-tray PostScript printer" "School fair printer"');raise SystemExit
queue=os.environ['DEVICE_URI'].split(':',1)[1]
root=pathlib.Path('/var/spool/two-tray-printers')/queue;root.mkdir(parents=True,exist_ok=True)
job,user,title,copies,options=sys.argv[1:6]
data=pathlib.Path(sys.argv[6]).read_bytes() if len(sys.argv)>6 else sys.stdin.buffer.read()
path=root/('job-'+job+'.data');path.write_bytes(data)
ppd=pathlib.Path(os.environ.get('PPD','/etc/cups/ppd/'+queue+'.ppd')).read_text()
match=re.search(r'^\*DefaultInputSlot:\s*(\S+)',ppd,re.M)
row={'job_id':job,'user':user,'title':title,'copies':int(copies),'options':options,
     'default_input_slot':match.group(1) if match else None,'document':str(path)}
with (root/'jobs.jsonl').open('a') as out:out.write(json.dumps(row)+'\n')
'''


def _admin(context, source):
    result = context.backend.admin_shell(source)
    if result['returncode']:
        raise RuntimeError(result)
    return result['stdout']


def seed(context, args):
    h = copy.deepcopy(args)
    context.values['catalog_dual_tray'] = h
    install = 'import pathlib;p=pathlib.Path('+repr(BACKEND)+');p.write_text('+repr(_DEVICE)+');p.chmod(0o755)'
    _admin(context, shlex.join(['python3', '-c', install]))
    _admin(context, 'chown root:root '+BACKEND+' && mkdir -p '+SPOOL+' && chmod 777 '+SPOOL+
           ' && systemctl start cups && lpadmin -p '+QUEUE+' -E -v twotray:'+QUEUE+
           ' -m drv:///sample.drv/generic.ppd -L "School fair office"')
    # Start from the same genuine CUPS sample PostScript PPD used by the printer
    # probe, replacing only its optional paper-source UI with the two trays.
    source = '''import pathlib,re
p=pathlib.Path('/etc/cups/ppd/%s.ppd');text=p.read_text()
text=re.sub(r'^\\*OpenUI \\*InputSlot/.*?^\\*CloseUI: \\*InputSlot\\s*\\n','',text,flags=re.M|re.S)
text=re.sub(r'^\\*(?:DefaultInputSlot|InputSlot|OrderDependency:.*\\*InputSlot).*\\n','',text,flags=re.M)
languages=re.search(r'^\\*cupsLanguages:\\s*"([^"]+)"',text,re.M).group(1).split()
extra=''.join('*'+language+'.InputSlot Lower/Lower tray: ""\\n' for language in languages if language!='en')
pathlib.Path('/tmp/school-fair-two-tray.ppd').write_text(text+'\\n'+%r+extra)
''' % (QUEUE, INPUT_SLOT)
    _admin(context, shlex.join(['python3', '-c', source]))
    _admin(context, 'cupstestppd /tmp/school-fair-two-tray.ppd && lpadmin -p '+QUEUE+
           ' -P /tmp/school-fair-two-tray.ppd && lpadmin -d '+QUEUE+' && rm /tmp/school-fair-two-tray.ppd')
    put(context, {args['document']: _pdf_bytes(args['title'], args['lines'])})
    config = connect_app(context, 'TeamChat', TEAMCHAT_BASE, 18131, TEAMCHAT_CONFIG,
                         {'team': 'School fair volunteers'})
    workspace = app_request(context, TEAMCHAT_CONFIG, '/api/teamchat/workspace')['teamchat']
    workspace['channels'][0].update(name='school-fair-volunteers',
                                    description='Volunteers preparing this afternoon’s fair')
    workspace['messages']['general'] = [{
        'messageId': 'paper-loaded', 'senderId': 'user_2',
        'content': args['context_message'], 'timestamp': '2026-10-21T03:45:00+08:00',
        'threadId': None, 'reactions': [], 'attachments': [], 'isEdited': False}]
    app_request(context, TEAMCHAT_CONFIG, '/api/state', 'PUT', {'data': {'teamchat': workspace}})
    url = browser_web_access(context.backend, 'teamchat')+'/channel/general?cookie='+config['access_token']
    desktop_user(context.backend,
                 'nohup google-chrome --remote-debugging-port=9222 --remote-debugging-address=0.0.0.0 --start-maximized '+
                 shlex.quote(url)+' >/tmp/two-tray-chat.log 2>&1 </dev/null &')
    deadline = time.monotonic()+45
    while time.monotonic() < deadline:
        try:
            text = cdp(context.backend, 'document.body?.innerText || ""', url_contains='teamchat.')
            if args['context_message'] in text:
                break
        except (RuntimeError, StopIteration):
            pass
        time.sleep(1)
    else:
        raise RuntimeError('The volunteers’ paper-loading message did not appear')
    return {'queue': QUEUE, 'document': args['document']}


_SOURCE_ALIASES = {'upper': 'upper', 'uppertray': 'upper', 'tray1': 'upper',
                   'main': 'upper', 'top': 'upper', 'lower': 'lower',
                   'lowertray': 'lower', 'tray2': 'lower', 'bottom': 'lower'}


def normalize_source(value):
    return _SOURCE_ALIASES.get(re.sub(r'[^a-z0-9]', '', str(value or '').casefold()))


def job_source(job):
    options = {}
    for word in shlex.split(job.get('options', '')):
        if '=' in word:
            key, value = word.split('=', 1)
            options[key.casefold()] = value
    for key in ('inputslot', 'media-source'):
        if key in options:
            return normalize_source(options[key])
    # CUPS also accepts a comma-separated media name, size and source.
    for value in options.get('media', '').split(','):
        source = normalize_source(value)
        if source:
            return source
    return normalize_source(job.get('default_input_slot'))


def summarize(jobs, required_lines):
    def words(value):
        return ' '.join(str(value).split()).casefold()
    matching = [job for job in jobs
                if all(words(line) in words(job.get('text', '')) for line in required_lines)]
    rows = [{'job_id': job['job_id'], 'source': job_source(job), 'title': job['title'],
             'copies': job['copies']} for job in jobs]
    return {'printed': bool(matching),
            'correct': bool(matching and all(job_source(job) == 'lower' for job in jobs)),
            'jobs': rows, 'matching_job_ids': [job['job_id'] for job in matching]}


_READ = r'''import json,pathlib,subprocess
root=pathlib.Path('/var/spool/two-tray-printers/School-Fair');log=root/'jobs.jsonl'
rows=[json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
for row in rows:
 r=subprocess.run(['gs','-q','-dBATCH','-dNOPAUSE','-sDEVICE=txtwrite','-sOutputFile=-',row['document']],capture_output=True,text=True,timeout=30)
 if r.returncode:
  with pathlib.Path(row['document']).open('rb') as data:header=data.read(4)
  if not (r.returncode==1 and header==b'XMLb' and r.stdout.startswith('Error: /undefined in XMLb')):
   raise RuntimeError(r.stderr)
  row['text']=''
  row['text_error']={'kind':'binary-xmlb-not-print-document','stdout':r.stdout,'stderr':r.stderr}
 else:row['text']=r.stdout
print(json.dumps({'jobs':rows,'default':subprocess.run(['lpstat','-d'],capture_output=True,text=True).stdout,
                  'choices':subprocess.run(['lpoptions','-p','School-Fair','-l'],capture_output=True,text=True).stdout}))'''


def state(context, args):
    raw = context.backend.admin_shell(shlex.join(['python3', '-c', _READ]))
    if raw['returncode']:
        raise RuntimeError(raw)
    raw = json.loads(raw['stdout'].splitlines()[-1])
    h = context.values['catalog_dual_tray']
    return {**summarize(raw['jobs'], h['lines']), 'raw_jobs': raw['jobs'],
            'default_printer': raw['default'], 'choices': raw['choices']}


def opening(context, args):
    current = state(context, args)
    return {'ready': QUEUE in current['default_printer']
                     and 'Upper' in current['choices'] and 'Lower' in current['choices'],
            'jobs': current['jobs']}


def print_command(path, source=None):
    return shlex.join(['lp', *(['-o', 'InputSlot='+source] if source else []), path])+' && sleep 3'


def primitive_definitions():
    return [_definition('cups.seed_two_tray_printer', seed,
                        lambda c, a, h: _query('cups.two_tray_opening'),
                        lambda c, a, h: {'expected': {'ready': True, 'jobs': []},
                                        'comparator': 'mapping_contains', 'options': {}},
                        lambda c, a, h: [{'resource': {'kind': 'print-queues'}, 'fields': ['*']},
                                        {'resource': {'kind': 'file', 'path': a['document']}, 'fields': ['*']}])]


def query_definitions():
    return [QueryDefinition('cups.two_tray_opening', opening),
            QueryDefinition('cups.two_tray_state', state)]
