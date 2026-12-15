"""scripts/games-launch-smoke.py: its fake Kitty terminal and its verdicts.

The real check runs every catalog game; these tests run small stand-in games
that behave like the SDK ones (probe for graphics, push keyboard flags, draw,
quit on a key) and like the failures the check exists to catch (exit before
the title screen, never draw).
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

from _env_support import sandbox_env

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "games_launch_smoke", ROOT / "scripts" / "games-launch-smoke.py")
smoke = importlib.util.module_from_spec(_spec)
sys.modules["games_launch_smoke"] = smoke
_spec.loader.exec_module(smoke)

GAME = textwrap.dedent(r'''
    import os, select, sys, termios, tty, fcntl, struct
    mode = sys.argv[1]
    fd = sys.stdin.fileno()
    tty.setraw(fd)
    out = sys.stdout.buffer
    def ask(query, until):
        out.write(query); out.flush()
        data = b""
        while until not in data:
            ready, _, _ = select.select([fd], [], [], 2)
            if not ready:
                return data
            data += os.read(fd, 1024)
        return data
    if mode == "exit-early":
        sys.stderr.write("cannot open physics profile\n")
        sys.exit(1)
    rows, cols, xpix, ypix = struct.unpack("HHHH", fcntl.ioctl(1, termios.TIOCGWINSZ, b"\0" * 8))
    if xpix < 320 or ypix < 180:
        sys.exit(3)
    reply = ask(b"\x1b_Gi=31,a=q,t=d,f=24,s=1,v=1;AAAA\x1b\\\x1b[c", b"c")
    if b"\x1b_Gi=31;OK" not in reply:
        sys.stderr.write("needs an interactive Kitty-graphics terminal\n")
        sys.exit(2)
    flags = ask(b"\x1b[?u", b"u")
    if b"\x1b[?0u" not in flags:
        sys.exit(4)
    out.write(b"\x1b[?1049h\x1b[>11u")
    if mode != "blank":
        out.write(b"\x1b_Ga=T,f=24,i=1,q=2,s=1,v=1;AAAA\x1b\\")
    out.flush()
    if mode == "ignore-keys":
        while True:
            select.select([], [], [], 1)
    if mode in ("plays", "freezes", "quit-ctrl", "quit-esc"):
        # Enter starts play; every key draws, except in play in "freezes".
        in_play = False
        while True:
            select.select([fd], [], [])
            chunk = os.read(fd, 64)
            if ((mode == "quit-ctrl" and b"\x1b[99;5u" in chunk) or
                    (mode == "quit-esc" and b"\x1b[27u" in chunk)):
                sys.exit(0)
            if b"\x1b[113u" in chunk:
                out.write(b"\x1b[<u\x1b[?1049l"); out.flush()
                sys.exit(0)
            if b"\x1b[13u" in chunk:
                in_play = True
                with open(os.path.join(os.environ["HOME"], "started"), "w") as note:
                    note.write(os.environ.get("XDG_DATA_HOME", "") + "\n")
            elif in_play and mode == "freezes":
                continue
            out.write(b"\x1b_Ga=T,f=24,i=1,q=2,s=1,v=1;AAAA\x1b\\"); out.flush()
    data = b""
    while True:
        select.select([fd], [], [])
        data += os.read(fd, 64)
        # flags 11 = disambiguate + event types + all keys as escapes
        if b"\x1b[113u" in data or b"\x1b[113;1u" in data:
            out.write(b"\x1b[<u\x1b[?1049l"); out.flush()
            sys.exit(0)
        if data == b"q":
            sys.exit(5)   # a legacy byte means the encoding ignored our flags
''')


class FakeTerminalTests(unittest.TestCase):
    def test_key_encoding_follows_pushed_flags(self):
        terminal = smoke.FakeKittyTerminal(-1)
        self.assertEqual(terminal.key("q"), b"q")
        self.assertEqual(terminal.key("esc"), b"\x1b")
        terminal.feed(b"\x1b[>1u")
        self.assertEqual(terminal.key("q"), b"q")
        self.assertEqual(terminal.key("esc"), b"\x1b[27u")
        self.assertEqual(terminal.key("ctrl-c"), b"\x1b[99;5u")
        terminal.feed(b"\x1b[>11u")
        self.assertEqual(terminal.key("q"), b"\x1b[113u\x1b[113;1:3u")
        terminal.feed(b"\x1b[<u\x1b[<u")
        self.assertEqual(terminal.keyboard_flags, 0)

    def test_arrows_and_control_keys(self):
        terminal = smoke.FakeKittyTerminal(-1)
        self.assertEqual(terminal.key("up"), b"\x1b[A")
        self.assertEqual(terminal.key("ctrl-q"), b"\x11")
        terminal.feed(b"\x1b[>3u")
        self.assertEqual(terminal.key("left"), b"\x1b[D\x1b[1;1:3D")
        self.assertEqual(terminal.key("ctrl-q"), b"\x1b[113;5u\x1b[113;5:3u")

    def test_application_cursor_keys_follow_curses_keypad_mode(self):
        terminal = smoke.FakeKittyTerminal(-1)
        terminal.feed(b"\x1b[?1h\x1b=")
        self.assertEqual(terminal.key("right"), b"\x1bOC")
        terminal.feed(b"\x1b[?1l\x1b>")
        self.assertEqual(terminal.key("right"), b"\x1b[C")

    def test_split_sequences_and_text_are_counted(self):
        terminal = smoke.FakeKittyTerminal(-1)
        terminal.feed(b"\x1b_Ga=T,f=24,i=1,q=2;AA")
        self.assertEqual(terminal.images, 0)
        terminal.feed(b"AA\x1b\\hello")
        self.assertEqual(terminal.images, 1)
        self.assertEqual(terminal.visible, 5)
        self.assertTrue(terminal.drew)


class SmokeVerdictTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.game = Path(self.temp.name) / "game.py"
        self.game.write_text(GAME)
        self.env = sandbox_env(TERM="xterm-kitty")

    def tearDown(self):
        self.temp.cleanup()

    def run_game(self, mode, keys=("q",), seconds=1.5):
        return smoke.smoke("fixture", [sys.executable, str(self.game), mode],
                           cwd=self.temp.name, env=self.env, seconds=seconds,
                           quit_keys=keys, via="binary")

    def test_a_game_that_reaches_its_title_and_quits_is_clean(self):
        result = self.run_game("good", keys=("esc", "q"))
        self.assertTrue(result.started, result)
        self.assertEqual(result.quit_key, "q")
        self.assertEqual(result.exit_status, 0)
        self.assertTrue(result.clean)
        self.assertTrue(result.restored_screen)

    def test_a_late_graphics_answer_reproduces_a_slow_tab(self):
        # The stand-in waits 2 s for the answer, like a probe with too short
        # a window; a 3 s delay must make it give up, as the real games did.
        result = smoke.smoke("fixture", [sys.executable, str(self.game), "good"],
                             cwd=self.temp.name, env=self.env, seconds=4,
                             quit_keys=("q",), via="binary", reply_delay=3.0)
        self.assertFalse(result.started)
        self.assertTrue(result.early_exit)
        self.assertIn("Kitty-graphics terminal", result.tail)

    def test_a_game_that_exits_before_its_title_fails(self):
        result = self.run_game("exit-early")
        self.assertFalse(result.started)
        self.assertTrue(result.early_exit)
        self.assertEqual(result.exit_status, 1)
        self.assertIn("physics profile", result.tail)

    def test_a_game_that_never_draws_fails(self):
        result = self.run_game("blank")
        self.assertFalse(result.started)
        self.assertIn("drew nothing", result.note)

    def test_a_game_that_ignores_quit_keys_is_terminated_and_reported(self):
        result = self.run_game("ignore-keys", keys=("q",))
        self.assertTrue(result.started)
        self.assertFalse(result.clean)
        self.assertIn("no quit key ended it", result.note)
        self.assertIsNotNone(result.exit_status)

    def test_a_small_text_menu_on_the_alternate_screen_counts_as_drawn(self):
        menu = Path(self.temp.name) / "menu.py"
        menu.write_text(textwrap.dedent(r'''
            import os, select, sys, tty
            tty.setraw(0)
            text = sys.argv[1]
            os.write(1, b"\x1b[?1049h\x1b[2J" + text.encode())
            while os.read(0, 16) != b"q":
                pass
            os.write(1, b"\x1b[?1049l")
        '''))
        for text, started in (("  PLAY  QUIT  " * 6, True), ("Loading", False)):
            with self.subTest(text=text):
                result = smoke.smoke("fixture", [sys.executable, str(menu), text],
                                     cwd=self.temp.name, env=self.env, seconds=1.5,
                                     quit_keys=("q",), via="binary")
                self.assertEqual(result.started, started, result)

    def test_binary_dir_runs_a_wsl_generation_by_name_and_alias(self):
        # A companion generation: bin/ wrappers beside game-catalog.json.
        generation = Path(self.temp.name) / "generation"
        bindir = generation / "bin"
        bindir.mkdir(parents=True)
        (generation / "game-catalog.json").write_text(
            '[{"name": "kilix-lander", "aliases": ["terminal-lander"]},'
            ' {"name": "broken", "aliases": []}]')
        for name, mode in (("kilix-lander", "good"), ("broken", "exit-early")):
            wrapper = bindir / name
            wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {self.game} {mode}\n")
            wrapper.chmod(0o755)
        (bindir / "terminal-lander").symlink_to("kilix-lander")
        output = Path(self.temp.name) / "out.json"
        status = smoke.main(["--binary-dir", str(bindir), "--seconds", "1.5", "--json", str(output)])
        results = {r["game"]: r for r in __import__("json").loads(output.read_text())}
        self.assertEqual(status, 1)
        self.assertTrue(results["kilix-lander"]["clean"])
        self.assertTrue(results["broken"]["early_exit"])
        self.assertEqual(results["kilix-lander"]["via"], "binary-dir")
        # Named by its catalog id (an alias), with that id's quit path first.
        self.assertEqual(smoke.quit_keys_for("kilix-lander", ("kilix-lander", "terminal-lander")),
                         smoke.QUIT_KEYS["terminal-lander"] + smoke.DEFAULT_QUIT_KEYS)
        status = smoke.main(["--binary-dir", str(bindir), "--seconds", "1.5",
                             "--require-clean-quit", "terminal-lander"])
        self.assertEqual(status, 0)
        self.assertEqual(smoke.main(["--binary-dir", str(bindir), "missing"]), 1)

    def play_game(self, mode, start_keys=("enter",), check_menu=False):
        result = smoke.Result(game="fixture", via="binary")
        scratch = Path(self.temp.name) / f"play-{mode}"
        env = smoke.play_environment(self.env, scratch)
        smoke.play(result, [sys.executable, str(self.game), mode], cwd=self.temp.name,
                   env=env, seconds=4, start_keys=start_keys, check_menu=check_menu)
        return result, scratch

    def test_graphical_play_stays_open_on_ctrl_c_and_escape(self):
        for mode, key in (("quit-ctrl", "ctrl-c"), ("quit-esc", "esc")):
            with self.subTest(mode=mode):
                result, _ = self.play_game(mode, check_menu=True)
                self.assertFalse(result.played)
                self.assertIn(key, result.play_note)
        result, _ = self.play_game("plays", check_menu=True)
        self.assertTrue(result.played, result)

    def test_interrupt_is_only_a_quit_fallback_for_text_games(self):
        self.assertNotIn("ctrl-c", smoke.DEFAULT_QUIT_KEYS)
        for game in smoke.START_KEYS:
            graphical = game not in ("solitaire", "tictactoe-tui")
            self.assertEqual(smoke.check_menu_for(game), graphical, game)
            self.assertEqual("ctrl-c" in smoke.quit_keys_for(game), not graphical, game)
        self.assertFalse(smoke.check_menu_for("solitaire-tui", ("solitaire",)))
        self.assertTrue(smoke.check_menu_for("kilix-solitaire"))
        self.assertTrue(smoke.check_menu_for("kilix-lander", ("terminal-lander",)))
        self.assertFalse(smoke.check_menu_for("unknown"))

    def test_play_starts_the_game_in_a_throwaway_profile(self):
        result, scratch = self.play_game("plays")
        self.assertTrue(result.played, result)
        self.assertEqual(result.start_keys, ["enter"])
        # The game saw the scratch HOME and XDG dirs, never the real ones.
        self.assertEqual((scratch / "home" / "started").read_text().strip(),
                         str(scratch / "home" / "data"))

    def test_a_game_that_stops_drawing_in_play_fails(self):
        result, _ = self.play_game("freezes")
        self.assertIs(result.played, False)
        self.assertIn("froze in play", result.play_note)
        self.assertIn("'right'", result.play_note)

    def test_a_game_that_dies_on_its_start_key_fails(self):
        result, _ = self.play_game("plays", start_keys=("q",))
        self.assertIs(result.played, False)
        self.assertIn("after start key 'q'", result.play_note)

    def test_play_environment_stubs_the_audio_players(self):
        env = smoke.play_environment({"PATH": "/usr/bin", "HOME": "/nowhere"},
                                     Path(self.temp.name) / "p")
        self.assertNotEqual(env["HOME"], "/nowhere")
        for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
            self.assertTrue(env[name].startswith(env["HOME"]) and Path(env[name]).is_dir())
        stubs, rest = env["PATH"].split(os.pathsep, 1)
        self.assertEqual(rest, "/usr/bin")
        for player in smoke.AUDIO_PLAYERS:
            self.assertTrue(os.access(Path(stubs) / player, os.X_OK))

    def test_catalog_and_wsl_have_a_play_path_for_every_game(self):
        path = ROOT / "third_party/kilix-content/src/kilix_content/catalog/plebian.json"
        games = {r["id"] for r in json.loads(path.read_text())["content"]
                 if r["kind"] == "game" and r["source"]["type"] == "git"}
        self.assertEqual(set(smoke.START_KEYS), games)
        wrappers = json.loads((ROOT / "windows/wsl/game-catalog.json").read_text())
        for entry in wrappers:
            names = (entry["name"], *entry.get("aliases", ()))
            keys = smoke.start_keys_for(names[0], names[1:])
            self.assertTrue(keys, names)
            self.assertEqual(keys, smoke.START_KEYS[next(name for name in names if name in games)])
        self.assertEqual(smoke.start_keys_for("chess-bash"), ("enter", "enter", "up", "enter"))
        self.assertEqual(smoke.start_keys_for("solitaire-tui", ("solitaire",)), ("d",))

    def test_play_keys_advance_past_the_armory_cinematic_and_stage_card(self):
        self.assertEqual(smoke.start_keys_for("bashed-earth"), ("enter",) * 4)
        self.assertEqual(smoke.start_keys_for("legend-of-kilix"), ("enter", "enter", "c"))
        self.assertEqual(smoke.start_keys_for("screemage-nukem-dingie-gerbils"), ("enter",) * 5)

    def test_play_keys_reach_the_field_open_a_tile_and_launch_the_ball(self):
        self.assertEqual(smoke.start_keys_for("kilix-fantasy"), ("right", "enter", "enter"))
        self.assertEqual(smoke.start_keys_for("kilix-minesweeper"), ("enter",) * 2)
        self.assertEqual(smoke.start_keys_for("kitty-brokeout"), ("enter",) * 2)

    def test_start_runs_from_main_and_a_freeze_fails_the_check(self):
        bindir = Path(self.temp.name) / "bin"
        bindir.mkdir()
        for name, mode in (("kilix-solitaire", "freezes"), ("joustix", "plays"),
                           ("test-title-only", "good")):
            wrapper = bindir / name
            wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {self.game} {mode}\n")
            wrapper.chmod(0o755)
        output = Path(self.temp.name) / "out.json"
        status = smoke.main(["--binary-dir", str(bindir), "--seconds", "3", "--start",
                             "--require-clean-quit", "--json", str(output),
                             "kilix-solitaire", "joustix", "test-title-only"])
        results = {r["game"]: r for r in json.loads(output.read_text())}
        self.assertEqual(status, 1)
        self.assertIs(results["kilix-solitaire"]["played"], False)
        self.assertTrue(results["kilix-solitaire"]["clean"])   # the title run still quit
        self.assertIs(results["joustix"]["played"], True)
        self.assertEqual(results["joustix"]["start_keys"], list(smoke.START_KEYS["joustix"]))
        self.assertIsNone(results["test-title-only"]["played"])      # no known start key
        # Without --start nothing is played and the title check passes.
        self.assertEqual(smoke.main(["--binary-dir", str(bindir), "--seconds", "3",
                                     "kilix-solitaire"]), 0)
        self.assertEqual(smoke.start_keys_for("kilix-lander", ("terminal-lander",)),
                         smoke.START_KEYS["terminal-lander"])
        self.assertEqual(smoke.start_keys_for("test-title-only"), ())

    def test_launch_environment_never_reaches_a_kilix_tab(self):
        with mock.patch.dict(os.environ, KITTY_LISTEN_ON="unix:@x", KITTY_WINDOW_ID="3",
                             TMUX="/t,1,2"):
            env = smoke.launch_environment()
        self.assertNotIn("KITTY_LISTEN_ON", env)
        self.assertNotIn("KITTY_WINDOW_ID", env)
        self.assertEqual(env["TERM"], "xterm-kitty")


if __name__ == "__main__":
    unittest.main()
