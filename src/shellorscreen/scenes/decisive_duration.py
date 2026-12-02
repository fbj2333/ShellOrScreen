"""Keep a time-driven decisive condition present throughout the episode."""
import time

def require_remaining(context,name,seconds):
    budget=float(context.task['parameters']['execution_limits']['max_episode_seconds'])
    if seconds<=budget:
        raise RuntimeError(f'{name}: remaining duration {seconds:.3f}s must exceed episode limit {budget:.3f}s')
    return {'condition':name,'remaining_seconds':round(seconds,3),'episode_seconds':budget,'pass':True}

def schedule(context,name,started,duration):
    context.values.setdefault('decisive_durations',{})[name]=started+duration
    return require_remaining(context,name,started+duration-time.monotonic())

def at_opening(context):
    rows=[require_remaining(context,name,deadline-time.monotonic())
          for name,deadline in context.values.get('decisive_durations',{}).items()]
    h=context.values.get('catalog_wireless_sync')
    if h and not h.get('precompleted'):
        from .wireless_sync_primitives import wireless_copy_state
        state=wireless_copy_state(context,{})
        rows.append(require_remaining(context,'wireless-sync',state['need_bytes']/(h['duration_bandwidth_kib']*1024)))
    return rows
