"""Fit frozen episode history after a native model rejects an oversized input."""
import json
import re
import urllib.request


def rejected_input(event, window):
    if not window or event.get('status') != 400:
        return False
    try:
        error = json.loads(event.get('response_body') or '{}')['error']
        message = error['message']
    except (KeyError, TypeError, ValueError):
        return False
    match = re.search(r"Input length \((\d+)\) exceeds model's maximum context length \((\d+)\)", message)
    if match:
        length, limit = map(int, match.groups())
        return limit == window['tokens'] and length > limit
    return (error.get('param') == 'input_tokens' and
            f"maximum context length is {window['tokens']} tokens" in message)


def image_count(messages):
    return sum(block.get('type') == 'image_url' for message in messages
               if isinstance(message.get('content'), list) for block in message['content'])


def native_count(profile, tools, messages):
    window = profile['context_window']
    gateway = profile['gateway']
    body = {'model': gateway['model'], 'messages': messages, 'tools': tools}
    parameters = profile.get('request_parameters', {})
    if 'chat_template_kwargs' in parameters:
        body['chat_template_kwargs'] = parameters['chat_template_kwargs']
    headers = {'Content-Type': 'application/json', 'X-ShellOrScreen-Run-ID': window['run_attempt_id']}
    if gateway.get('api_key'):
        headers['Authorization'] = 'Bearer ' + gateway['api_key']
    request = urllib.request.Request(window['tokenize_url'], data=json.dumps(body).encode(), headers=headers)
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)['count']


def fit_history(build, count, original, turns, limit):
    """Keep the most recent complete turns, then the most recent images that fit."""
    images = image_count(original)
    sizes = {}

    def fits(history, pictures):
        key = history, pictures
        if key not in sizes:
            sizes[key] = count(build(history, pictures))
        return sizes[key] < limit

    def largest(first, last, accepted):
        best = None
        while first <= last:
            middle = (first + last) // 2
            if accepted(middle):
                best = middle
                first = middle + 1
            else:
                last = middle - 1
        return best

    history = turns
    if images > 1 and fits(turns, images - 1):
        pictures = images - 1
    else:
        minimum = min(images, 1)
        if not fits(turns, minimum):
            history = largest(1, turns - 1, lambda n: fits(n, minimum))
            if history is None:
                raise ValueError(f'User request and latest observation exceed the {limit}-token context window')
        available = image_count(build(history, images))
        pictures = largest(min(minimum, available), available, lambda n: fits(history, n))

    messages = build(history, pictures)
    return messages, {'limit': limit, 'input_tokens': sizes[history, pictures],
                      'omitted_turns': turns - history, 'omitted_images': images - image_count(messages),
                      'retained_turns': history, 'retained_images': image_count(messages)}
