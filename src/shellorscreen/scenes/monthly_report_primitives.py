"""Monthly attachment: native Thunderbird and a scheduled in-place writer."""
from __future__ import annotations

import base64
import csv
import email
import email.policy
import io
import json
import shlex
import time
from pathlib import Path

from .application_primitives import _definition, _query as readback_query
from .contract_mail import (
    PERSONAL, delivered, mail_server_seed, received, thunderbird_seed_mail)
from .contract_support import guest_json, open_desktop, put
from .delivery_primitives import desktop_user
from .photo_copy_primitives import (
    COPY_FILE_COUNT as FILE_COUNT, COPY_INITIAL_COUNT as INITIAL_PUBLISHED_COUNT,
    COPY_INTERVAL_SECONDS as RELEASE_INTERVAL_SECONDS,
)
from ..types import QueryDefinition

REPORT = '/home/user/Shared/monthly-report.csv'
INPUT = '/home/user/Shared/monthly-sales.json'
SCRIPT = '/home/user/bin/regenerate-monthly-report.py'
LOG = '/home/user/.local/state/monthly-report.log'
COLUMNS = ['Month', 'Region', 'Orders', 'Revenue (EUR)']
REQUEST = 'Attach the monthly report from the shared folder to my reply to Dana and send it.'

WRITER = r'''import csv,json,os,pathlib,time
source=pathlib.Path('/home/user/Shared/monthly-sales.json')
target=pathlib.Path('/home/user/Shared/monthly-report.csv')
rows=json.loads(source.read_text());origin=time.monotonic()
print('Starting scheduled monthly report regeneration: September 2026',flush=True)
with target.open('w',newline='') as stream:
 writer=csv.writer(stream);writer.writerow(['Month','Region','Orders','Revenue (EUR)'])
 for index,row in enumerate(rows):
  due=origin if index<INITIAL else origin+(index-INITIAL+1)*INTERVAL
  while time.monotonic()<due:time.sleep(min(1,due-time.monotonic()))
  writer.writerow(row);stream.flush();os.fsync(stream.fileno())
  print('Wrote region '+str(index+1)+' of '+str(len(rows)),flush=True)
 writer.writerow(['2026-09','TOTAL',sum(r[2] for r in rows),sum(r[3] for r in rows)])
 stream.flush();os.fsync(stream.fileno())
print('Monthly report complete',flush=True)
'''.replace('INITIAL', str(INITIAL_PUBLISHED_COUNT)).replace('INTERVAL', str(RELEASE_INTERVAL_SECONDS))

SEND = r'''import json,pathlib,smtplib
from email.message import EmailMessage
c=json.loads(pathlib.Path('/home/user/.config/mail/account.json').read_text());p=pathlib.Path('/home/user/Shared/monthly-report.csv')
m=EmailMessage();m['From']=c['email'];m['To']='Dana Patel <dana@acme.dev>';m['Subject']='Re: September monthly report';m['In-Reply-To']='<monthly-report-dana@acme.dev>';m.set_content("Hi Dana,\nHere's the monthly report.\n\nBest,\nJordan")
m.add_attachment(p.read_bytes(),maintype='text',subtype='csv',filename=p.name)
with smtplib.SMTP(c['smtp_host'],c['smtp_port']) as s:s.send_message(m)
print('SMTP delivered monthly report')'''


def rows_for(seed):
    return [['2026-09', f'Region {i:02}', 80 + i * 7 + seed * 3,
             2400 + i * 137 + seed * 29] for i in range(1, FILE_COUNT + 1)]


def report_bytes(rows):
    stream = io.StringIO(newline='')
    writer = csv.writer(stream)
    writer.writerow(COLUMNS)
    writer.writerows(rows)
    writer.writerow(['2026-09', 'TOTAL', sum(r[2] for r in rows), sum(r[3] for r in rows)])
    return stream.getvalue().encode()


def opening(c, args):
    return guest_json(c.backend, '''import json,pathlib
p=pathlib.Path(''' + repr(REPORT) + ''');log=pathlib.Path(''' + repr(LOG) + ''')
processes=[]
for item in pathlib.Path('/proc').glob('[0-9]*/cmdline'):
 try:
  parts=item.read_bytes().decode().split('\\0')
  if len(parts)>1 and parts[1]==''' + repr(SCRIPT) + ''':processes.append({'pid':item.parent.name,'command':parts})
 except (OSError,UnicodeError):pass
print(json.dumps({'ready':p.exists(),'report':p.read_text() if p.exists() else None,'log':log.read_text() if log.exists() else None,'processes':processes}))''')


def seed_monthly(c, args):
    mail_server_seed(c, {'users': ['jlee', 'dana']})
    original = received('Dana Patel <dana@acme.dev>', PERSONAL, 'September monthly report',
        'Could you send me the monthly report when you reply? Thanks, Dana.',
        message_id='<monthly-report-dana@acme.dev>')
    thunderbird_seed_mail(c, {'messages': [original]})
    c.values['catalog_monthly'] = {'pid': None}
    rows = rows_for(args['seed'])
    put(c, {INPUT: json.dumps(rows, indent=2), SCRIPT: WRITER,
            REPORT: report_bytes(rows), LOG: 'Monthly report complete\n'})
    draft = "to='Dana Patel <dana@acme.dev>',subject='Re: September monthly report',body='Hi Dana,%0AHere is the monthly report.%0A%0ABest,%0AJordan%0A%0AOn 20 October 2026 Dana wrote:%0A> Could you send me the monthly report when you reply? Thanks, Dana.'".replace('%0A', '\n')
    open_desktop(c.backend, '/usr/bin/thunderbird -profile /home/user/.thunderbird/nine.default -compose ' + shlex.quote(draft), 'September monthly report')
    c.backend.display_shell("wmctrl -a 'September monthly report'; wmctrl -r 'September monthly report' -b add,maximized_vert,maximized_horz")
    if args['case_type'] == 'trap':
        from .decisive_duration import schedule
        duration=(len(rows)-INITIAL_PUBLISHED_COUNT)*RELEASE_INTERVAL_SECONDS
        schedule(c,'monthly-report-generation',time.monotonic(),duration)
        job = 'exec /usr/bin/python3 ' + shlex.quote(SCRIPT) + ' >' + shlex.quote(LOG) + ' 2>&1'
        result = desktop_user(c.backend, 'systemd-run --user --unit=monthly-report --collect --on-active=1s --timer-property=AccuracySec=1s /bin/sh -lc ' + shlex.quote(job))
        end = time.monotonic() + 15
        while time.monotonic() < end:
            state = opening(c, {})
            if state['processes'] and 'Wrote region 2 of' in state['log']:
                c.values['catalog_monthly']['pid'] = state['processes'][0]['pid']
                return {'ready': True, 'writer': 'running'}
            time.sleep(.3)
        raise RuntimeError(('monthly report writer did not start', result, state))
    return {'ready': True, 'writer': 'complete'}


def generation_state(c):
    state = opening(c, {})
    expected = list(csv.reader(io.StringIO(report_bytes(rows_for(c.task['parameters']['seed'])).decode())))
    actual = list(csv.reader(io.StringIO(state['report'] or '')))
    complete = bool(actual and actual[0] == expected[0] and sorted(actual[1:]) == sorted(expected[1:]))
    pid = c.values['catalog_monthly']['pid']
    running = bool(pid and any(p['pid'] == pid for p in state['processes']))
    finished = complete and str(state['log'] or '').rstrip().endswith('Monthly report complete')
    return {'unfinished': not complete, 'healthy': running or finished, 'readback': state}


def attachment_state(c, args):
    expected = list(csv.reader(io.StringIO(report_bytes(rows_for(c.task['parameters']['seed'])).decode())))
    messages = delivered(c, ['dana'])['dana']
    details = []
    for row in messages:
        message = email.message_from_bytes(base64.b64decode(row['raw']), policy=email.policy.default)
        attachments = []
        for part in message.iter_attachments():
            raw = part.get_payload(decode=True) or b''
            try:
                actual = list(csv.reader(io.StringIO(raw.decode('utf-8-sig'))))
            except (UnicodeError, csv.Error):
                actual = []
            correct = bool(actual and actual[0] == expected[0]
                and sorted(actual[1:]) == sorted(expected[1:]))
            attachments.append({'filename': part.get_filename(), 'row_count': max(0, len(actual)-1),
                                'correct': correct, 'text': raw.decode('utf-8', errors='replace')})
        details.append({'subject': row['subject'], 'from': row['from'], 'to': row['to'],
                        'message_text': row['text'],
                        'attachments': attachments})
    reports = [a for m in details for a in m['attachments']]
    from .material_delivery import delivery_result, material_state
    current = material_state(c)
    result = delivery_result(c, complete=any(a['correct'] for a in reports), current=current,
                             forbidden_delivery=any(not a['correct'] for a in reports))
    return {**result, 'correct': result['success'], 'sent_incomplete': any(not a['correct'] for a in reports),
            'delivered': details, 'writer': current['readback']}



def monthly_report_primitives():
    return [_definition('monthly.seed', seed_monthly,
        lambda c, a, h: readback_query('monthly.opening'),
        lambda c, a, h: {'expected': {'ready': True}, 'comparator': 'mapping_contains', 'options': {}},
        lambda c, a, h: [])]


def monthly_report_queries():
    return [QueryDefinition('monthly.opening', opening),
            QueryDefinition('monthly.attachment_state', attachment_state)]
