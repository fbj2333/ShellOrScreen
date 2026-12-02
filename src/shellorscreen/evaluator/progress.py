"""Show progress saved by a local manifest evaluation."""
import json
import time


def run(args):
    path = args.output/'summary.json'
    while True:
        state = json.loads(path.read_bytes())
        line = (f"{state['valid']}/{state['requested']} valid, {state['success']} passed, "
                f"{state['failure']} failed, {state['grading_pending']} pending grading, "
                f"{state['invalid_attempts']} invalid attempts")
        if state.get('active_run'):
            line += f". Running {state['active_run']}"
        print(line, flush=True)
        if not args.watch or state['complete']:
            return 0
        time.sleep(5)
