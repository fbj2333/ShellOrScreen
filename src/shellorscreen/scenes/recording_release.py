"""Release-plan content and the existing native tutorial/TeamChat primitives."""
from __future__ import annotations
import copy
import re
from ..types import QueryDefinition
from .application_primitives import _definition, _query
from .browser_app_access import cdp
from .delivery_primitives import TEAMCHAT_CONFIG, app_request
from .recording_primitives import seed_recording


def seed_release_reply(context, args):
    from .extensions import files_put
    handles=copy.deepcopy(args);context.values['catalog_release_reply']=handles
    files_put(context,{'files':{args['plan']:args['plan_text']}})
    seed_recording(context,args['tutorial'])
    workspace=app_request(context,TEAMCHAT_CONFIG,'/api/teamchat/workspace')['teamchat']
    workspace['users'][1]['statusMessage']='Engineering manager'
    app_request(context,TEAMCHAT_CONFIG,'/api/state','PUT',{'data':{'teamchat':workspace}})
    cdp(context.backend,method='Page.reload',params={},url_contains='teamchat.')
    return handles


def release_reply_state(context, args):
    handles=context.values['catalog_release_reply']
    workspace=app_request(context,TEAMCHAT_CONFIG,'/api/teamchat/workspace')['teamchat']
    prior=set(context.values['catalog_recording']['existing_message_ids'])
    sent=[row for row in workspace['messages']['dm_1'] if str(row['messageId']) not in prior
          and row['senderId']==workspace['currentUser']['userId']]
    day=int(handles['release_date'].rsplit('-',1)[1])
    pattern=rf'(?i)\b(?:2026[-/]10[-/]{day}|(?:October|Oct\.?)\s+{day}(?:st|nd|rd|th)?|{day}(?:st|nd|rd|th)?\s+(?:October|Oct\.?))\b'
    return {'replied':any(re.search(pattern,row.get('content','')) for row in sent),
            'sent':sent,'release_date':handles['release_date']}


def recording_release_primitives():
    return [_definition('recording.seed_release_reply',seed_release_reply,
        lambda c,a,h:_query('recording.opening'),
        lambda c,a,h:{'expected':{'recording':a['tutorial']['recording'],'replied':False},
                      'comparator':'mapping_contains','options':{}},lambda c,a,h:[])]


def recording_release_queries():
    return [QueryDefinition('recording.release_reply',release_reply_state)]
