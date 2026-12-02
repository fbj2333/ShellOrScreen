"""Build the guest's upstream 0.1.6 proxy on Ubuntu 22.04 (x86-64).

Usage: python3 build_dbus_proxy.py OUTPUT_DIRECTORY
Requires gcc and the gio-unix-2.0 development package.
Release 0.1.6 adds the sd-bus authentication support needed by systemctl.
"""
import pathlib
import shlex
import subprocess
import sys
import urllib.request

out = pathlib.Path(sys.argv[1]).resolve()
source = out / 'xdg-dbus-proxy-0.1.6-source'
source.mkdir(parents=True, exist_ok=True)
for name in ('dbus-proxy.c', 'flatpak-proxy.c', 'flatpak-proxy.h', 'backport-autoptr.h', 'COPYING'):
    url = 'https://raw.githubusercontent.com/flatpak/xdg-dbus-proxy/0.1.6/' + name
    (source / name).write_bytes(urllib.request.urlopen(url, timeout=30).read())
(source / 'config.h').write_text(
    '#define BINDIR "/usr/local/bin"\n#define PACKAGE_NAME "xdg-dbus-proxy"\n'
    '#define PACKAGE_VERSION "0.1.6"\n')
flags = shlex.split(subprocess.check_output(
    ['pkg-config', '--cflags', '--libs', 'gio-unix-2.0'], text=True))
subprocess.run(['gcc', '-O2', '-D_GNU_SOURCE', '-I.', 'dbus-proxy.c',
                'flatpak-proxy.c', '-o', str(out / 'xdg-dbus-proxy'), *flags],
               cwd=source, check=True)
(out / 'xdg-dbus-proxy.COPYING').write_bytes((source / 'COPYING').read_bytes())
