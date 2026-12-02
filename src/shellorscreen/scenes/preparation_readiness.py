"""Wait for the original application predicates before giving the model control."""
import time


def window(backend, predicate, description, timeout=300):
    deadline = time.monotonic() + timeout
    while True:
        listing = backend.display_shell('wmctrl -lx', timeout=30)
        if predicate(listing):
            return listing
        if time.monotonic() >= deadline:
            raise RuntimeError(description + ' did not become ready: ' + listing)
        time.sleep(1)


def uno(operation, transient, timeout=300):
    deadline = time.monotonic() + timeout
    while True:
        try:
            return operation()
        except Exception as error:
            if not any(reason in str(error) for reason in transient) or time.monotonic() >= deadline:
                raise
            time.sleep(1)
