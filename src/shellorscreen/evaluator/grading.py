"""Grade the evidence in a local attempt directory after terminal collection."""
import json
from pathlib import Path

from shellorscreen.scenes.saved_grading import recover_saved_run, write_json
from shellorscreen.scenes.window_evidence import WindowEvidenceError


def grade_attempt(directory):
    directory = Path(directory)
    path = directory / 'run.json'
    record = json.loads(path.read_text())
    if record.get('valid') or record.get('measurement_invalidated'):
        return record
    try:
        result = recover_saved_run(directory, after_release=True)
        if result is not None:
            return result
        receipt = directory / 'grading-pending.json'
        reason = json.loads(receipt.read_text())['error'] if receipt.exists() else 'Saved terminal inputs are incomplete'
    except WindowEvidenceError as error:
        clock = directory / 'recording/window-clock.json'
        if clock.exists():
            record['window_clock'] = json.loads(clock.read_text())
        record.update(valid=False, success=None, stage='extract_terminal', claim='invalid',
                      grading_status='invalid', measurement_invalidated=True,
                      invalid_reason=f'WindowEvidenceError: {error}')
        record.pop('grading_error', None)
        write_json(path, record)
        return record
    except Exception as error:
        reason = f'{type(error).__name__}: {error}'
    record.update(valid=None, success=None, stage='grade', claim='grading_pending',
                  grading_status='pending', grading_error=reason)
    record.pop('invalid_reason', None)
    write_json(path, record)
    return record
