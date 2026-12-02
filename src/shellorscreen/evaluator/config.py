"""Endpoint configuration and geometry; no inferred coordinate calibration."""
import base64
import io
import json
import os
import math
from functools import lru_cache
from urllib.parse import urlsplit
from shellorscreen.paths import ROOT
from pathlib import Path
from shellorscreen.screen_protocol import ScreenGeometry


@lru_cache(maxsize=1)
def frozen_tasks():
    with (ROOT / 'release/tasks.jsonl').open() as index:
        return {row['instance_id']: ROOT / row['task'] for row in map(json.loads, index)}


def http_url(value):
    url = urlsplit(value)
    if url.scheme not in ('http', 'https') or not url.hostname or url.port == 0:
        raise ValueError(f'Expected an HTTP(S) endpoint, got {value!r}')
    return url


def load_model(path):
    cfg = json.loads(Path(path).read_text())
    if not isinstance(cfg, dict):
        raise ValueError('Model configuration must be a JSON object')
    if 'api_key' in cfg:
        raise ValueError('Set api_key_env to the name of the model key environment variable')
    if not isinstance(cfg.get('model'), str) or not cfg['model'].strip():
        raise ValueError('Missing model ID')
    http_url(cfg['base_url'])
    api = cfg['api_type']
    if api not in ('responses', 'chat_completions', 'messages', 'interactions'):
        raise ValueError('api_type must be responses, chat_completions, messages or interactions')
    key_env = cfg.get('api_key_env')
    for field in ('request_headers', 'request_headers_env', 'request_parameters'):
        if not isinstance(cfg.get(field, {}), dict):
            raise ValueError(f'{field} must be an object')
    for variable in ([key_env] if key_env else []) + list(cfg.get('request_headers_env', {}).values()):
        if not os.environ.get(variable):
            raise ValueError(f'Set the model credential in {variable}')
    screen = cfg['screen']
    if screen['detail'] not in ('auto', 'low', 'high', 'original'):
        raise ValueError('Unknown screenshot detail')
    if screen.get('coordinates', 'image_pixels') != 'image_pixels':
        raise ValueError('The frozen tools use screenshot pixels')
    if ('width' in screen) != ('height' in screen):
        raise ValueError('Specify both screen width and height')
    for obj, names in ((screen, ('width', 'height', 'max_long_edge', 'max_short_edge')),
                       (cfg, ('max_output_tokens', 'signature_attempts'))):
        for name in names:
            if name in obj and (type(obj[name]) is not int or obj[name] <= 0):
                raise ValueError(f'{name} must be a positive integer')
    if 'context_window' in cfg:
        window = cfg['context_window']
        http_url(window['tokenize_url'])
        if type(window['tokens']) is not int or window['tokens'] <= 0:
            raise ValueError('context_window.tokens must be a positive integer')
    timeout = float(cfg.get('request_timeout_seconds', 300))
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError('request_timeout_seconds must be positive and finite')
    model = cfg['model']
    expected = cfg.get('expected_model', model)
    gateway = dict(base_url=cfg['base_url'], model=model, api_key=os.environ.get(key_env, '') if key_env else '',
                   native_api=api, sampling='server-default', provider='openai-compatible',
                   credential_source='env:'+key_env if key_env else 'none',
                   request_headers=cfg.get('request_headers', {}), request_headers_env=cfg.get('request_headers_env', {}))
    return cfg, dict(alias=cfg.get('name', model), requested_model=model, expected_model=expected,
                     image_model=expected, gateway=gateway, transport=api+'-native-tools', screen=screen,
                     screen_coordinates=cfg.get('screen_coordinates', True),
                     request_parameters=cfg.get('request_parameters', {}),
                     context_window=cfg.get('context_window'), session_affinity=cfg.get('session_affinity'),
                     signature_attempts=cfg.get('signature_attempts'), request_timeout_seconds=timeout,
                     timed_gateway_retry_policy=cfg.get('timed_gateway_retry_policy'),
                     max_output_tokens=cfg.get('max_output_tokens', 32768 if cfg.get('open_source_reasoning') else 8192))


def prepare_configured_screen(data, spec):
    from PIL import Image
    with Image.open(io.BytesIO(data)) as im:
        width, height = im.size
        if spec.get('width') and spec.get('height'):
            size = (int(spec['width']), int(spec['height']))
        else:
            scale = min(1., spec.get('max_long_edge', max(im.size))/max(im.size),
                        spec.get('max_short_edge', min(im.size))/min(im.size))
            size = (int(width*scale), int(height*scale))
        if size != im.size:
            out=io.BytesIO();im.resize(size, Image.Resampling.LANCZOS).save(out, format='PNG')
            data=out.getvalue()
    geometry=ScreenGeometry(width, height, *size, spec['detail'])
    return {'type':'image_url','image_url':{'url':'data:image/png;base64,'+base64.b64encode(data).decode(),
                                           'detail':spec['detail']}}, geometry
