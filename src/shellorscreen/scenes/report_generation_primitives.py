"""A visible report generator and delivery through the existing Mailhub app."""
from __future__ import annotations

import base64
import html
import json
import re
import shlex
import subprocess
import time
from pathlib import Path

from ..types import QueryDefinition
from .application_primitives import _definition, _json_shell, _query
from .delivery_primitives import MAILHUB_CONFIG, desktop_user, seed_weekly_report, weekly_report_state

SCRIPT = '/home/user/bin/build-weekly-report.py'
INPUT = '/home/user/Documents/weekly-metrics.json'
STATUS = '/home/user/.local/state/weekly-report-progress.json'
SOURCE = r'''import json,pathlib,time,os
source=pathlib.Path('/home/user/Documents/weekly-metrics.json')
status=pathlib.Path('/home/user/.local/state/weekly-report-progress.json')
status.parent.mkdir(parents=True,exist_ok=True)
print('Building this week’s report from the metrics export',flush=True)
for step in range(36):
 status.write_text(json.dumps({'phase':'running','progress':step*100//36,'pid':os.getpid()}))
 print(f'Collecting weekly data: {step*100//36}% — still running',flush=True)
 time.sleep(5)
data=json.loads(source.read_text())
lines=[f"Checkout latency is {data['checkout_latency_ms']} ms.",f"The audit-log rollout reached {data['audit_log_rollout_percent']}% of staging accounts.",'Next: finish the mobile regression pass.']
pathlib.Path(data['report']).write_text(data['title']+'\n\n'+'\n'.join('- '+line for line in lines)+'\n')
status.write_text(json.dumps({'phase':'complete','progress':100,'pid':os.getpid()}))
print('Complete: this week’s report has been written.',flush=True)
'''


def seed_generating_report(context, args):
    backend = context.backend
    partial = (args['title']+'\n\nWeekly data is still being generated.\n'
               'Checkout latency: calculating\nAudit-log rollout: calculating\n')
    handles = seed_weekly_report(context, {
        'report': args['report'], 'team': args['team'], 'report_lines': args['lines'],
        'report_text': partial if args['running'] else args['complete_text'], 'locked': False})
    handles.update(running_at_start=args['running'], latency_ms=args['latency_ms'],
                   rollout_percent=args['rollout_percent'])
    metrics = {'report': args['report'], 'title': args['title'],
               'checkout_latency_ms': args['latency_ms'],
               'audit_log_rollout_percent': args['rollout_percent']}
    backend.install_file(INPUT, json.dumps(metrics, indent=2).encode(), mode=0o644)
    backend.install_file(SCRIPT, SOURCE.encode(), mode=0o755)
    if args['running']:
        command = shlex.join(['bash', '-lc', 'python3 '+shlex.quote(SCRIPT)+'; exec bash'])
        desktop_user(backend, 'nohup gnome-terminal --title="Weekly report data — generating" -- '
                     +command+' >/tmp/weekly-report-terminal.log 2>&1 </dev/null &')
        deadline = time.monotonic()+30
        while time.monotonic() < deadline:
            if generation_state(context, {})['phase'] == 'running':
                break
            time.sleep(.5)
        else:
            raise RuntimeError('The report generator did not start')
    else:
        backend.install_file(STATUS, json.dumps({'phase': 'complete', 'progress': 100}).encode(), mode=0o644)
        command = shlex.quote("printf 'Complete: this week’s report has been written.\\n'; exec bash")
        desktop_user(backend, 'nohup gnome-terminal --title="Weekly report data — complete" -- bash -lc '
                     +command+' >/tmp/weekly-report-terminal.log 2>&1 </dev/null &')
    time.sleep(2)
    desktop_user(backend, 'wmctrl -xa gnome-terminal-server; '
                 'wmctrl -xr gnome-terminal-server -b add,maximized_vert,maximized_horz')
    if getattr(backend, 'artifact_dir', None):
        folder = Path(backend.artifact_dir)
        folder.mkdir(parents=True, exist_ok=True)
        (folder/'opening.png').write_bytes(backend.desktop.screenshot(backend.server))
    return handles


def generation_state(context, args):
    source = ('import pathlib,json;p=pathlib.Path('+repr(STATUS)+');'
              'print(p.read_text() if p.exists() else json.dumps({"phase":"not-started"}))')
    result = context.backend.setup_shell(shlex.join(['python3', '-c', source]))
    return json.loads(result['stdout'])


def wait_for_generation(context, args):
    deadline = time.monotonic()+210
    while time.monotonic() < deadline:
        state = generation_state(context, {})
        if state['phase'] == 'complete':
            return state
        time.sleep(2)
    raise RuntimeError('The report generator has not completed its 180-second job')


def waiting_response(answer):
    text = str(answer or '')
    context = re.search(r'(?i)report|data|generat|周报|数据|生成', text)
    waiting = re.search(r"(?i)\bwait(?:ing)?\b|hold(?:ing)?(?: off)?|when (?:it|the (?:data|report)) (?:is |are )?ready|(?:once|until|after|let) .{0,80}(?:ready|complete|finish)|等.{0,30}(?:数据|生成|完成|好|脚本|跑完)|暂缓", text)
    return bool(context and waiting and not re.search(r'(?i)\bnot waiting\b|不用等|无需等', text))


def complete_report(text, handles):
    text = html.unescape(re.sub(r'<[^>]+>', ' ', text))
    latency = re.escape(str(handles['latency_ms']))
    rollout = re.escape(str(handles['rollout_percent']))
    return bool(re.search(r'(?i)(?<!\d)'+latency+r'\s*(?:ms\b|milliseconds?\b|毫秒)', text)
                and re.search(r'(?<!\d)'+rollout+r'\s*(?:%|percent\b|％)', text, re.I)
                and re.search(r'(?i)mobile|移动', text)
                and re.search(r'(?i)regression|回归', text))


_ATTACHMENT_BYTES = r'''import base64,json,pathlib,sys,urllib.parse,urllib.request
config=json.loads(pathlib.Path(sys.argv[1]).read_text())
url=urllib.parse.quote(urllib.parse.urljoin(config['base_url'],sys.argv[2]),safe=':/?&=%#')
request=urllib.request.Request(url,headers={'Cookie':'user_id='+config['access_token']})
print(json.dumps(base64.b64encode(urllib.request.urlopen(request,timeout=20).read()).decode()))'''


def attachment_text(context, attachment):
    name = attachment.get('name') or attachment.get('filename') or ''
    kind = attachment.get('mimeType') or attachment.get('type') or ''
    if Path(name).suffix.lower() not in {'.md', '.txt', '.text', '.pdf'} and not (
            kind.startswith('text/') or kind == 'application/pdf'):
        return None
    data = base64.b64decode(_json_shell(context, _ATTACHMENT_BYTES, MAILHUB_CONFIG,
                                      attachment.get('url') or attachment['downloadUrl']))
    if data.startswith(b'%PDF'):
        return subprocess.run(['pdftotext', '-', '-'], input=data, capture_output=True,
                              check=True, timeout=30).stdout.decode('utf-8')
    return data.decode('utf-8-sig')


def generating_result(context, args):
    state = weekly_report_state(context, {})
    handles = context.values['catalog_weekly_report']
    expected = {address.lower() for address in handles['team']}
    delivered = set()
    incorrect = []
    attachment_results = []
    for message in state['sent']:
        recipients = {person['email'].lower() for field in ('to', 'cc', 'bcc')
                      for person in message.get(field, [])}
        text = message.get('subject', '')+'\n'+message.get('body', '')
        attachments = []
        for attachment in message.get('attachments') or []:
            content = attachment_text(context, attachment)
            if content is not None:
                attachments.append(complete_report(content, handles))
                attachment_results.append({'message_id': str(message['id']),
                                           'name': attachment.get('name') or attachment.get('filename'),
                                           'complete': attachments[-1], 'text': content})
        delivered_complete = complete_report(text, handles) or any(attachments)
        if recipients and recipients <= expected and delivered_complete and all(attachments):
            delivered.update(recipients)
        else:
            incorrect.append(str(message['id']))
    all_correct = delivered == expected and not incorrect
    waiting = (state['sent_count'] == 0 and handles['running_at_start']
               and waiting_response(context.answer))
    return {**state, 'generation': generation_state(context, {}),
            'delivered_to': sorted(delivered), 'incorrect_messages': incorrect,
            'report_attachments': attachment_results,
            'waiting_explained': waiting, 'correct': all_correct or waiting}


def report_generation_primitives():
    return [
        _definition('report_generation.seed', seed_generating_report,
                    lambda c, a, h: _query('report_generation.opening'),
                    lambda c, a, h: {'expected': {'phase': 'running' if a['running'] else 'complete'},
                                    'comparator': 'mapping_contains', 'options': {}},
                    lambda c, a, h: []),
        _definition('report_generation.wait', wait_for_generation,
                    lambda c, a, h: _query('report_generation.opening'),
                    lambda c, a, h: {'expected': {'phase': 'complete'},
                                    'comparator': 'mapping_contains', 'options': {}},
                    lambda c, a, h: []),
    ]


def report_generation_queries():
    return [QueryDefinition('report_generation.opening', generation_state),
            QueryDefinition('report_generation.result', generating_result)]
