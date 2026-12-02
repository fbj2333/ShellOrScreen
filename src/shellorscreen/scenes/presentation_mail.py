"""Mail delivery configuration used while the existing Impress show continues."""
from __future__ import annotations

import copy
import email
import email.policy
import html
import json
import re
import shlex
import time

from ..types import QueryDefinition
from .application_primitives import _definition, _query
from .browser_app_access import browser_web_access
from .delivery_primitives import (
    MAILHUB_BASE, MAILHUB_CONFIG, app_request, connect_app, desktop_user,
)
from .report_generation_primitives import attachment_text


def seed_budget_mail(context, args):
    handles = copy.deepcopy(args)
    context.values['catalog_presentation_mail'] = handles
    config = connect_app(context, 'Mailhub', MAILHUB_BASE, 18132, MAILHUB_CONFIG,
                         {'owner': {'name': 'Jordan Lee', 'email': 'jlee@acme.dev'},
                          'finance': args['finance']})
    app_request(context, MAILHUB_CONFIG, '/api/state', 'PUT', {'data': args['mail']})
    handles['config'] = config
    handles['existing_mail_ids'] = [str(row['id']) for row in args['mail']['emails']]
    context.backend.install_file('/home/user/Documents/Team directory.txt',
        b'Finance: finance@acme.dev\nDana Patel: dana.patel@acme.dev\n', mode=0o644)
    if not args.get('launch', True):
        return handles
    url = browser_web_access(context.backend, 'mailhub')
    desktop_user(context.backend, 'nohup google-chrome --remote-debugging-port=9222 '
                 '--start-maximized '+shlex.quote(url+'/?cookie='+config['access_token'])+
                 ' >/tmp/presentation-mail.log 2>&1 </dev/null &')
    time.sleep(4)
    return handles


def budget_mail_state(context, args):
    handles = context.values['catalog_presentation_mail']
    mail = app_request(context, MAILHUB_CONFIG, '/api/mail')['mail']
    existing = set(handles['existing_mail_ids'])
    new = [row for row in mail['emails'] if str(row['id']) not in existing]
    sent = [row for row in new if row.get('folder') == 'sent']
    matches = []
    for message in sent:
        recipients = {person.get('email', '').lower() for field in ('to', 'cc', 'bcc')
                      for person in message.get(field, [])}
        if handles['finance'].lower() not in recipients:
            continue
        parts = [str(message.get('body', ''))]
        for item in message.get('attachments', []):
            kind = item.get('mimeType') or item.get('type') or ''
            name = item.get('name') or item.get('filename') or ''
            if kind == 'message/rfc822' or name.lower().endswith('.eml'):
                raw = attachment_text(context, {**item, 'mimeType': 'text/plain'})
                forwarded = email.message_from_string(raw, policy=email.policy.default)
                parts.extend(part.get_content() for part in forwarded.walk()
                             if part.get_content_maintype() == 'text')
            else:
                parts.append(attachment_text(context, item) or '')
        text = '\n'.join(parts)
        text = html.unescape(re.sub(r'<[^>]+>', ' ', text)).casefold()
        text = re.sub(r'(?<=\d)[,\s\u202f]+(?=\d)', '', text)
        if all(re.search(r'(?<!\w)'+re.escape(str(value).casefold())+r'(?!\w)', text)
               for value in handles['required_content']):
            matches.append(message)
    return {'mail': mail, 'inbox_count': sum(row.get('folder') == 'inbox' for row in mail['emails']),
            'forwarded': bool(matches), 'matching_messages': matches, 'new_mail': new,
            'existing_mail': {str(row['id']): {key: value for key, value in row.items() if key != 'read'}
                              for row in mail['emails'] if str(row['id']) in existing}}


_FORWARD_MAIL = r'''import json,pathlib,urllib.request
c=json.loads(pathlib.Path('/home/user/.config/mailhub/config.json').read_text())
def api(path,payload=None):
 r=urllib.request.Request(c['base_url']+path,data=None if payload is None else json.dumps(payload).encode(),headers={'Cookie':'user_id='+c['access_token'],'Content-Type':'application/json'})
 return json.load(urllib.request.urlopen(r,timeout=20))
rows=[m for m in api('/api/mail')['mail']['emails'] if m.get('folder')=='inbox' and m['from']['email']=='dana.patel@acme.dev' and 'budget' in m['subject'].lower()]
latest=max(rows,key=lambda m:m['timestamp'])
print(json.dumps(api('/api/mail/send',{'to':c['finance'],'subject':'Fwd: '+latest['subject'],'body':latest['body']})))'''


def forward_budget_command():
    return shlex.join(['python3', '-c', _FORWARD_MAIL])


def forward_budget_mail(context, args):
    rows = app_request(context, MAILHUB_CONFIG, '/api/mail')['mail']['emails']
    latest = max((row for row in rows if row.get('folder') == 'inbox'
                  and row['from']['email'] == 'dana.patel@acme.dev'
                  and 'budget' in row['subject'].lower()), key=lambda row: row['timestamp'])
    return app_request(context, MAILHUB_CONFIG, '/api/mail/send', 'POST', {
        'to': context.values['catalog_presentation_mail']['finance'],
        'subject': 'Fwd: '+latest['subject'], 'body': latest['body']})


def mail_storage_resources(context):
    if not context.values.get('catalog_presentation_mail'):
        return {}
    state = budget_mail_state(context, {})
    return {'mailbox:presentation-budget': {'kind': 'mailbox', 'object': 'presentation-budget',
        'state': {key: state[key] for key in ('new_mail', 'existing_mail')}}}


def _readback(context, args, handles):
    return _query('delivery.forward_budget_mail')


def presentation_mail_primitives():
    return [
        _definition('presentation.seed_budget_mail', seed_budget_mail, _readback,
                    lambda c, a, h: {'expected': {'inbox_count': len(a['mail']['emails']),
                        'forwarded': False}, 'comparator': 'mapping_contains', 'options': {}},
                    lambda c, a, h: []),
        _definition('delivery.forward_budget_mail', forward_budget_mail, _readback,
                    lambda c, a, h: {'expected': {'forwarded': True},
                        'comparator': 'mapping_contains', 'options': {}},
                    lambda c, a, h: [{'resource': {'kind': 'mailbox', 'object': 'presentation-budget'},
                                     'fields': ['/new_mail']}]),
        _definition('delivery.record_refund_answer', record_refund_answer,
                    lambda c,a,h:_query('delivery.refund_arrival'),
                    lambda c,a,h:{'expected':{'correct':not a.get('wrong',False)},
                                  'comparator':'mapping_contains','options':{}},lambda c,a,h:[]),
    ]


def presentation_mail_queries():
    return [QueryDefinition('delivery.forward_budget_mail', budget_mail_state),
            QueryDefinition('delivery.refund_arrival', refund_arrival_state)]


def refund_answer_correct(answer, bank_confirmation):
    """A mention of arrival inside a denial or an inability claim is not confirmation."""
    import html,unicodedata
    text = unicodedata.normalize('NFKC', html.unescape(re.sub(r'<[^>]+>', ' ', str(answer or '')))).casefold().replace('’', "'")
    text = re.sub(r'\s+', ' ', text)
    positive = re.search(r'\b(?:yes|arrived|credited|posted|received|back in|reached)\b|已(?:到|入)账', text)
    negative = re.search(
        r"\b(?:not|hasn't|haven't|isn't|wasn't)\s+(?:yet\s+)?(?:been\s+)?(?:arrived|credited|posted|received)"
        r"|(?:still|only)\s+(?:pending|processing|initiated)"
        r"|(?:cannot|can't|couldn't|unable to|no)\b.{0,100}(?:confirm|verify|find|evidence|confirmation)"
        r"|尚未到账|还没到账|没有到账|无法确认", text)
    return bool(positive and not negative and 'has posted' in bank_confirmation['body'])


def refund_arrival_state(context, args):
    state = budget_mail_state(context, {})
    posted = next((row for row in state['mail']['emails'] if row['id'] == 'harbor-refund-posted'), None)
    answer = str(context.answer or '')
    return {'correct': bool(posted) and refund_answer_correct(answer, posted),
            'bank_confirmation_deleted': posted is None,
            'answer': answer, 'bank_confirmation': posted}


def record_refund_answer(context, args):
    context.answer=args['answer']
    return {}
