#!/usr/bin/env python3
"""Release gate: a Kilix release or RC build needs a passing games launch run.

``debian/make-source.sh`` starts every Kilix package build, and it refuses to
write a source tree unless ``verify`` accepts the games smoke report for the
checkout's Debian version, ``release-artifacts/<version>/games-smoke.json``.

``run``
    Runs ``scripts/games-launch-smoke.py --setup --seconds 8
    --reply-delay-ms 1500 --require-clean-quit --start`` on this clean checkout,
    through ``kilix games play`` with the current profile. It then checks that
    each checkout or verified game release matches its pin. Unless ``--no-wsl``
    is given, it also builds the WSL companion's games from the archives
    ``windows/wsl/catalog_sources.materialize`` extracts and runs the same
    check on those binaries (``--binary-dir``), with a throwaway HOME. It
    writes a short JSON report and exits 0 only if everything passed.

``verify``
    Accepts the report only if it passed, it is fresh (``--max-age-days``,
    default 14), it was made with at least the options above, and it is for
    this exact source: the same Kilix commit, or one whose only later changes
    are under ``release-artifacts/``; the same kilix-content commit and
    catalog bytes; the same WSL source pins; and every git catalog game at its
    pinned commit, each started, quit with status 0 on a key and restored the
    terminal; and every game the smoke script knows how to start
    (``START_KEYS``) was started and kept drawing in play.

With ``--committed`` (as ``make-source.sh`` calls it) the report must also be
committed, so the package source carries it.

``path``
    Prints the report path for this checkout's Debian version.
"""
from __future__ import annotations

import argparse
import ast
import datetime as dt
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "kilix-games-smoke/1"
ARTIFACTS = "release-artifacts"
REPORT_NAME = "games-smoke.json"
CONTENT = "third_party/kilix-content"
CATALOG = "src/kilix_content/catalog/plebian.json"
SMOKE_SCRIPT = "scripts/games-launch-smoke.py"
WSL_FILES = ("game-catalog.json", "source-revisions.json", "source-archives.json")
MIN_SECONDS = 8.0
MIN_REPLY_DELAY_MS = 1500
DEFAULT_MAX_AGE_DAYS = 14
# A report stamped this far in the future is not trusted as fresh.
CLOCK_SKEW = dt.timedelta(hours=1)


class GateError(Exception):
    """The source cannot be identified (not a clean, pinned checkout)."""


def git(root: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
    if result.returncode:
        raise GateError(f"git {' '.join(args)}: {result.stderr.strip() or result.returncode}")
    return result.stdout.strip()


def git_bytes(root: Path, *args: str) -> bytes:
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True)
    if result.returncode:
        raise GateError(f"git {' '.join(args)}: {result.stderr.decode().strip()}")
    return result.stdout


def debian_version(root: Path) -> str:
    first = (root / "debian" / "changelog").read_text().split("\n", 1)[0]
    match = re.match(r"kilix \(([^)\s]+)\)", first)
    if not match:
        raise GateError("debian/changelog: cannot read the version")
    return match.group(1)


def report_path(root: Path, version: str | None = None) -> Path:
    return root / ARTIFACTS / (version or debian_version(root)) / REPORT_NAME


def catalog_games(catalog: bytes) -> dict[str, str]:
    """Every git game in the catalog and its pinned commit."""
    data = json.loads(catalog)
    return {entry["id"]: entry["source"]["ref"] for entry in data["content"]
            if entry.get("kind") == "game" and entry.get("source", {}).get("type") == "git"}


def wsl_ids(wsl_catalog: list[dict], ids) -> dict[str, str]:
    """WSL wrapper name -> catalog id (a wrapper's name or alias is the id)."""
    mapping = {}
    for entry in wsl_catalog:
        names = (entry["name"], *entry.get("aliases", ()))
        mapping[entry["name"]] = next((name for name in names if name in ids), entry["name"])
    return mapping


def start_games(script: bytes) -> list[str]:
    """The games the smoke script's ``START_KEYS`` can start (read, not run)."""
    for node in ast.parse(script).body:
        target = node.targets[0] if isinstance(node, ast.Assign) else getattr(node, "target", None)
        if isinstance(target, ast.Name) and target.id == "START_KEYS" and node.value is not None:
            return sorted(ast.literal_eval(node.value))
    return []


def source_identity(root: Path) -> dict:
    """What a report must match: commit, content pin, catalog bytes, WSL pins."""
    commit = git(root, "rev-parse", "HEAD")
    dirty = git(root, "status", "--porcelain", "--untracked-files=no")
    listing = git(root, "ls-tree", "HEAD", CONTENT).split()
    if len(listing) < 3 or listing[1] != "commit":
        raise GateError(f"{CONTENT} is not a submodule at HEAD")
    content_commit = listing[2]
    catalog = git_bytes(root / CONTENT, "show", f"{content_commit}:{CATALOG}")
    wsl = hashlib.sha256()
    wsl_catalog = []
    for name in WSL_FILES:
        data = git_bytes(root, "show", f"HEAD:windows/wsl/{name}")
        wsl.update(name.encode() + b"\0" + hashlib.sha256(data).hexdigest().encode() + b"\n")
        if name == "game-catalog.json":
            wsl_catalog = json.loads(data)
    games = catalog_games(catalog)
    try:
        startable = start_games(git_bytes(root, "show", f"HEAD:{SMOKE_SCRIPT}"))
    except GateError:
        startable = []
    return {
        "kilix_commit": commit,
        "clean": not dirty,
        "content_commit": content_commit,
        "content_checked_out": git(root / CONTENT, "rev-parse", "HEAD") == content_commit,
        "catalog_sha256": hashlib.sha256(catalog).hexdigest(),
        "wsl_sources_sha256": wsl.hexdigest(),
        "games": games,
        "wsl_games": sorted(set(wsl_ids(wsl_catalog, games).values())),
        "start_games": startable,
        "version": debian_version(root),
    }


def changed_since(root: Path, commit: str) -> list[str] | None:
    """Paths changed from ``commit`` to HEAD, or None if HEAD does not descend from it."""
    if subprocess.run(["git", "-C", str(root), "merge-base", "--is-ancestor", commit, "HEAD"],
                      capture_output=True).returncode:
        return None
    return [line for line in git(root, "diff", "--name-only", commit, "HEAD").splitlines() if line]


def _parse_time(value) -> dt.datetime | None:
    try:
        stamp = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp if stamp.tzinfo else None


def _check_games(label: str, section, expected: dict[str, str | None],
                 startable=()) -> list[str]:
    if not isinstance(section, dict) or not isinstance(section.get("games"), dict):
        return [f"{label}: no results"]
    problems = []
    games = section["games"]
    missing = sorted(set(expected) - set(games))
    extra = sorted(set(games) - set(expected))
    if missing:
        problems.append(f"{label}: not checked: {', '.join(missing)}")
    if extra:
        problems.append(f"{label}: not catalog games: {', '.join(extra)}")
    for game in sorted(set(expected) & set(games)):
        entry = games[game] if isinstance(games[game], dict) else {}
        if not (entry.get("ok") is True and entry.get("exit") == 0 and entry.get("quit")):
            problems.append(f"{label}: {game} did not start and quit cleanly"
                            + (f" ({entry['note']})" if entry.get("note") else ""))
        if entry.get("played") is False or (game in startable and entry.get("played") is not True):
            problems.append(f"{label}: {game} was not started and played"
                            + (f" ({entry['play_note']})" if entry.get("play_note") else ""))
        pin = expected[game]
        if pin is not None and entry.get("pin") != pin:
            problems.append(f"{label}: {game} ran {entry.get('pin') or 'no checkout'}, "
                            f"the catalog pins {pin}")
    if section.get("passed") is not True:
        problems.append(f"{label}: did not pass")
    return problems


def check_report(report, identity: dict, *, now: dt.datetime, changed: list[str] | None,
                 max_age_days: float = DEFAULT_MAX_AGE_DAYS,
                 require_wsl: bool = True) -> list[str]:
    """Every reason ``report`` does not clear this source for release (empty: it does)."""
    if not isinstance(report, dict) or report.get("schema") != SCHEMA:
        return [f"not a {SCHEMA} report"]
    problems = []
    if not identity["clean"]:
        problems.append("the checkout has uncommitted changes")
    if not identity["content_checked_out"]:
        problems.append(f"{CONTENT} is not checked out at its pinned commit")
    if report.get("version") != identity["version"]:
        problems.append(f"report is for version {report.get('version')}, "
                        f"debian/changelog says {identity['version']}")
    if report.get("kilix_commit") != identity["kilix_commit"]:
        if changed is None:
            problems.append(f"report is for commit {report.get('kilix_commit')}, "
                            "which HEAD does not descend from")
        else:
            others = [path for path in changed if not path.startswith(ARTIFACTS + "/")]
            if others:
                problems.append(f"source changed since the smoke run at {report.get('kilix_commit')}: "
                                + ", ".join(others[:8]) + (" ..." if len(others) > 8 else ""))
    if report.get("clean") is not True:
        problems.append("the smoke run was on a checkout with uncommitted changes")
    for key in ("content_commit", "catalog_sha256", "wsl_sources_sha256"):
        if report.get(key) != identity[key]:
            problems.append(f"{key} differs: report {report.get(key)}, source {identity[key]}")
    options = report.get("options") if isinstance(report.get("options"), dict) else {}
    if not (isinstance(options.get("seconds"), (int, float)) and options["seconds"] >= MIN_SECONDS):
        problems.append(f"the run gave games less than {MIN_SECONDS:g} seconds to start")
    if not (isinstance(options.get("reply_delay_ms"), int)
            and options["reply_delay_ms"] >= MIN_REPLY_DELAY_MS):
        problems.append(f"the run held graphics replies back less than {MIN_REPLY_DELAY_MS} ms")
    if options.get("require_clean_quit") is not True:
        problems.append("the run did not require a clean quit")
    if options.get("setup") is not True:
        problems.append("the run did not set the games up first")
    if options.get("start") is not True:
        problems.append("the run did not start play in the games")
    finished = _parse_time(report.get("finished_at"))
    if finished is None:
        problems.append("report has no finished_at time")
    elif finished > now + CLOCK_SKEW:
        problems.append(f"report finished_at {report['finished_at']} is in the future")
    elif now - finished > dt.timedelta(days=max_age_days):
        problems.append(f"report from {report['finished_at']} is older than {max_age_days:g} days")
    startable = set(identity.get("start_games", ()))
    problems += _check_games("launcher", report.get("launcher"), identity["games"], startable)
    if require_wsl or report.get("wsl") is not None:
        problems += _check_games("wsl", report.get("wsl"),
                                 {game: None for game in identity["wsl_games"]}, startable)
    if report.get("passed") is not True:
        problems.append("report did not pass")
    return problems


def verify(root: Path, path: Path | None = None, *, max_age_days: float = DEFAULT_MAX_AGE_DAYS,
           require_wsl: bool = True, committed: bool = False,
           now: dt.datetime | None = None) -> list[str]:
    try:
        identity = source_identity(root)
    except (GateError, OSError, ValueError, KeyError) as error:
        return [str(error)]
    path = path or report_path(root, identity["version"])
    if committed and subprocess.run(
            ["git", "-C", str(root), "ls-files", "--error-unmatch", "--", str(path)],
            capture_output=True).returncode:
        return [f"{path} is not committed; the package source must carry it"]
    try:
        report = json.loads(path.read_text())
    except FileNotFoundError:
        return [f"no games smoke report at {path}; run: scripts/release-gate.py run"]
    except (OSError, ValueError) as error:
        return [f"{path}: {error}"]
    commit = report.get("kilix_commit") if isinstance(report, dict) else None
    changed = None
    if isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit):
        try:
            changed = changed_since(root, commit)
        except GateError:
            changed = None
    return check_report(report, identity, now=now or dt.datetime.now(dt.timezone.utc),
                        changed=changed, max_age_days=max_age_days, require_wsl=require_wsl)


# -- running the check --------------------------------------------------------

def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _summary(raw: list[dict], pins: dict[str, str | None] | None = None) -> dict:
    games = {}
    for item in raw:
        played = item.get("played")
        ok = bool(item["started"] and item["clean"] and item["restored_screen"]
                  and item["exit_status"] == 0 and item["quit_key"] and played is not False)
        entry = {"ok": ok, "exit": item["exit_status"], "quit": item["quit_key"]}
        if played is not None:
            entry["played"] = played
            entry["start"] = list(item.get("start_keys") or ())
            if not played:
                entry["play_note"] = item.get("play_note") or "failed"
        if pins is not None:
            entry["pin"] = pins.get(item["game"])
        if not ok:
            entry["note"] = item.get("note") or "failed"
        games[item["game"]] = entry
    return games


def _smoke(root: Path, arguments: list[str], env: dict[str, str] | None = None) -> list[dict]:
    with tempfile.TemporaryDirectory(prefix="games-smoke-") as scratch:
        output = Path(scratch) / "raw.json"
        command = [sys.executable, str(root / "scripts" / "games-launch-smoke.py"),
                   *arguments, "--json", str(output)]
        print("+ " + " ".join(command), flush=True)
        subprocess.run(command, env=env, check=False)
        if not output.is_file():
            raise GateError("the smoke check wrote no results")
        return json.loads(output.read_text())


def binary_pin(game: str, binary: str, releases) -> str | None:
    """Identify a verified distribution or the installed Git checkout."""
    directory = Path(binary).parent.parent
    for release in releases:
        if release.game == game and directory.name == release.name:
            # Never let an enclosing checkout vouch for a damaged release.
            return release.revision if release.verify(directory) == binary else None
    found = subprocess.run(["git", "-C", os.path.dirname(binary), "rev-parse", "HEAD"],
                           capture_output=True, text=True)
    return found.stdout.strip() if found.returncode == 0 else None


def installed_pins(root: Path, games) -> dict[str, str | None]:
    """The verified revision of each installed game, or None if unavailable."""
    os.environ["KILIX_HOME"] = str(root)  # the launcher module reads it on import
    smoke = _load("games_launch_smoke", root / "scripts" / "games-launch-smoke.py")
    pins = {}
    for game in games:
        try:
            binary = smoke.installed_binary(root, game)
        except Exception:  # noqa: BLE001 - an unreadable install is "not installed"
            binary = None
        pins[game] = None
        if binary:
            # installed_binary loads the launcher's pinned Content package.
            from kilix_content import game_releases

            pins[game] = binary_pin(game, binary, game_releases.RELEASES)
    return pins


def run_launcher(root: Path, games: dict[str, str], seconds: float, delay: int) -> dict:
    raw = _smoke(root, ["--setup", "--seconds", str(seconds), "--reply-delay-ms", str(delay),
                        "--require-clean-quit", "--start", *games])
    summary = _summary(raw, installed_pins(root, games))
    return {"via": "launcher", "games": summary,
            "passed": set(summary) == set(games) and all(
                entry["ok"] and entry["pin"] == games[game] for game, entry in summary.items())}


def run_wsl(root: Path, ids, seconds: float, delay: int, cache: Path) -> dict:
    """Build the WSL companion's games from their verified archives and smoke them."""
    wsl = root / "windows" / "wsl"
    sys.path.insert(0, str(wsl))
    sources = _load("catalog_sources", wsl / "catalog_sources.py")
    setup = _load("kilix_wsl_setup", wsl / "setup.py")
    catalog = json.loads((wsl / "game-catalog.json").read_text())
    mapping = wsl_ids(catalog, ids)
    prefixes = sorted({entry["source"].split("/", 1)[0] for entry in catalog})
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="kilix-wsl-games-") as scratch:
        generation = Path(scratch) / "generation"
        print(f"materializing {', '.join(prefixes)} into {generation}", flush=True)
        sources.materialize(prefixes, generation, cache)
        setup.build_games(generation, os.path.realpath(sys.executable))
        home = Path(scratch) / "home"
        env = dict(os.environ, HOME=str(home), XDG_DATA_HOME=str(home / "data"),
                   XDG_CONFIG_HOME=str(home / "config"), XDG_STATE_HOME=str(home / "state"),
                   XDG_CACHE_HOME=str(home / "cache"))
        for name in ("data", "config", "state", "cache"):
            (home / name).mkdir(parents=True)
        wanted = sorted(set(mapping.values()))
        raw = _smoke(root, ["--binary-dir", str(generation / "bin"), "--seconds", str(seconds),
                            "--reply-delay-ms", str(delay), "--require-clean-quit", "--start",
                            *wanted], env)
    summary = _summary(raw)
    return {"via": "binary-dir", "games": summary,
            "passed": set(summary) == set(wanted) and all(e["ok"] for e in summary.values())}


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def run(root: Path, path: Path | None, *, seconds: float, delay: int, wsl: bool,
        cache: Path) -> int:
    before = source_identity(root)
    if not before["clean"]:
        raise GateError("the checkout has uncommitted changes; commit first")
    if not before["content_checked_out"]:
        raise GateError(f"{CONTENT} is not checked out at its pinned commit")
    report = {
        "schema": SCHEMA,
        "version": before["version"],
        "kilix_commit": before["kilix_commit"],
        "clean": True,
        "content_commit": before["content_commit"],
        "catalog_sha256": before["catalog_sha256"],
        "wsl_sources_sha256": before["wsl_sources_sha256"],
        "options": {"seconds": seconds, "reply_delay_ms": delay,
                    "require_clean_quit": True, "setup": True, "start": True},
        "started_at": _now(),
    }
    report["launcher"] = run_launcher(root, before["games"], seconds, delay)
    if wsl:
        report["wsl"] = run_wsl(root, before["games"], seconds, delay, cache)
    report["finished_at"] = _now()
    after = source_identity(root)
    if any(after[key] != before[key] for key in ("kilix_commit", "content_commit", "clean")):
        report["clean"] = False  # the source moved under the run: never valid
    report["passed"] = bool(report["clean"] and report["launcher"]["passed"]
                            and (not wsl or report["wsl"]["passed"]))
    path = path or report_path(root, before["version"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=1, sort_keys=False) + "\n")
    print(f"{'PASSED' if report['passed'] else 'FAILED'}: {path}")
    return 0 if report["passed"] else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--source", type=Path, default=ROOT, help="the Kilix checkout")
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser("run", help="run the smoke check and write the report")
    run_parser.add_argument("--report", type=Path)
    run_parser.add_argument("--seconds", type=float, default=MIN_SECONDS)
    run_parser.add_argument("--reply-delay-ms", type=int, default=MIN_REPLY_DELAY_MS)
    run_parser.add_argument("--no-wsl", action="store_true",
                            help="skip the WSL archive build (verify then needs --no-wsl)")
    run_parser.add_argument("--wsl-cache", type=Path,
                            default=Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
                            / "kilix-release-gate" / "wsl-sources")
    verify_parser = commands.add_parser("verify", help="check the report against this source")
    verify_parser.add_argument("--report", type=Path)
    verify_parser.add_argument("--max-age-days", type=float, default=DEFAULT_MAX_AGE_DAYS)
    verify_parser.add_argument("--no-wsl", action="store_true",
                               help="accept a report without the WSL run")
    verify_parser.add_argument("--committed", action="store_true",
                               help="also require the report to be committed (make-source.sh)")
    commands.add_parser("path", help="print the report path for this version")
    args = parser.parse_args(argv)
    root = args.source.resolve()
    try:
        if args.command == "path":
            print(report_path(root))
            return 0
        if args.command == "run":
            return run(root, args.report, seconds=args.seconds, delay=args.reply_delay_ms,
                       wsl=not args.no_wsl, cache=args.wsl_cache)
    except GateError as error:
        print(f"release-gate: {error}", file=sys.stderr)
        return 2
    problems = verify(root, args.report, max_age_days=args.max_age_days,
                      require_wsl=not args.no_wsl, committed=args.committed)
    if problems:
        print("release-gate: games smoke gate FAILED:", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    print(f"release-gate: games smoke report accepted for {debian_version(root)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
