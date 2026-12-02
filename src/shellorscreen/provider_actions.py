"""Map published computer actions to the same VM keyboard/mouse executor."""
from . import provider_native
from .provider_refusal import ModelRefusal

KEYS = {'Return':'enter','Enter':'enter','Escape':'esc','BackSpace':'backspace','Delete':'delete',
        'Page_Up':'pageup','Page_Down':'pagedown','Super_L':'win','Super':'win','super':'win','Control_L':'ctrl',
        'Control':'ctrl','Alt_L':'alt','Shift_L':'shift','space':'space',
        'ArrowUp':'up','ArrowDown':'down','ArrowLeft':'left','ArrowRight':'right',
        'PageUp':'pageup','PageDown':'pagedown','Meta':'win'}
def key(value): return KEYS.get(value, value.lower())
def call(name, *args, **kw):
    return 'pyautogui.'+name+'('+', '.join([repr(a) for a in args]+[k+'='+repr(v) for k,v in kw.items()])+')'

def translate(api, item, geometry, *, user_confirmed=False):
    name = item['name']; a = item.get('input', item.get('arguments', {}))
    native = item.get('toolset_name') == 'computer' if api == 'messages' else name not in provider_native.CUSTOM
    decision=a.get('safety_decision',{})
    if decision.get('decision') == 'require_confirmation' and not user_confirmed:
        return {'action': 'ask_user', 'arguments': {
            'question': decision.get('explanation') or a.get('intent') or
                        'Please confirm this computer action.'}}
    if decision.get('decision') == 'blocked':
        raise ModelRefusal('Provider did not authorize this action: '+str(decision),
                           source='native_action', decision=decision['decision'])
    if not native: return {'action':name, 'arguments':a}
    def xy(p):
        scale = (geometry.desktop_width/geometry.image_width, geometry.desktop_height/geometry.image_height) if api=='messages' else (geometry.desktop_width/1000, geometry.desktop_height/1000)
        return (min(geometry.desktop_width-1, max(0, int(p[0]*scale[0]))),
                min(geometry.desktop_height-1, max(0, int(p[1]*scale[1]))))
    p = a.get('coordinate') if api=='messages' else ([a['x'],a['y']] if 'x' in a else None)
    pos = xy(p) if p is not None else None
    aliases={'click':'left_click','move':'mouse_move','mouse_down':'left_mouse_down','mouse_up':'left_mouse_up',
             'take_screenshot':'screenshot','drag_and_drop':'left_click_drag','press_key':'key'}
    name=aliases.get(name,name); code=[]
    if name=='screenshot': return {'action':'screenshot','arguments':{}}
    if name=='zoom': return {'action':'native_zoom','arguments':{'region':a['region']}}
    if name=='cursor_position': return {'action':'native_position','arguments':{}}
    if name=='wait': return {'action':'native_wait','arguments':{'seconds':a.get('duration',a.get('seconds',1))}}
    modifiers = [key(k) for k in a.get('text','').split('+')] if api=='messages' and name in {'left_click','right_click','middle_click','double_click','triple_click','left_click_drag','scroll'} and a.get('text') else []
    code.extend(call('keyDown',k) for k in modifiers)
    if name in {'left_click','right_click','middle_click','double_click','triple_click'}:
        button={'right_click':'right','middle_click':'middle'}.get(name,'left')
        code.append(call('click',*(pos or ()),button=button,clicks={'double_click':2,'triple_click':3}.get(name,1),interval=0.1))
    elif name=='mouse_move': code.append(call('moveTo',*pos))
    elif name in {'left_mouse_down','left_mouse_up'}:
        if pos: code.append(call('moveTo',*pos))
        code.append(call('mouseDown' if name=='left_mouse_down' else 'mouseUp',button='left'))
    elif name=='left_click_drag':
        start=xy(a['start_coordinate']) if api=='messages' else xy([a['start_x'],a['start_y']])
        end=pos if api=='messages' else xy([a['end_x'],a['end_y']])
        code.extend([call('moveTo',*start),call('dragTo',*end,duration=0.5)])
    elif name=='type':
        # The existing GUI executor provides Unicode typing for write calls.
        code.append(call('write',a['text']))
        if a.get('press_enter'):code.append(call('press','enter'))
    elif name in {'key','hotkey'}:
        keys=a.get('keys') or (a.get('text',a.get('key','')).split('+'))
        for _ in range(a.get('repeat',1)):
            code.append(call('hotkey',*[key(k) for k in keys]) if len(keys)>1 else call('press',key(keys[0])))
    elif name in {'key_down','key_up'}:code.append(call('keyDown' if name=='key_down' else 'keyUp',key(a['key'])))
    elif name=='hold_key':
        keys=[key(k) for k in a['text'].split('+')]
        code.extend(call('keyDown',k) for k in keys);code.append(call('sleep',a['duration']))
        code.extend(call('keyUp',k) for k in reversed(keys))
    elif name=='scroll':
        if pos:code.append(call('moveTo',*pos))
        direction=a.get('scroll_direction',a.get('direction'))
        amount=a['scroll_amount'] if api=='messages' else a['magnitude_in_wheel_clicks']
        code.append(call('hscroll' if direction in {'left','right'} else 'scroll',amount*(1 if direction in {'up','right'} else -1)))
    else: raise ValueError('Unsupported native computer action: '+name)
    code.extend(call('keyUp',k) for k in reversed(modifiers))
    return {'action':'gui','arguments':{'code':'; '.join(code)}}
