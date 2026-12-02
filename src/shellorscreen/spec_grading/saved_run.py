"""Apply the episode protocol and the template specification to saved facts."""
import json
from pathlib import Path
from .engine import evaluate_spec,load_spec
from .readers import read_facts
from ..native_actions import final_answer


def normalized_steps(record):
    # Fixed reference routes store action/arguments beside each other; model
    # trajectories store an action object. Both describe the same tool call.
    return [{**step,'action':{'action':step['action'],'arguments':step.get('arguments',{})}}
            if isinstance(step.get('action'),str) else step for step in record.get('steps',[])]


def saved_answer(record):
    steps=[];terminal_answer=None
    for original in normalized_steps(record):
        step=original
        action=step.get('action')or{}
        if not step.get('native_terminal_action') and action.get('action')=='native_batch':
            terminal=[c for c in action.get('arguments',{}).get('calls',[]) if c.get('name')=='done']
            if terminal:
                step={**step,'native_terminal_action':{'action':'done','arguments':terminal[-1].get('input',terminal[-1].get('arguments',{}))}}
        steps.append(step)
        terminal=step.get('native_terminal_action')or step.get('action')or{}
        if terminal.get('action')=='done':
            value=(terminal.get('arguments')or{}).get('answer')
            if isinstance(value,str)and value.strip()and value not in('None','null'):terminal_answer=value
    if terminal_answer is not None:return terminal_answer
    answer=final_answer(steps)
    if answer in('None','null'):answer=None
    return answer or (record.get('answer') if record.get('answer') not in ('None','null') else None)


def evaluate_saved_run(record,task):
    record={**record,'answer':saved_answer(record),'steps':normalized_steps(record)}
    business=(record.get('grade')or{}).get('business')or{}
    checks=business.get('checks',[])
    needs_render=any(
        c.get('func')=='n06.public_results' and any('text'not in x for x in (c.get('actual')or{}).get('artifacts',[])) or
        c.get('func')=='calc.chart_png_semantics' and any('axis_estimates'not in x for x in (c.get('actual')or{}).get('artifacts',[]))
        for c in checks)
    if needs_render and record.get('source'):
        from ..scenes.saved_grading import refresh_ocr_inputs
        try:refresh_ocr_inputs(business,Path(record['source']).parent)
        except FileNotFoundError as error:record['artifact_readback_missing']=str(error)
    spec=load_spec(task['parameters']['values']['template_id'])
    protocol=json.loads(Path(__file__).with_name('episode_protocol.json').read_text())
    model=record.get('requested_model')or record.get('model_alias')or record.get('model')or''
    refused=(record.get('provider_refusal')or{}).get('decision')=='safety'
    protocol_result=evaluate_spec(protocol,{'f':{'gemini':'gemini' in str(model).lower(),
                                                'safety_refused':refused}})
    if protocol_result['success'] is False:
        protocol_result.update(specification=spec['id'],revision=spec['revision'],
                               protocol_revision=protocol['revision'],
                               terminal_conditions_required=False)
        return protocol_result
    facts=read_facts(record,task)
    result=evaluate_spec(spec,facts)
    if record.get('_audit_changes') and result['success'] is not None and (result['success'] != record.get('_selected_old_success') or result['success'] != record.get('_audit_comparison_success',record.get('_selected_old_success'))):
        import ast
        from .engine import Unknown
        def serial(value):
            if isinstance(value,Unknown):return {'missing':list(value.reasons)}
            if isinstance(value,dict):return {k:serial(v)for k,v in value.items()}
            if isinstance(value,(list,tuple)):return [serial(v)for v in value]
            return value
        inputs={};bindings={}
        for section in ('business','allowed_changes','background_protection'):
            for clause in spec[section]:
                names=set()
                for node in ast.walk(ast.parse(clause['expression'],mode='eval')):
                    if isinstance(node,ast.Attribute) and isinstance(node.value,ast.Name) and node.value.id in ('f','a','e','p'):
                        name=node.value.id+'.'+node.attr;names.add(name)
                        value=facts.get(node.value.id,{})
                        inputs[name]=serial(value.get(node.attr,Unknown((name,))) if isinstance(value,dict) else value)
                bindings[clause['id']]=sorted(names)
        result['audit_observations']=inputs
        result['clause_observations']=bindings
    result['protocol_revision']=protocol['revision']
    return result
