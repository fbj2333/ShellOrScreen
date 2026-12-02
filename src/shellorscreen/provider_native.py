"""Native Messages and Interactions wire formats for the shared episode loop."""
from __future__ import annotations
import copy
import json
import os

APIS = {'messages', 'interactions'}
CUSTOM = {'run_shell', 'view_file', 'ask_user', 'done', 'fail'}

def headers(gateway, *, preview=False):
    value = {'Content-Type': 'application/json'}
    key = None if preview else gateway.get('api_key')
    api = gateway.get('native_api')
    if api == 'messages':
        value['anthropic-version'] = '2023-06-01'
        if key: value['x-api-key'] = key
    elif api == 'interactions':
        if key: value['x-goog-api-key'] = key
    elif key: value['Authorization'] = 'Bearer ' + key
    value.update(gateway.get('request_headers', {}))
    for name, variable in gateway.get('request_headers_env', {}).items():
        value[name] = '${' + variable + '}' if preview else os.environ[variable]
    return value

def blocks(content, api):
    if isinstance(content, str): return [{'type': 'text', 'text': content}]
    output = []
    for item in content or []:
        if item.get('type') == 'text': output.append(dict(item))
        elif item.get('type') == 'image_url':
            url = item['image_url']['url']; meta, data = url.split(',', 1)
            mime = meta.split(':', 1)[1].split(';', 1)[0]
            output.append({'type': 'image', 'source': {'type': 'base64', 'media_type': mime, 'data': data}}
                          if api == 'messages' else {'type': 'image', 'mime_type': mime, 'data': data})
    return output

def request(gateway, messages, tools, maximum, extra):
    api = gateway['native_api']; system = []; history = []
    for msg in messages:
        role = msg['role']
        if role == 'system':
            system.append(msg['content']); continue
        if '_provider_history' in msg:
            raw = copy.deepcopy(msg['_provider_history'])
            if api == 'messages': history.append({'role': 'assistant', 'content': raw})
            else: history.extend(raw)
        elif '_provider_results' in msg:
            results = copy.deepcopy(msg['_provider_results'])
            if api == 'messages': history.append({'role': 'user', 'content': results})
            else: history.extend(results)
        elif role != 'tool':
            content = blocks(msg.get('content'), api)
            if not content: content = [{'type': 'text', 'text': ' '}]
            if api == 'messages': history.append({'role': role, 'content': content})
            else: history.append({'type': 'user_input' if role == 'user' else 'model_output', 'content': content})
    custom = [t['function'] for t in tools or [] if t['function']['name'] in CUSTOM]
    if api == 'messages':
        declarations = [{'type': 'computer_toolset_20260801'}] + [
            {'name': f['name'], 'description': f.get('description', ''), 'input_schema': f['parameters']} for f in custom]
        merged = []
        for msg in history:
            if merged and merged[-1]['role'] == msg['role']: merged[-1]['content'].extend(msg['content'])
            else: merged.append(msg)
        body = {'model': gateway['model'], 'system': '\n'.join(system), 'messages': merged,
                'tools': declarations, 'max_tokens': maximum,
                'tool_choice': {'type': 'auto', 'disable_parallel_tool_use': True}, **extra}
        endpoint = '/messages'
    else:
        declarations = [{'type': 'computer_use', 'environment': 'desktop'}] + [
            {'type': 'function', **f} for f in custom]
        body = {'model': gateway['model'], 'system_instruction': '\n'.join(system), 'input': history,
                'tools': declarations, 'store': False, **extra}
        body['generation_config'] = {**body.get('generation_config', {}), 'max_output_tokens': maximum}
        endpoint = '/interactions'
    return gateway['base_url'].rstrip('/') + endpoint, body, False

def normalize(payload, api):
    if api == 'messages':
        raw = payload.get('content', []); calls = [x for x in raw if x.get('type') == 'tool_use']
        text = '\n'.join(x['text'] for x in raw if x.get('type') == 'text')
        u = payload.get('usage', {})
        usage = {'prompt_tokens': sum(u.get(k, 0) for k in ('input_tokens','cache_creation_input_tokens','cache_read_input_tokens')),
                 'completion_tokens': u.get('output_tokens', 0), 'provider_usage': u}
        length = payload.get('stop_reason') == 'max_tokens'
    else:
        raw = payload.get('steps', []); calls = [x for x in raw if x.get('type') == 'function_call']
        text = payload.get('output_text') or '\n'.join(b['text'] for x in raw if x.get('type') == 'model_output'
                                                       for b in x.get('content', []) if b.get('type') == 'text')
        u = payload.get('usage', {})
        usage = {'prompt_tokens': u.get('total_input_tokens', u.get('input_tokens', 0)),
                 'completion_tokens': u.get('total_output_tokens', u.get('output_tokens', 0))+u.get('total_thought_tokens',0), 'provider_usage': u,
                 'completion_tokens_details':{'reasoning_tokens':u.get('total_thought_tokens',0)},
                 'prompt_tokens_details':{'cached_tokens':u.get('total_cached_tokens',0)}}
        length = payload.get('status') == 'incomplete'
    message = {'role': 'assistant', 'content': text or None, '_provider_history': raw, '_provider_api': api}
    if calls:
        message['tool_calls'] = [{'id': payload.get('id') or calls[0]['id'], 'type': 'function', 'function': {
            'name': 'native_batch', 'arguments': json.dumps({'api': api, 'calls': calls})}}]
    usage['total_tokens'] = usage['prompt_tokens'] + usage['completion_tokens']
    return {'id': payload.get('id'), 'model': payload.get('model'), 'usage': usage,
            'choices': [{'message': message, 'finish_reason': 'length' if length else 'tool_calls' if calls else 'stop'}]}

def result(api, call, content, error=False, *, safety_acknowledgement=False):
    if api == 'messages':
        value = {'type': 'tool_result', 'tool_use_id': call['id'], 'content': blocks(content, api)}
        if call.get('toolset_name'): value['toolset_name'] = call['toolset_name']
    else:
        output = blocks(content, api)
        requires_confirmation = (call.get('arguments', {}).get('safety_decision', {})
                                 .get('decision') == 'require_confirmation')
        if call['name'] not in CUSTOM or requires_confirmation:
            # Computer Use requires a URL even for desktop actions without a
            # browser URL. Omitting it rejects the next request upstream.
            state = {'url': ''}
            if requires_confirmation:
                state['safety_acknowledgement'] = bool(safety_acknowledgement)
                # The native action was not performed. This is a failed tool
                # execution, while the local ask_user reply is a valid step.
                if not safety_acknowledgement: error = True
            elif safety_acknowledgement:
                state['safety_acknowledgement'] = True
            text = '\n'.join(item['text'] for item in output if item['type'] == 'text')
            if text: state['result'] = text
            output = [{'type': 'text', 'text': json.dumps(state)}] + [
                item for item in output if item['type'] != 'text']
        value = {'type': 'function_result', 'call_id': call['id'], 'name': call['name'], 'result': output}
    if error: value['is_error'] = True
    return value

def system_prompt(shared, api):
    from .screen_protocol import COORDINATES
    coordinates = ('Computer actions use full screenshot pixel coordinates.' if api == 'messages' else
                   'Computer action coordinates are integers from 0 to 999, relative to the full screenshot.')
    return shared.replace(COORDINATES, coordinates).replace('The gui, wait, and screenshot', 'The computer actions')
