"""Online and archived runs execute the same terminal specification."""
import copy
import json
from pathlib import Path
from .engine import conjunction, unknown, Unknown, Expression, load_spec
from .saved_run import evaluate_saved_run


def grade(interpreter, business, final_storage, record=None):
    task=copy.deepcopy(interpreter.task)
    task['parameters']=copy.deepcopy(interpreter.context.parameters)
    record={**(record or {}),'answer':interpreter.context.answer,
            'readback_inventory':'full_archive',
            'grade':{'business':business,'baseline':interpreter.baseline,'final_storage':final_storage}}
    record.setdefault('saved_setup',{'operations':interpreter.setup_record})
    folder=getattr(interpreter.context.backend,'artifact_dir',None)
    if folder:
        folder=Path(folder);record.setdefault('source',str(folder/'run.json'))
        for name in ('recording/window-analysis.json','recording/recording-inputs.json',
                     'recording/print-spool/readback.json','print-spool/readback.json'):
            path=folder/name
            if path.is_file():record.setdefault('saved_inputs',{})[name]=json.loads(path.read_text())
    result=evaluate_saved_run(record,task)
    spec=load_spec(task['parameters']['values']['template_id'])
    if result.get('terminal_conditions_required') is False:
        spec=json.loads(Path(__file__).with_name('episode_protocol.json').read_text())
    def section(name):
        rows={key:value for key,value in result['clauses'].items()if value['section']==name}
        # Preserve alternative valid outcomes, e.g. complete delivery OR a
        # truthful explanation when completion is unavailable.
        values={key:(x['value'] if x['value'] is not None else unknown(*x['missing']))
                if x['section']==name else True for key,x in result['clauses'].items()}
        value=Expression(values).evaluate(spec['accept'])
        return {'pass':None if isinstance(value,Unknown)else value,'checks':rows,
                'difference':[key for key,x in rows.items()if x['value'] is not True]or None}
    business_result=section('business')
    # Preserve the observations for future reading, separately from predicates.
    business_result['checks']=business['checks']
    allowed=section('allowed_changes');background=section('background_protection')
    preservation=conjunction([v if v is not None else unknown('preservation fact missing')for v in(allowed['pass'],background['pass'])])
    return {'business':business_result,'allowed_changes':allowed,'background_protection':background,
            'preservation':{'pass':None if isinstance(preservation,Unknown)else preservation},
            'success':result['success'],'status':result['status'],'specification':result,
            'baseline':copy.deepcopy(interpreter.baseline),'final_storage':final_storage}
