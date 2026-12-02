"""Only explicit waits and guest shell execution consume the model's time budget."""
import time


class ActionTimeExhausted(RuntimeError):
    pass


class ActionBudget:
    def __init__(self, seconds):
        self.limit = float(seconds)
        self.spent = 0.0

    @property
    def elapsed(self):
        return self.spent

    @property
    def remaining(self):
        return max(0.0, self.limit - self.spent)

    def check(self):
        if self.remaining <= 0:
            raise ActionTimeExhausted('model-directed wait and shell time exhausted')

    def add(self, seconds):
        self.spent += max(0.0, float(seconds))
        self.check()

    def sleep(self, seconds):
        self.check()
        actual = min(seconds, self.remaining)
        time.sleep(actual)
        self.add(actual)
