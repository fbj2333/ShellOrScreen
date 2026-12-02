
# Workstation keyboard layout helper for shifted symbols.
# keyboardMapping above takes, for each character, the keycode that carries its
# keysym at the lowest level, and _keyDown adds shift for every character
# pyautogui counts as shifted. On this machine's pc105 keymap the extra ISO key
# (keycode 94) has `less` unshifted and `greater` shifted, so '<' went out as
# keycode 94 with shift -- a '>'. For each shifted character, use a keycode
# whose shifted level is that character. Printable ASCII keysyms equal the
# character's code, so no name lookup is needed.
def _bench_keycode_shifted_to(keysym):
    info = _display.display.info
    for keycode in range(info.min_keycode, info.max_keycode + 1):
        if _display.keycode_to_keysym(keycode, 1) == keysym:
            return keycode
    return None


for _bench_c in [c for c in keyboardMapping
                 if isinstance(c, str) and len(c) == 1 and pyautogui.isShiftCharacter(c)]:
    _bench_kc = keyboardMapping[_bench_c]
    if _bench_kc is not None and _display.keycode_to_keysym(_bench_kc, 1) != ord(_bench_c):
        _bench_fixed = _bench_keycode_shifted_to(ord(_bench_c))
        if _bench_fixed is not None:
            keyboardMapping[_bench_c] = _bench_fixed
