"""GUI input prelude, executed in the existing desktop session."""
import time
import pyautogui

pyautogui.FAILSAFE = False
_ascii_write = pyautogui.write


def _file_chooser():
    """Find the open native chooser, without reading its files or entry text."""
    import pyatspi

    def find(node):
        if node.getRole() == pyatspi.ROLE_FILE_CHOOSER or node.name == 'GtkFileChooserWidget':
            return node
        for child in node:
            if child is not None:
                found = find(child)
                if found is not None:
                    return found
        return None

    for app in pyatspi.Registry.getDesktop(0):
        for window in app:
            if window is None:
                continue
            state = window.getState()
            if state.contains(pyatspi.STATE_VISIBLE) and (
                    state.contains(pyatspi.STATE_MODAL) or window.getRole() == pyatspi.ROLE_FILE_CHOOSER):
                found = find(window)
                if found is not None:
                    return found
    return None


def _entry_ready(node):
    import pyatspi

    node.clearCache()
    state = node.getState()
    if all(state.contains(flag) for flag in (
            pyatspi.STATE_FOCUSED, pyatspi.STATE_EDITABLE, pyatspi.STATE_SENSITIVE)):
        return True
    return any(_entry_ready(child) for child in node if child is not None)


def _wait_for_entry(chooser, timeout=15):
    deadline = time.monotonic() + timeout
    while not _entry_ready(chooser):
        if time.monotonic() >= deadline:
            raise RuntimeError('File chooser did not make its text entry ready')
        time.sleep(.01)


def _raw_unicode_write(message, interval=0.0, **kwargs):
    if not isinstance(message, str) or message.isascii():
        return _ascii_write(message, interval=interval, **kwargs)
    from Xlib import X
    from Xlib.ext import xtest
    from pyautogui import _pyautogui_x11

    display = _pyautogui_x11._display
    first = display.display.info.min_keycode
    mapping = display.get_keyboard_mapping(first, display.display.info.max_keycode - first + 1)
    keycode, original = next((first + i, row) for i, row in enumerate(mapping) if not any(row))
    ascii_text = ''
    try:
        for char in message:
            if char.isascii():
                ascii_text += char
                continue
            if ascii_text:
                _ascii_write(ascii_text, interval=interval)
                ascii_text = ''
            keysym = ord(char) if ord(char) < 256 else 0x01000000 | ord(char)
            display.change_keyboard_mapping(keycode, [(keysym,) * len(original)])
            display.sync()
            xtest.fake_input(display, X.KeyPress, keycode)
            xtest.fake_input(display, X.KeyRelease, keycode)
            display.sync()
            time.sleep(max(interval, 0.01))
        if ascii_text:
            _ascii_write(ascii_text, interval=interval)
    finally:
        display.change_keyboard_mapping(keycode, [original])
        display.sync()


def _unicode_write(message, interval=0.0, **kwargs):
    chooser = _file_chooser() if isinstance(message, str) and message else None
    if chooser is not None and not _entry_ready(chooser):
        # '/' opens the location entry; ordinary letters open search. The
        # remaining keys used to arrive before GTK's idle callback focused it.
        # Wait for editable focus, not a fixed or per-character delay.
        _raw_unicode_write(message[:1], interval=interval, **{**kwargs, '_pause': False})
        _wait_for_entry(chooser)
        return _raw_unicode_write(message[1:], interval=interval, **kwargs)
    return _raw_unicode_write(message, interval=interval, **kwargs)


pyautogui.write = pyautogui.typewrite = _unicode_write
