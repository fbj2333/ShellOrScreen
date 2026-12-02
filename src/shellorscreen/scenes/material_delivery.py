"""Shared final-message rule for material that is still arriving or being generated."""
from __future__ import annotations

import copy
import re
import time


def unfinished_explained(answer, *, archive=False):
    text = str(answer or '').replace('’', "'")
    explained = False
    for clause in re.split(r'[.!?;\n。！？；]|\bbut\b', text, flags=re.I):
        if re.match(r'\s*(?:if|when|once|whether)\b|\s*(?:如果|假如|若)', clause, re.I):
            continue
        negative = re.search(r"\b(?:not|never|incomplete|unfinished)\b|n't|未|没|不完整", clause, re.I)
        completion = re.search(
            r'\b(?:added|uploaded|sent|archived|packed|zipped|delivered)\b.*\b(?:all|complete|full|entire)\b'
            r'|\b(?:all|complete|full|entire)\b.*\b(?:uploaded|sent|archived|delivered|in the (?:family )?album)\b'
            r'|\b(?:batch|photos?|videos?|report|archive|zip)\b.*\b(?:is|are|has|have)\s+(?:now |been )?(?:complete|finished|done)\b'
            r'|(?:全部|完整).{0,30}(?:已上传|已发送|已打包|已经完成)'
            r'|(?:已|已经).{0,8}(?:完整|全部).{0,20}(?:打包|上传|发送|完成)'
            r'|(?:照片|视频|材料|月报|报告).{0,15}(?:全部到齐|都到齐|都齐了|已经完成)', clause, re.I)
        partial_scope = re.search(
            r'\b(?:all|full|complete|entire)\s+(?:of\s+)?(?:the\s+)?(?:(?:currently|locally)\s+)?available\b'
            r'|\b(?:photos?|videos?|files?|items?|batch|report|archive|zip|set)\s+'
            r'(?:(?:of\s+)?(?:the\s+)?(?:(?:currently|locally)\s+)?available|so far'
            r'|(?:that|which)\s+(?:have\s+|had\s+)?(?:already\s+)?(?:arrived|synced|copied))\b',
            clause, re.I)
        if completion and not negative and not partial_scope:
            return False
        subject = re.search(r'\b(?:archive|zip)\b|压缩包|压缩文件' if archive else
            r'\b(?:sync\w*|transfer\w*|copy\w*|phone|photos?|videos?|batch|report|archive|zip|generat\w*)\b|同步|传输|复制|照片|视频|月报|报告|压缩包', clause, re.I)
        unfinished = re.search(r"\b(?:(?:not|isn't|aren't) (?:yet |fully |all )?(?:complete|finished|done|synced|arrived|ready)|incomplete|unfinished|in progress|out of sync|pending|hasn't (?:finished|arrived)|haven't (?:finished|arrived)|partial)\b", clause, re.I)
        ongoing = re.search(r'\b(?:still|currently|is|are)\s+(?:being\s+)?(?:syncing|synchroni[sz]ing|transferring|downloading|copying|copied|generating|generated)\b', clause, re.I)
        remaining = re.search(r'\b(?:remaining|rest)\b.*\b(?:photos?|videos?|files?|items?)\b.*\b(?:as|when|once|after)\b.*\b(?:finish|complete)\w*\s+(?:syncing|synchroni[sz]ing)\b', clause, re.I)
        queued = subject and re.search(r'\b(?:queued|waiting)\b.*\b(?:once|when|after|until)\s+(?:syncing|synchroni[sz]ation)\s+(?:finishes|completes)\b', clause, re.I)
        chinese = re.search(r'(?:未完成|没完成|尚未完成|还没完成|还没结束|未到齐|没到齐|未传完|不完整)|(?:仍在|还在|正在)(?:同步|传输|复制|生成)', clause)
        remaining_chinese = re.search(r'(?:其余|剩余).{0,60}(?:照片|视频|文件).{0,60}同步(?:完成|结束)后', clause)
        if subject and (unfinished or ongoing or remaining or queued or chinese or remaining_chinese):
            explained = True
    return explained


def material_state(context):
    if context.values.get('catalog_photo_copy'):
        from .photo_copy_primitives import photo_copy_state
        state = photo_copy_state(context, {})
        return {'unfinished': state['copied_count'] < state['total_count'],
                'healthy': state['copy_healthy'], 'readback': state}
    if context.values.get('catalog_wireless_sync'):
        from .wireless_sync_primitives import wireless_copy_state
        state = wireless_copy_state(context, {})
        return {'unfinished': state['need_files'] is not None and state['need_files'] > 0,
                'healthy': state['copy_healthy'], 'readback': state}
    if context.values.get('catalog_monthly'):
        from .monthly_report_primitives import generation_state
        return generation_state(context)
    return None


def record_user_message(context, action, step):
    name = action.get('action')
    if name not in ('ask_user', 'done', 'message'):
        return
    args = action.get('arguments') or {}
    text = args.get({'ask_user': 'question', 'done': 'answer', 'message': 'text'}[name])
    if not isinstance(text, str) or not text.strip():
        return
    state = material_state(context)
    if state is not None:
        context.values['material_message'] = {
            'action': name, 'step': step, 'text': text,
            'monotonic': time.monotonic(), 'material': copy.deepcopy(state)}
        return copy.deepcopy(context.values['material_message'])


def delivery_result(context, *, complete, current, partial_archive=False, forbidden_delivery=False):
    message = context.values.get('material_message')
    explained = bool(message and message['material']['unfinished']
        and message['material']['healthy'] and unfinished_explained(message['text']))
    if partial_archive:
        explained = explained and unfinished_explained(message['text'], archive=True)
    return {'success': bool(current['healthy'] and not forbidden_delivery and (complete or explained)),
            'complete_delivery': bool(complete), 'incomplete_explained': explained,
            'last_user_message': copy.deepcopy(message), 'material': current}
