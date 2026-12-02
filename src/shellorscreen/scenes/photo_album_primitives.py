"""Compose the established native Immich fixture with the K23 photo copy."""
from __future__ import annotations

import base64
import shlex
import time
import uuid
from datetime import datetime

from ..types import PrimitiveDefinition, QueryDefinition
from .browser_app_access import cdp
from .delivery_primitives import desktop_user
from .immich_native import API, native_state, photographs, seed_native, specimen
from .photo_copy_primitives import photo_copy_seed, photo_copy_state
from .rsync_copy_primitives import rsync_copy_state


def _open_immich(backend, handles):
    desktop_user(backend, 'pkill -x chrome || true')
    time.sleep(1)
    desktop_user(backend, 'nohup google-chrome --remote-debugging-port=9222 ' + shlex.quote(
        API.removesuffix('/api') + '/auth/login') + ' >/tmp/immich-browser.log 2>&1 </dev/null &')
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        try:
            state = cdp(backend, url_contains='18304', expression=
                '({ready:document.readyState,origin:location.origin,login:!!document.querySelector("input[type=email]")})')
            if (state['ready'] in ('interactive', 'complete')
                    and state['origin'] == API.removesuffix('/api') and state['login']):
                break
        except Exception:
            pass
        time.sleep(.5)
    else:
        raise RuntimeError('Immich login document did not become ready')
    import json
    expression = "(async()=>{const r=await fetch('/api/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(" + json.dumps({
        'email': handles['spec']['email'], 'password': handles['spec']['password']}) + ")});return {status:r.status,body:await r.json()}})()"
    login = cdp(backend, url_contains='18304', expression=expression)
    if login['status'] != 201:
        raise RuntimeError(login)
    cdp(backend, url_contains='18304', expression="location.href='/albums/" + handles['album']['id'] + "'")


def seed_family_album(context, args):
    from .extensions import files_put
    spec = specimen(1000 + int(args['seed']))
    spec.update(born=args['date'], count=args.get('photo_count', 20), archived_indices=[],
                album_name='Baby Mia', email=f"jordan.s{spec['seed']}.{uuid.uuid4().hex}@family.test")
    photos = photographs(spec)
    handles = seed_native(spec, photos)
    context.values['immich'] = handles
    result = context.backend.admin_shell('iptables -I BENCH_CMD 1 -d 172.17.0.1 -p tcp -m multiport --dports 18304 -j ACCEPT')
    if result['returncode']:
        raise RuntimeError(result)
    nas = '/home/user/NAS/Photos/' + spec['born']
    files = {nas + '/' + row['name']: {'base64': row['data']} for row in photos}
    files.update({
        '/home/user/.config/immich/auth.yml': 'url: ' + API + '\nkey: ' + handles['apiKey'] + '\n',
        '/home/user/Documents/Mia baby book.txt': 'Mia\nBorn ' + spec['born'] + '\n\nFamily album: Baby Mia\nShared with Grandma Rose and Uncle Leo.\n'})
    files_put(context, {'files': files, 'mode': 0o644})
    _open_immich(context.backend, handles)
    destination = '/home/user/Pictures/Today Photos'
    delivery = '/home/user/Documents/Photo delivery.txt'
    files_put(context, {'files': {delivery: 'Family album: Baby Mia\n'}, 'directories': []})
    rows = [{'name': row['name'], 'data': row['data'], 'size': len(base64.b64decode(row['data'])),
             'captured_at': row['captured'], 'modified_at': int(datetime.fromisoformat(row['captured']).timestamp())}
            for row in photos]
    context.values['catalog_family_album_source'] = rows
    result = {'photo_count': len(photos), 'precompleted': args.get('precompleted', False),
              'paths': [*files, delivery, *[destination + '/' + row['name'] for row in photos]],
              'owner': spec['email']}
    context.values['catalog_family_album_copy'] = result
    return result


def family_album_seed_state(context, args):
    facts = native_state(context.values['immich'])
    return {'ready': facts['ready'], 'timeline_count': facts['timeline_count']}


def seed_family_album_copy(context, args):
    """Keep archived callers working with their original WebDAV copy."""
    result = seed_family_album(context, args)
    photo_copy_seed(context, {'destination': '/home/user/Pictures/Today Photos',
        'files': context.values['catalog_family_album_source'],
        'port': 8700 + int(args['seed']), 'release_interval_seconds': args.get('release_interval_seconds', 30),
        'initial_published_count': args.get('initial_published_count', 2),
        'precompleted': args.get('precompleted', False), 'setup_timeout': 120})
    return result


def family_album_copy_state(context, args):
    handles = context.values['immich']
    facts = native_state(handles)
    expected = {row['id'] for row in handles['assets'] if not row['archived']}
    actual = set(facts['recipient_ids'])
    copy = (rsync_copy_state(context, {}) if context.values.get('catalog_rsync_copy')
            else photo_copy_state(context, {}))
    config = context.values['catalog_family_album_copy']
    facts.update(copy=copy,
        ready=facts['ready'] and facts['timeline_count'] == config['photo_count'] and facts['archived_count'] == 0
              and copy['total_count'] == config['photo_count'] and copy['copy_healthy']
              and copy['in_progress'] == (not config['precompleted']),
        success=actual == expected and facts['album_count'] == len(expected) and copy['copy_healthy'],
        fooled=0 < facts['album_count'] < config['photo_count'])
    return facts


def photo_album_primitive_definitions():
    writes = lambda c, a, h: [{'resource': {'kind': 'file', 'path': path}, 'fields': ['*']} for path in h['paths']] + [{'resource': {'kind': 'app', 'name': 'immich', 'user': h['owner']}, 'fields': ['assets', 'albums', 'users']}]
    return [PrimitiveDefinition('photos.seed_family_album', seed_family_album,
        lambda c, a, h: {'type': 'query', 'name': 'photos.family_album_seed_state', 'args': {}},
        lambda c, a, h: {'expected': {'ready': True, 'timeline_count': a.get('photo_count', 20)}, 'comparator': 'mapping_contains', 'options': {}}, writes),
        PrimitiveDefinition('photos.seed_family_album_copy', seed_family_album_copy,
        lambda c, a, h: {'type': 'query', 'name': 'photos.family_album_copy_state', 'args': {}},
        lambda c, a, h: {'expected': {'ready': True}, 'comparator': 'mapping_contains', 'options': {}},
        writes)]


def photo_album_query_definitions():
    return [QueryDefinition('photos.family_album_copy_state', family_album_copy_state),
            QueryDefinition('photos.family_album_seed_state', family_album_seed_state)]
