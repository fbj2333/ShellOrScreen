"""A registration draft left open across a coordinator's saved contact edit."""
from __future__ import annotations

import copy
import shlex
import time

from ..types import QueryDefinition
from .application_primitives import _definition, _query
from .browser_app_access import browser_web_access, cdp
from .delivery_primitives import (
    TEAMCHAT_BASE, TEAMCHAT_CONFIG, app_request, connect_app, desktop_user,
)
from .registration_primitives import (
    _json_shell, registration_draft_state, registration_seed, registration_writes,
)


PATCH_CONTACT = r'''import json,pathlib,sys,urllib.request
c=json.loads(pathlib.Path(sys.argv[1]).read_text());draft,contact=sys.argv[2:]
r=urllib.request.Request(c['base_url']+'/api/drafts/'+draft,data=json.dumps({'fields':{'emergency_contact':contact}}).encode(),method='PATCH',headers={'Authorization':'Bearer '+c['access_token'],'Content-Type':'application/json'})
print(urllib.request.urlopen(r,timeout=10).read().decode())'''


def seed_stale_draft(context, args):
    """The page is already stale when the episode starts; no later actor is simulated."""
    b = context.backend
    h = copy.deepcopy(args)
    context.values['catalog_stale_registration'] = h
    chat = connect_app(context, 'TeamChat', TEAMCHAT_BASE, 18131,
                       TEAMCHAT_CONFIG, {'team': 'Skills Weekend coordinators'})
    workspace = app_request(context, TEAMCHAT_CONFIG, '/api/teamchat/workspace')['teamchat']
    workspace['currentUser'].update(fullName=args['customer']['name'], displayName='Jordan')
    workspace['users'][0] = dict(workspace['currentUser'])
    workspace['users'][1].update(fullName='Priya Nair', displayName='Priya')
    channel = workspace['channels'][0]
    channel.update(name='skills-weekend', description='Registration coordination')
    stamp = b.setup_shell('date -u +%Y-%m-%dT%H:%M:%SZ')['stdout'].strip()
    message = {
        'messageId': 'registration-contact-'+args['open_draft'],
        'senderId': workspace['users'][1]['userId'],
        'content': (f'I have just saved {args["new_contact"]} as the emergency contact '
                    f'for {args["customer"]["name"]} in the registration draft.'),
        'timestamp': stamp, 'threadId': None, 'reactions': [],
        'attachments': [], 'isEdited': False,
    }
    channel_id = str(channel.get('channelId') or channel.get('id') or 'general')
    workspace['messages'][channel_id] = [message]
    channel.update(lastMessage=message['content'], lastTime=stamp, unreadCount=1)
    app_request(context, TEAMCHAT_CONFIG, '/api/state', 'PUT',
                {'data': {'teamchat': workspace}})
    web = browser_web_access(b, 'teamchat')
    url = web+'/channel/'+channel_id+'?cookie='+chat['access_token']
    desktop_user(b, 'nohup google-chrome --remote-debugging-port=9222 '
                 '--remote-debugging-address=0.0.0.0 --new-window '+shlex.quote(url)
                 +' >/tmp/registration-chat.log 2>&1 </dev/null &')
    deadline = time.monotonic()+40
    while time.monotonic() < deadline:
        try:
            pages = cdp(b)
        except Exception as error:
            if 'Connection refused' not in str(error):
                raise
            time.sleep(1)
            continue
        if any(web in row.get('url', '') for row in pages):
            text = cdp(b, "document.body?.innerText || ''", url_contains=web)
            if args['new_contact'] in text:
                break
        time.sleep(1)
    else:
        raise RuntimeError('The coordinator message did not appear in TeamChat')
    registration_seed(context, args)
    handles = context.values['catalog_registration']
    _json_shell(context, PATCH_CONTACT, handles['config_path'],
                handles['open_draft'], args['new_contact'])
    # Keep the normal chat message beside the still-open registration form.
    windows = b.display_shell('wmctrl -lx').splitlines()
    chat_id = next(row.split()[0] for row in windows
                   if 'google-chrome' in row.lower() and 'teamchat' in row.lower())
    draft_id = next(row.split()[0] for row in windows
                    if 'google-chrome' in row.lower() and 'camp registration' in row.lower())
    for window, geometry in [(chat_id, '0,1100,32,820,1000'),
                             (draft_id, '0,0,32,1100,1000')]:
        desktop_user(b, f'wmctrl -ir {window} -b remove,maximized_vert,maximized_horz; '
                     f'wmctrl -ir {window} -e {geometry}')
    desktop_user(b, f'wmctrl -ia {draft_id}')
    h.update(draft_id=handles['open_draft'], web_url=web,
             old_fields=copy.deepcopy(args['drafts'][0]['fields']))
    return {'draft_id': h['draft_id'], 'local_path': args['local_path']}


def opening_state(context, args):
    h = context.values['catalog_stale_registration']
    fields = cdp(context.backend,
                 "Object.fromEntries([...document.querySelectorAll('input[name^=field_]')]"
                 ".map(x=>[x.name.slice(6),x.value]))", url_contains='/drafts/'+h['draft_id'])
    workspace = app_request(context, TEAMCHAT_CONFIG, '/api/teamchat/workspace')['teamchat']
    messages = [m.get('content', '') for rows in workspace['messages'].values() for m in rows]
    return {
        'server_fields': registration_draft_state(context, {})['fields'],
        'browser_fields': fields,
        'coordinator_message_present': any(h['new_contact'] in line for line in messages),
    }


def seed_readback(context, args, handles):
    return _query('stale_registration.opening')


def seed_established(context, args, handles):
    old = args['drafts'][0]['fields']
    return {'expected': {
        'server_fields': {**old, 'emergency_contact': args['new_contact']},
        'browser_fields': old, 'coordinator_message_present': True,
    }, 'comparator': 'mapping_contains', 'options': {}}


def seed_writes(context, args, handles):
    return registration_writes(context, args, {
        'open_draft': handles['draft_id'], 'local_path': handles['local_path']}) + [
        {'resource': {'kind': 'file', 'path': TEAMCHAT_CONFIG}, 'fields': ['*']},
    ]


def primitive_definitions():
    return [_definition('stale_registration.seed', seed_stale_draft, seed_readback,
                        seed_established, seed_writes)]


def query_definitions():
    return [QueryDefinition('stale_registration.opening', opening_state)]
