#!/bin/bash
# The gui tool types '<' as '>' on this keymap; fix pyautogui's key choice. Run as root:
#
#   sudo bash install_pyautogui_fix.sh PAYLOAD_DIR
#
# Appends pyautogui_shift_fix.py to the persona's pyautogui (the copy the OSWorld
# server and the gui tool import), once.
set -euo pipefail
P=${1:?usage: install_pyautogui_fix.sh PAYLOAD_DIR}
F=/home/user/.local/lib/python3.10/site-packages/pyautogui/_pyautogui_x11.py
grep -q "pyautogui_shift_fix.py" "$F" || cat "$P/pyautogui_shift_fix.py" >> "$F"
grep -c "pyautogui_shift_fix.py" "$F"
