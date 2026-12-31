"""Pinned public source acquisition; no credentials, models or working trees."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tarfile
import tempfile
import urllib.request

HERE = Path(__file__).resolve().parent


class PublicArchive(tarfile.TarFile):
    def chown(self, tarinfo, targetpath, numeric_owner):
        # The embedded Windows engine supplies geteuid() for Unix-only callers.
        # That shim must not make tarfile attempt nonexistent Unix ownership APIs.
        if sys.platform != 'win32':
            super().chown(tarinfo, targetpath, numeric_owner)


def digest(path):
    value = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            value.update(block)
    return value.hexdigest()


def download(url, target, expected):
    if not re.fullmatch('[0-9a-fA-F]{64}', expected):
        raise ValueError('A SHA256 from a trusted publisher is required')
    if target.is_file() and digest(target) == expected.lower():
        return
    if not url.startswith('https://'):
        raise ValueError('Downloads require HTTPS')
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.download-', dir=target.parent)
    try:
        request = urllib.request.Request(url, headers={'User-Agent': 'Kilix/0.2.2'})
        with os.fdopen(fd, 'wb') as output, urllib.request.urlopen(request, timeout=120) as response:
            if not response.url.startswith('https://'):
                raise ValueError('Refusing a non-HTTPS redirect')
            shutil.copyfileobj(response, output)
        if digest(temporary) != expected.lower():
            raise ValueError('Download SHA256 mismatch: ' + url)
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def repository(prefix):
    return {'games': 'kilix-games', 'needle': 'kilix-needle'}.get(prefix, prefix.rsplit('/', 1)[-1])


def revisions(prefixes):
    pins = json.loads((HERE / 'source-revisions.json').read_text())
    return {path: pin for path, pin in pins.items()
            if any(path == prefix or path.startswith(prefix + '/') for prefix in prefixes)}


def _carrier_engine():
    """Load only Content packaged beside this companion or its source host."""
    roots = (HERE.parent / 'wsl-bin', HERE.parent.parent)
    for root in roots:
        loader = root / 'config/kilix_sdk/_packages.py'
        content = root / 'third_party/kilix-content/src'
        if not loader.is_file() or not (content / 'kilix_content/__init__.py').is_file():
            continue
        spec = importlib.util.spec_from_file_location('_companion_packages', loader)
        if spec is None or spec.loader is None:
            raise ImportError('packaged Content loader is unavailable')
        packages = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(packages)
        packages.load_pinned_package('kilix_content', (content,),
                                     'packaged Content is unavailable')
        from kilix_content.source_carrier import materialize_source
        return materialize_source
    raise ImportError('packaged Content source-carrier engine is unavailable')


def _source_carrier(repository_url, destination, revision):
    """Ask Content's single source-carrier authority for the complete closure."""
    try:
        materialize_source = _carrier_engine()
    except ImportError as error:
        raise ValueError('Source acquisition requires the Content source-carrier engine') from error
    destination.parent.mkdir(parents=True, exist_ok=True)
    return materialize_source(repository_url, revision, destination)


def _playalong_carrier(destination, revision):
    return _source_carrier('https://github.com/itsmygithubacct/kilix-playalong.git', destination, revision)


def _needle_carrier(destination, revision):
    return _source_carrier('https://github.com/itsmygithubacct/kilix-needle.git', destination, revision)


def materialize(prefixes, destination, cache):
    """Extract the exact reviewed closure, including explicit submodule pins."""
    hashes = json.loads((HERE / 'source-archives.json').read_text())
    pins = revisions(prefixes)
    if not all(prefix in pins for prefix in prefixes):
        raise ValueError('Source prefix has no reviewed revision')
    carrier_roots = set()
    for prefix, acquire in (('apps/kilix-playalong', _playalong_carrier), ('needle', _needle_carrier)):
        if prefix in pins and acquire(destination / prefix, pins[prefix]):
            carrier_roots.add(prefix)
    # Detect a missing carrier anywhere in the selection before downloading archives.
    public = []
    for prefix, pin in pins.items():
        if any(prefix == root or prefix.startswith(root + '/') for root in carrier_roots):
            continue  # Content verified and materialized this complete closure.
        repo = repository(prefix)
        key = repo + '/' + pin
        if key not in hashes:
            raise ValueError('Exact source requires a configured verified source carrier: ' + prefix)
        public.append((prefix, repo, pin, hashes[key]))
    for prefix, repo, pin, expected in public:
        archive = cache / (repo + '-' + pin + '.tar.gz')
        download(f'https://codeload.github.com/itsmygithubacct/{repo}/tar.gz/{pin}', archive, expected)
        target = destination / prefix
        target.mkdir(parents=True, exist_ok=True)
        with PublicArchive.open(archive, 'r:gz') as source:
            members = source.getmembers()
            top = repo + '-' + pin
            for member in members:
                if member.name == top:
                    member.name = '.'
                elif member.name.startswith(top + '/'):
                    member.name = member.name[len(top) + 1:]
                else:
                    raise ValueError('Unexpected source archive root')
                if member.islnk():
                    if not member.linkname.startswith(top + '/'):
                        raise ValueError('Unexpected source archive hard link')
                    member.linkname = member.linkname[len(top) + 1:]
            source.extractall(target, members=members, filter='data')
    return pins
