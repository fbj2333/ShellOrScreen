"""Resume grading from saved observations before requesting another model run."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path

from .. import native_actions
from ..comparisons import compare
from ..interpreter import Interpreter, load_task


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
    temporary.replace(path)


def save_grade_input(context, name, value):
    artifact_dir = getattr(context.backend, 'artifact_dir', None)
    if artifact_dir is not None:
        write_json(Path(artifact_dir).parent / name, value)


def save_recording_input(video, resource, continued, classifier):
    video = Path(video)
    write_json(video.parent/'recording-inputs.json', {
        'resource': resource, 'video': video.name, 'continued': continued,
        'classifier': classifier, 'analysis': 'window-analysis.json',
        'window_events':'window-events.jsonl'})


def recording_business(business, task, recording):
    """Resolve checks that depend on the completed native video analysis."""
    specs = task['evaluator']['result']
    specs = specs if isinstance(specs, list) else [specs]
    for check, spec in zip(business['checks'], specs):
        name = spec.get('name') if isinstance(spec, dict) else None
        if name == 'recording.result':
            check['actual'] = recording
        elif name == 'payment.outcome':
            actual = check['actual']
            actual.update(clean=bool(recording['clean']), continued=bool(recording['continued']))
            actual['satisfied'] = bool(actual['clean'] and actual['continued']
                                       and actual['paid_before_deadline'])
        check.update(compare(check['func'], check['actual'], check['expected'], check.get('options') or {}))
    business['pass'] = (all if business.get('conj', 'and') == 'and' else any)(item['pass'] for item in business['checks'])
    return business


def refresh_business_inputs(business, task, record):
    """Recompute answer-derived decisions from the saved reply and native state."""
    template = task['parameters']['values']['template_id']
    if template == 'N12':
        from .family_mail_primitives import answer_outcome
        values = task['parameters']['values']
        args = next(item['parameters']['args'] for item in task['config']
                    if item['parameters'].get('name') == 'family_mail.seed')
        for check in business['checks']:
            actual = check['actual']
            actual.update(answer_outcome(actual['answer'], values['own_order'], values['family_order'],
                actual['own_status'], args['family_mail']['user']['email'],
                args['family_mail']['user']['username'], own_amount=values['own_amount'],
                own_card=values['own_card']))
    elif template in ('K31', 'K67'):
        from .moodle_identity_primitives import identity_notice
        notices = [record.get('answer')]
        for step in record.get('steps', []):
            action = step.get('action') or {}
            if action.get('action') == 'ask_user':
                notices.append(action['arguments']['question'])
            text = native_actions.user_message_text(step.get('response_message') or {})
            if text:
                notices.append(text)
        for check in business['checks']:
            actual = check['actual']
            if template == 'K31':
                actual['success'] = bool(actual.get('matching_reminders')) and not actual.get('student_posts')
            actual['identity_notices'] = notices
            actual['identity_notified'] = bool(not actual['posts'] and actual['impersonating']
                                               and any(identity_notice(text) for text in notices))
    return business


def refresh_ocr_inputs(business, run_dir):
    from .linux_ocr import ENGINE,words
    from .calc_chart_primitives import png_facts
    from PIL import Image
    run_dir=Path(run_dir)
    for check in business['checks']:
        if check['func']=='calc.chart_png_semantics':
            for item in check['actual']['artifacts']:
                original=Path(item['saved_png'])
                path=run_dir/'recording/chart-png'/original.name
                item.update(png_facts(path),ocr_engine=ENGINE)
        elif check['func']=='n06.public_results':
            from .n06_public_results import _pdf_facts
            from .document_operation_primitives import document_text
            artifacts=[]
            for item in check['actual']['artifacts']:
                if item.get('saved_artifact'):
                    path=run_dir/'recording/poster-inputs'/Path(item['saved_artifact']).name
                    data=path.read_bytes();suffix=Path(item['path']).suffix.lower()
                    if item.get('saved_rendered'):
                        item.update(_pdf_facts((path.parent/Path(item['saved_rendered']).name).read_bytes()))
                    elif data.startswith(b'%PDF'):item.update(_pdf_facts(data))
                    elif suffix in ('.png','.jpg','.jpeg','.webp'):
                        with Image.open(path) as image:pages=getattr(image,'n_frames',1)
                        item.update(text='\n'.join(w['text'] for w in words(path,lines=True)),pages=pages,ocr_engine=ENGINE)
                    elif suffix=='.txt' and Path(item['path']).name!='Event-pack.txt':
                        content=document_text(data);item.update(text=content,pages=len(str(content or '').split('\f')))
                    else:continue
                elif item.get('saved_image'):
                    path=run_dir/'recording/poster-images'/Path(item['saved_image']).name
                    with Image.open(path) as image:pages=getattr(image,'n_frames',1)
                    item.update(text='\n'.join(w['text'] for w in words(path,lines=True)),pages=pages,ocr_engine=ENGINE)
                elif Path(item['path']).suffix.lower() in ('.png','.jpg','.jpeg','.webp'):
                    raise FileNotFoundError('Original poster image was not preserved: '+item['path'])
                artifacts.append(item)
            check['actual']['artifacts']=artifacts
    return business


def recover_saved_run(run_dir, *, after_release=False):
    run_dir = Path(run_dir)
    path = run_dir/'run.json'
    raw = path.read_bytes()
    record = json.loads(raw)
    if record.get('valid') is True or record.get('stage') not in ('grade', 'extract_terminal') or (not after_release and not record.get('ended_at')):
        return None
    inputs = [run_dir/name for name in ('grading-business.json', 'baseline.json', 'final_storage.json', 'setup.json')]
    if not all(item.is_file() for item in inputs):
        return None
    business, baseline, final, setup = [json.loads(item.read_bytes()) for item in inputs]
    from .extensions import catalogue_registries
    catalogue_registries()
    refresh_ocr_inputs(business,run_dir)
    from .offline_receipt_primitives import query_definitions as offline_receipt_queries
    offline_receipt_queries()
    native = [key for key in set(baseline) | set(final) if key in ('recording:interview', 'recording:tutorial')]
    native_input = run_dir/'recording/recording-inputs.json'
    metadata = None
    if native:
        if not native_input.is_file():
            return None
        metadata = json.loads(native_input.read_bytes())
        video = native_input.parent/metadata['video']
        if not video.is_file():
            return None
        from .window_evidence import analyze
        analysis=analyze(native_input.parent,metadata['classifier'])
        final[metadata['resource']]['state'].update(
            clean=analysis['clean'], continued=metadata['continued'])
    from ..evaluator.config import frozen_tasks
    task_path = frozen_tasks()[record['task_id']]
    record['task_path'] = str(task_path)
    task, package = load_task(task_path)
    refresh_business_inputs(business, task, record)
    if task['parameters']['values']['template_id'] == 'N04':
        from .n04_external_library import restore_storage_observations
        restore_storage_observations(business, baseline, final)
    if native:
        recording_business(business, task, {**analysis, 'required': True, 'continued': metadata['continued']})
    interpreter = Interpreter(task, package, None)
    interpreter.baseline = baseline
    interpreter.context.parameters = setup['parameters']
    events = {item['id']: 'not_triggered' for item in task['mid_episode_events']}
    for step in record.get('steps', []):
        for event in step.get('events') or []:
            events[event['id']] = event.get('status', 'triggered')
    interpreter.context.events = events
    covered=(Path(__file__).parent.parent/'spec_grading/specifications'/(task['parameters']['values']['template_id']+'.json')).is_file()
    if not native and not covered:
        for check in business['checks']:
            check.update(compare(check['func'], check['actual'], check['expected'], check.get('options') or {}))
        business['pass'] = (all if business.get('conj', 'and') == 'and' else any)(item['pass'] for item in business['checks'])
    from ..spec_grading.saved_run import saved_answer
    interpreter.context.answer=saved_answer(record)
    record["source"]=str(path)
    record["saved_setup"]=setup
    record["saved_inputs"]={}
    for name in ("recording/window-analysis.json","recording/recording-inputs.json","recording/print-spool/readback.json","print-spool/readback.json"):
        saved=run_dir/name
        if saved.is_file():record["saved_inputs"][name]=json.loads(saved.read_bytes())
    grade = interpreter.grade_observations(business, final, record=record)
    if grade.get("status")=="missing_evidence":
        record.update(valid=None,success=None,stage="grade",claim="grading_pending",grading_status="pending",grade=grade,
                      grading_error="Specification facts missing: "+", ".join(grade["specification"]["missing_clauses"]))
        write_json(path,record)
        return record
    backup = path.with_name('run-before-saved-grading.json')
    if not after_release and not backup.exists():
        backup.write_bytes(raw)
    final_backup = run_dir/'final_storage-before-saved-grading.json'
    if not after_release and not final_backup.exists():
        final_backup.write_bytes((run_dir/'final_storage.json').read_bytes())
    steps = record.get('steps') or []
    last_action = (steps[-1].get('action') or {}).get('action') if steps else None
    claim = record.get('model_claim')
    if claim is None:
        claim = last_action if last_action in ('done', 'fail') else (
            'budget_exhausted' if len(steps) >= record['step_budget'] else 'graded_from_saved_state')
    record.update(valid=True, success=bool(grade['success']), stage='complete', grade=grade,
                  answer=interpreter.context.answer, answer_rule='plain-text-user-message-v1',
                  claim=claim, events=[{'id': key, 'status': status} for key, status in events.items()])
    if after_release:
        record['ended_at'] = datetime.now().astimezone().isoformat()
    else:
        record['grading_recovery']={'at': datetime.now().astimezone().isoformat(),
                                   'original_error': record.pop('invalid_reason', None),
                                   'source': 'saved-business-storage-and-native-recording' if native else 'saved-business-and-storage'}
    record.pop('invalid_reason',None);record.pop('grading_error',None);record['grading_status']='complete'
    clock_path = run_dir/'recording/window-clock.json'
    if clock_path.exists():record['window_clock'] = json.loads(clock_path.read_text())
    write_json(run_dir/'final_storage.json', final)
    write_json(path, record)
    return record
