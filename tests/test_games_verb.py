"""`kilix games play` must have an answer for every id `kilix games list` prints.

The shared vocabulary (kilix_sdk.settings.GAME_TOGGLE_IDS) is what every
desktop builds its games menu from, and the play verb is what those menus
delegate to. One of its ids — minesweeper — is a window of the bundled
desktop rather than catalog content; before DESKTOP_APP_GAMES such ids fell
into ensure()'s "unknown game" SystemExit, which flew out of main() and took
the tab with it. Solitaire was the other; it is now catalog content (the
kilix-games terminal game) under the same id. These tests run the real launcher in a sandboxed HOME,
the way the review box hit it.
"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _env_support import SYSTEM_PATH  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "config"))


def _play(home, *args):
    env = {
        "HOME": home,
        "PATH": SYSTEM_PATH,
        "TERM": "xterm",
        "KILIX_HOME": ROOT,
    }
    return subprocess.run(
        [os.path.join(ROOT, "kilix"), "games", *args],
        stdin=subprocess.DEVNULL, capture_output=True, text=True,
        timeout=120, env=env)


class DesktopGamesPlayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = self.temp.name

    def tearDown(self):
        self.temp.cleanup()

    def test_list_offers_minesweeper_and_solitaire(self):
        result = _play(self.home, "list")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("minesweeper=", result.stdout)
        self.assertIn("solitaire=", result.stdout)

    def test_puzzllm_has_an_independent_game_setting_and_menu_entry(self):
        def check_menu(enabled):
            listing = _play(self.home, "list")
            self.assertEqual(listing.returncode, 0, listing.stderr)
            state = "on" if enabled else "off"
            self.assertIn(f"puzzllm={state}\tPuzzLLM", listing.stdout.splitlines())
            self.assertIn("chess-bash=on\tChess Bash", listing.stdout.splitlines())
            paths = [os.path.join(ROOT, part) for part in ("desktop", "config")]
            code = """
import games
menu = games.available_games()
print(games.CONTENT_CATALOG.require("puzzllm").install_id)
print("puzzllm" in menu, "chess-bash" in menu)
"""
            result = subprocess.run(
                [sys.executable, "-c", code], capture_output=True, text=True,
                timeout=60, env={"HOME": self.home, "PATH": "/usr/bin:/bin",
                                 "KILIX_HOME": ROOT, "PYTHONPATH": os.pathsep.join(paths)})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.splitlines(), ["puzzllm", f"{enabled} True"])

        check_menu(True)
        for action in ("disable", "enable"):
            saved = _play(self.home, action, "puzzllm")
            self.assertEqual(saved.returncode, 0, saved.stderr)
            check_menu(action == "enable")

    def test_setup_only_succeeds_with_nothing_to_install(self):
        for game in ("minesweeper",):
            result = _play(self.home, "play", game, "--setup-only")
            self.assertEqual(result.returncode, 0,
                             f"{game}: {result.stderr!r}")
            self.assertIn("built into the desktop",
                          result.stdout + result.stderr, game)

    def test_a_disabled_desktop_game_is_refused_with_the_remedy(self):
        result = _play(self.home, "disable", "minesweeper")
        self.assertEqual(result.returncode, 0, result.stderr)
        result = _play(self.home, "play", "minesweeper", "--setup-only")
        self.assertEqual(result.returncode, 1)
        self.assertIn("kilix games enable minesweeper", result.stderr)

    def test_an_unknown_id_fails_with_words_not_a_dead_tab(self):
        result = _play(self.home, "play", "no-such-game", "--setup-only")
        self.assertEqual(result.returncode, 1)
        self.assertIn("unknown game", result.stderr)
        self.assertIn("kilix games list", result.stderr)

    def test_the_backend_reports_desktop_games_ready(self):
        # Readiness must be truthy so no surface prompts "isn't set up yet"
        # for a game whose runtime ships with the checkout.
        code = ("import sys; sys.path.insert(0, %r); sys.path.insert(0, %r);"
                "import games;"
                "assert games.game_ready('minesweeper');"
                "assert 'solitaire' in games.GAMES;"
                "assert 'solitaire' not in games.DESKTOP_APP_GAMES;"
                "print('ready')") % (os.path.join(ROOT, "desktop"),
                                     os.path.join(ROOT, "config"))
        env = {"HOME": self.home, "PATH": SYSTEM_PATH,
               "KILIX_HOME": ROOT}
        result = subprocess.run([sys.executable, "-c", code],
                                capture_output=True, text=True, timeout=60,
                                env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ready", result.stdout)

    def test_play_boots_the_bundled_desktop_with_the_app_open(self):
        # The launch argv is the bundled desktop's own main with --app — the
        # same door the Start menu uses — pinned as text because the exec
        # itself needs a kitty terminal no test harness has.
        games = (Path(ROOT) / "desktop" / "games.py").read_text(
            encoding="utf-8")
        self.assertIn("DESKTOP_APP_GAMES", games)
        self.assertIn('"minesweeper": ("mines", "Minesweeper")', games)
        self.assertNotIn('"solitaire": ("sol"', games)
        self.assertIn('"--app", app', games)
        main = (Path(ROOT) / "desktop" / "main.py").read_text(
            encoding="utf-8")
        self.assertIn('"--app"', main)
        self.assertIn("desk.shell.open_app(a.app)", main)


if __name__ == "__main__":
    unittest.main()


class PlayFromAnAgentShellTests(unittest.TestCase):
    """Outside a Kilix pane's own terminal (an agent's shell: no tty, or a pty with
    TERM=dumb), `play` sets the game up there and boots it in a new tab, instead of
    failing with "needs an interactive Kitty-protocol terminal" (2026-09-29 apps
    benchmark). This sandbox has no built engine, so the new-tab step stops at once
    with its remedy; what is asserted is that the launcher took that path, after the
    setup, without starting a build."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = self.temp.name

    def tearDown(self):
        self.temp.cleanup()

    def _run(self, **extra):
        env = {"HOME": self.home, "PATH": SYSTEM_PATH, "TERM": "dumb",
               "KILIX_HOME": ROOT, **extra}
        return subprocess.run(
            [os.path.join(ROOT, "kilix"), "games", "play", "minesweeper"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=120, env=env)

    def test_an_agent_shell_sets_up_then_asks_for_a_new_tab(self):
        dead = os.path.join(self.home, "no-such.sock")
        result = self._run(KITTY_LISTEN_ON=f"unix:{dead}")
        out = result.stdout + result.stderr
        self.assertIn("built into the desktop", out)   # setup ran here
        self.assertIn("cannot open a new tab", out)     # then a tab was asked for
        self.assertNotEqual(result.returncode, 0)       # no engine in the sandbox

    def test_without_a_kilix_socket_nothing_asks_for_a_tab(self):
        result = self._run()
        self.assertNotIn("cannot open a new tab", result.stdout + result.stderr)
