"""Install digest-pinned tools from the evaluator host into the desktop user's ~/.local."""
from __future__ import annotations

import hashlib
import io
import json
import os
import posixpath
import re
import shlex
import tarfile
import time
from pathlib import Path
from shellorscreen.paths import ROOT

from shellorscreen.scenes import env

MANIFEST = Path(__file__).with_name('user_tools.json')
CHUNK_BYTES = 4 * 1024 * 1024


def vendor_directory() -> Path:
    default = ROOT / 'user-tools'
    return Path(os.environ.get('SOS_USER_TOOLS_ROOT', default))


def describe(name: str) -> dict:
    tools = json.loads(MANIFEST.read_text())['tools']
    if name not in tools:
        raise ValueError(f'unknown vendored tool: {name}')
    return dict(tools[name])


def inspect_archive(data: bytes) -> list[dict]:
    """Validate the closed, relative archive namespace before uploading anything."""
    entries = []
    seen = set()
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as archive:
        for member in archive:
            name = member.name
            if not name or name.startswith('/') or any(x in ('..', '') for x in name.split('/')):
                raise ValueError(f'unsafe archive path: {name}')
            if name in seen or not (member.isfile() or member.isdir() or member.issym()):
                raise ValueError(f'duplicate or unsupported archive member: {name}')
            seen.add(name)
            if member.issym():
                target = posixpath.normpath(posixpath.join(posixpath.dirname(name), member.linkname))
                if member.linkname.startswith('/') or target == '..' or target.startswith('../'):
                    raise ValueError(f'archive symlink escapes ~/.local: {name}')
            entries.append({'path': name, 'kind': 'link' if member.issym() else 'file' if member.isfile() else 'dir'})
    return entries


INSTALL = r'''
import hashlib,json,os,pathlib,shutil,sys,tarfile,tempfile
plan=json.loads(sys.argv[1])
if os.getuid()!=1000: raise RuntimeError('tool installation must run as desktop uid 1000')
root=pathlib.Path('/home/user/.local')
if root.is_symlink(): raise RuntimeError('~/.local must not be a symlink')
root.mkdir(parents=True,exist_ok=True)
cache=root/'share/user-tools/cache'
cache.resolve().relative_to(root.resolve())
cache.mkdir(parents=True,exist_ok=True)
archive_path=cache/(plan['sha256']+'.tar.gz')
fd,tmp=tempfile.mkstemp(dir=cache,prefix='.assembling-')
try:
    digest=hashlib.sha256()
    with os.fdopen(fd,'wb') as output:
        for name in plan['chunks']:
            part=pathlib.Path(name)
            part.resolve().relative_to(cache.resolve())
            if part.is_symlink(): raise RuntimeError('a tool chunk became a symlink')
            with part.open('rb') as source:
                while True:
                    block=source.read(1024*1024)
                    if not block:break
                    digest.update(block);output.write(block)
    if digest.hexdigest()!=plan['sha256']: raise RuntimeError('tool archive digest differs after upload')
    os.replace(tmp,archive_path)
    installed=0
    with tarfile.open(archive_path,'r:gz') as archive:
        for member in archive:
            parts=pathlib.PurePosixPath(member.name)
            if parts.is_absolute() or '..' in parts.parts:raise RuntimeError('unsafe tool archive path')
            target=root.joinpath(*parts.parts)
            target.parent.resolve().relative_to(root.resolve())
            target.parent.mkdir(parents=True,exist_ok=True)
            if member.isdir():
                target.resolve().relative_to(root.resolve());target.mkdir(exist_ok=True);continue
            if not (member.isfile() or member.issym()):raise RuntimeError('unsupported tool archive member')
            if target.is_dir() and not target.is_symlink():raise RuntimeError('file would replace a directory')
            if member.issym():
                if pathlib.PurePosixPath(member.linkname).is_absolute():raise RuntimeError('absolute tool symlink')
                (target.parent/member.linkname).resolve().relative_to(root.resolve())
                if target.exists() or target.is_symlink():target.unlink()
                target.symlink_to(member.linkname)
            else:
                fd,staged=tempfile.mkstemp(dir=target.parent,prefix='.tool-install-')
                try:
                    with os.fdopen(fd,'wb') as out,archive.extractfile(member) as source:shutil.copyfileobj(source,out)
                    os.chmod(staged,0o755 if member.mode & 0o111 else 0o644)
                    os.replace(staged,target)
                finally:
                    if os.path.exists(staged):os.unlink(staged)
            installed+=1
    entrypoints={}
    for name,relative in plan['entrypoints'].items():
        path=root/relative;path.resolve().relative_to(root.resolve())
        if not path.is_file() or not os.access(path,os.R_OK|os.X_OK):raise RuntimeError('tool entrypoint is not executable: '+name)
        entrypoints[name]=str(path)
    print(json.dumps({'ok':True,'tool':plan['tool'],'sha256':plan['sha256'],'installed':installed,'entrypoints':entrypoints}))
finally:
    if os.path.exists(tmp):os.unlink(tmp)
    for name in plan['chunks']:
        path=pathlib.Path(name)
        if path.is_file() and not path.is_symlink():path.unlink()
'''


def install(server: str, name: str, *, expected_sha256: str | None = None, deadline: float | None = None) -> dict:
    """Install one manifest entry, using checked carriers and uid-1000 atomic extraction."""
    spec = describe(name)
    if expected_sha256 is not None and expected_sha256 != spec['sha256']:
        raise ValueError('recorded tool digest differs from the vendored manifest')
    if Path(spec['file']).name != spec['file'] or not re.fullmatch('[0-9a-f]{64}', spec['sha256']):
        raise ValueError('invalid vendored artifact descriptor')
    source = vendor_directory() / spec['file']
    if source.is_symlink():
        raise ValueError('vendored artifact must not be a symlink')
    data = source.read_bytes()
    if len(data) != spec['size'] or hashlib.sha256(data).hexdigest() != spec['sha256']:
        raise ValueError('vendored artifact digest or size differs before upload')
    inspect_archive(data)
    preflight = ("import os,pathlib; assert os.getuid()==1000; "
                 "root=pathlib.Path('/home/user/.local'); assert not root.is_symlink(); "
                 "cache=root/'share/user-tools/cache'; cache.resolve().relative_to(root.resolve()); "
                 "cache.mkdir(parents=True,exist_ok=True)")
    env.shell(server, 'python3 -c ' + shlex.quote(preflight), 'unsafe user-tool installation directory')
    chunks = []
    try:
        for n, offset in enumerate(range(0, len(data), CHUNK_BYTES)):
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError('live tool installation deadline reached')
            target = f'/home/user/.local/share/user-tools/cache/{spec["sha256"]}.part-{n:04d}'
            chunks.append(target)
            env.install_file(server, target, data[offset:offset + CHUNK_BYTES], mode=0o600)
        plan = {'tool': name, 'sha256': spec['sha256'], 'entrypoints': spec['entrypoints'], 'chunks': chunks}
        command = 'python3 -c ' + shlex.quote(INSTALL) + ' ' + shlex.quote(json.dumps(plan))
        result = env.shell(server, command, f'could not install vendored {name} as the desktop user')
        installed = json.loads(result['stdout'].strip().splitlines()[-1])
        receipt_path = f'/home/user/.local/share/user-tools/installed/{name}.json'
        receipt = {'tool': name, 'sha256': spec['sha256'], 'versions': spec.get('versions', {}),
                   'sources': spec.get('sources', []), 'entrypoints': spec['entrypoints']}
        env.install_file(server, receipt_path, (json.dumps(receipt, sort_keys=True) + '\n').encode(), mode=0o644)
        return {**installed, 'versions': receipt['versions'], 'receipt': receipt_path}
    finally:
        if chunks:
            env.shell(server, 'rm -f -- ' + ' '.join(shlex.quote(x) for x in chunks), 'could not remove tool upload chunks')
