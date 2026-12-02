# Third-Party Notices

ShellOrScreen uses the following third-party components.

- **OSWorld** (`https://github.com/xlang-ai/OSWorld`, Apache License 2.0):
  Base Ubuntu desktop workstation image referenced in `release/workstation-sources.json` and VM pool patterns adapted in `src/shellorscreen/workstation/vmpool.py`. The Apache license text is included in `licenses/Apache-2.0.txt`.
- **xdg-dbus-proxy** (`https://github.com/flatpak/xdg-dbus-proxy`, LGPL-2.1-or-later):
  Built from upstream source via `src/shellorscreen/workstation/guest/build_dbus_proxy.py` for guest D-Bus sandbox isolation; license text included at `src/shellorscreen/workstation/guest/xdg-dbus-proxy.COPYING`.
- **MailHub Web** (`https://github.com/Task-Web/mailhub_web`):
  Local webmail application built from upstream source via `release/build-mailhub.sh` with the UI identity header patch in `release/mailhub-identity.patch`.
