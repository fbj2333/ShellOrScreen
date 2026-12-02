#!/bin/bash
# The clipboard for the command line, as on a Mac: run as root in the guest.
#
#   sudo bash install_clipboard.sh PAYLOAD_DIR
#
# Installs the bridge (a user service of the persona's graphical session, which
# owns and reads the CLIPBOARD selection) and the commands the agent reaches for
# (xclip, xsel, pbcopy, pbpaste), which talk only to the bridge's socket. The
# agent's uid still has no X connection and no bus.
set -euo pipefail
P=${1:?usage: install_clipboard.sh PAYLOAD_DIR}
install -d -m 0755 /usr/local/libexec/bench
install -m 0755 "$P/clipboard-bridge" /usr/local/libexec/bench/clipboard-bridge
install -m 0755 "$P/clip-client-user" /usr/local/libexec/bench/clip-client-user
install -m 0755 "$P/clip-client" /usr/local/libexec/bench/clip-client
for c in xclip xsel pbcopy pbpaste; do
    ln -sfn /usr/local/libexec/bench/clip-client "/usr/local/bin/$c"
done
install -m 0644 "$P/bench-clipboard.tmpfiles" /etc/tmpfiles.d/bench-clipboard.conf
systemd-tmpfiles --create /etc/tmpfiles.d/bench-clipboard.conf
install -m 0644 "$P/bench-clipboard.service" /etc/systemd/user/bench-clipboard.service
systemctl --global enable bench-clipboard.service
ls -ld /run/bench-clipboard
