"""One to three fixed screenshots; record geometry without fitting click offsets."""
import json
from .config import load_model,prepare_configured_screen
from shellorscreen.paths import ROOT
from shellorscreen.agent.gateway import limited_chat
from shellorscreen import native_actions, provider_actions, provider_native
from shellorscreen.agent import episode

def run(args):
    cfg,profile=load_model(args.model);output=args.output.resolve();output.mkdir(parents=True,exist_ok=True)
    cases=json.loads((ROOT/'benchmark/coordinate-preflight/cases.json').read_text())['cases']
    api = cfg['api_type']
    system = episode.system_prompt('both', screen_coordinates=True)
    if api in provider_native.APIS:
        system = provider_native.system_prompt(system, api)
    results=[]
    for case in cases[:3]:
        raw=(ROOT/'benchmark/coordinate-preflight'/case['image']).read_bytes()
        image,geometry=prepare_configured_screen(raw,cfg['screen'])
        description = geometry.description() if api != 'interactions' else (
            f'Desktop screenshot: {geometry.image_width} x {geometry.image_height} pixels.')
        response=limited_chat(gateway=profile['gateway'],messages=[
            {'role':'system','content':system},
            {'role':'user','content':[{'type':'text','text':case['request']},
                                      {'type':'text','text':description},image]}],
            tools=episode.native_tool_list('both',screen_coordinates=True),max_completion_tokens=2048,
            extra=profile['request_parameters'], timeout=profile['request_timeout_seconds'], attempts=2)
        action=native_actions.select_action(response['choices'][0]['message']).action
        mapped = None
        if action and api in provider_native.APIS:
            calls = action['arguments']['calls']
            translated = [provider_actions.translate(api, call, geometry) for call in calls]
            mapped = translated[0] if len(translated) == 1 else translated
        elif action:
            mapped = geometry.desktop_action(action)
        results.append(dict(case=case['image'],geometry=geometry.metadata(),target_bounds=case['target_bounds'],
                            action=action,desktop_action=mapped,served_model=response.get('model'),response=response))
    rule = ('desktop_x=x*desktop_width/1000; desktop_y=y*desktop_height/1000' if api == 'interactions'
            else 'desktop_x=image_x*desktop_width/image_width; desktop_y=image_y*desktop_height/image_height')
    result={'model':cfg['model'],'screen':cfg['screen'],'geometry_rule':rule,
            'size_selection':'Declared screenshot geometry; no fitted offsets or hit-rate optimization','cases':results}
    (output/'preflight.json').write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps({k:v for k,v in result.items() if k!='cases'}),flush=True)
    return 0 if all(case['action'] for case in results) else 2
