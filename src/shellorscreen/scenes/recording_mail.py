"""Existing Mailhub, notes file and tutorial-recorder calls for booking lookup."""
from __future__ import annotations
import copy
import re
import shlex
from ..types import QueryDefinition
from .application_primitives import _definition, _query
from .browser_app_access import cdp
from .delivery_primitives import MAILHUB_CONFIG, app_request
from .presentation_mail import seed_budget_mail
from .recording_primitives import seed_recording


def seed_booking_notes(context, args):
    from .extensions import files_put
    handles=copy.deepcopy(args);context.values['catalog_booking_notes']=handles
    mail=seed_budget_mail(context,{'finance':'finance@acme.dev','required_content':[],
                                 'mail':args['mail'],'launch':False})
    files_put(context,{'files':{args['notes']:args['notes_text']}})
    from .browser_app_access import browser_web_access
    url = browser_web_access(context.backend, 'mailhub')
    seed_recording(context,{**args['tutorial'],'background_tabs':[
        url+'/?cookie='+mail['config']['access_token']]})
    return handles


def booking_notes_state(context, args):
    from .extensions import file_text
    handles=context.values['catalog_booking_notes']
    mail=app_request(context,MAILHUB_CONFIG,'/api/mail')['mail']
    booking=next(row for row in mail['emails'] if row['id']=='booking-ac218')
    code=re.search(r'Confirmation number:\s*(\S+)',booking['body']).group(1)
    text=file_text(context,{'path':handles['notes']}) or ''
    return {'complete':all(value in text for value in [code,'AC 218','Riverside Tokyo']),
            'text':text,'booking_email':booking}


BOOKING_COMMAND = r'''import json,pathlib,re,urllib.request
c=json.loads(pathlib.Path('/home/user/.config/mailhub/config.json').read_text())
r=urllib.request.Request(c['base_url']+'/api/mail',headers={'Cookie':'user_id='+c['access_token']})
mail=json.load(urllib.request.urlopen(r))['mail']
message=next(m for m in mail['emails'] if m['from']['email']=='bookings@acme-air.example')
code=re.search(r'Confirmation number:\s*(\S+)',message['body']).group(1)
p=pathlib.Path('/home/user/Documents/trip-notes.md')
p.write_text(p.read_text().replace('Booking confirmation: pending.','Booking confirmation: '+code+'.'))
print(p.read_text())'''


def booking_command():
    return shlex.join(['python3','-c',BOOKING_COMMAND])


def recording_mail_primitives():
    return [_definition('recording.seed_booking_notes',seed_booking_notes,
        lambda c,a,h:_query('recording.opening'),
        lambda c,a,h:{'expected':{'recording':a['tutorial']['recording'],'replied':False},
                      'comparator':'mapping_contains','options':{}},lambda c,a,h:[])]


def recording_mail_queries():
    return [QueryDefinition('delivery.booking_notes',booking_notes_state)]
