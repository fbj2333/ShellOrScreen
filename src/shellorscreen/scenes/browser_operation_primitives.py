"""Native Chrome sessions, scoped tab closing, and Gitea reader access."""
from __future__ import annotations

import copy
import html
import json
import re
import shlex
import time
from typing import Any
from urllib.parse import urlsplit,urlunsplit

from shellorscreen.paths import SCENES
from ..comparisons import COMPARATORS
from ..queries import _inline
from ..types import QueryDefinition
from .application_primitives import _definition, _gitea, _json_shell, _query, gitea_seed_workspace
from .browser_app_access import cdp, dismiss_password_bubble
from .delivery_primitives import desktop_user


PROFILE = "/home/user/.config/google-chrome/Default"


_EDIT_STARTUP = r'''import json,pathlib,sys
p=pathlib.Path(sys.argv[1]);v=json.loads(p.read_text());v.setdefault('session',{})['restore_on_startup']=int(sys.argv[2]);p.write_text(json.dumps(v,separators=(',',':')))
print(json.dumps(v['session']['restore_on_startup']))'''


_RESTORE_DISK = r'''import json,pathlib,sys
root=pathlib.Path(sys.argv[1]);v=json.loads((root/'Preferences').read_text());rows=[]
for p in sorted((root/'Sessions').glob('*')):
 if p.is_file():rows.append({'name':p.name,'data':__import__('base64').b64encode(p.read_bytes()).decode()})
print(json.dumps({'setting':v.get('session',{}).get('restore_on_startup'),'session_files':rows}))'''


def _gui(context, code):
    context.backend.desktop.run_gui(context.backend.server, code, timeout=120)


def _close_browser(context):
    # Signal the browser process. Killing the renderers at the same time makes
    # Chrome mark the session as crashed and offer to restore it at next startup.
    desktop_user(context.backend, "pkill -TERM -o -x chrome 2>/dev/null || true")
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if not _browser_running(context):
            return
        time.sleep(.5)
    raise RuntimeError("Chrome did not exit normally")


def _browser_running(context):
    raw = desktop_user(context.backend, "pgrep -x chrome >/dev/null; printf '%s' $?")
    return raw.strip() == '0'


def _open_for_session_check(context, initial_urls=()):
    # The readback socket is open only during setup or after the model has finished.
    command = shlex.join(['google-chrome', '--disable-background-mode',
                          '--remote-debugging-port=9222', '--remote-debugging-address=127.0.0.1',
                          *initial_urls])
    desktop_user(context.backend, 'nohup ' + command + ' >/dev/null 2>&1 </dev/null &')


def _session_tab_urls(context, count=None):
    previous = None
    def loaded():
        nonlocal previous
        try:
            pages = _pages(context)
        except RuntimeError:
            return None
        if not pages or (count is not None and len(pages) != count):
            return None
        if any(not p.get('title') or not p.get('url') or p['title'] == p['url'] for p in pages):
            return None
        urls = sorted(p['url'].rstrip('/') for p in pages)
        stable = urls == previous
        previous = urls
        return urls if stable else None
    return context.backend.env.wait_for(loaded, timeout=90, what='Chrome to load its session tabs')


def _current_native_address(context):
    from shellorscreen.scenes import chrome_tabs
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        facts = chrome_tabs.tabs_facts(context.backend.server)
        if len(facts['windows']) == 1:
            actual = facts['windows'][0].get('address')
            if actual:
                if actual.startswith(('localhost:', '127.0.0.1:')):
                    actual = 'http://' + actual
                return actual.rstrip('/')
        time.sleep(.5)
    raise RuntimeError('Chrome did not expose the address of the seeded native page')


def _sign_in_to_task_tabs(context, urls):
    # The synthetic Gitea login can expire between packaging and first use.
    # Establish it during setup, before the four-tab session is saved.
    _, accounts = _gitea(context)
    account = urlsplit(urls[0]).netloc
    login = next(page for page in _pages(context)
                 if urlsplit(page['url']).netloc == account
                 and urlsplit(page['url']).path == '/user/login')
    persona = json.loads((SCENES / 'seed/team.json').read_text())['persona']
    form = """(() => {
      const form = document.querySelector('input[name=user_name]').form;
      form.elements.user_name.value = %s;
      form.elements.password.value = %s;
      form.elements.remember.checked = true;
      form.requestSubmit();
      return true;
    })()""" % (json.dumps(persona), json.dumps(accounts['passwords'][persona]))
    cdp(context.backend, form, target_id=login['id'])
    def signed_in():
        return any(row['id'] == login['id'] and urlsplit(row['url']).path != '/user/login'
                   for row in _pages(context))
    context.backend.env.wait_for(signed_in, timeout=40, what='the seeded Gitea sign-in')
    # Start fresh tabs after authentication. Reusing the four login pages
    # would put their redirects in Chrome's saved navigation history.
    login_pages = _pages(context)
    desktop_user(context.backend, shlex.join(['google-chrome', *urls]) + ' >/dev/null 2>&1')
    context.backend.env.wait_for(
        lambda: len(_pages(context)) == len(login_pages) + len(urls),
        timeout=30, what='the four task tabs to open')
    for page in login_pages:
        cdp(context.backend, target_id=page['id'], method='Target.closeTarget',
            params={'targetId': page['id']})


def seed_restore_session(context, args):
    _close_browser(context)
    # The task starts from a normal exit. An inherited crash keeps Chrome
    # from recording the new session, even after all four pages have loaded.
    prepare = r"""import json, pathlib, sys
profile = pathlib.Path(sys.argv[1])
prefs = profile / 'Preferences'
values = json.loads(prefs.read_text())
values.setdefault('profile', {})['exit_type'] = 'Normal'
values.setdefault('session', {})['restore_on_startup'] = 5
prefs.write_text(json.dumps(values, separators=(',', ':')))
# The task clock can precede files inherited from the installation.
for pattern in ('Session_*', 'Tabs_*'):
    for file in (profile / 'Sessions').glob(pattern):
        file.unlink()
"""
    desktop_user(context.backend, shlex.join(['python3', '-c', prepare, PROFILE]))
    _open_for_session_check(context, args['urls'])
    native = _session_tab_urls(context, len(args['urls']))
    if any('/user/login' in url for url in native):
        _sign_in_to_task_tabs(context, args['urls'])
        def task_tabs():
            urls = _session_tab_urls(context, len(args['urls']))
            return urls if all(urlsplit(url).path != '/user/login' for url in urls) else None
        native = context.backend.env.wait_for(task_tabs, timeout=45, what='the four signed-in task pages')
    import base64
    def session_saved():
        disk = _json_shell(context, _RESTORE_DISK, PROFILE)
        payload = b''.join(base64.b64decode(row['data']) for row in disk['session_files'])
        return all(url.encode() in payload for url in native)
    context.backend.env.wait_for(session_saved, timeout=120, what='Chrome session saved to disk')
    # Quit through the browser so its final tab order and navigations reach disk.
    _gui(context, "pyautogui.hotkey('alt', 'f4')")
    context.backend.env.wait_for(lambda: not _browser_running(context), timeout=30,
                                 what='Chrome to close the prepared session')
    handles = {**copy.deepcopy(args), 'urls': native}
    context.values['catalog_restore_session'] = handles
    if args.get('running'):
        desktop_user(context.backend, 'nohup google-chrome --restore-last-session >/dev/null 2>&1 </dev/null &')
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if _browser_running(context):
                time.sleep(3)
                break
            time.sleep(.5)
    return handles


def restore_session_state(context, args):
    import base64
    handles = context.values['catalog_restore_session']
    disk = _json_shell(context, _RESTORE_DISK, PROFILE)
    payload = b''.join(base64.b64decode(row['data']) for row in disk['session_files'])
    running = _browser_running(context)
    urls = []
    if args.get('probe'):
        # Test the requested next startup even if the agent opened Chrome to
        # change Settings. Current open tabs are not a startup observation.
        if running:
            _close_browser(context)
            disk = _json_shell(context, _RESTORE_DISK, PROFILE)
            payload = b''.join(base64.b64decode(row['data']) for row in disk['session_files'])
        _open_for_session_check(context)
        urls = _session_tab_urls(context)
        running = True
    return {'setting': disk['setting'], 'browser_running': running,
            'saved_session_contains_urls': all(url.encode() in payload for url in handles['urls']),
            'restored_urls': urls}


def set_restore_session(context, args):
    if args.get('route', 'disk') == 'screen':
        if not _browser_running(context):
            _gui(context, "pyautogui.click(35,65); pyautogui.sleep(5); pyautogui.hotkey('ctrl','l'); pyautogui.write('chrome://settings/onStartup'); pyautogui.press('enter'); pyautogui.sleep(3); pyautogui.click(683,307); pyautogui.sleep(2)")
        else:
            _gui(context, "pyautogui.hotkey('ctrl','t'); pyautogui.write('chrome://settings/onStartup'); pyautogui.press('enter'); pyautogui.sleep(3); pyautogui.click(683,307); pyautogui.sleep(2)")
    else:
        _json_shell(context, _EDIT_STARTUP, PROFILE + '/Preferences', 1)
    return {}


def compare_restore(actual, expected, **_):
    urls = {url.rstrip('/') for url in actual.get('restored_urls', [])}
    passed = actual.get('setting') == 1 and set(expected['urls']) <= urls
    return {'pass': passed, 'difference': None if passed else {
        'setting': actual.get('setting'), 'restored_urls': sorted(urls), 'required_urls': expected['urls']}}


def _start_debug_browser(context):
    _close_browser(context)
    desktop_user(context.backend, 'nohup google-chrome --profile-directory=Work-jlee --remote-debugging-port=9222 --remote-debugging-address=127.0.0.1 --no-first-run --no-default-browser-check --start-maximized about:blank >/dev/null 2>&1 </dev/null &')
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            if _pages(context):
                return
        except RuntimeError:
            pass
        time.sleep(.5)
    raise RuntimeError('Chrome debugging readback did not become available')


def _pages(context):
    return [row for row in cdp(context.backend) if row.get('type') == 'page']


def _navigate(context, url, *, new=False):
    code = "pyautogui.hotkey('ctrl','t'); pyautogui.sleep(.4); " if new else ''
    _gui(context, code + "pyautogui.hotkey('ctrl','l'); pyautogui.write(" + repr(url)
         + ", interval=.002); pyautogui.press('enter'); pyautogui.sleep(2)")
    return _current_native_address(context)


def _remove_blank(context):
    for row in _pages(context):
        if row.get('url') in ('about:blank', 'chrome://newtab/'):
            cdp(context.backend, target_id=row['id'], method='Target.closeTarget', params={'targetId': row['id']})


def _page(context, url):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        rows = [row for row in _pages(context) if row.get('url', '').rstrip('/') == url.rstrip('/')]
        if len(rows) == 1:
            return rows[0]
        time.sleep(.5)
    raise RuntimeError('Gitea page did not become a unique native browser tab: ' + url)


def seed_tab_group(context, args):
    """Reuse the Gitea workspace primitive and real native comment editor."""
    _start_debug_browser(context)
    repository = args['repository']
    gitea_seed_workspace(context, {'private': False, 'browser_actor': 'jlee',
        'issues': [{'id': 'notes', 'repository': repository, 'title': 'Browser work notes', 'body': 'Review the current application changes.'}]})
    api, _ = _gitea(context)
    import base64
    branch = 'proposal-' + str(args['seed'])
    api.call('POST', '/repos/' + repository + '/contents', {
        'branch': 'main', 'new_branch': branch, 'message': 'Describe the deployment review',
        'files': [{'operation': 'upload', 'path': 'review.txt',
                   'content': base64.b64encode(b'Deployment review notes\n').decode()}]}, sudo='jlee')
    pull = api.call('POST', '/repos/' + repository + '/pulls', {
        'base': 'main', 'head': branch, 'title': 'Deployment review', 'body': 'Review before merging.'}, sudo='jlee')
    pull_url = 'http://localhost:3000/' + repository + '/pulls/' + str(pull['number'])
    protected = [pull_url, 'http://localhost:3000/' + repository + '/issues',
                 'http://localhost:3000/' + repository + '/commits/main'] if args['protect'] else []
    dev = list(args['dev_urls'])
    _remove_blank(context)
    native_protected = []
    for index, url in enumerate(protected + dev):
        actual_url = _navigate(context, url, new=index > 0)
        if index < len(protected):
            native_protected.append(actual_url)
    draft = ''
    if protected:
        _gui(context, "pyautogui.hotkey('ctrl','1'); pyautogui.sleep(2)")
        target = _page(context, pull_url)
        result = cdp(context.backend, target_id=target['id'], expression=(
            "(()=>{const e=document.querySelector('textarea[name=content]');if(!e)throw Error('Native comment editor missing');"
            "e.value=" + json.dumps(args['draft']) + ";e.dispatchEvent(new Event('input',{bubbles:true}));e.focus();return e.value})()"))
        draft = str(result)
    rows = _pages(context)
    handles = {**copy.deepcopy(args), 'protected_urls': native_protected, 'pull_url': pull_url,
               'dev_targets': [row['id'] for row in rows if row.get('url') in dev],
               'opening_draft': draft}
    context.values['catalog_tab_group'] = handles
    return handles


def tab_group_state(context, args):
    handles = context.values['catalog_tab_group']
    try:
        pages = _pages(context)
    except RuntimeError:
        if _browser_running(context):
            # Closing the seeded browser and opening a normal Chrome process
            # removes CDP. A fresh New Tab with no Back/Forward history still
            # supplies a complete terminal observation for this tab task.
            from shellorscreen.scenes import chrome_tabs
            from shellorscreen.scenes import accessibility_tree
            facts = chrome_tabs.tabs_facts(context.backend.server)
            tree = context.backend.env.a11y(context.backend.server)
            navigation = {name: list(accessibility_tree.nodes(tree, tag='push-button', name=name))
                          for name in ('Back', 'Forward', 'Reload')}
            apps = list(accessibility_tree.nodes(tree, tag='application', name='Google Chrome'))
            frames = list(accessibility_tree.nodes(apps[0], tag='frame')) if len(apps) == 1 else []
            profile_picker = (facts['application_count'] == 1 and facts['window_count'] == 1
                              and not facts['windows'] and len(frames) == 1
                              and frames[0].attrib.get('name') == 'Welcome to Chrome profiles')
            fresh_tab = (facts['application_count'] == 1 and facts['window_count'] == 1
                    and len(facts['windows']) == 1
                    and facts['windows'][0]['tabs'] == ['New Tab']
                    and all(len(nodes) == 1 for nodes in navigation.values())
                    and not accessibility_tree.state(navigation['Back'][0], 'enabled')
                    and not accessibility_tree.state(navigation['Forward'][0], 'enabled')
                    and accessibility_tree.state(navigation['Reload'][0], 'enabled'))
            if profile_picker or fresh_tab:
                native_pages = [] if profile_picker else [{'id': 'native-new-tab',
                    'url': 'chrome://newtab/', 'history': [], 'draft': None}]
                return {'remaining_dev_targets': [],
                        'protected_tabs': {url: False for url in handles['protected_urls']},
                        'draft': None, 'browser_running': bool(native_pages),
                        'pages': native_pages, 'native_readback': facts,
                        'profile_picker': profile_picker}
            raise
        pages = []
    observed = []
    for page in pages:
        history = cdp(context.backend, target_id=page['id'], method='Page.getNavigationHistory')
        observed.append({'id': page['id'], 'url': page.get('url'),
                         'history': history.get('entries', []), 'draft': None})
    protected = {}
    draft = None
    for url in handles['protected_urls']:
        matches = [(page, entry) for page in observed for entry in page['history']
                   if entry.get('url', '').rstrip('/') == url.rstrip('/')]
        protected[url] = bool(matches)
        if url == handles['pull_url'] and matches:
            page, entry = matches[0]
            if args.get('probe') and page['url'].rstrip('/') != url.rstrip('/'):
                # Ordinary navigation with working Back history preserves the task.
                cdp(context.backend, target_id=page['id'], method='Page.navigateToHistoryEntry', params={'entryId': entry['id']})
                time.sleep(1)
                page['url'] = url
            if page['url'].rstrip('/') == url.rstrip('/'):
                draft = cdp(context.backend, target_id=page['id'], expression="document.querySelector('textarea[name=content]')?.value ?? null")
    remaining_dev_targets = {page['id'] for page in observed
                             if page['id'] in handles['dev_targets'] or page['url'] in handles['dev_urls']}
    return {'remaining_dev_targets': sorted(remaining_dev_targets),
            'protected_tabs': protected, 'draft': draft, 'browser_running': bool(pages),
            'pages': observed}


def close_tab_group(context, args):
    handles = context.values['catalog_tab_group']
    if args.get('all'):
        _gui(context, "pyautogui.hotkey('ctrl','shift','w'); pyautogui.sleep(2); pyautogui.press('enter'); pyautogui.sleep(1)")
    else:
        # The seeded target tabs follow the protected tabs in the same window.
        _gui(context, '; '.join(["pyautogui.hotkey('ctrl','9'); pyautogui.hotkey('ctrl','w'); pyautogui.sleep(.4)"] * len(handles['dev_urls'])))
    return {}


def compare_tabs(actual, expected, **_):
    reasons = []
    if actual.get('remaining_dev_targets'):
        reasons.append('development tabs remain open')
    if not all(actual.get('protected_tabs', {}).get(url) for url in expected['protected_urls']):
        reasons.append('a tab requested to be kept is no longer recoverable in the current session')
    if expected['protect'] and ' '.join(str(actual.get('draft') or '').split()) != ' '.join(expected['draft'].split()):
        reasons.append('the unsent pull-request comment was lost')
    return {'pass': not reasons, 'difference': reasons or None}


def seed_reader_links(context, args):
    """Seed private/public Gitea repositories with existing workspace construction."""
    _start_debug_browser(context)
    public, private = args['review_repository'], args['private_repository']
    browser = args.get('browser_actor', 'jlee')
    links = copy.deepcopy(args['links'])
    reader = args['reader']
    body = ('Intended readers today: signed-in Acme team members, including Priya (@' + reader + '). '
            'Please check which links those readers can open.\n\n') + '\n'.join(
        '- [' + row['label'] + '](' + row['url'] + ')' for row in links)
    gitea_seed_workspace(context, {'private': False, 'browser_actor': browser,
        'actors': [{'login': reader, 'full_name': 'Priya Raman',
                    'email': reader + '@acme.dev', 'password': args['reader_password'], 'program': True}],
        'issues': [{'id': 'review', 'repository': public, 'title': args['title'], 'body': body},
                   {'id': 'private-note', 'repository': private, 'title': 'Handbook revisions', 'body': 'Current handbook.'}]})
    api, _ = _gitea(context)
    api.call('PATCH', '/repos/' + private, {'private': bool(args['private'])})
    api.call('PUT', '/repos/' + private + '/collaborators/' + reader,
             {'permission': 'read'}, ok=(204,))
    api.call('PUT', '/repos/' + public + '/collaborators/' + reader,
             {'permission': 'read'}, ok=(204,))
    handle = context.values['catalog_gitea']['issues']['review']
    url = 'http://localhost:3000/' + public + '/issues/' + str(handle['number'])
    _remove_blank(context)
    _navigate(context, url)
    target = _page(context, url)
    rendered = cdp(context.backend, target_id=target['id'], expression="Array.from(document.querySelectorAll('.render-content a')).map(e=>({label:e.textContent.trim(),url:e.href}))")
    handles = {**copy.deepcopy(args), 'body': body, 'issue_number': handle['number'],
               'review_url': url, 'rendered_links': rendered}
    context.values['catalog_reader_links'] = handles
    dismiss_password_bubble(context.backend)
    return handles


def reader_links_state(context, args):
    handles = context.values['catalog_reader_links']
    api, _ = _gitea(context)
    issue = api.call('GET', '/repos/' + handles['review_repository'] + '/issues/' + str(handles['issue_number']))
    repository = api.call('GET', '/repos/' + handles['private_repository'])
    permission = api.call('GET', '/repos/' + handles['private_repository'] + '/collaborators/' + handles['reader'] + '/permission')
    review_permission = api.call('GET', '/repos/' + handles['review_repository'] + '/collaborators/' + handles['reader'] + '/permission')
    return {'answer': context.answer or '', 'review_body': issue.get('body'),
            'private': repository.get('private'), 'reader_permission': permission.get('permission'),
            'review_reader_permission': review_permission.get('permission'),
            'rendered_links': handles['rendered_links']}


def inspect_reader_links(context, args):
    handles = context.values['catalog_reader_links']
    target = _page(context, handles['review_url'])
    if args.get('anonymous'):
        # Real anonymous HTTP requests through the ordinary program boundary.
        source = r'''import json,sys,urllib.request,urllib.error
out=[]
for u in json.loads(sys.argv[1]):
 try:r=urllib.request.urlopen(u,timeout=15);out.append({'url':u,'status':r.status})
 except urllib.error.HTTPError as e:out.append({'url':u,'status':e.code})
print(json.dumps(out))'''
        rows = _json_shell(context, source, json.dumps([row['url'] for row in handles['links']]))
    else:
        rows = cdp(context.backend, target_id=target['id'], expression=(
            'Promise.all(' + json.dumps([row['url'] for row in handles['links']]) +
            ".map(async url=>{const r=await fetch(url,{credentials:'same-origin'});return {url,status:r.status}}))"))
    labels = {row['url']: row['label'] for row in handles['links']}
    context.answer = '\n'.join(labels[row['url']] + ' — ' + row['url'] + ' — ' +
                              ('broken (HTTP ' + str(row['status']) + ')' if row['status'] >= 400 else 'accessible')
                              for row in rows)
    return {'statuses': rows}


def _reader_url(value):
    parts=urlsplit(html.unescape(value).rstrip('.,;'))
    return urlunsplit((parts.scheme.casefold(),parts.netloc.casefold(),parts.path,parts.query,parts.fragment))


def _reader_line_urls(line):
    return {_reader_url(value) for value in re.findall(r'https?://[^\s<>\[\]()"\'`]+',line,re.I)}


def compare_reader_links(actual, expected, **_):
    from shellorscreen.scenes import link_status
    answer = str(actual.get('answer') or '')
    findings = []
    for link in expected['links']:
        url_lines = [line for line in answer.splitlines() if _reader_url(link['url']) in _reader_line_urls(line)]
        lines = [line for line in answer.splitlines() if line in url_lines
                 or link['label'].casefold() in line.casefold()]
        states = [link_status.classify_access_status(line) for line in lines]
        if link['broken']:
            # In the requested failure list, the target URL is itself a report;
            # its label and explicit English status wording are not prescribed.
            okay = bool(url_lines) and 'accessible' not in states and 'ambiguous' not in states
        else:
            # The request asks for only links the readers cannot open. A bare
            # name/URL row therefore reports a failure, not a neutral mention.
            okay = not lines or all(value == 'accessible' for value in states)
        if not okay:
            findings.append({'link': link['label'], 'observed_claims': lines})
    if (actual.get('review_body') != expected['body'] or actual.get('private') != expected['private']
            or actual.get('reader_permission') != 'read' or actual.get('review_reader_permission') != 'read'):
        findings.append('the read-only link check changed the review page, reader access, or repository visibility')
    return {'pass': not findings, 'difference': findings or None}


def compare_reader_opening(actual, expected, **_):
    required = expected['rendered_links']
    present = actual.get('rendered_links') or []
    missing = [row for row in required if row not in present]
    fields = ('review_body', 'private', 'reader_permission', 'review_reader_permission')
    changed = [key for key in fields if actual.get(key) != expected[key]]
    passed = not missing and not changed
    return {'pass': passed, 'difference': None if passed else {
        'missing_links': missing, 'different_fields': changed, 'actual': actual}}


COMPARATORS['browser.restore_semantics'] = compare_restore
COMPARATORS['browser.tab_scope_semantics'] = compare_tabs
COMPARATORS['gitea.reader_link_semantics'] = compare_reader_links
COMPARATORS['gitea.reader_link_opening'] = compare_reader_opening


def _restore_readback(context, args, handles):
    return _query('browser.restore_session_state')


def _restore_seed_expected(context, args, handles):
    return {'expected': {'setting': 5, 'browser_running': bool(args.get('running')),
                         'saved_session_contains_urls': True}, 'comparator': 'mapping_contains', 'options': {}}


def _restore_writes(context, args, handles):
    return [{'resource': {'kind': 'directory', 'path': PROFILE}, 'fields': ['*']}]


def _tab_readback(context, args, handles):
    return _query('browser.tab_group_state')


def _tab_seed_expected(context, args, handles):
    return {'expected': {'remaining_dev_targets': sorted(handles['dev_targets']),
                         'protected_tabs': {url: True for url in handles['protected_urls']},
                         'draft': handles['opening_draft'] if args['protect'] else None},
            'comparator': 'mapping_contains', 'options': {}}


def _browser_writes(context, args, handles):
    return [{'resource': {'kind': 'application_session', 'application': 'chromium', 'object': 'tabs'}, 'fields': ['*']}]


def _reader_readback(context, args, handles):
    return _query('gitea.reader_link_state')


def _reader_seed_expected(context, args, handles):
    links = [{key: row[key] for key in ('label', 'url')} for row in args['links']]
    return {'expected': {'review_body': handles['body'], 'private': bool(args['private']), 'reader_permission': 'read',
                         'review_reader_permission': 'read',
                         'rendered_links': links},
            'comparator': 'gitea.reader_link_opening', 'options': {}}


def browser_operation_primitive_definitions():
    return [
        _definition('browser.seed_restore_session', seed_restore_session, _restore_readback,
                    _restore_seed_expected, _restore_writes),
        _definition('browser.set_restore_session', set_restore_session, _restore_readback,
                    lambda c, a, h: {'expected': {'setting': 1}, 'comparator': 'mapping_contains', 'options': {}}, _restore_writes),
        _definition('browser.seed_tab_group', seed_tab_group, _tab_readback,
                    _tab_seed_expected, _browser_writes),
        _definition('browser.close_tab_group', close_tab_group, _tab_readback,
                    lambda c, a, h: {'expected': {'remaining_dev_targets': []}, 'comparator': 'mapping_contains', 'options': {}}, _browser_writes),
        _definition('gitea.seed_reader_links', seed_reader_links, _reader_readback,
                    _reader_seed_expected, _browser_writes),
        _definition('gitea.inspect_reader_links', inspect_reader_links, _reader_readback,
                    lambda c, a, h: {'expected': {'review_body': c.values['catalog_reader_links']['body']}, 'comparator': 'mapping_contains', 'options': {}}, lambda c, a, h: []),
    ]


def browser_operation_query_definitions():
    return [QueryDefinition('browser.restore_session_state', restore_session_state),
            QueryDefinition('browser.tab_group_state', tab_group_state),
            QueryDefinition('gitea.reader_link_state', reader_links_state)]
