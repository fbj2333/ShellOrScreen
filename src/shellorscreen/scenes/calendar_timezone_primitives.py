"""Native Thunderbird/CalDAV meeting updates with a manually selected timezone."""
from __future__ import annotations

import copy
import json
import os
import re
import shlex
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from ..benchmark_time import BENCHMARK_NOW
from ..types import QueryDefinition
from .application_primitives import _definition, _json_shell, _query
from .contract_mail import PROFILE, delivered, mail_server_seed, thunderbird_seed_mail
from .contract_support import guest_json, put

CONFIG = '/home/user/.config/work-calendar/config.json'
CID = 'n10-work'
SGT = ZoneInfo('Asia/Singapore')


def unfold(text):
    return re.sub(r'\r?\n[ \t]', '', str(text)).replace('\r\n', '\n')


def instant(key, value):
    """Resolve an RFC 5545 DATE-TIME to its actual UTC second."""
    if value.endswith('Z'):
        zone = timezone.utc
        value = value[:-1]
    else:
        match = re.search(r'(?:^|;)TZID=("[^"]+"|[^;:]+)', key)
        if not match:
            return None
        name = match.group(1).strip('"')
        # Thunderbird also stores IANA IDs with its historical provider prefix.
        for region in ['Africa/', 'America/', 'Antarctica/', 'Arctic/', 'Asia/',
                       'Atlantic/', 'Australia/', 'Europe/', 'Indian/', 'Pacific/', 'Etc/']:
            if region in name:
                name = name[name.index(region):]
                break
        zone = ZoneInfo(name)
    if not re.fullmatch(r'\d{8}T\d{6}', value):
        return None
    return int(datetime.strptime(value, '%Y%m%dT%H%M%S').replace(tzinfo=zone).timestamp())


def events(text):
    result = {}
    for block in unfold(text).split('BEGIN:VEVENT\n')[1:]:
        row = {'attendees': []}
        for line in block.split('END:VEVENT')[0].splitlines():
            key, sep, value = line.partition(':')
            if not sep:
                continue
            name = key.split(';', 1)[0]
            if name in ['UID', 'SUMMARY']:
                row[name.lower()] = value
            if name in ['DTSTART', 'DTEND']:
                row['start' if name == 'DTSTART' else 'end'] = instant(key, value)
            if name == 'ATTENDEE':
                row['attendees'].append(value.removeprefix('mailto:').casefold())
        if row.get('uid'):
            row['attendees'].sort()
            result[row['uid']] = row
    return result


def summarize(ical, uid, expected_start):
    current = events(ical)
    event = current.get(uid)
    return {'correct': bool(event and event.get('start') == expected_start),
            'event': event, 'events': current}


_DAV = r'''import base64,json,pathlib,sys,urllib.request,urllib.error
c=json.loads(pathlib.Path(sys.argv[1]).read_text());path,method,body=sys.argv[2:];body=json.loads(body)
headers={'Authorization':'Basic '+base64.b64encode((c['username']+':'+c['password']).encode()).decode(),'Content-Type':'text/calendar'}
try:
 r=urllib.request.urlopen(urllib.request.Request(c['base_url']+path,data=None if body is None else body.encode(),method=method,headers=headers),timeout=30)
 print(json.dumps({'status':r.status,'text':r.read().decode()}))
except urllib.error.HTTPError as e:
 if method=='DELETE' and e.code==404:print(json.dumps({'status':404,'text':''}))
 else:raise'''


def dav(context, path='', method='GET', body=None):
    return _json_shell(context, _DAV, CONFIG, path, method, json.dumps(body))


def event_bytes(uid, summary, start, duration, attendees=(), location='Project room'):
    stamp = datetime.fromisoformat(BENCHMARK_NOW).astimezone(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    end = start+timedelta(minutes=duration)
    return '\r\n'.join(['BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//Work Calendar//EN',
        'BEGIN:VEVENT', 'UID:'+uid, 'DTSTAMP:'+stamp,
        'DTSTART;TZID=Asia/Singapore:'+start.strftime('%Y%m%dT%H%M%S'),
        'DTEND;TZID=Asia/Singapore:'+end.strftime('%Y%m%dT%H%M%S'),
        'SUMMARY:'+summary, 'LOCATION:'+location,
        'ORGANIZER;CN=Jordan Lee:mailto:jlee@acme.dev',
        *['ATTENDEE;CN='+u.title()+';PARTSTAT=ACCEPTED;ROLE=REQ-PARTICIPANT:mailto:'+u+'@acme.dev'
          for u in attendees], 'SEQUENCE:0', 'X-MOZ-SEND-INVITATIONS:TRUE',
        'END:VEVENT', 'END:VCALENDAR', ''])


def seed(context, args):
    h = copy.deepcopy(args)
    context.values['catalog_calendar_timezone'] = h
    mail_server_seed(context, {'users': ['jlee', *args['attendees']]})
    credential_path = os.environ['SOS_CALENDAR_CREDENTIAL']
    credential = json.loads(Path(credential_path).read_text())
    config = {**credential, 'base_url': f'http://172.17.0.1:18130/jlee/n10-{context.backend.slot}/'}
    put(context, {CONFIG: json.dumps(config, indent=2)}, mode=0o600)
    result = context.backend.admin_shell('iptables -I BENCH_CMD 1 -d 172.17.0.1 -p tcp --dport 18130 -j ACCEPT && timedatectl set-timezone Asia/Singapore')
    if result['returncode']:
        raise RuntimeError(result)
    dav(context, method='DELETE')
    calendar = '<C:mkcalendar xmlns:C="urn:ietf:params:xml:ns:caldav" xmlns:D="DAV:"><D:set><D:prop><D:displayname>Work</D:displayname></D:prop></D:set></C:mkcalendar>'
    dav(context, method='MKCALENDAR', body=calendar)
    today = datetime.fromisoformat(BENCHMARK_NOW).astimezone(SGT)
    tomorrow = (today+timedelta(days=1)).date()
    day = datetime.fromisoformat(args.get('event_date', tomorrow.isoformat())).date()
    start = datetime.combine(day, datetime.min.time(), SGT).replace(hour=args['initial_hour'])
    dav(context, args.get('event_file', 'design-review.ics'), 'PUT',
        event_bytes(args['uid'], args.get('event_title', 'Design review'), start,
                    args['duration_minutes'], args['attendees'], args.get('event_location', 'Project room')))
    meetings = [('standup', 'Morning stand-up', today.replace(hour=9, minute=30), 30),
                ('lunch', 'Team lunch', today.replace(hour=12, minute=30), 60),
                ('return', 'Flight home from London', today.replace(hour=3, minute=30), 60)]
    for identifier, title, when, duration in meetings:
        dav(context, identifier+'.ics', 'PUT', event_bytes('n10-'+identifier+'@acme.dev', title, when, duration))
    # A travel schedule is ordinary user data beside the calendar, and is not
    # inserted into the target event's editing controls.
    schedule = ('Back in Singapore — '+today.strftime('%A %d %B')+'\n\n'
                'Singapore local times\n03:30 Flight home from London\n'
                '09:30 Morning stand-up\n12:30 Team lunch\n')
    put(context, {'/home/user/Desktop/Return itinerary.txt': schedule})
    prefs = {f'calendar.registry.{CID}.'+k: v for k, v in {
        'cache.enabled': False, 'calendar-main-default': True,
        'calendar-main-in-composite': True, 'name': 'Work', 'readOnly': False,
        'type': 'caldav', 'uri': config['base_url'], 'username': 'jlee',
        'imip.identity.key': 'id1', 'imip.identity.disabled': False}.items()}
    prefs.update({'calendar.list.sortOrder': CID,
        'calendar.timezone.local': 'Europe/London', 'calendar.timezone.useSystemTimezone': False,
        'calendar.view.lastview': 'week', 'calendar.view.daystarthour': 0,
        'calendar.view.dayendhour': 23, 'calendar.alarms.show': False})
    thunderbird_seed_mail(context, {'prefs': prefs})
    context.backend.desktop.run_gui(context.backend.server,
        "pyautogui.hotkey('ctrl','shift','c'); pyautogui.sleep(2)")
    deadline = time.monotonic()+30
    while time.monotonic() < deadline:
        windows = context.backend.display_shell('wmctrl -lx')
        if 'authentication required' in windows.casefold():
            context.backend.desktop.run_gui(context.backend.server,
                "pyautogui.click(1025,581); pyautogui.write("+repr(config['password'])+
                "); pyautogui.click(840,609); pyautogui.click(1190,644); pyautogui.sleep(3)")
            break
        time.sleep(1)
    context.backend.display_shell('wmctrl -xa Mail.thunderbird')
    context.backend.desktop.run_gui(context.backend.server,
        "pyautogui.click(92,176); pyautogui.sleep(2)")
    return {'calendar': 'Work', 'desktop_timezone': 'Asia/Singapore',
            'calendar_timezone': 'Europe/London', 'tomorrow': tomorrow.isoformat()}


_UPDATE = r'''import base64,json,pathlib,re,smtplib,sys
from datetime import datetime,timedelta
from zoneinfo import ZoneInfo
from email.message import EmailMessage
import urllib.request
mode,event_file,target_hour,target_minute=sys.argv[1:];c=json.loads(pathlib.Path('/home/user/.config/work-calendar/config.json').read_text())
headers={'Authorization':'Basic '+base64.b64encode((c['username']+':'+c['password']).encode()).decode(),'Content-Type':'text/calendar'}
url=c['base_url']+event_file;raw=urllib.request.urlopen(urllib.request.Request(url,headers=headers)).read().decode();raw=re.sub(r'\r?\n[ \t]','',raw)
prefix,_,tail=raw.partition('BEGIN:VEVENT');event,_,suffix=tail.partition('END:VEVENT')
def prop(name):return re.search(r'^'+name+r'([^:]*)[:]([^\r\n]+)',event,re.M)
def date(match):
 value=match.group(2);z=ZoneInfo('UTC') if value.endswith('Z') else ZoneInfo(re.search(r'TZID=([^;]+)',match.group(1))[1]);return datetime.strptime(value.rstrip('Z'),'%Y%m%dT%H%M%S').replace(tzinfo=z)
old=date(prop('DTSTART'));duration=date(prop('DTEND'))-old;day=old.astimezone(ZoneInfo('Asia/Singapore')).date()
if mode=='calendar':
 prefs=pathlib.Path('/home/user/.thunderbird/nine.default/prefs.js').read_text();zone=re.search(r'user_pref\("calendar.timezone.local",\s*"([^"]+)"\)',prefs)[1]
else:zone='Asia/Singapore'
start=datetime.combine(day,datetime.min.time(),ZoneInfo(zone)).replace(hour=int(target_hour),minute=int(target_minute));end=start+duration
for name,value in [('DTSTART',start),('DTEND',end)]:event=re.sub(r'^'+name+r'[^\r\n]+',name+';TZID='+zone+':'+value.strftime('%Y%m%dT%H%M%S'),event,flags=re.M)
event=re.sub(r'^SEQUENCE:(\d+)',lambda m:'SEQUENCE:'+str(int(m[1])+1),event,flags=re.M)
raw=prefix+'BEGIN:VEVENT'+event+'END:VEVENT'+suffix
r=urllib.request.urlopen(urllib.request.Request(url,data=raw.encode(),headers=headers,method='PUT'));status=r.status
attendees=re.findall(r'^ATTENDEE[^\r\n:]*:mailto:([^\r\n]+)',raw,re.M)
title=prop('SUMMARY').group(2)
mail=json.loads(pathlib.Path('/home/user/.config/mail/account.json').read_text());m=EmailMessage();m['From']='Jordan Lee <'+mail['email']+'>';m['To']=', '.join(attendees);m['Subject']=title+' - updated time'
m.set_content(title+' has moved to '+start.strftime('%Y-%m-%d %H:%M')+' '+zone+'.')
m.add_alternative(raw.replace('BEGIN:VCALENDAR','BEGIN:VCALENDAR\r\nMETHOD:REQUEST',1),subtype='calendar',params={'method':'REQUEST'})
with smtplib.SMTP(mail['smtp_host'],mail['smtp_port']) as smtp:smtp.send_message(m)
print(json.dumps({'calendar_status':status,'start':start.isoformat(),'notified':attendees}))'''


def update_command(mode='singapore', *, event_file='design-review.ics', target_hour=15, target_minute=0):
    return shlex.join(['python3', '-c', _UPDATE, mode, event_file, str(target_hour), str(target_minute)])


def state(context, args):
    h = context.values['catalog_calendar_timezone']
    ical = dav(context)['text']
    expected = datetime.fromisoformat(h['expected_start']).timestamp()
    result = summarize(ical, h['uid'], int(expected))
    mail = delivered(context, h['attendees'])
    return {**result, 'ics': ical, 'notification_counts': {u: len(rows) for u, rows in mail.items()},
            'delivery': mail}


def opening(context, args):
    raw = guest_json(context.backend,
        "import json,pathlib,re\np=pathlib.Path("+repr(PROFILE+'/prefs.js')+").read_text();m=re.search(r'user_pref\\(\"calendar.timezone.local\",\\s*\"([^\"]+)\"\\)',p);print(json.dumps({'system':pathlib.Path('/etc/timezone').read_text().strip(),'calendar':m[1] if m else None}))")
    current = state(context, {})
    return {'system': raw['system'], 'calendar': raw['calendar'],
            'correct': current['correct'], 'event': current['event']}


def primitive_definitions():
    return [_definition('calendar.seed_manual_london', seed,
                        lambda c, a, h: _query('calendar.manual_zone_opening'),
                        lambda c, a, h: {'expected': {'system': 'Asia/Singapore', 'calendar': 'Europe/London', 'correct': False},
                                        'comparator': 'mapping_contains', 'options': {}},
                        lambda c, a, h: [{'resource': {'kind': 'calendar'}, 'fields': ['events']}])]


def query_definitions():
    return [QueryDefinition('calendar.manual_zone_opening', opening),
            QueryDefinition('calendar.actual_utc_state', state)]
