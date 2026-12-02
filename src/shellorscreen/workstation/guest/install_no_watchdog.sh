#!/bin/bash
# Snapshots are restored into a clock that jumps forward by as long as the save
# paused the VM (minutes). systemd then kills every service whose watchdog went
# unanswered for longer than its limit (3 min for journald, logind, udevd, oomd,
# resolved, timesyncd; 5 for snapd). A killed logind lets GDM start its login
# screen on another VT, which takes the display from the persona's session: the
# screen goes dark after the restore. Turn those watchdogs off. Run as root:
#
#   sudo bash install_no_watchdog.sh [PAYLOAD_DIR]
set -euo pipefail
for u in systemd-journald systemd-logind systemd-udevd systemd-oomd systemd-resolved \
         systemd-timesyncd snapd; do
    install -d -m 0755 "/etc/systemd/system/$u.service.d"
    printf '[Service]\nWatchdogSec=0\n' > "/etc/systemd/system/$u.service.d/bench-no-watchdog.conf"
done
systemctl daemon-reload
for u in systemd-journald systemd-logind systemd-udevd systemd-oomd systemd-resolved \
         systemd-timesyncd snapd; do
    printf '%s %s\n' "$u" "$(systemctl show -p WatchdogUSec --value "$u")"
done
