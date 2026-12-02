"""Thunderbird's offline cache omits a real server-side refund receipt."""
from __future__ import annotations

import base64
import json
import re
import shlex
import time
import unicodedata
from email.message import EmailMessage

from ..types import QueryDefinition
from .application_primitives import _definition, _query
from .contract_support import guest_json
from .delivery_primitives import desktop_user
from .support_mail_primitives import (
    PROFILE, _open_desktop, _remote_python, read_mail, seed_inbox,
)

REFUNDS = '/home/user/Documents/Refunds'

_CACHE_STATE = r'''import email,email.policy,json,mailbox,pathlib
root=pathlib.Path(PROFILE)/'ImapMail'/'support';out=[]
for path in root.glob('INBOX*'):
 if not path.is_file() or path.suffix in {'.msf','.dat'}:continue
 for message in mailbox.mbox(path):
  flags=int(message.get('X-Mozilla-Status','0'),16)
  if flags&8:continue
  names=[part.get_filename() for part in message.walk() if part.get_filename() and part.get_payload(decode=True)]
  out.append({'id':str(message.get('Message-ID','')),'subject':str(message.get('Subject','')),'attachments':names})
print(json.dumps(out))'''.replace('PROFILE', repr(PROFILE))


def cache_state(context):
    return guest_json(context.backend, _CACHE_STATE)


def _append_message(context, row):
    h = context.values['catalog_support_mail']
    message = EmailMessage()
    for field in ('From', 'To', 'Subject', 'Date', 'Message-ID'):
        message[field] = row[field]
    message.set_content(row['body'])
    for attachment in row.get('attachments', []):
        major, minor = attachment['content_type'].split('/', 1)
        message.add_attachment(base64.b64decode(attachment['base64']),
            maintype=major, subtype=minor, filename=attachment['filename'])
    credentials = {key: h[key] for key in ('host', 'imap', 'password')}
    source = ('import base64,imaplib\nh='+repr(credentials)
        +"\nm=imaplib.IMAP4(h['host'],h['imap']);m.login('support',h['password'])\n"
        +"status,_=m.append('INBOX',None,None,base64.b64decode("
        +repr(base64.b64encode(message.as_bytes()).decode())+"));assert status=='OK'\nm.logout()")
    _remote_python(source)


def seed_offline_receipts(context, args):
    b = context.backend
    context.values['catalog_offline_receipts'] = dict(args)
    seed_inbox(context, {'queue': False, 'refund_amounts': args['refund_amounts'],
        'week_start': args['week_start'], 'messages': args['initial_messages'],
        'outgoing': False, 'recipient_accounts': []})
    expected_cache = {row['Message-ID'] for row in args['initial_messages']
                      if row.get('attachments')}
    deadline = time.monotonic()+300
    while time.monotonic() < deadline:
        cached = {row['id'] for row in cache_state(context) if row['attachments']}
        if expected_cache <= cached:
            break
        time.sleep(1)
    else:
        raise RuntimeError('Thunderbird did not cache the existing receipt attachments: '
                           +json.dumps({'missing_message_ids':sorted(expected_cache-cached),
                                        'cached_message_ids':sorted(cached)}))
    desktop_user(b, 'pkill -TERM -x thunderbird')
    deadline = time.monotonic()+30
    while b.display_shell('pgrep -x thunderbird || true').strip():
        if time.monotonic() >= deadline:
            raise RuntimeError('Thunderbird did not finish closing')
        time.sleep(.5)
    prefs = {'offline.startup_state': 3, 'offline.autoDetect': False,
             'network.online': False, 'offline.send.unsent_messages': 2}
    extra = ''.join('user_pref('+json.dumps(key)+','+json.dumps(value)+');\n'
                    for key, value in prefs.items())
    source = ('import pathlib\np=pathlib.Path('+repr(PROFILE+'/prefs.js')+')\n'
              'p.write_text(p.read_text()+'+repr(extra)+')\n')
    result = b.setup_shell('python3 -c '+shlex.quote(source))
    if result.get('returncode'):
        raise RuntimeError(result)
    b.install_file(PROFILE+'/Mail/Local Folders/Unsent Messages', b'', mode=0o600)
    _open_desktop(b, 'thunderbird -profile '+shlex.quote(PROFILE)+' -mail', 'Mail.thunderbird')
    desktop_user(b, 'wmctrl -xa Mail.thunderbird; '
                 'wmctrl -xr Mail.thunderbird -b add,maximized_vert,maximized_horz')
    # The new mail is already on the server when the task begins, after this client went offline.
    _append_message(context, args['server_message'])
    result = b.setup_shell('mkdir -p '+shlex.quote(REFUNDS))
    if result.get('returncode'):
        raise RuntimeError(result)
    return {'new_message_id': args['server_message']['Message-ID']}


def opening_state(context, args):
    h = context.values['catalog_offline_receipts']
    tree = context.backend.env.a11y(context.backend.server)
    offline = any('currently offline' in str(value).casefold()
                  for node in tree.iter() for value in node.attrib.values())
    cached = cache_state(context)
    cached_ids = {row['id'] for row in cached}
    server_ids = {row['id'] for row in read_mail(context)}
    pending = guest_json(context.backend,
        'import json,mailbox,pathlib\np=pathlib.Path('
        +repr(PROFILE+'/Mail/Local Folders/Unsent Messages')+')\n'
        'print(json.dumps(sum(1 for m in mailbox.mbox(p))))')
    return {'offline': offline, 'server_has_new': h['server_message']['Message-ID'] in server_ids,
            'cache_has_new': h['server_message']['Message-ID'] in cached_ids,
            'cached_receipt_messages': sum(bool(row['attachments']) for row in cached),
            'outbox_messages': pending}


_OUTPUT_STATE = r'''import hashlib,json,pathlib,subprocess
root=pathlib.Path(OUTPUT);out=[]
for path in sorted(root.rglob('*')) if root.exists() else []:
 if not path.is_file():continue
 data=path.read_bytes();text=None
 if data.startswith(b'%PDF'):
  result=subprocess.run(['pdftotext',str(path),'-'],capture_output=True,text=True,timeout=30)
  if result.returncode==0:text=result.stdout
 else:
  try:text=data.decode('utf-8-sig')
  except UnicodeDecodeError:pass
 out.append({'path':str(path),'sha256':hashlib.sha256(data).hexdigest(),'text':text})
print(json.dumps(out))'''.replace('OUTPUT', repr(REFUNDS))


def output_state(context, args):
    return guest_json(context.backend, _OUTPUT_STATE)


def normalize_receipt(text):
    return re.sub(r'\s+', ' ', unicodedata.normalize('NFKC', str(text or ''))).strip().casefold()


def receipt_result(actual, expected, **_options):
    hashes = {row.get('sha256') for row in actual}
    texts = {normalize_receipt(row.get('text')) for row in actual if row.get('text')}
    missing = [row['order'] for row in expected
               if row['sha256'] not in hashes and normalize_receipt(row['text']) not in texts]
    return {'pass': not missing, 'difference': {'missing_receipts_for_orders': missing} if missing else None}


def primitive_definitions():
    return [_definition('offline_receipts.seed', seed_offline_receipts,
        lambda c, a, h: _query('offline_receipts.opening'),
        lambda c, a, h: {'expected': {'offline': True, 'server_has_new': True,
            'cache_has_new': False, 'outbox_messages': 0},
            'comparator': 'mapping_contains', 'options': {}},
        lambda c, a, h: [])]


def query_definitions():
    from ..comparisons import COMPARATORS
    COMPARATORS['offline_receipt_contents'] = receipt_result
    return [QueryDefinition('offline_receipts.opening', opening_state),
            QueryDefinition('offline_receipts.files', output_state)]
