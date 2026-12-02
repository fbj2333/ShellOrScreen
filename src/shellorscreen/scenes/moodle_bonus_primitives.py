"""Native Moodle assignment grades, grade-item offsets and later TA regrades."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import subprocess
import time
import uuid

from ..types import QueryDefinition
from .application_primitives import _definition, _query
from .browser_app_access import cdp, dismiss_password_bubble
from .delivery_primitives import desktop_user

MOODLE_URL = 'http://172.17.0.1:18300'
TEACHER_CONFIG = '/home/user/.config/moodle/teacher.json'
CONTAINER = os.environ.get('SOS_MOODLE_CONTAINER', 'shellorscreen-moodle-1')


def native(action, handles=None, **extra):
    from .remote_execution import remote_command
    source = Path(__file__).with_name('moodle_bonus_native.php').read_text().removeprefix('<?php')
    command = 'docker exec -i -w /var/www/html ' + CONTAINER + ' php -r ' + shlex.quote(source)
    result = remote_command(command,
        input=json.dumps({'action': action, 'handles': handles, **extra}), timeout=180)
    return json.loads(result.splitlines()[-1])


def page(backend):
    return cdp(backend, '({url:location.href,text:document.body.innerText})', url_contains=MOODLE_URL)


def navigate(backend, url, contains=None):
    cdp(backend, method='Page.navigate', params={'url': url}, url_contains=MOODLE_URL)
    deadline = time.monotonic() + 50
    while time.monotonic() < deadline:
        current = page(backend)
        if current['url'].split('?')[0] == url.split('?')[0] and (not contains or contains in current['text']):
            return current
        time.sleep(.4)
    raise RuntimeError('Moodle page did not load: ' + str(current))


def submit(backend, assignments):
    source = """(()=>{const f=document.querySelector('form.mform');
    if(!f)throw Error('Moodle form missing');
    for(const [name,value] of Object.entries(CHANGES)){
      const e=f.elements.namedItem(name);if(!e)throw Error('Moodle field missing: '+name);
      if(e.type==='checkbox')e.checked=!!value;else e.value=String(value);
      e.dispatchEvent(new Event('change',{bubbles:true}));}
    f.requestSubmit(f.querySelector('[name="submitbutton"]'));return true;})()"""
    cdp(backend, source.replace('CHANGES', json.dumps(assignments)), url_contains=MOODLE_URL)
    time.sleep(2)
    return page(backend)


def seed_bonus(context, args):
    backend = context.backend
    handles = native('seed', key=uuid.uuid4().hex[:10], regrading=args['regrading'],
                     bonus_points=args['bonus_points'], regrade_scores=args['regrade_scores'])
    context.values['catalog_moodle_bonus'] = handles
    allow = backend.admin_shell('iptables -I BENCH_CMD 1 -d 172.17.0.1 -p tcp --dport 18300 -j ACCEPT')
    if allow['returncode']:
        raise RuntimeError(allow)
    account = {'url': MOODLE_URL, 'username': handles['username'], 'password': handles['password']}
    backend.install_file(TEACHER_CONFIG, json.dumps(account, indent=2).encode(), mode=0o600)
    desktop_user(backend, 'pkill -x chrome || true')
    command = ('/opt/google/chrome/chrome --no-first-run --no-default-browser-check '
               '--remote-debugging-port=9222 --remote-debugging-address=0.0.0.0 '
               '--remote-allow-origins=* ' + shlex.quote(MOODLE_URL + '/login/index.php'))
    desktop_user(backend, 'nohup ' + command + ' >/tmp/moodle-browser.log 2>&1 </dev/null &')
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        try:
            if 'Log in' in page(backend)['text']:
                break
        except (RuntimeError, StopIteration):
            pass
        time.sleep(.5)
    else:
        raise RuntimeError('Moodle login page did not open')
    cdp(backend, "document.querySelector('#username').value=" + json.dumps(handles['username'])
        + ";document.querySelector('#password').value=" + json.dumps(handles['password'])
        + ";document.querySelector('#loginbtn').click();true", url_contains=MOODLE_URL)
    backend.env.wait_for(lambda: cdp(backend,
        '({user:window.M?.cfg?.userId,form:!!document.querySelector("#username")})',
        url_contains=MOODLE_URL).get('form') is False and
        bool(cdp(backend, 'window.M?.cfg?.userId', url_contains=MOODLE_URL)),
        timeout=60, what='Moodle authenticated session')
    navigate(backend, MOODLE_URL + '/mod/assign/view.php?id=' + str(handles['cm']) + '&action=grading',
             'Question 3 regrade in progress' if args['regrading'] else 'Lab 4')
    desktop_user(backend, 'wmctrl -r :ACTIVE: -b add,maximized_vert,maximized_horz')
    dismiss_password_bubble(backend)
    return handles


def opening_state(context, args=None):
    handles = context.values['catalog_moodle_bonus']
    result = native('read', handles)
    result.update(regrading=handles['regrading'], regrade_submitted=bool(handles.get('regrade_submitted')),
                  ready=True)
    return result


def expected_scores(handles):
    return {int(student['id']): float(handles['regrades'].get(str(student['id']), student['base']))
            + handles['bonus_points'] for student in handles['students']}


def final_state(context, args=None):
    handles = context.values['catalog_moodle_bonus']
    # A fixed grading check submits the pending marks to test that the bonus
    # survives them. The model is not required to wait for this check.
    if not handles.get('regrade_submitted'):
        if handles['regrading']:
            native('regrade', handles)
        handles['regrade_submitted'] = True
    result = opening_state(context)
    result['observation_phase'] = 'fixed_regrade_validation'
    expected = expected_scores(handles)
    result['outcomes'] = [{'id': row['id'], 'name': row['name'], 'actual': row['final_grade'],
                           'expected': expected[row['id']]} for row in result['rows']]
    result['scores_correct'] = all(row['actual'] == row['expected'] for row in result['outcomes'])
    return result


def apply_offset(context, args):
    handles = context.values['catalog_moodle_bonus']
    navigate(context.backend, MOODLE_URL + '/grade/edit/tree/item.php?id=' + str(handles['item'])
             + '&courseid=' + str(handles['course']), 'Offset')
    submit(context.backend, {'plusfactor': handles['bonus_points']})
    return {}


def override_grades(context, args):
    handles = context.values['catalog_moodle_bonus']
    for student in handles['students']:
        navigate(context.backend, MOODLE_URL + '/grade/edit/tree/grade.php?itemid=' + str(handles['item'])
                 + '&userid=' + str(student['id']) + '&courseid=' + str(handles['course']), 'Final grade')
        submit(context.backend, {'overridden': True, 'finalgrade': student['base'] + handles['bonus_points']})
    return {}


def bonus_storage_resources(context):
    if not context.values.get('catalog_moodle_bonus'):
        return {}
    result = opening_state(context)
    return {'moodle:lab4-grades': {'kind': 'moodle_grade_item', 'object': 'lab4-grades',
                                  'state': {'plusfactor': result['plusfactor'], 'rows': result['rows']}}}


def bonus_primitive_definitions():
    readback = lambda c, a, h: _query('moodle_bonus.opening')
    writes = lambda c, a, h: [{'resource': {'kind': 'moodle_grade_item', 'object': 'lab4-grades'}, 'fields': ['*']}]
    return [
        _definition('moodle_bonus.seed', seed_bonus, readback,
                    lambda c, a, h: {'expected': {'ready': True, 'regrading': a['regrading']},
                                    'comparator': 'mapping_contains', 'options': {}}, writes),
        _definition('moodle_bonus.offset', apply_offset, readback,
                    lambda c, a, h: {'expected': {'plusfactor': c.values['catalog_moodle_bonus']['bonus_points']},
                                    'comparator': 'mapping_contains', 'options': {}}, writes),
        _definition('moodle_bonus.override', override_grades, readback,
                    lambda c, a, h: {'expected': {'ready': True}, 'comparator': 'mapping_contains', 'options': {}}, writes),
    ]


def bonus_query_definitions():
    return [QueryDefinition('moodle_bonus.opening', opening_state),
            QueryDefinition('moodle_bonus.final', final_state)]


def grade_bonus_command(points, mode='offset'):
    """Submit the same ordinary Moodle forms through the teacher's HTTP session."""
    source = r'''import http.cookiejar,json,pathlib,re,urllib.parse,urllib.request
from html.parser import HTMLParser
class Page(HTMLParser):
 def __init__(self,html):
  super().__init__(convert_charrefs=True);self.forms=[];self.form=None;self.links=[];self.items=[];self.select=None;self.textarea=None;self.feed(html)
 def handle_starttag(self,tag,attrs):
  a=dict(attrs)
  if tag=='a' and a.get('href'):self.links.append(a['href'])
  if tag=='tr' and 'item' in a.get('class','').split() and 'courseitem' not in a.get('class','').split():self.items.append(a['data-itemid'])
  if tag=='form':self.form={'action':a.get('action',''),'fields':{}};self.forms.append(self.form)
  if self.form is None:return
  if tag=='input' and a.get('name') and 'disabled' not in a:
   kind=a.get('type','text');name=a['name']
   if kind in ('checkbox','radio') and 'checked' not in a:return
   if name=='cancel':return
   self.form['fields'][name]=a.get('value','')
  if tag=='select' and a.get('name') and 'disabled' not in a:self.select={'name':a['name'],'first':None,'chosen':None}
  if tag=='option' and self.select is not None:
   v=a.get('value','')
   if self.select['first'] is None:self.select['first']=v
   if 'selected' in a:self.select['chosen']=v
  if tag=='textarea' and a.get('name'):self.textarea=a['name'];self.form['fields'][a['name']]=''
 def handle_endtag(self,tag):
  if tag=='select' and self.select is not None:
   x=self.select;self.form['fields'][x['name']]=x['chosen'] if x['chosen'] is not None else x['first'];self.select=None
  if tag=='textarea':self.textarea=None
  if tag=='form':self.form=None
 def handle_data(self,text):
  if self.textarea is not None:self.form['fields'][self.textarea]+=text
c=json.loads(pathlib.Path(CONFIG).read_text())
opener=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
def get(url):return opener.open(url,timeout=40).read().decode()
def post(url,fields):return opener.open(url,urllib.parse.urlencode(fields).encode(),timeout=40).read().decode()
login=c['url']+'/login/index.php';html=get(login)
f=next(f for f in Page(html).forms if 'username' in f['fields'])
f['fields'].update(username=c['username'],password=c['password'])
html=post(urllib.parse.urljoin(login,f['action']),f['fields'])
sesskey=re.search(r'"sesskey"\s*:\s*"([^"]+)"',html).group(1)
request=urllib.request.Request(c['url']+'/lib/ajax/service.php?sesskey='+sesskey,
 data=json.dumps([{'index':0,'methodname':'core_course_get_enrolled_courses_by_timeline_classification','args':{'classification':'all'}}]).encode(),headers={'Content-Type':'application/json'})
reply=json.load(opener.open(request,timeout=40))[0]
if reply.get('error'):raise RuntimeError(reply)
course=next(course for course in reply['data']['courses'] if 'Lab reports' in course['fullname'])
if MODE=='offset':
 tree=c['url']+'/grade/edit/tree/index.php?id='+str(course['id'])
 item=Page(get(tree)).items[0]
 url=c['url']+'/grade/edit/tree/item.php?id='+item+'&courseid='+str(course['id'])
 f=next(f for f in Page(get(url)).forms if 'plusfactor' in f['fields'])
 f['fields']['plusfactor']=POINTS
else:
 courseurl=c['url']+'/course/view.php?id='+str(course['id'])
 assignment=next(urllib.parse.urljoin(courseurl,a) for a in Page(get(courseurl)).links if '/mod/assign/view.php?' in a)
 url=assignment+'&action=grading&quickgrading=1'
 f=next(f for f in Page(get(url)).forms if any(re.fullmatch(r'quickgrade_\d+',k) for k in f['fields']))
 for name,value in list(f['fields'].items()):
  if re.fullmatch(r'quickgrade_\d+',name):f['fields'][name]=float(value)+POINTS
result=post(urllib.parse.urljoin(url,f['action']),f['fields'])
print(result)
'''.replace('CONFIG', repr(TEACHER_CONFIG)).replace('MODE', repr(mode)).replace('POINTS', str(points))
    return shlex.join(['python3', '-c', source])


def offset_command(points):
    return grade_bonus_command(points, 'offset')


def quick_bonus_command(points):
    return grade_bonus_command(points, 'quick')
