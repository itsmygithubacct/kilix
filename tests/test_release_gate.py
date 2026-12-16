"""scripts/release-gate.py and the make-source.sh games smoke gate.

The verdicts are checked on hand-made reports; the source identity, the
"only release-artifacts changed" rule and make-source.sh itself run against a
disposable superproject with a kilix-content submodule. No game is started.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from _env_support import sandbox_env

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("release_gate", ROOT / "scripts" / "release-gate.py")
gate = importlib.util.module_from_spec(_spec)
sys.modules["release_gate"] = gate
_spec.loader.exec_module(gate)

NOW = dt.datetime(2026, 12, 3, 12, 0, tzinfo=dt.timezone.utc)
PINS = {"kilix-pong": "a" * 40, "terminal-lander": "b" * 40}
WSL_CATALOG = [{"name": "kilix-pong", "source": "games/kilix-pong", "aliases": ["pong"]},
               {"name": "kilix-lander", "source": "games/kilix-lander",
                "aliases": ["lander", "terminal-lander"]}]


def identity(**changes) -> dict:
    base = {"kilix_commit": "1" * 40, "clean": True, "content_commit": "2" * 40,
            "content_checked_out": True, "catalog_sha256": "3" * 64,
            "wsl_sources_sha256": "4" * 64, "games": dict(PINS),
            "wsl_games": sorted(PINS), "start_games": ["kilix-pong"],
            "version": "0.2.4~rc3"}
    base.update(changes)
    return base


def good_report() -> dict:
    ok = {"ok": True, "exit": 0, "quit": "q"}
    played = {"played": True, "start": ["enter"]}
    return {
        "schema": gate.SCHEMA, "version": "0.2.4~rc3", "kilix_commit": "1" * 40, "clean": True,
        "content_commit": "2" * 40, "catalog_sha256": "3" * 64, "wsl_sources_sha256": "4" * 64,
        "options": {"seconds": 8.0, "reply_delay_ms": 1500, "require_clean_quit": True,
                    "setup": True, "start": True},
        "started_at": "2026-12-03T10:00:00Z", "finished_at": "2026-12-03T10:10:00Z",
        "launcher": {"via": "launcher", "passed": True,
                     "games": {game: dict(ok, pin=pin, **(played if game == "kilix-pong" else {}))
                               for game, pin in PINS.items()}},
        "wsl": {"via": "binary-dir", "passed": True,
                "games": {game: dict(ok, **(played if game == "kilix-pong" else {}))
                          for game in PINS}},
        "passed": True,
    }


def check(report, ident=None, changed=None, **kwargs):
    return gate.check_report(report, ident or identity(), now=NOW, changed=changed, **kwargs)


class VerdictTests(unittest.TestCase):
    def assertRefused(self, problems, fragment):
        self.assertTrue(any(fragment in problem for problem in problems),
                        f"{fragment!r} not in {problems}")

    def test_a_matching_passing_report_is_accepted(self):
        self.assertEqual(check(good_report()), [])

    def test_wrong_schema_or_not_an_object(self):
        self.assertRefused(check({"schema": "other"}), "not a")
        self.assertRefused(check([]), "not a")

    def test_another_commit_is_accepted_only_if_just_release_artifacts_changed(self):
        report = good_report()
        report["kilix_commit"] = "9" * 40
        self.assertEqual(check(report, changed=["release-artifacts/0.2.4~rc3/games-smoke.json"]), [])
        self.assertRefused(check(report, changed=["release-artifacts/x.json", "desktop/games.py"]),
                           "source changed since the smoke run")
        self.assertRefused(check(report, changed=None), "does not descend")

    def test_content_catalog_and_wsl_pins_must_match(self):
        for key in ("content_commit", "catalog_sha256", "wsl_sources_sha256"):
            with self.subTest(key=key):
                report = good_report()
                report[key] = "f" * len(report[key])
                self.assertRefused(check(report), f"{key} differs")

    def test_version_must_match_the_changelog(self):
        self.assertRefused(check(good_report(), identity(version="0.2.4~rc4")), "version")

    def test_weaker_options_are_refused(self):
        for key, value, fragment in (("seconds", 6.0, "seconds"),
                                     ("reply_delay_ms", 0, "held graphics"),
                                     ("require_clean_quit", False, "clean quit"),
                                     ("setup", False, "set the games up"),
                                     ("start", None, "start play")):
            with self.subTest(key=key):
                report = good_report()
                report["options"][key] = value
                self.assertRefused(check(report), fragment)

    def test_stale_future_or_undated_reports_are_refused(self):
        for stamp, fragment in (("2026-11-01T00:00:00Z", "older than"),
                                ("2026-12-04T00:00:00Z", "in the future"),
                                ("yesterday", "no finished_at"),
                                ("2026-12-03T10:00:00", "no finished_at")):
            with self.subTest(stamp=stamp):
                report = good_report()
                report["finished_at"] = stamp
                self.assertRefused(check(report), fragment)
        report = good_report()
        report["finished_at"] = "2026-11-25T00:00:00Z"
        self.assertEqual(check(report, max_age_days=14), [])
        self.assertRefused(check(report, max_age_days=7), "older than")

    def test_every_catalog_game_must_be_checked_and_nothing_else(self):
        report = good_report()
        del report["launcher"]["games"]["terminal-lander"]
        self.assertRefused(check(report), "not checked: terminal-lander")
        report = good_report()
        report["launcher"]["games"]["doom"] = {"ok": True, "exit": 0, "quit": "q", "pin": "c" * 40}
        self.assertRefused(check(report), "not catalog games: doom")

    def test_a_failed_or_unclean_game_is_refused(self):
        for change in ({"ok": False, "note": "exited before the title screen"},
                       {"exit": 1}, {"quit": ""}, {"exit": None}):
            with self.subTest(change=change):
                report = good_report()
                report["launcher"]["games"]["kilix-pong"].update(change)
                self.assertRefused(check(report), "kilix-pong did not start and quit cleanly")

    def test_a_startable_game_must_have_been_played(self):
        for section in ("launcher", "wsl"):
            for change in ({"played": False, "play_note": "the picture froze in play"},
                           {"played": None}):
                with self.subTest(section=section, change=change):
                    report = good_report()
                    report[section]["games"]["kilix-pong"].update(change)
                    self.assertRefused(check(report), f"{section}: kilix-pong was not started")
        # A game with no known start key is checked to its title only, but a
        # play run that was made and failed is never accepted.
        report = good_report()
        report["launcher"]["games"]["terminal-lander"].update(played=False, play_note="froze")
        self.assertRefused(check(report), "terminal-lander was not started and played (froze)")

    def test_the_start_games_come_from_the_smoke_scripts_table(self):
        script = b"X = 1\nSTART_KEYS: dict = {'b': ('enter',), 'a': ('down', 'enter')}\n"
        self.assertEqual(gate.start_games(script), ["a", "b"])
        self.assertEqual(gate.start_games(b"START_KEYS = {}\n"), [])
        self.assertEqual(gate.start_games(b"pass\n"), [])
        self.assertIn("kilix-solitaire",
                      gate.start_games((ROOT / "scripts" / "games-launch-smoke.py").read_bytes()))

    def test_a_game_off_its_catalog_pin_is_refused(self):
        report = good_report()
        report["launcher"]["games"]["kilix-pong"]["pin"] = "c" * 40
        self.assertRefused(check(report), "kilix-pong ran " + "c" * 40)
        report["launcher"]["games"]["kilix-pong"]["pin"] = None
        self.assertRefused(check(report), "kilix-pong ran no checkout")

    def test_the_wsl_run_is_required_unless_waived(self):
        report = good_report()
        del report["wsl"]
        self.assertRefused(check(report), "wsl: no results")
        self.assertEqual(check(report, require_wsl=False), [])
        report = good_report()
        report["wsl"]["games"]["kilix-pong"]["ok"] = False
        # A WSL section that is present is always checked.
        self.assertRefused(check(report, require_wsl=False), "wsl: kilix-pong")

    def test_failed_sections_dirty_runs_and_dirty_checkouts_are_refused(self):
        report = good_report()
        report["launcher"]["passed"] = False
        self.assertRefused(check(report), "launcher: did not pass")
        report = good_report()
        report["passed"] = False
        self.assertRefused(check(report), "report did not pass")
        report = good_report()
        report["clean"] = False
        self.assertRefused(check(report), "uncommitted changes")
        self.assertRefused(check(good_report(), identity(clean=False)), "uncommitted changes")
        self.assertRefused(check(good_report(), identity(content_checked_out=False)),
                           "not checked out at its pinned commit")


class HelperTests(unittest.TestCase):
    def test_release_pin_requires_verified_binary_and_never_uses_parent_git(self):
        game = "kilix-billiards"
        binary = f"/games/edition/bin/{game}"
        release = Mock(game=game, revision="a" * 40)
        release.name = "edition"
        with patch.object(gate.subprocess, "run") as git:
            release.verify.return_value = binary
            self.assertEqual(gate.binary_pin(game, binary, [release]), release.revision)
            release.verify.assert_called_once_with(Path("/games/edition"))
            release.verify.return_value = None
            self.assertIsNone(gate.binary_pin(game, binary, [release]))
            release.verify.return_value = binary + ".old"
            self.assertIsNone(gate.binary_pin(game, binary, [release]))
            git.assert_not_called()
            git.return_value = subprocess.CompletedProcess([], 0, "b" * 40 + "\n")
            checkout = f"/games/{game}/bin/{game}"
            self.assertEqual(gate.binary_pin(game, checkout, [release]), "b" * 40)
            git.assert_called_once()

    def test_wsl_wrapper_names_map_to_catalog_ids_through_aliases(self):
        self.assertEqual(gate.wsl_ids(WSL_CATALOG, PINS),
                         {"kilix-pong": "kilix-pong", "kilix-lander": "terminal-lander"})

    def test_the_real_wsl_catalog_covers_the_real_game_catalog(self):
        catalog = ROOT / "third_party" / "kilix-content" / gate.CATALOG
        if not catalog.is_file():
            self.skipTest("kilix-content is not checked out")
        ids = gate.catalog_games(catalog.read_bytes())
        wsl = json.loads((ROOT / "windows" / "wsl" / "game-catalog.json").read_text())
        self.assertEqual(set(gate.wsl_ids(wsl, ids).values()), set(ids))

    def test_summary_of_raw_smoke_results(self):
        raw = [{"game": "kilix-pong", "started": True, "clean": True, "restored_screen": True,
                "exit_status": 0, "quit_key": "esc", "note": ""},
               {"game": "terminal-lander", "started": False, "clean": False,
                "restored_screen": True, "exit_status": 1, "quit_key": "",
                "note": "exited before the title screen"},
               {"game": "kilix-hangman", "started": True, "clean": True,
                "restored_screen": False, "exit_status": 0, "quit_key": "q", "note": ""}]
        summary = gate._summary(raw, {"kilix-pong": "a" * 40})
        self.assertEqual(summary["kilix-pong"], {"ok": True, "exit": 0, "quit": "esc", "pin": "a" * 40})
        self.assertEqual(summary["terminal-lander"]["note"], "exited before the title screen")
        self.assertFalse(summary["terminal-lander"]["ok"])
        self.assertFalse(summary["kilix-hangman"]["ok"])


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
                           "-c", "protocol.file.allow=always", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


class SourceFixtureTests(unittest.TestCase):
    """A superproject laid out like Kilix, with a kilix-content submodule."""

    VERSION = "0.2.4~rc3"

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="release-gate-test-"))
        self.addCleanup(shutil.rmtree, self.base)
        content = self.base / "content"
        catalog = content / gate.CATALOG
        catalog.parent.mkdir(parents=True)
        catalog.write_text(json.dumps({"content": [
            {"id": game, "kind": "game", "source": {"type": "git", "ref": pin}}
            for game, pin in PINS.items()] + [{"id": "doom", "kind": "game",
                                               "source": {"type": "custom"}}]}))
        _git(content, "init", "-q")
        _git(content, "add", ".")
        _git(content, "commit", "-qm", "catalog")
        self.repo = self.base / "kilix"
        for path in ("debian", "scripts", "windows/wsl"):
            (self.repo / path).mkdir(parents=True)
        self.set_version(self.VERSION)
        (self.repo / "debian/bundled-submodules").write_text("")
        shutil.copy(ROOT / "debian/make-source.sh", self.repo / "debian/make-source.sh")
        shutil.copy(ROOT / "scripts/release-gate.py", self.repo / "scripts/release-gate.py")
        (self.repo / gate.SMOKE_SCRIPT).write_text("START_KEYS = {'kilix-pong': ('enter',)}\n")
        (self.repo / "windows/wsl/game-catalog.json").write_text(json.dumps(WSL_CATALOG))
        (self.repo / "windows/wsl/source-revisions.json").write_text("{}")
        (self.repo / "windows/wsl/source-archives.json").write_text("{}")
        _git(self.repo, "init", "-q")
        _git(self.repo, "submodule", "add", "-q", str(content), gate.CONTENT)
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-qm", "source")

    def set_version(self, version, distribution="UNRELEASED"):
        (self.repo / "debian/changelog").write_text(
            f"kilix ({version}) {distribution}; urgency=medium\n\n  * Test.\n\n"
            " -- t <t@t>  Thu, 03 Dec 2026 00:00:00 +0000\n")

    def write_report(self, **changes):
        ident = gate.source_identity(self.repo)
        report = good_report()
        report.update(version=ident["version"], kilix_commit=ident["kilix_commit"],
                      content_commit=ident["content_commit"],
                      catalog_sha256=ident["catalog_sha256"],
                      wsl_sources_sha256=ident["wsl_sources_sha256"],
                      finished_at=dt.datetime.now(dt.timezone.utc).isoformat())
        report.update(changes)
        path = gate.report_path(self.repo)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report))
        return path

    def commit(self, message="change"):
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "--allow-empty", "-m", message)

    def verify(self, *args):
        return subprocess.run([sys.executable, str(self.repo / "scripts/release-gate.py"),
                               "--source", str(self.repo), "verify", *args],
                              capture_output=True, text=True)

    def make_source(self, **env):
        out = self.base / "out"
        shutil.rmtree(out, ignore_errors=True)
        return subprocess.run(["bash", str(self.repo / "debian/make-source.sh"), str(out)],
                              capture_output=True, text=True,
                              env=sandbox_env(**env)), out

    def test_identity_reads_the_pinned_catalog_and_the_wsl_mapping(self):
        ident = gate.source_identity(self.repo)
        self.assertEqual(ident["games"], PINS)
        self.assertEqual(ident["wsl_games"], sorted(PINS))
        self.assertEqual(ident["version"], self.VERSION)
        self.assertEqual(ident["start_games"], ["kilix-pong"])
        self.assertTrue(ident["clean"] and ident["content_checked_out"])

    def test_a_committed_report_clears_its_own_commit_and_the_next(self):
        self.write_report()
        result = self.verify("--committed")
        self.assertEqual(result.returncode, 1)
        self.assertIn("is not committed", result.stderr)
        self.commit("games smoke report")
        result = self.verify("--committed")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_source_change_after_the_run_needs_a_new_run(self):
        self.write_report()
        self.commit("games smoke report")
        (self.repo / "scripts" / "new.py").write_text("print()\n")
        self.commit("more source")
        result = self.verify()
        self.assertEqual(result.returncode, 1)
        self.assertIn("scripts/new.py", result.stderr)

    def test_a_wsl_pin_change_needs_a_new_run(self):
        self.write_report()
        self.commit("games smoke report")
        (self.repo / "windows/wsl/source-revisions.json").write_text('{"games": "x"}')
        self.commit("repin")
        result = self.verify()
        self.assertEqual(result.returncode, 1)
        self.assertIn("wsl_sources_sha256 differs", result.stderr)

    def test_make_source_refuses_without_a_report_and_builds_with_one(self):
        result, out = self.make_source()
        self.assertEqual(result.returncode, 1)
        self.assertIn("refusing to build", result.stderr)
        self.assertFalse(out.joinpath(f"kilix-{self.VERSION}").exists())
        report = self.write_report()
        self.commit("games smoke report")
        result, out = self.make_source()
        self.assertEqual(result.returncode, 0, result.stderr)
        tree = out / f"kilix-{self.VERSION}"
        self.assertTrue(tree.joinpath(report.relative_to(self.repo)).is_file())
        self.assertTrue(tree.joinpath("debian/games-gate").read_text().startswith(
            f"passed: release-artifacts/{self.VERSION}/games-smoke.json "))

    def test_make_source_refuses_a_failed_report(self):
        self.write_report(passed=False)
        self.commit("games smoke report")
        result, _ = self.make_source()
        self.assertEqual(result.returncode, 1)
        self.assertIn("report did not pass", result.stderr)

    def test_skip_is_only_for_unreleased_development_versions(self):
        for version, distribution, allowed in (("0.2.4~rc3", "UNRELEASED", False),
                                               ("0.2.4", "UNRELEASED", False),
                                               ("0.2.4~rc3+games1", "unstable", False),
                                               ("0.2.4~rc3+games1", "UNRELEASED", True)):
            with self.subTest(version=version, distribution=distribution):
                self.set_version(version, distribution)
                self.commit(version)
                result, out = self.make_source(KILIX_GAMES_GATE="skip")
                self.assertEqual(result.returncode == 0, allowed, result.stderr)
                if allowed:
                    self.assertIn("skipped", out.joinpath(
                        f"kilix-{version}", "debian/games-gate").read_text())
                else:
                    self.assertIn("is refused", result.stderr)


if __name__ == "__main__":
    unittest.main()
