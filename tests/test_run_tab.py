"""An app launch from a restored pane reaches the terminal that replaced its own.

Everything runs against a fake /proc tree; frontend_context.refresh is not
mocked, and no terminal or shell is started.
"""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "config"))
import run_tab  # noqa: E402
from kilix_sdk import caller_context, frontend_context as context  # noqa: E402
from _caller_context_support import bind_test_caller  # noqa: E402

SID = "0123456789abcdef"
KITTEN = "/fixture/kitten"
ROUTE = ("KITTY_PID", "KITTY_WINDOW_ID", "KITTY_LISTEN_ON", "KITTY_PUBLIC_KEY",
         "KILIX_RC_PASSWORD_FILE")


class Launched(Exception):
    """Stands in for the process image that os.execv would have replaced."""


class RunTab(unittest.TestCase):
    """The pane's terminal 10 is gone; its replacement 20 runs attach helper 40."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.proc = self.root / "proc"
        self.proc.mkdir()
        self.runtime = self.root / "broker-runtime"
        self.runtime.mkdir(mode=0o700)
        self.broker = self.root / "kitty-pty-broker"
        self.kitty = self.root / "kitty"
        for path in (self.broker, self.kitty):
            path.write_text("private process fixture")
            path.chmod(0o700)
        bind_test_caller(self, self.broker, self.runtime, SID)
        broker = {"KITTY_PTY_BROKER_SESSION": SID,
                  "KITTY_PTY_BROKER_RUNTIME": str(self.runtime),
                  "KITTY_PTY_BROKER_EXECUTABLE": str(self.broker)}
        self.inherited = {**broker, **dict(zip(ROUTE, (
            "10", "1", "unix:@kilix-10", "old-key", "/old-password")))}
        self.current = {**broker, **dict(zip(ROUTE, (
            "20", "7", "unix:@kilix-20", "new-key", "/new-password")))}
        self.process("20", self.kitty, ["kitty"], {}, parent=1)
        self.process("40", self.broker, [str(self.broker), "--runtime-dir",
                                         str(self.runtime), "attach", SID],
                     self.current, parent=20)
        patcher = mock.patch.object(context, "_PROC", self.proc)
        patcher.start()
        self.addCleanup(patcher.stop)

    def process(self, pid, executable, argv, environment, parent):
        path = self.proc / pid
        path.mkdir()
        (path / "exe").symlink_to(executable)
        (path / "stat").write_text(
            f"{pid} (fixture) " + " ".join(["S", str(parent)] + ["0"] * 17 + ["12345"]))
        (path / "cmdline").write_bytes(
            b"\0".join(os.fsencode(arg) for arg in argv) + b"\0")
        (path / "environ").write_bytes(b"\0".join(
            f"{key}={value}".encode() for key, value in environment.items()) + b"\0")

    def launch(self):
        """Return the client's argv and the route it would inherit."""
        seen = []

        def execv(path, argv):
            seen.append((path, argv, {key: os.environ.get(key) for key in ROUTE}))
            raise Launched

        arguments = ["run_tab.py", KITTEN, "/old-password", "chromium",
                     "/fixture/kilix", "/usr/bin/chromium", "a b"]
        with mock.patch.dict(os.environ, self.inherited, clear=True), \
                mock.patch.object(sys, "argv", arguments), \
                mock.patch.object(run_tab.os, "execv", side_effect=execv), \
                self.assertRaises(Launched):
            run_tab.main()
        path, argv, route = seen[0]
        self.assertEqual(path, KITTEN)
        self.assertEqual(argv[-5:], ["--", "/fixture/kilix", "run", "/usr/bin/chromium", "a b"])
        return argv[argv.index("--password-file") + 1], route

    def route_of(self, environment):
        return {key: environment[key] for key in ROUTE}

    def test_restored_pane_launches_through_the_replacement_terminal(self):
        password, route = self.launch()
        self.assertEqual(route, self.route_of(self.current))
        self.assertEqual(password, "/new-password")

    def test_live_terminal_keeps_its_own_route(self):
        self.process("10", self.kitty, ["kitty"], {}, parent=1)
        password, route = self.launch()
        self.assertEqual(route, self.route_of(self.inherited))
        self.assertEqual(password, "/old-password")

    def test_unproved_ownership_still_launches_on_the_inherited_route(self):
        # A tmux server is not a descendant of the broker it inherited.
        orphan = self.root / "orphan-proc"
        path = orphan / str(os.getpid())
        path.mkdir(parents=True)
        (path / "exe").symlink_to("/usr/bin/python3")
        (path / "comm").write_text("python3\n")
        (path / "cmdline").write_bytes(b"python3\0fixture\0")
        (path / "stat").write_text(
            f"{os.getpid()} (fixture) " + " ".join(["S", "1"] + ["0"] * 17 + ["777"]))
        with mock.patch.object(caller_context, "_PROC", orphan):
            with self.assertRaises(caller_context.BrokerOwnershipUnavailable):
                caller_context.require_pane_local(self.inherited)
            password, route = self.launch()
        self.assertEqual(route, self.route_of(self.inherited))
        self.assertEqual(password, "/old-password")


if __name__ == "__main__":
    unittest.main()
