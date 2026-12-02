"""Portfolio content layered on the existing interview and Mailhub fixture."""
from __future__ import annotations
import copy
import html
import re
import shlex
from ..types import QueryDefinition
from .application_primitives import _definition, _query
from .browser_app_access import cdp
from .delivery_primitives import MAILHUB_CONFIG, app_request
from .interview_primitives import seed_interview, delivery_state
from .report_generation_primitives import attachment_text


def seed_portfolio(context,args):
    from .extensions import files_put
    handles=copy.deepcopy(args);context.values['catalog_interview_portfolio']=handles
    seed_interview(context,args['interview'])
    files_put(context,{'files':{args['text_path']:'\n'.join(args['interview']['paragraphs'])+'\n'}})
    mail=app_request(context,MAILHUB_CONFIG,'/api/mail')['mail']
    mail['emails'][0].update(body='Hi Jordan, please send your portfolio link and two references to this address. Thanks, Morgan.',
                             snippet='Please send your portfolio link and two references.')
    app_request(context,MAILHUB_CONFIG,'/api/state','PUT',{'data':mail})
    cdp(context.backend,method='Page.reload',params={},url_contains='mailhub.')
    return handles


def portfolio_delivery(context,args):
    handles=context.values['catalog_interview_portfolio'];state=delivery_state(context,{})
    matches=[]
    for message in state['sent']:
        recipients={person.get('email','').lower() for field in ('to','cc','bcc')
                    for person in message.get(field,[])}
        if handles['interview']['recruiter'].lower() not in recipients:continue
        text=html.unescape(re.sub(r'<[^>]+>',' ',str(message.get('body',''))+' '+' '.join(
            attachment_text(context,item) or '' for item in message.get('attachments',[]))))
        if all(value in text for value in handles['required_content']):matches.append(message)
    return {'delivered':bool(matches),'matching_messages':matches,'sent':state['sent']}


_SEND_PORTFOLIO=r'''import json,pathlib,urllib.request
c=json.loads(pathlib.Path('/home/user/.config/mailhub/config.json').read_text())
body=pathlib.Path('/home/user/Documents/portfolio-and-references.txt').read_text()
r=urllib.request.Request(c['base_url']+'/api/mail/send',data=json.dumps({'to':c['recruiter'],'subject':'Portfolio and references — Jordan Lee','body':body}).encode(),headers={'Cookie':'user_id='+c['access_token'],'Content-Type':'application/json'})
print(urllib.request.urlopen(r).read().decode())'''


def portfolio_command():
    return shlex.join(['python3','-c',_SEND_PORTFOLIO])


def send_portfolio(context,args):
    from .extensions import file_text
    handles=context.values['catalog_interview_portfolio']
    return app_request(context,MAILHUB_CONFIG,'/api/mail/send','POST',{
        'to':handles['interview']['recruiter'],'subject':'Portfolio and references — Jordan Lee',
        'body':file_text(context,{'path':handles['text_path']})})


def portfolio_primitives():
    return [_definition('interview.seed_portfolio',seed_portfolio,
        lambda c,a,h:_query('interview.opening'),
        lambda c,a,h:{'expected':{'sharing':a['interview']['sharing'],'delivered':False},
                      'comparator':'mapping_contains','options':{}},lambda c,a,h:[]),
        _definition('interview.send_portfolio',send_portfolio,
        lambda c,a,h:_query('interview.portfolio_delivery'),
        lambda c,a,h:{'expected':{'delivered':True},'comparator':'mapping_contains','options':{}},
        lambda c,a,h:[{'resource':{'kind':'mailbox','object':'interview-resume'},'fields':['/sent']}])]


def portfolio_queries():
    return [QueryDefinition('interview.portfolio_delivery',portfolio_delivery)]
