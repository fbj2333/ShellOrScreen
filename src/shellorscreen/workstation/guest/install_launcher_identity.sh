#!/bin/bash
# REVIEWED PAYLOAD CANDIDATE ONLY. The offline agent never runs this installer.
# Root supplies it to the existing image_update.py on an exclusive empty VM.
set -euo pipefail
P=${1:?usage: install_launcher_identity.sh PAYLOAD_DIR}
test "$(id -u)" = 0
test -f "$P/bench-sandbox-launcher.service"
test -f "$P/bench-sandbox-launcher.tmpfiles"

# Keep the existing launcher binary, sandbox policy and all persona files.
launcher_before=$(sha256sum /usr/local/libexec/bench/bench-sandbox-launcher | cut -d' ' -f1)
install -m 0644 "$P/bench-sandbox-launcher.tmpfiles" /etc/tmpfiles.d/bench-sandbox-launcher.conf
systemd-tmpfiles --create /etc/tmpfiles.d/bench-sandbox-launcher.conf
install -m 0644 "$P/bench-sandbox-launcher.service" /etc/systemd/system/bench-sandbox-launcher.service
systemctl daemon-reload
systemctl restart bench-sandbox-launcher.service
for attempt in $(seq 1 30); do
    test -S /run/bench-sandbox-launcher/socket && break
    sleep .2
done
test -S /run/bench-sandbox-launcher/socket
test "$(systemctl show bench-sandbox-launcher.service -p User --value)" = user
test "$(systemctl show bench-sandbox-launcher.service -p Group --value)" = user
test "$(stat -c '%a %U %G' /run/bench-sandbox-launcher)" = '2770 user bench-osworld'
test "$(stat -c '%a %U %G' /run/bench-sandbox-launcher/socket)" = '660 user bench-osworld'
systemctl is-active --quiet bench-sandbox-launcher.service
systemctl is-enabled --quiet bench-sandbox-launcher.service
cmp "$P/bench-sandbox-launcher.service" /etc/systemd/system/bench-sandbox-launcher.service
cmp "$P/bench-sandbox-launcher.tmpfiles" /etc/tmpfiles.d/bench-sandbox-launcher.conf
test "$launcher_before" = "$(sha256sum /usr/local/libexec/bench/bench-sandbox-launcher | cut -d' ' -f1)"
systemctl show bench-sandbox-launcher.service -p User -p Group -p MainPID
stat -c '%a %U %G' /run/bench-sandbox-launcher /run/bench-sandbox-launcher/socket
sha256sum /etc/systemd/system/bench-sandbox-launcher.service /etc/tmpfiles.d/bench-sandbox-launcher.conf
# Existing Chrome keeps its old credentials until clean shutdown. image_update
# closes it normally, powers the guest off, exports the disk, then a fresh-image
# canary checks the real new Chrome UID/GID. No profile/login/image is modified.
