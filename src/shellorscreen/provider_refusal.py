"""Provider refusals are completed failures, not infrastructure retries."""


class ModelRefusal(ValueError):
    def __init__(self, message, *, source, decision):
        super().__init__(message)
        self.details = {'source': source, 'decision': decision, 'message': message}


def mark_failed(record, details):
    previous = {key: record[key] for key in
                ('valid', 'success', 'stage', 'claim', 'invalid_reason') if key in record}
    record.setdefault('refusal_reclassification', previous)
    record.update(valid=True, success=False, stage='complete', claim='model_refusal',
                  model_claim='model_refusal', grading_status='complete',
                  provider_refusal=details)
    record.pop('invalid_reason', None)
    record.pop('grading_error', None)
    record.setdefault('grade', {}).update(success=False, provider_completion={
        'pass': False, 'reason': details})
    return record
