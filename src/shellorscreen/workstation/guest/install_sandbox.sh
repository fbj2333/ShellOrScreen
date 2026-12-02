#!/bin/bash
# Install the same-user command-line sandbox on top of ws-permission-r18.
#
#   bash install_sandbox.sh PAYLOAD_DIR
#
# What this file lays down, and why each piece exists:
#
#   * /opt/bench-sandbox/{user-command-sandbox, bash-env, bin/*}: the
#     sandbox entry the OSWorld server calls and its stable PATH.
#   * /opt/bench-sandbox/bin/{xclip,xsel,pbcopy,pbpaste}: talk to
#     bench-clipboard's socket (the CLIPBOARD selection, over the same
#     bridge as before); primary/secondary refused explicitly.
#   * /opt/bench-sandbox/bin/<desktop-command>: wrappers derived from visible,
#     non-terminal system desktop entries, plus documented companion clients
#     and aliases.  They forward argv to the launcher, which runs the real
#     binary in the persona's session with the full argv.
#   * /usr/local/libexec/bench/{bench-cmd-exec,user-command-sandbox,
#     bench-sandbox-launcher}: root, persona-session, and per-command
#     helpers.  bench-cmd-exec is the sudo entry; the OSWorld server is
#     the only caller allowed to run it, and it moves the caller into
#     /bench-cmd.slice before dropping to uid=user.
#   * /etc/systemd/system/bench-cmd.slice: the cgroup the iptables owner
#     rule matches on.
#   * bench-cmd-firewall(.service): iptables owner-rule that rejects the
#     harness ports (5000, 8080, 9222, 9223, 2002, 5700, 5900, 8006) for
#     whatever the sandbox runs, and keeps r18's private-range rejection
#     in place so the command line cannot reach another VM's OSWorld
#     server or the container gateway.  Loopback ports beyond the
#     harness ports are open (Gitea :3000, the user's own dev server).
#   * bench-xhost-close(.service): removes SI:localuser:user from xhost
#     after Xsession has added it.  The persona's already-running apps
#     keep their X connections; new processes with only the persona's
#     cookie can no longer connect.  Combined with the sandbox's
#     tmpfs /run/user/1000/gdm, the X abstract socket refuses the
#     sandbox with "Authorization required".
#   * bench-sandbox-launcher(.service): runs as the persona in the
#     graphical session; accepts a Unix socket, runs the real binary
#     with the requested argv, streams stdout/stderr and the exit code
#     back.  argv[0] must be in ALLOWED_COMMANDS.
#
# The existing r18 pieces stay in place unchanged (bench-clipboard,
# bench-screen-access, bench-profile-acl, bench-grader-guard).  This
# script also removes the old `agent` account's paths that the boundary
# was built around, so the sandbox is the single command-line path.
set -euo pipefail
P=${1:?usage: install_sandbox.sh PAYLOAD_DIR}
export DEBIAN_FRONTEND=noninteractive

step() { printf '\n== %s\n' "$*"; }

step "protected service accounts (should already exist from r18)"
id bench-osworld >/dev/null 2>&1 || useradd --system --user-group --home-dir /opt/bench/osworld \
    --create-home --shell /usr/sbin/nologin --comment "screen-side OSWorld" bench-osworld
id bench-clipboard >/dev/null 2>&1 || useradd --system --user-group --home-dir /nonexistent \
    --no-create-home --shell /usr/sbin/nologin --comment "screen-side clipboard" bench-clipboard
id bench-grader >/dev/null 2>&1 || useradd --system --user-group --home-dir /nonexistent \
    --no-create-home --shell /usr/sbin/nologin --comment "screen-side grader" bench-grader

step "sandbox tree at /opt/bench-sandbox"
install -d -o root -g root -m 0755 /opt/bench-sandbox
install -d -o root -g root -m 0755 /opt/bench-sandbox/bin
install -m 0755 "$P/user-command-sandbox" /opt/bench-sandbox/user-command-sandbox
install -m 0755 "$P/sandbox-command-runner" /opt/bench-sandbox/command-runner
install -m 0644 "$P/bench-sandbox-bash-env" /opt/bench-sandbox/bash-env
install -m 0755 "$P/sandbox-launch" /opt/bench-sandbox/bin/soffice
install -m 0755 "$P/sandbox-kill" /opt/bench-sandbox/bin/kill
install -m 0755 "$P/sandbox-clip" /opt/bench-sandbox/bin/xclip

step "derive visible desktop commands and install launcher wrappers"
install -d -o root -g root -m 0755 /etc/bench-sandbox
python3 - /etc/bench-sandbox/launcher-commands <<'PY'
import configparser
import glob
import os
import shlex
import shutil
import sys

out = sys.argv[1]
resolve_path = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/usr/games"
denied = {
    "accerciser", "gnome-screenshot", "gnome-terminal", "remmina",
    "remmina-file-wrapper", "seahorse", "xterm", "xdotool", "wmctrl",
    "scrot", "import",
}
commands = set()
for path in sorted(glob.glob("/usr/share/applications/*.desktop")):
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read(path, encoding="utf-8")
        entry = parser["Desktop Entry"]
        if entry.get("Type") != "Application":
            continue
        if entry.getboolean("Hidden", fallback=False) or entry.getboolean("NoDisplay", fallback=False):
            continue
        # Terminal applications already work as normal commands inside the
        # sandbox; forwarding them would invent a new on-screen terminal.
        if entry.getboolean("Terminal", fallback=False):
            continue
        words = shlex.split(entry.get("Exec", ""))
    except (OSError, ValueError, KeyError):
        continue
    if not words:
        continue
    if os.path.basename(words[0]) == "env":
        words.pop(0)
        while words and ("=" in words[0] or words[0].startswith("-")):
            words.pop(0)
    if not words:
        continue
    command = os.path.basename(words[0])
    if command not in denied and shutil.which(command, path=resolve_path):
        commands.add(command)

# Stable command aliases and companion clients used by the installed apps.
commands.update({
    "code", "crontab", "cvlc", "gimp", "google-chrome", "localc",
    "lodraw", "loimpress", "lowriter", "rhythmbox-client", "soffice",
    "sqlitebrowser", "xdg-open",
})
commands.difference_update(denied)
with open(out, "w", encoding="utf-8") as handle:
    for command in sorted(commands):
        handle.write(command + "\n")
print("launcher commands derived from visible desktop Exec lines:")
print("\n".join(sorted(commands)))
PY
chown root:root /etc/bench-sandbox/launcher-commands
chmod 0644 /etc/bench-sandbox/launcher-commands

# Wrappers that go through the persona launcher: one script, many names.
# Clear old launcher symlinks so a rerun exactly matches the derived policy.
find /opt/bench-sandbox/bin -maxdepth 1 -type l -delete
while IFS= read -r n; do
    [ -n "$n" ] || continue
    [ "$n" = soffice ] && continue
    ln -sfn soffice "/opt/bench-sandbox/bin/$n"
done < /etc/bench-sandbox/launcher-commands
# Clipboard clients that go straight to the bench-clipboard socket.
for n in xsel pbcopy pbpaste; do
    ln -sfn xclip "/opt/bench-sandbox/bin/$n"
done

# r18's tea config was created by the separate `agent` account.  The command
# shell is now the persona, so restore normal ownership of this user config.
if [ -d /home/user/.config/tea ]; then
    chown -R user:user /home/user/.config/tea
fi

# r18 made the clipboard socket private to the old agent helper.  The new
# sandbox is uid=user and reaches the same narrow GET/SET-only bridge directly.
install -m 0644 "$P/bench-clipboard.tmpfiles" /etc/tmpfiles.d/bench-clipboard.conf
systemd-tmpfiles --create /etc/tmpfiles.d/bench-clipboard.conf

step "root entry + launcher installed under /usr/local/libexec/bench"
install -d -o root -g root -m 0755 /usr/local/libexec/bench
if ! command -v apparmor_parser >/dev/null 2>&1; then
    echo "install_sandbox.sh: apparmor_parser is required for the r23 /proc wall" >&2
    exit 1
fi
install -m 0644 "$P/bench-command-sandbox.profile" /etc/apparmor.d/bench-command-sandbox
apparmor_parser -r /etc/apparmor.d/bench-command-sandbox
install -m 0755 "$P/bench-cmd-exec" /usr/local/libexec/bench/bench-cmd-exec
install -m 0755 "$P/bench-sandbox-launcher" /usr/local/libexec/bench/bench-sandbox-launcher
install -m 0755 "$P/bench-sandbox-bus" /usr/local/libexec/bench/bench-sandbox-bus
install -m 0755 "$P/xdg-dbus-proxy" /usr/bin/xdg-dbus-proxy
install -m 0644 "$P/bench-osworld-session-policy.conf" \
    /etc/dbus-1/session.d/bench-osworld.conf
if ! grep -q 'allow user="bench-osworld"' /usr/share/defaults/at-spi2/accessibility.conf; then
    sed -i '/<allow user="root"\/>/a\    <allow user="bench-osworld"/>' \
        /usr/share/defaults/at-spi2/accessibility.conf
fi

step "cgroup slice, firewall, xhost-close"
install -m 0755 "$P/bench-screen-access" /usr/local/sbin/bench-screen-access
install -m 0644 "$P/bench-cmd.slice" /etc/systemd/system/bench-cmd.slice
install -m 0644 "$P/bench-cmd.tmpfiles" /etc/tmpfiles.d/bench-cmd.conf
systemd-tmpfiles --create /etc/tmpfiles.d/bench-cmd.conf
install -m 0755 "$P/bench-cmd-firewall" /usr/local/sbin/bench-cmd-firewall
install -m 0644 "$P/bench-cmd-firewall.service" /etc/systemd/system/bench-cmd-firewall.service
install -m 0755 "$P/bench-xhost-close" /usr/local/sbin/bench-xhost-close
install -m 0644 "$P/bench-xhost-close.service" /etc/systemd/system/bench-xhost-close.service
# Migrate the launcher's old user:bench-osworld 0770 RuntimeDirectory to a
# setgid socket directory. The service now runs as user:user; socket group
# access must not depend on desktop applications inheriting the helper GID.
install -m 0644 "$P/bench-sandbox-launcher.tmpfiles" /etc/tmpfiles.d/bench-sandbox-launcher.conf
systemd-tmpfiles --create /etc/tmpfiles.d/bench-sandbox-launcher.conf
install -m 0644 "$P/bench-sandbox-launcher.service" /etc/systemd/system/bench-sandbox-launcher.service
install -m 0644 "$P/bench-sandbox-bus.service" /etc/systemd/system/bench-sandbox-bus.service

# The old r18 owner-rule was matched on the `agent` uid and covered the same
# harness ports.  Replace it: the same-user sandbox no longer runs as `agent`.
if [ -f /etc/systemd/system/agent-firewall.service ]; then
    systemctl disable agent-firewall.service 2>/dev/null || true
    rm -f /etc/systemd/system/multi-user.target.wants/agent-firewall.service
fi

step "sudo rule: only OSWorld can enter the sandbox"
cat > /etc/sudoers.d/bench-sandbox <<'SUDO'
# The OSWorld server drops the caller into /bench-cmd.slice, then to
# uid=user, then into the mount+user namespace.  Nothing else may.
bench-osworld ALL=(root) NOPASSWD: /usr/local/libexec/bench/bench-cmd-exec, /usr/local/libexec/bench/bench-cmd-exec *
# The persona's clipboard is the same bridge as r18; keep the existing rule
# and add the sandbox uid as a caller.
user ALL=(bench-clipboard) NOPASSWD: /usr/local/libexec/bench/clip-client-user *
bench-osworld ALL=(bench-clipboard) NOPASSWD: /usr/local/libexec/bench/clip-client-user *
SUDO
chmod 0440 /etc/sudoers.d/bench-sandbox
visudo -cf /etc/sudoers.d/bench-sandbox >/dev/null

# Retire the r18-era `agent`-side sudoers and wrappers so the old path is
# gone.  This is the "same-user sandbox and nothing else" line: the model
# never runs as `agent`.
rm -f /etc/sudoers.d/bench-boundary /etc/sudoers.d/bench-agent
for f in /usr/local/bin/libreoffice /usr/local/bin/soffice /usr/local/bin/thunderbird \
         /usr/local/bin/vlc /usr/local/bin/xdg-open /usr/local/bin/gsettings \
         /usr/local/bin/kill /usr/local/bin/pkill /usr/local/bin/killall \
         /usr/local/bin/xclip /usr/local/bin/xsel /usr/local/bin/pbcopy /usr/local/bin/pbpaste; do
    if [ -L "$f" ] || [ -f "$f" ]; then
        # The clipboard clients under /usr/local/bin are for the persona's
        # session (r18 uses them there); the sandbox does not use them.
        case "$f" in
            /usr/local/bin/xclip|/usr/local/bin/xsel|/usr/local/bin/pbcopy|/usr/local/bin/pbpaste)
                : ;;   # keep for the persona's session
            *) rm -f "$f" ;;
        esac
    fi
done

step "clipboard bridge caller list (add uid=user; keep bench-osworld)"
# The bridge's ALLOWED_UIDS covers user, bench-clipboard, and (as a
# migration fallback) `agent`.  With the same-user sandbox, `agent` is
# unused, but the bridge already accepts the persona.
if [ -x /usr/local/libexec/bench/clip-client ]; then
    # The clip-client shim always runs as bench-clipboard through sudo.
    :
fi

step "OSWorld service identity + working dir"
install -d -m 0755 /etc/systemd/system/osworld.service.d
cat > /etc/systemd/system/osworld.service.d/identity.conf <<'UNIT'
[Service]
User=bench-osworld
Group=bench-osworld
WorkingDirectory=/opt/bench/osworld
ExecStart=
ExecStart=/usr/bin/python /opt/bench/osworld/main.py
Environment="HOME=/home/user"
Environment="PYTHONPATH=/home/user/.local/lib/python3.10/site-packages"
Environment="DISPLAY=:0"
Environment="XAUTHORITY=/run/user/1000/gdm/Xauthority"
Environment="DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus"
Environment="XDG_RUNTIME_DIR=/run/user/1000"
UNIT
install -d -o bench-osworld -g bench-osworld -m 0750 /opt/bench/osworld
if [ -d /home/user/server ] && [ ! -e /opt/bench/osworld/main.py ]; then
    cp -a /home/user/server/. /opt/bench/osworld/
fi
chown -R bench-osworld:bench-osworld /opt/bench/osworld
chmod 0750 /opt/bench/osworld
# /screenshot overwrites this fixed file. Create it with private permissions
# before the first request, and preserve those permissions in the base image.
install -d -o bench-osworld -g bench-osworld -m 0700 /opt/bench/osworld/screenshots
touch /opt/bench/osworld/screenshots/screenshot.png
chown -R bench-osworld:bench-osworld /opt/bench/osworld/screenshots
find /opt/bench/osworld/screenshots -type d -exec chmod 0700 {} +
find /opt/bench/osworld/screenshots -type f -exec chmod 0600 {} +
setfacl -m u:bench-osworld:rx /home/user /home/user/.local /home/user/.local/lib \
    /home/user/.local/lib/python3.10 2>/dev/null || true
setfacl -R -m u:bench-osworld:rX /home/user/.local/lib/python3.10/site-packages 2>/dev/null || true

# The persona's home is 750 to keep bench-osworld out by default; the
# per-directory ACLs below let OSWorld upload seed files into the task
# folders.
setfacl -m u:bench-osworld:--x /home/user 2>/dev/null || true
for d in Desktop Documents Downloads Music Pictures Public Templates Videos qa code; do
    [ -d "/home/user/$d" ] || continue
    setfacl -R -m u:bench-osworld:rwX "/home/user/$d" 2>/dev/null || true
done

step "reload and enable"
systemctl daemon-reload
systemctl enable bench-cmd.slice bench-cmd-firewall.service \
    bench-sandbox-launcher.service bench-sandbox-bus.service \
    bench-xhost-close.service osworld.service

step "start the new services on the running system"
systemctl start bench-cmd.slice
systemctl restart bench-cmd-firewall.service
systemctl restart bench-sandbox-launcher.service bench-sandbox-bus.service
systemctl start bench-xhost-close.service

step "one-line acceptance from root (before check_isolation is rerun)"
if [ -x /usr/local/libexec/bench/bench-cmd-exec ] && [ -w /sys/fs/cgroup/bench-cmd.slice/cgroup.procs ]; then
    sudo -n -u bench-osworld sudo -n /usr/local/libexec/bench/bench-cmd-exec -- id || true
fi
echo "install_sandbox.sh done"

# A synchronous restart kills this installer because it is a child of the
# OSWorld service cgroup.  Schedule it after the script has returned to the
# image-update driver; a rebooted image also gets the installed drop-in.
if [ "${BENCH_SKIP_OSWORLD_RESTART:-0}" != 1 ]; then
    systemd-run --quiet --collect --unit="bench-osworld-restart-$$" --on-active=2s \
        /bin/systemctl restart osworld.service
fi
