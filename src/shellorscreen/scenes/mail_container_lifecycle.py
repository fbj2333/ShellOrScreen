"""Reset prestarted mail services through GreenMail's administration API."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re

from .remote_execution import remote_python


PREPARE = r'''
import json,os,pathlib,urllib.request
registry=pathlib.Path(os.environ.get('SOS_MAIL_RUNTIME',
    '/srv/shellorscreen/fixtures/mail-runtime.json'))
endpoint=json.loads(registry.read_text())[NAME]['api']
def call(method,path,body=None):
    data=json.dumps(body).encode() if body is not None else (b'' if method=='POST' else None)
    request=urllib.request.Request(endpoint+path,data=data,method=method,
                                   headers={'Content-Type':'application/json'})
    with urllib.request.urlopen(request,timeout=15) as response:
        return json.load(response)
# Deleting a previously selected IMAP mailbox fails in the existing GreenMail
# build. Its reset API clears mailbox/session state inside the same Java process.
reset=call('POST','/api/service/reset')
if reset.get('message')!='Performed reset':raise RuntimeError(reset)
for login,password in CREDENTIALS.items():
    call('POST','/api/user',{'email':login+'@acme.dev','login':login,'password':password})
print('GreenMail mailboxes cleared and episode accounts configured')
'''


def host_imap(connection):
    registry = os.environ.get('SOS_FROZEN_GUEST_PORTS')
    if registry:
        ports = json.loads(Path(registry).read_text())
        return {**connection, 'host':'127.0.0.1', 'imap':ports[str(connection['imap'])]}
    return connection


def prepare(name, credentials):
    if not re.fullmatch(r'sos-(?:nine-mail|second-support)-\d+', name):
        raise ValueError(name)
    remote_python(PREPARE.replace('NAME', repr(name)).replace('CREDENTIALS', repr(credentials)))
