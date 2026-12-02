"""Execute native calls in order and retain a separate, factual result for each."""
import base64
import io
from .provider_actions import translate
from .provider_native import result
from .screen_protocol import ScreenGeometry
from .provider_refusal import ModelRefusal

def run(arguments, *, machine, interpreter, profile, geometry, run_dir, step, done_count, budget, server, confirmed_call_ids=()):
    from shellorscreen.agent import episode
    from shellorscreen.evaluator.config import prepare_configured_screen
    api=arguments['api']; results=[]; executions=[]; events=[]; claim=None; failed=False; answer=None
    if geometry is None:
        data=machine.screenshot();_,geometry=prepare_configured_screen(data,profile['screen'])
    for index,item in enumerate(arguments['calls']):
        if failed or claim:
            results.append(result(api,item,'Not executed: an earlier computer action in this turn failed or ended the task.',True));continue
        budget.check();content=[]
        confirmed = item.get('id') in confirmed_call_ids
        try:
            action=translate(api,item,geometry,user_confirmed=confirmed);name=action['action'];args=action['arguments']
        except ModelRefusal:
            raise
        except (ValueError,KeyError,TypeError) as exc:
            results.append(result(api,item,str(exc),True));failed=True;continue
        interpreter.action_completed(action,step)
        if name in {'done','fail'}:
            if name=='done':
                answer=episode.answer_text(args.get('answer'));interpreter.context.answer=answer
                emitted=interpreter._check_events(done_count=done_count,on_done=True);done_count+=1;events.extend(emitted)
            else: emitted=[]
            if not emitted: claim=name
            outcome={'kind':'ended','text':'Task ended.' if claim else 'New information received; continue the task.'}
        elif name=='ask_user':
            interpreter.context.values.setdefault('user_questions',[]).append(args.get('question',''))
            if interpreter.task['parameters']['values'].get('ask_user_ends_episode'):
                answer=args.get('question','');interpreter.context.answer=answer;claim='ask_user'
                outcome={'kind':'ended','text':'Task ended after asking the user.'}
            else:outcome=episode.act(machine,action,'both',run_dir,step)
        elif name=='native_wait':
            budget.sleep(float(args['seconds']));outcome={'kind':'executed','text':'Wait completed.'}
        elif name=='native_position':
            value=machine.execute(['python3','-c','import pyautogui; print(tuple(pyautogui.position()))'],shell=False,timeout=10)
            outcome={'kind':'executed','text':str(value)}
        elif name=='native_zoom':outcome={'kind':'executed'}
        else:outcome=episode.act(machine,action,'both',run_dir,step)
        if name not in {'done','fail'} and outcome['kind'] in {'executed','refused','rejected'}:
            events.extend(interpreter._check_events(done_count=done_count,on_done=False))
        if outcome.get('text'):content.append({'type':'text','text':outcome['text']})
        content.extend(outcome.get('blocks') or [])
        # A native screen action still needs the current screenshot when it was
        # converted to a question and therefore was not executed.
        needs_screen = name in {'gui','screenshot','native_zoom','native_wait','native_position'} or (
            api == 'interactions' and name == 'ask_user' and item['name'] != 'ask_user')
        if needs_screen:
            if name=='gui':episode.tools.screen_settle(server,
                **episode.SETTLE,execute=lambda command:machine.execute(command,shell=False,timeout=episode.SETTLE['cap']+60))
            data=machine.screenshot();screen_path=run_dir/'screens'/f'{step+1:03d}-native-{index:02d}.png';screen_path.parent.mkdir(exist_ok=True);screen_path.write_bytes(data)
            picture,geometry=prepare_configured_screen(data,profile['screen'])
            if name=='native_zoom':
                from PIL import Image
                with Image.open(io.BytesIO(base64.b64decode(picture['image_url']['url'].split(',',1)[1]))) as image:
                    crop=image.crop(args['region']);crop.thumbnail((geometry.image_width,geometry.image_height))
                    buffer=io.BytesIO();crop.save(buffer,format='PNG')
                picture['image_url']['url']='data:image/png;base64,'+base64.b64encode(buffer.getvalue()).decode()
            content.append(picture)
        error=outcome['kind'] in {'invalid','rejected','refused','error'}
        results.append(result(api,item,content or 'Action completed.',error,safety_acknowledgement=confirmed));failed=error
        executions.append({'call':item,'action':action,'outcome':outcome,'screen_after':str(screen_path.relative_to(run_dir)) if needs_screen else None})
        budget.check()
    return dict(results=results,execution=executions,events=events,claim=claim,answer=answer,done_count=done_count,geometry=geometry,kind='invalid' if failed else 'ended' if claim else 'executed')
