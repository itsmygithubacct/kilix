#!/usr/bin/env python3
"""Build offline game packages from complete, pinned Linux distributions."""

from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
EPOCH = "1797379200"  # 2026-12-16 UTC
NAMES = {"kilix-billiards": "Kilix Billiards", "kilix-pinball": "Kilix Pinball"}


def editions():
    sys.path.insert(0, str(ROOT / "third_party/kilix-content/src"))
    from kilix_content import game_releases, verified_packaged_catalog

    catalog = verified_packaged_catalog()
    result = []
    for game in NAMES:
        spec = catalog.require(game)
        choices = [x for x in game_releases.RELEASES if x.game == game
                   and x.revision == spec.ref and x.renderer == "terminal"]
        if len(choices) != 1 or spec.repository != f"https://github.com/itsmygithubacct/{game}":
            raise SystemExit(f"missing matching release for {game}")
        result.append(choices[0])
    return result


def package_version(game):
    return game.version + "-1"


def dependencies(path):
    """Resolve dependencies only for the desktop media build."""
    selected = os.environ.get("KILIX_PREINSTALL_GAMES", "0")
    if selected not in ("0", "1"):
        raise SystemExit("KILIX_PREINSTALL_GAMES must be 0 or 1")
    value = ""
    if selected == "1":
        arch = subprocess.check_output(["dpkg-architecture", "-qDEB_HOST_ARCH"],
                                       text=True).strip()
        if arch != "amd64":
            raise SystemExit("the preinstalled game packages require amd64")
        value = ", ".join(f"{g.game} (= {package_version(g)})" for g in editions())
    key = "kilix:GameDepends="
    old = path.read_text().splitlines() if path.exists() else []
    lines = [line for line in old if not line.startswith(key)]
    path.write_text("\n".join([*lines, key + value]) + "\n")


def prepare(game, release_dir, cache):
    from kilix_content import fetch_exact, safe_extract_tar, sha256_file

    payload = release_dir / "game.tar.gz"
    if cache is None:
        fetch_exact(game.url, str(payload), expected_bytes=game.size,
                    expected_sha256=game.sha256)
    else:
        cached = cache / (game.name + ".tar.gz")
        if cached.is_symlink() or not cached.is_file() or cached.stat().st_size != game.size:
            raise SystemExit(f"invalid game input {cached.name}")
        shutil.copyfile(cached, payload)
    if payload.stat().st_size != game.size or sha256_file(payload) != game.sha256:
        raise SystemExit(f"incorrect download for {game.game}")
    with tarfile.open(payload, "r:gz") as archive:
        safe_extract_tar(archive, str(release_dir), max_members=256,
                         max_bytes=64 * 1024 * 1024)
    if not game.verify(release_dir / game.name):
        raise SystemExit(f"invalid release manifest for {game.game}")


def package(game, target, cache):
    version = package_version(game)
    name = f"{game.game}_{version}_amd64.deb"
    with tempfile.TemporaryDirectory(dir=target) as tmp:
        work = Path(tmp)
        prepare(game, work, cache)
        root = work / "root"
        app = root / "usr/lib/kilix/games" / game.name
        doc = root / "usr/share/doc" / game.game
        link = root / "usr/games" / game.game
        control = root / "DEBIAN/control"
        for directory in (app.parent, link.parent, doc, control.parent):
            directory.mkdir(parents=True, exist_ok=True)
        (work / game.name).rename(app)
        link.symlink_to(os.path.relpath(app / "bin" / game.game, link.parent))
        notices = [app / "NOTICE.txt", app / "LICENSE",
                   *sorted((app / "third_party").rglob("LICENSE*"))]
        (doc / "copyright").write_bytes(
            b"\n\n".join(str(p.relative_to(app)).encode() + b"\n" + p.read_bytes()
                         for p in notices))
        control.write_text(
            f"Package: {game.game}\nVersion: {version}\nArchitecture: amd64\n"
            "Maintainer: itsmygithubacct <itsmygithubacct@users.noreply.github.com>\n"
            "Section: games\nPriority: optional\n"
            "Depends: libc6 (>= 2.38), zlib1g\nRecommends: pulseaudio-utils\n"
            f"Homepage: https://github.com/itsmygithubacct/{game.game}\n"
            f"Description: {NAMES[game.game]} with integrated game audio\n"
            " Complete offline game for Kilix or another Kitty graphics terminal.\n"
            " Includes mixed sound effects for in-game use. See the installed notices.\n")
        for p in [root, *root.rglob("*")]:
            if not p.is_symlink():
                p.chmod(0o755 if p.is_dir() or p == app / "bin" / game.game else 0o644)
            os.utime(p, (int(EPOCH), int(EPOCH)), follow_symlinks=False)
        if not game.verify(app):
            raise SystemExit("installed game failed verification")
        deb = work / name
        subprocess.run(["dpkg-deb", "--root-owner-group", "-Zxz", "-z6",
                        "--build", root, deb], check=True, stdout=subprocess.DEVNULL,
                       env=dict(os.environ, SOURCE_DATE_EPOCH=EPOCH))
        digest = hashlib.sha256(deb.read_bytes()).hexdigest()
        os.link(deb, target / name)
        print(f"{digest}  {name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build", help="write both independent amd64 packages")
    build.add_argument("directory", type=Path)
    build.add_argument("--cache", type=Path, help="offline directory of pinned release archives")
    dep = commands.add_parser("dependencies", help="set the kilix-native dependencies")
    dep.add_argument("substvars", type=Path)
    args = parser.parse_args()
    if args.command == "dependencies":
        dependencies(args.substvars)
        return
    args.directory.mkdir(exist_ok=True, parents=True)
    for game in editions():
        package(game, args.directory, args.cache)


if __name__ == "__main__":
    main()
