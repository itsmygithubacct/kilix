"""Pinned distribution artifacts for the coding-agent installers.

A bootstrap script hash is not an artifact pin. The vendor scripts select a
moving "latest" payload, so replacing that hash with the hash of today's
script still does not name the bytes that would be executed. An entry below
is installed only when every listed publisher reports the pinned digest and
the downloaded bytes match it. The Kilix confirmation is the only prompt.
Nothing here accepts a vendor licence or copies credentials into the process
that runs ``--version``.

Reviewed 2026-11-27 without executing a vendor bootstrap:

Codex 0.172.0. ``releases.openai.com`` release metadata and the GitHub
release ``rust-v0.172.0`` report the same digest for
``codex-package_SHA256SUMS`` and for both Linux package archives. The
checksum files downloaded from the two hosts were byte-identical and name
those digests.

Claude Code 2.1.332, x86_64. GitHub's asset digest for
``claude-linux-x64.tar.gz`` matches ``SHASUMS256.txt``. Unpacking that
archive produced one member, ``claude``, whose sha256 is the ``linux-x64``
checksum in the downloads manifest for that version. The arm64 archive
digest matches the same two GitHub documents, and the manifest publishes a
``linux-arm64`` executable checksum. Installation checks the archive and
executable against their respective digests.

Grok is absent. The stable channel is a version pointer. The binary URL on
the download host and the object-store URL return one object (same etag,
md5 and length). No checksum document is published beside it, so there is
no second digest to pin.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
from pathlib import Path


_MAX_BYTES = 800 * 1024 * 1024

# Bootstrap rows stay on the 2026-09-25 script hashes. These are the
# artifact pins, keyed by agent id.
ARTIFACTS = {
    "codex": {
        "version": "0.172.0",
        "tag": "rust-v0.172.0",
        "kind": "two-publishers",
        "checksum_name": "codex-package_SHA256SUMS",
        "checksum_sha256":
            "a8ec955bfa912219452807052e2e590f86f794a2969741cba7b479f9cafb7b3e",
        "publishers": (
            {
                "name": "releases.openai.com",
                "checksum_url":
                    "https://releases.openai.com/codex/releases/0.172.0/"
                    "codex-package_SHA256SUMS",
                "metadata_url":
                    "https://releases.openai.com/codex/releases/0.172.0/"
                    "release.json",
                "asset_url":
                    "https://releases.openai.com/codex/releases/0.172.0/{asset}",
            },
            {
                "name": "github.com/openai/codex",
                "checksum_url":
                    "https://github.com/openai/codex/releases/download/"
                    "rust-v0.172.0/codex-package_SHA256SUMS",
                "metadata_url":
                    "https://api.github.com/repos/openai/codex/releases/tags/"
                    "rust-v0.172.0",
                "asset_url":
                    "https://github.com/openai/codex/releases/download/"
                    "rust-v0.172.0/{asset}",
            },
        ),
        "platforms": {
            "x86_64": {
                "asset": "codex-package-x86_64-unknown-linux-musl.tar.gz",
                "sha256":
                    "63e3b00065ed7f62166d0522e17f663cb866a31d80d03e63365482ed34a1d991",
                "layout": "tree",
                "member": "bin/codex",
            },
            "aarch64": {
                "asset": "codex-package-aarch64-unknown-linux-musl.tar.gz",
                "sha256":
                    "faf17b8071927f33346a805dc8cb45de4e08c0d75cf0e5e68cecddca28b8861e",
                "layout": "tree",
                "member": "bin/codex",
            },
        },
    },
    "claude": {
        "version": "2.1.332",
        "tag": "v2.1.332",
        "kind": "archive-and-manifest",
        "checksum_name": "SHASUMS256.txt",
        "checksum_sha256":
            "1137efd10bed77d80eb17958f3942e80feabbb9ab1aa3f33e7d167aadbe87a5e",
        "checksum_url":
            "https://github.com/anthropics/claude-code/releases/download/"
            "v2.1.332/SHASUMS256.txt",
        "metadata_url":
            "https://api.github.com/repos/anthropics/claude-code/releases/tags/"
            "v2.1.332",
        "manifest_url":
            "https://downloads.claude.ai/claude-code-releases/2.1.332/"
            "manifest.json",
        "asset_url":
            "https://github.com/anthropics/claude-code/releases/download/"
            "v2.1.332/{asset}",
        "platforms": {
            "x86_64": {
                "asset": "claude-linux-x64.tar.gz",
                "sha256":
                    "cab5bc60de00f7238b7974d281db4c177385490744ee44b329f6509e1606ca3c",
                "binary_sha256":
                    "a2df1f41bb00250992926420d0063f89b127cb81abdd284dbefb80c50ff1d026",
                "manifest_key": "linux-x64",
                "layout": "file",
                "member": "claude",
            },
            "aarch64": {
                "asset": "claude-linux-arm64.tar.gz",
                "sha256":
                    "e9378099be748c8dd473884ec47cf8eea5dfcc3ae70cfaeba2695d06846d28f2",
                "binary_sha256":
                    "50c305fcb8912851ce774429131d94ed6f84edbe3d8d0ed7a59dade5d893acc0",
                "manifest_key": "linux-arm64",
                "layout": "file",
                "member": "claude",
            },
        },
    },
}


def machine_arch(machine: str) -> str:
    if machine in {"x86_64", "amd64"}:
        return "x86_64"
    if machine in {"aarch64", "arm64"}:
        return "aarch64"
    return ""


def fetch(url: str, dest: Path, *, timeout: float) -> str:
    """Download ``url`` to ``dest`` and return the sha256 of the bytes.

    Redirects off HTTPS are refused. The body is capped so a wrong response
    cannot fill the disk.
    """
    if not url.startswith("https://"):
        raise RuntimeError(f"refusing non-https URL {url}")
    opener = urllib.request.build_opener(_HttpsOnlyRedirect())
    request = urllib.request.Request(
        url, headers={"User-Agent": "kilix-install", "Accept": "*/*"})
    hasher = hashlib.sha256()
    total = 0
    try:
        with opener.open(request, timeout=timeout) as response:
            final = response.geturl()
            if not final.startswith("https://"):
                raise RuntimeError(f"refusing non-https response from {url}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("wb") as handle:
                while True:
                    block = response.read(1024 * 1024)
                    if not block:
                        break
                    total += len(block)
                    if total > _MAX_BYTES:
                        raise RuntimeError(f"response from {url} exceeds {_MAX_BYTES} bytes")
                    hasher.update(block)
                    handle.write(block)
    except (OSError, urllib.error.URLError) as error:
        raise RuntimeError(f"could not download {url}: {error}") from error
    return hasher.hexdigest()


class _HttpsOnlyRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not str(newurl).startswith("https://"):
            raise RuntimeError(f"refusing redirect to {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def install(agent: dict, artifact: dict, *, assume_yes: bool,
            fetch_to=None, probe=None, machine: str | None = None) -> int:
    """Install one pinned artifact, or refuse it.

    ``fetch_to`` and ``probe`` exist so a test can supply the publisher
    documents and the version check without touching the network.
    """
    machine = machine if machine is not None else os.uname().machine
    arch = machine_arch(machine)
    platform = (artifact.get("platforms") or {}).get(arch)
    if platform is None:
        print(f"kilix install: {agent['label']} has no pinned artifact "
              f"for this machine ({machine}).", file=sys.stderr)
        return 2
    _print_plan(agent, artifact, platform)
    if not assume_yes:
        try:
            answer = input("run it? [y/N] ").strip().lower()
        except EOFError:
            answer = ""
        if answer not in ("y", "yes"):
            print("cancelled.")
            return 1
    fetch_to = fetch_to or fetch
    probe = probe or _probe_version
    try:
        with tempfile.TemporaryDirectory(prefix=f"kilix-{agent['id']}-") as tmp:
            root = Path(tmp)
            archive = _download_verified(artifact, platform, root, fetch_to)
            placed = _place(agent, artifact, platform, archive, probe)
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"kilix install: {error}", file=sys.stderr)
        return 1
    print(f"{agent['label']} is installed: {placed}")
    if shutil.which(agent["command"]) is None:
        print(f"{agent['label']} is installed at {placed}, but that "
              "directory is not on this shell's PATH.")
        print("kilix pane shells put ~/.local/bin on PATH; open a new pane, "
              "or add the directory to PATH for this shell.")
    return 0


def _print_plan(agent: dict, artifact: dict, platform: dict) -> None:
    print(f"{agent['label']} installs from a pinned distribution artifact:")
    print(f"    version {artifact['version']}")
    print(f"    asset {platform['asset']}")
    print(f"    sha256 {platform['sha256']}")
    binary = platform.get("binary_sha256")
    if binary:
        print(f"    binary sha256 {binary}")
    print(f"    checksum {artifact['checksum_name']} "
          f"sha256 {artifact['checksum_sha256']}")
    if artifact["kind"] == "two-publishers":
        for publisher in artifact["publishers"]:
            print(f"    publisher {publisher['name']}")
            print(f"        {publisher['checksum_url']}")
            print(f"        {publisher['metadata_url']}")
            print(f"        {publisher['asset_url'].format(asset=platform['asset'])}")
    else:
        print(f"    checksum {artifact['checksum_url']}")
        print(f"    release {artifact['metadata_url']}")
        print(f"    manifest {artifact['manifest_url']}")
        print(f"    archive {artifact['asset_url'].format(asset=platform['asset'])}")
    print("The vendor bootstrap is not run. No licence prompt is answered.")


def _download_verified(artifact: dict, platform: dict, root: Path, fetch_to) -> Path:
    if artifact["kind"] == "two-publishers":
        return _download_two_publishers(artifact, platform, root, fetch_to)
    if artifact["kind"] == "archive-and-manifest":
        return _download_archive_manifest(artifact, platform, root, fetch_to)
    raise RuntimeError(f"unknown artifact kind {artifact['kind']}")


def _download_two_publishers(artifact, platform, root: Path, fetch_to) -> Path:
    publishers = artifact["publishers"]
    if len(publishers) < 2:
        raise RuntimeError("an artifact needs two publishers")
    hosts = {_host(item["checksum_url"]) for item in publishers}
    if len(hosts) < 2:
        raise RuntimeError("the publishers are not independent")
    for publisher in publishers:
        checksum = root / f"checksum-{publisher['name'].replace('/', '_')}"
        digest = fetch_to(publisher["checksum_url"], checksum, timeout=60)
        if digest != artifact["checksum_sha256"]:
            raise RuntimeError(
                f"checksum from {publisher['name']} sha256 {digest} does not "
                f"match pin {artifact['checksum_sha256']}")
        named = _checksum_line(checksum.read_text(encoding="utf-8"), platform["asset"])
        if named != platform["sha256"]:
            raise RuntimeError(
                f"checksum from {publisher['name']} names {named} for "
                f"{platform['asset']}, not {platform['sha256']}")
        metadata = root / f"metadata-{publisher['name'].replace('/', '_')}"
        fetch_to(publisher["metadata_url"], metadata, timeout=60)
        document = _read_json(metadata, publisher["metadata_url"])
        _require_release(document, artifact, platform, publisher["name"])
    archive = root / platform["asset"]
    first = publishers[0]
    url = first["asset_url"].format(asset=platform["asset"])
    digest = fetch_to(url, archive, timeout=900)
    if digest != platform["sha256"]:
        raise RuntimeError(
            f"archive from {first['name']} sha256 {digest} does not match "
            f"pin {platform['sha256']}")
    return archive


def _download_archive_manifest(artifact, platform, root: Path, fetch_to) -> Path:
    if _host(artifact["manifest_url"]) == _host(artifact["asset_url"]):
        raise RuntimeError("the manifest host and the archive host are the same")
    checksum = root / artifact["checksum_name"]
    digest = fetch_to(artifact["checksum_url"], checksum, timeout=60)
    if digest != artifact["checksum_sha256"]:
        raise RuntimeError(
            f"checksum file sha256 {digest} does not match pin "
            f"{artifact['checksum_sha256']}")
    named = _checksum_line(checksum.read_text(encoding="utf-8"), platform["asset"])
    if named != platform["sha256"]:
        raise RuntimeError(
            f"checksum file names {named} for {platform['asset']}, "
            f"not {platform['sha256']}")
    metadata = root / "release.json"
    fetch_to(artifact["metadata_url"], metadata, timeout=60)
    document = _read_json(metadata, artifact["metadata_url"])
    _require_release(document, artifact, platform, "release metadata")
    sums_digest = _asset_digest(document, artifact["checksum_name"])
    if sums_digest != artifact["checksum_sha256"]:
        raise RuntimeError(
            "release metadata digest for the checksum file does not match the pin")
    manifest_path = root / "manifest.json"
    fetch_to(artifact["manifest_url"], manifest_path, timeout=60)
    manifest = _read_json(manifest_path, artifact["manifest_url"])
    if manifest.get("version") != artifact["version"]:
        raise RuntimeError(
            f"manifest version {manifest.get('version')} does not match "
            f"{artifact['version']}")
    platforms = manifest.get("platforms") or {}
    entry = platforms.get(platform["manifest_key"]) or {}
    published = str(entry.get("checksum") or "").lower()
    if published != platform["binary_sha256"]:
        raise RuntimeError(
            f"manifest checksum {published or 'missing'} does not match "
            f"pinned binary {platform['binary_sha256']}")
    archive = root / platform["asset"]
    url = artifact["asset_url"].format(asset=platform["asset"])
    digest = fetch_to(url, archive, timeout=900)
    if digest != platform["sha256"]:
        raise RuntimeError(
            f"archive sha256 {digest} does not match pin {platform['sha256']}")
    return archive


def _require_release(document: dict, artifact: dict, platform: dict, source: str) -> None:
    tag = document.get("tag_name")
    if tag != artifact["tag"]:
        raise RuntimeError(
            f"{source} tag {tag} does not match pin {artifact['tag']}")
    published = _asset_digest(document, platform["asset"])
    if published != platform["sha256"]:
        raise RuntimeError(
            f"{source} digest for {platform['asset']} is {published}, "
            f"not {platform['sha256']}")
    if artifact["kind"] == "two-publishers":
        sums = _asset_digest(document, artifact["checksum_name"])
        if sums != artifact["checksum_sha256"]:
            raise RuntimeError(
                f"{source} digest for {artifact['checksum_name']} does not match the pin")


def _asset_digest(document: dict, name: str) -> str:
    for asset in document.get("assets") or []:
        if asset.get("name") != name:
            continue
        digest = str(asset.get("digest") or "")
        prefix = "sha256:"
        if digest.startswith(prefix) and len(digest) == len(prefix) + 64:
            return digest[len(prefix):].lower()
        raise RuntimeError(f"release metadata digest for {name} is not a sha256")
    raise RuntimeError(f"release metadata has no asset {name}")


def _checksum_line(text: str, name: str) -> str:
    found = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1] == name:
            found.append(parts[0].lower())
    if len(found) != 1 or len(found[0]) != 64 or any(c not in "0123456789abcdef" for c in found[0]):
        raise RuntimeError(f"checksum file has no single sha256 for {name}")
    return found[0]


def _read_json(path: Path, url: str) -> dict:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise RuntimeError(f"could not read JSON from {url}: {error}") from error
    if not isinstance(document, dict):
        raise RuntimeError(f"JSON from {url} is not an object")
    return document


def _place(agent: dict, artifact: dict, platform: dict, archive: Path, probe) -> str:
    bindir = Path.home() / ".local/bin"
    bindir.mkdir(parents=True, exist_ok=True)
    command = bindir / agent["command"]
    layout = platform["layout"]
    with tempfile.TemporaryDirectory(dir=bindir, prefix=".kilix-install-") as tmp:
        prepared = Path(tmp) / agent["command"]
        if layout == "file":
            digest = _copy_member(archive, platform["member"], prepared)
            if digest != platform["binary_sha256"]:
                raise RuntimeError("unpacked binary does not match its pinned sha256")
            prepared.chmod(0o755)
            _check_version(prepared, artifact["version"], probe)
            os.replace(prepared, command)
        elif layout == "tree":
            root = Path.home() / ".local/share/kilix/agents" / agent["id"]
            root.mkdir(parents=True, exist_ok=True)
            generation = Path(tempfile.mkdtemp(prefix=artifact["version"] + "-", dir=root))
            try:
                _extract_tree(archive, generation)
                member = generation / platform["member"]
                if not member.is_file() or member.is_symlink():
                    raise RuntimeError(f"archive has no regular file {platform['member']}")
                if member.stat().st_mode & (stat.S_ISUID | stat.S_ISGID):
                    raise RuntimeError("archive executable has unsafe permissions")
                member.chmod(0o755)
                _check_version(member, artifact["version"], probe)
                prepared.symlink_to(member)
                os.replace(prepared, command)
            except Exception:
                shutil.rmtree(generation, ignore_errors=True)
                raise
        else:
            raise RuntimeError(f"unknown layout {layout}")
    return str(command)


def _check_version(path: Path, version: str, probe) -> None:
    code, text = probe(str(path))
    if code or not re.search(r"(?<![\w.+-])" + re.escape(version) + r"(?![\w.+-])", text):
        raise RuntimeError(f"{path.name} --version did not report {version}")


def _open_member(archive: Path, name: str):
    handle = tarfile.open(archive, "r:*")
    try:
        members = handle.getmembers()
        _reject_unsafe(members)
        matches = [item for item in members if item.name == name]
        if len(matches) != 1 or not matches[0].isreg():
            handle.close()
            raise RuntimeError(f"archive member {name} is not one regular file")
        extracted = handle.extractfile(matches[0])
        if extracted is None:
            handle.close()
            raise RuntimeError(f"could not read archive member {name}")
        return handle, extracted
    except Exception:
        handle.close()
        raise


def _copy_member(archive: Path, name: str, dest: Path) -> str:
    handle, extracted = _open_member(archive, name)
    hasher = hashlib.sha256()
    total = 0
    try:
        with dest.open("wb") as out:
            while True:
                block = extracted.read(1024 * 1024)
                if not block:
                    break
                total += len(block)
                if total > _MAX_BYTES:
                    raise RuntimeError(
                        f"archive member {name} exceeds {_MAX_BYTES} bytes")
                hasher.update(block)
                out.write(block)
    finally:
        handle.close()
    return hasher.hexdigest()


def _member_bytes(archive: Path, name: str) -> bytes:
    handle, extracted = _open_member(archive, name)
    try:
        payload = extracted.read(_MAX_BYTES + 1)
    finally:
        handle.close()
    if len(payload) > _MAX_BYTES:
        raise RuntimeError(f"archive member {name} exceeds {_MAX_BYTES} bytes")
    return payload


def _extract_tree(archive: Path, dest: Path) -> None:
    with tarfile.open(archive, "r:*") as handle:
        members = handle.getmembers()
        _reject_unsafe(members)
        kwargs = {"path": dest, "members": members}
        if hasattr(tarfile, "data_filter"):
            kwargs["filter"] = "data"
        handle.extractall(**kwargs)


def _reject_unsafe(members) -> None:
    for member in members:
        name = member.name
        parts = Path(name).parts
        if (not name or name.startswith("/") or name.startswith("\\")
                or ".." in parts):
            raise RuntimeError(f"archive member is not safe: {name}")
        if member.issym() or member.islnk():
            link = member.linkname or ""
            parent = Path(name).parent
            resolved = Path(os.path.normpath(str(parent / link)))
            if link.startswith("/") or ".." in Path(link).parts or ".." in resolved.parts:
                raise RuntimeError(f"archive link escapes: {name}")
        if member.ischr() or member.isblk() or member.isfifo():
            raise RuntimeError(f"archive member is a device: {name}")


def _host(url: str) -> str:
    return url.split("://", 1)[-1].split("/", 1)[0].lower()


def _probe_version(path: str):
    env = {
        "HOME": os.path.expanduser("~"),
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
    }
    result = subprocess.run(
        [path, "--version"], cwd="/", env=env, stdin=subprocess.DEVNULL,
        capture_output=True, text=True, timeout=30, check=False)
    return result.returncode, (result.stdout or "") + (result.stderr or "")
