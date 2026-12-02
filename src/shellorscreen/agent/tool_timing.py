"""Timing and bounded transport for one model tool call."""
import contextlib
import time
import urllib.error

TRANSFER_SECONDS = 300.0


class TransferTimeout(ConnectionError):
    pass


class TransferWindow:
    def __init__(self):
        self.spent = 0.0

    @property
    def remaining(self):
        remaining = TRANSFER_SECONDS - self.spent
        if remaining <= 0:
            raise TransferTimeout('tool transport exceeded 300 seconds')
        return remaining

    def charge(self, seconds):
        self.spent += max(0.0, seconds)
        self.remaining

    def retry_sleep(self, seconds):
        seconds = min(seconds, self.remaining)
        time.sleep(seconds)
        self.charge(seconds)


def read_response(response, deadline):
    if isinstance(response, urllib.error.HTTPError):
        response = response.fp
    chunks = []
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TransferTimeout('tool response exceeded its transport deadline')
        if response.fp is None:
            return b''.join(chunks)
        response.fp.raw._sock.settimeout(remaining)
        data = response.read1(64 * 1024)
        if not data:
            return b''.join(chunks)
        chunks.append(data)


@contextlib.contextmanager
def measure(timing, key):
    start = time.monotonic()
    try:
        yield
    finally:
        timing[key] = timing.get(key, 0.0) + time.monotonic() - start
