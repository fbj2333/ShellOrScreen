#!/bin/bash
# Install the second-stage command-line boundary on an existing workstation
# image.  The shell keeps the host uid `agent` (so X and the protected helper
# accounts stay outside it), receives ACLs to the persona's ordinary files, and
# enters a small mount namespace with a filtered session bus.
set -euo pipefail
P=${1:?usage: install_permission_boundary.sh PAYLOAD_DIR}
H=/home/user
export DEBIAN_FRONTEND=noninteractive

step() { printf '\n== %s\n' "$*"; }

step "protected service accounts"
id bench-osworld >/dev/null 2>&1 || useradd --system --user-group --home-dir /opt/bench/osworld \
    --create-home --shell /usr/sbin/nologin --comment "screen-side OSWorld" bench-osworld
id bench-clipboard >/dev/null 2>&1 || useradd --system --user-group --home-dir /nonexistent \
    --no-create-home --shell /usr/sbin/nologin --comment "screen-side clipboard" bench-clipboard
id bench-grader >/dev/null 2>&1 || useradd --system --user-group --home-dir /nonexistent \
    --no-create-home --shell /usr/sbin/nologin --comment "screen-side grader" bench-grader

step "persona files: agent gets the user's ordinary file powers"
# The old image used a sticky home and a small ACL allowlist.  Remove that
# artificial boundary, then remove the browser/keyring exceptions below.
chmod o-rwx "$H"
chmod -t "$H" 2>/dev/null || true
setfacl -m u:agent:rwx "$H"
setfacl -R -m u:agent:rwX "$H"
find "$H" -type d -exec setfacl -m d:u:agent:rwx {} + 2>/dev/null || true
# The browser's stored login state and the keyring remain screen-side.
for protected in "$H/.local/share/keyrings" "$H/server"; do
    if [ -e "$protected" ]; then
        find "$protected" -type d -exec setfacl -x u:agent -x d:u:agent {} + 2>/dev/null || true
        find "$protected" -type f -exec setfacl -x u:agent {} + 2>/dev/null || true
        chmod -R go-rwx "$protected" 2>/dev/null || true
    fi
done
# Chrome stays usable from the command line, except for the stored secrets
# named by the task design.  History, Sessions, Bookmarks and Preferences keep
# the agent ACL so a task can edit them and restart Chrome.
for secret in \
    "$H/.config/google-chrome/Default/Cookies" \
    "$H/.config/google-chrome/Default/Network/Cookies" \
    "$H/.config/google-chrome/Default/Login Data" \
    "$H/.config/google-chrome/Default/Login Data For Account" \
    "$H/.config/google-chrome/Default/Web Data"; do
    if [ -e "$secret" ]; then
        setfacl -x u:agent "$secret" 2>/dev/null || true
        chmod go-rwx "$secret" 2>/dev/null || true
    fi
done
# The ordinary Chrome profile remains command-line-editable application state.
# Reapply the ACL after the base profile permissions, then remove it once more
# from only the named secret files.
for chrome_root in "$H/.config/google-chrome" "$H/.cache/google-chrome"; do
    if [ -d "$chrome_root" ]; then
        setfacl -R -m u:agent:rwX "$chrome_root"
    fi
done
for secret in \
    "$H/.config/google-chrome/Default/Cookies" \
    "$H/.config/google-chrome/Default/Network/Cookies" \
    "$H/.config/google-chrome/Default/Login Data" \
    "$H/.config/google-chrome/Default/Login Data For Account" \
    "$H/.config/google-chrome/Default/Web Data"; do
    if [ -e "$secret" ]; then
        setfacl -x u:agent "$secret" 2>/dev/null || true
        chmod go-rwx "$secret" 2>/dev/null || true
    fi
done
for ordinary in \
    "$H/.config/google-chrome/Default/History" \
    "$H/.config/google-chrome/Default/Bookmarks" \
    "$H/.config/google-chrome/Default/Preferences"; do
    [ -e "$ordinary" ] && setfacl -m u:agent:rw,m::rw "$ordinary" 2>/dev/null || true
done
# The command-line agent can edit the applications' own settings and data.
# The protected browser and server paths above are the only exceptions.

step "screen-side OSWorld server outside the agent's uid"
install -d -o root -g root -m 0755 /opt/bench
rm -rf /opt/bench/osworld
install -d -o user -g user -m 0750 /opt/bench/osworld
cp -a "$H/server/." /opt/bench/osworld/
chown -R user:user /opt/bench/osworld
# The server must be able to upload task fixtures into the persona's normal
# task directories while remaining unable to write the protected server copy.
setfacl -m u:bench-osworld:--x "$H"
for d in Desktop Documents Downloads Music Pictures Public Templates Videos qa code; do
    [ -d "$H/$d" ] || continue
    setfacl -R -m u:bench-osworld:rwX "$H/$d"
done

install -d -m 0755 /etc/systemd/system/osworld.service.d
cat > /etc/systemd/system/osworld.service.d/identity.conf <<'UNIT'
[Service]
User=user
Group=user
WorkingDirectory=/opt/bench/osworld
ExecStart=
ExecStart=/usr/bin/python /opt/bench/osworld/main.py
Environment="DISPLAY=:0"
Environment="DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus"
Environment="XDG_RUNTIME_DIR=/run/user/1000"
UNIT

step "screen-side X access and filtered session bus"
install -m 0755 "$P/bench-screen-access" /usr/local/sbin/bench-screen-access
install -m 0644 "$P/bench-screen-access.service" /etc/systemd/system/bench-screen-access.service
install -m 0755 "$P/bench-profile-acl" /usr/local/sbin/bench-profile-acl
install -m 0644 "$P/bench-profile-acl.service" /etc/systemd/system/bench-profile-acl.service
install -m 0644 "$P/bench-agent-session-policy.conf" /etc/dbus-1/session.d/bench-agent.conf
systemctl --global disable bench-agent-bus.service 2>/dev/null || true
rm -f /etc/systemd/user/bench-agent-bus.service /etc/tmpfiles.d/bench-agent-bus.conf

step "clipboard: a protected service with a narrow client"
install -m 0755 "$P/clipboard-bridge" /usr/local/libexec/bench/clipboard-bridge
install -m 0755 "$P/clip-client-user" /usr/local/libexec/bench/clip-client-user
install -m 0755 "$P/clip-client" /usr/local/libexec/bench/clip-client
for c in xclip xsel pbcopy pbpaste; do
    ln -sfn /usr/local/libexec/bench/clip-client "/usr/local/bin/$c"
done
install -m 0644 "$P/bench-clipboard.tmpfiles" /etc/tmpfiles.d/bench-clipboard.conf
systemd-tmpfiles --create /etc/tmpfiles.d/bench-clipboard.conf
install -m 0644 "$P/bench-clipboard.service" /etc/systemd/system/bench-clipboard.service
systemctl --global disable bench-clipboard.service 2>/dev/null || true
rm -f /etc/systemd/user/bench-clipboard.service

step "ordinary process controls, scoped to the persona"
install -m 0755 "$P/bench-signal-persona" /usr/local/bin/kill
install -m 0755 "$P/bench-pkill-persona" /usr/local/bin/pkill
install -m 0755 "$P/bench-killall-persona" /usr/local/bin/killall
cat > /usr/local/libexec/bench/agent-env <<'ENV'
# bash reads this through BASH_ENV.  kill is a bash builtin, so make its
# ordinary spelling cross only to the persona's uid as well.
kill() { /usr/local/bin/kill "$@"; }
ENV

# Launching an installed desktop application is still an ordinary command,
# but its GUI process must have the persona's X credentials.  The shell does
# not receive those credentials itself.  Applications with D-Bus activation
# continue to use the filtered session bus directly.
for app in libreoffice soffice thunderbird vlc xdg-open; do
    if [ -x "/usr/bin/$app" ]; then
        cat > "/usr/local/bin/$app" <<EOF_APP
#!/bin/sh
export DISPLAY=:0 XAUTHORITY=/run/user/1000/gdm/Xauthority DBUS_SESSION_BUS_ADDRESS=unix:path=/run/bench-agent-bus/session
exec /usr/bin/sudo -n -u user /usr/bin/$app "\$@"
EOF_APP
        chmod 0755 "/usr/local/bin/$app"
    fi
done

cat > /usr/local/bin/gsettings <<'EOF_GSETTINGS'
#!/bin/sh
export DISPLAY=:0 XAUTHORITY=/run/user/1000/gdm/Xauthority DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus
exec /usr/bin/sudo -n --preserve-env=DISPLAY,XAUTHORITY,DBUS_SESSION_BUS_ADDRESS -u user /usr/bin/gsettings "$@"
EOF_GSETTINGS
chmod 0755 /usr/local/bin/gsettings

cat > /etc/sudoers.d/bench-boundary <<'SUDO'
# OSWorld remains a screen-side service, but it may start only the agent shell.
bench-osworld ALL=(agent) NOPASSWD: /usr/local/libexec/bench/agent-shell *
# The clipboard command is the only path from the agent to its bridge.
agent ALL=(bench-clipboard) NOPASSWD: /usr/local/libexec/bench/clip-client-user *
bench-osworld ALL=(bench-clipboard) NOPASSWD: /usr/local/libexec/bench/clip-client-user *
# Ordinary kill/pkill/killall names target the persona's own applications.  The
# protected services have distinct uids and therefore remain unsignalable.
agent ALL=(user) NOPASSWD: /usr/bin/kill, /usr/bin/kill *, /usr/bin/pkill, /usr/bin/pkill *, /usr/bin/killall, /usr/bin/killall *, /usr/bin/libreoffice, /usr/bin/libreoffice *, /usr/bin/soffice, /usr/bin/soffice *, /usr/bin/thunderbird, /usr/bin/thunderbird *, /usr/bin/vlc, /usr/bin/vlc *, /usr/bin/xdg-open, /usr/bin/xdg-open *, SETENV: /usr/bin/gsettings, SETENV: /usr/bin/gsettings *
SUDO
chmod 0440 /etc/sudoers.d/bench-boundary
visudo -cf /etc/sudoers.d/bench-boundary >/dev/null

step "shell and protected-helper services"
install -m 0755 "$P/agent-shell" /usr/local/libexec/bench/agent-shell
install -m 0644 "$P/bench-grader-guard.service" /etc/systemd/system/bench-grader-guard.service
systemctl daemon-reload
systemctl enable bench-screen-access.service bench-profile-acl.service bench-clipboard.service bench-grader-guard.service osworld.service

step "done"
