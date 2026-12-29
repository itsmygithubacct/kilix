"""A restored pane's launcher commands reach the terminal that replaced its own.

The decision runs against a fake /proc tree; frontend_context.refresh is not
mocked. The launcher's function runs in bash with a stand-in for the helper, so
no terminal, broker or real /proc entry takes part.
"""
import contextlib
import io
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from test_agent_control_refresh import Fixture
import frontend_route
from kilix_sdk import caller_context, frontend_context

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = (ROOT / "kilix").read_text()
ROUTE = frontend_route.ROUTE


class HelperTests(Fixture):
    def run_helper(self, environment):
        with mock.patch.dict(os.environ, environment, clear=True), \
                contextlib.redirect_stdout(io.StringIO()) as output, \
                contextlib.redirect_stderr(io.StringIO()) as errors:
            status = frontend_route.main()
            after = {name: os.environ.get(name) for name in (*ROUTE, *environment)}
        self.assertEqual(after, environment)     # it only reports
        return status, output.getvalue(), errors.getvalue()

    def test_a_restored_pane_gets_all_five_values_together(self):
        status, output, errors = self.run_helper({**self.stale, **self.broker_identity})
        self.assertEqual((status, errors), (0, ""))
        self.assertEqual(dict(line.split("=", 1) for line in output.splitlines()),
                         {name: self.fresh[name] for name in ROUTE})

    def test_a_running_terminal_prints_nothing(self):
        self.process(10, self.kitty, ["kitty"], {}, parent=1)
        self.assertEqual(self.run_helper({**self.stale, **self.broker_identity}), (0, "", ""))

    def test_a_shared_codex_server_is_refused_with_the_reason(self):
        self.process(100, self.kitty, ["tool"], {}, parent=200)
        self.process(200, self.kitty, ["codex", "app-server"], {}, parent=1)
        (self.proc / "100/comm").write_text("python3\n")
        (self.proc / "200/comm").write_text("codex\n")
        with mock.patch.object(caller_context, "_PROC", self.proc), \
                mock.patch.object(caller_context.os, "getpid", return_value=100):
            status, output, errors = self.run_helper({**self.stale, **self.broker_identity})
        self.assertEqual((status, output), (3, ""))
        self.assertIn("codex --no-daemon", errors)


class LauncherTests(unittest.TestCase):
    """_kilix_refresh_route, taken from the launcher and run on its own."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "config").mkdir()
        self.function = re.search(r"^_kilix_refresh_route\(\) \{\n.*?^\}\n", LAUNCHER,
                                  re.S | re.M).group(0)
        self.dead = subprocess.Popen(["/bin/true"])
        self.dead.wait()
        self.environment = {"PATH": "/usr/bin:/bin", "KILIX_HOME": str(self.root),
                            "KITTY_PID": str(self.dead.pid), "KITTY_WINDOW_ID": "34",
                            "KITTY_LISTEN_ON": "unix:@kilix-10", "KITTY_PUBLIC_KEY": "1:old",
                            "KILIX_RC_PASSWORD_FILE": "/old password"}

    def route(self, helper, **environment):
        (self.root / "config/frontend_route.py").write_text(helper)
        script = ("set -euo pipefail\n" + self.function + "_kilix_refresh_route\n"
                  "exec python3 -c 'import os; print(*(os.environ.get(n, \"\") for n in "
                  + repr(ROUTE).replace("'", '"') + "), sep=\"\\n\")'\n")
        done = subprocess.run(["bash", "-c", script], env={**self.environment, **environment},
                              capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.splitlines(), done.stderr

    def test_the_new_values_are_exported_exactly(self):
        new = ["20", "4", "unix:@kilix-20", "1:a=b$(echo no)`id`==", "/new pass=word"]
        lines = "\n".join(f"{n}={v}" for n, v in zip(ROUTE, new)) + "\nPATH=/evil"
        self.assertEqual(self.route(f"print({lines!r})"), (new, ""))

    def test_no_change_leaves_the_route(self):
        values, errors = self.route("")
        self.assertEqual((values[1:3], errors), (["34", "unix:@kilix-10"], ""))

    def test_a_refusal_is_reported_and_the_command_goes_on(self):
        values, errors = self.route("import sys\nsys.exit(print('no proof', file=sys.stderr) or 3)")
        self.assertEqual(values[1], "34")
        self.assertIn("no proof", errors)

    def test_outside_kilix_the_helper_is_not_started(self):
        self.assertEqual(self.route("raise SystemExit('started')", KITTY_LISTEN_ON="")[1], "")

    def test_every_direct_terminal_command_refreshes_first(self):
        # A new site that forgets this fails in every restored pane.
        lines = LAUNCHER.splitlines()
        sites = [i for i, line in enumerate(lines)
                 if re.search(r'"\$(KITTEN|kitten)" @ ', line)
                 or "config/tmux_native.py\" open" in line]
        self.assertGreaterEqual(len(sites), 9)
        for index in sites:
            # From the start of the function or "inside Kilix" block around it.
            start = max(i for i in range(index) if lines[i] == "" or lines[i].endswith("() {")
                        or lines[i].lstrip().startswith('&& [ -n "${KITTY_LISTEN_ON:-}" ]'))
            before = "\n".join(lines[start:index])
            self.assertIn("_kilix_refresh_route", before, lines[index])

    def test_the_switcher_follows_its_pane_itself(self):
        # Refreshed here, it could not tell that a number is from before a restart.
        switch = LAUNCHER[LAUNCHER.index("\n  switch|switcher)"):]
        self.assertNotIn("_kilix_refresh_route", switch[:switch.index("exit 127 ;;")])

    def test_speak_reads_this_pane_anew_but_never_an_old_number(self):
        speak = re.search(r"^_kilix_voice_pane_text\(\) \{\n.*?^\}\n", LAUNCHER, re.S | re.M).group(0)
        kitten = self.root / "kitten"
        kitten.write_text("#!/bin/sh\necho \"$KITTY_LISTEN_ON $*\"\n")
        kitten.chmod(0o700)
        new = "\n".join(f"{n}={v}" for n, v in zip(ROUTE, ("20", "4", "unix:@kilix-20", "1:n", "/p")))
        (self.root / "config/frontend_route.py").write_text(f"print({new!r})")
        for pane, terminal in (("", "unix:@kilix-20"), ("7", "unix:@kilix-10")):
            with self.subTest(pane=pane):
                done = subprocess.run(
                    ["bash", "-c", "set -euo pipefail\n" + self.function + speak
                     + '_kilix_voice_pane_text "$1" screen', "speak", pane],
                    env={**self.environment, "KILIX_KITTEN": str(kitten)},
                    capture_output=True, text=True, timeout=30, check=False)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertTrue(done.stdout.startswith(terminal + " "), done.stdout)
                self.assertIn(f"--match id:{pane or 4} ", done.stdout)

    def test_the_raw_remote_control_command_is_not_rebound(self):
        # Its caller may hold a window number that now belongs to another pane.
        kittens = LAUNCHER[LAUNCHER.index("# Kittens (kilix icat"):]
        self.assertNotIn("_kilix_refresh_route", kittens)


class DesktopTests(unittest.TestCase):
    def test_the_built_in_desktop_follows_its_pane(self):
        for name in ("desktop/shell.py", "desktop/apps/settings.py"):
            source = (ROOT / name).read_text()
            for match in re.finditer(r'\[kitten, "@"', source):
                self.assertIn("refresh_route()", source[max(0, match.start() - 300):match.start()], name)
        self.assertTrue(callable(frontend_context.refresh))


if __name__ == "__main__":
    unittest.main()
