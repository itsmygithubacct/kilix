"""Headless native tmux panes: a pty stands in for the Kilix terminal."""

import importlib
import os
from pathlib import Path
import pty
import select
import signal
import struct
import subprocess
import sys
import tempfile
import time
import unittest

from unittest import mock

from _env_support import sandbox_env


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "config"))
NATIVE = importlib.import_module("tmux_native")


def control_module_root():
    """Where ``kilix_tmux.control_mode`` lives for the bridge subprocess."""
    override = os.environ.get("KILIX_TMUX_MODULE_ROOT", "")
    candidates = []
    if override:
        candidates.append(Path(override))
    candidates.append(Path(__file__).resolve().parents[2] / "kilix-tmux")
    candidates.append(ROOT / "third_party" / "kilix-tmux")
    for path in candidates:
        if (path / "kilix_tmux" / "control_mode.py").is_file():
            return path
    try:
        importlib.import_module("kilix_tmux.control_mode")
    except ImportError:
        return None
    return Path()


CONTROL_ROOT = control_module_root()

RAW = r"""
import os, sys, tty
tty.setraw(0)
os.write(1, b"READY\n")
while True:
    block = os.read(0, 4096)
    if not block:
        break
    os.write(1, block)
"""

QUERIES = r"""
import os, select, sys, time, tty
tty.setraw(0)
os.write(1, b"READY\n")
got = b""
while b"GO" not in got:
    got += os.read(0, 4096)
os.write(1, b"\033[c")
end = time.monotonic() + 1.5
ans = b""
while time.monotonic() < end:
    ready, _, _ = select.select([0], [], [], 0.05)
    if ready:
        ans += os.read(0, 4096)
os.write(1, b"\nANS:" + ans.hex().encode() + b"\n")
os.write(1, b"\033_Gi=1,a=q\033\\")
end = time.monotonic() + 1.5
gfx = b""
while time.monotonic() < end:
    ready, _, _ = select.select([0], [], [], 0.05)
    if ready:
        gfx += os.read(0, 4096)
os.write(1, b"\nGFX:" + gfx.hex().encode() + b"\n")
time.sleep(0.4)
"""

PASS = bytes.fromhex("1b50746d75783b1b1b5b33316d48491b1b5b306d1b5c")
UNWRAPPED = bytes.fromhex("1b5b33316d48491b5b306d")


class CodecTests(unittest.TestCase):
    def test_passthrough_unwraps_and_queries_outside_it_are_marked(self):
        tap = NATIVE.OutputTap()
        for split in range(len(PASS) + 1):
            with self.subTest(split=split):
                tap = NATIVE.OutputTap()
                first, kinds_a = tap.feed(PASS[:split])
                second, kinds_b = tap.feed(PASS[split:])
                self.assertEqual(first + second, UNWRAPPED)
                self.assertEqual(kinds_a + kinds_b, [])
        plain, kinds = NATIVE.OutputTap().feed(
            b"\033[c\033[>c\033[5n\033[6n\033[>q\033[>1u")
        self.assertEqual(plain, b"\033[c\033[>c\033[5n\033[6n\033[>q\033[>1u")
        self.assertEqual(kinds, ["da", "da2", "dsr", "cpr", "xtversion"])

    def test_reply_gate_drops_only_the_answer_tmux_already_sent(self):
        now = 10.0
        gate = NATIVE.ReplyGate()
        gate.expect("da", now)
        dropped = gate.feed(b"\033[?62;9cZ", now + 0.1)
        self.assertEqual(dropped, b"Z")
        kept = gate.feed(b"\033_Gi=1;OK\033\\", now + 0.1)
        self.assertEqual(kept, b"\033_Gi=1;OK\033\\")
        gate.expect("xtversion", now)
        version = gate.feed(b"\033P>|kilix 0\033\\X", now + 0.1)
        self.assertEqual(version, b"X")
        gate.expect("da", now)
        late = gate.feed(b"\033[?62c", now + 2)
        self.assertIn(b"\033[?62c", late)

    def test_native_keys_become_split_and_kill_and_partial_bytes_wait(self):
        mark = b"\x1b_kilix-native;"
        commands, forward, hold = NATIVE.scan_native(b"ab" + mark + b"vsplit\x1b\\c")
        self.assertEqual(commands, [(b"P", b"h")])
        self.assertEqual(forward, b"abc")
        self.assertEqual(hold, b"")
        first, forwarded, held = NATIVE.scan_native(b"zz" + mark[:4])
        self.assertEqual(first, [])
        self.assertEqual(forwarded, b"zz")
        second, rest, held = NATIVE.scan_native(held + mark[4:] + b"kill\x1b\\!")
        self.assertEqual(second, [(b"X", b"")])
        self.assertEqual(rest, b"!")
        self.assertEqual(held, b"")

    def test_nested_launch_uses_the_parent_split_and_its_kitty_window(self):
        if CONTROL_ROOT is None:
            self.skipTest("kilix_tmux.control_mode is not installed")
        sys.path.insert(0, str(CONTROL_ROOT))
        control = importlib.import_module("kilix_tmux.control_mode")
        bridge = NATIVE.Bridge(control, None, "", "/tmp/native-test", launch=True, pause_after=0)
        tree = control.parse_layout(
            "80x24,0,0{40x24,0,0,0,39x24,41,0[39x12,41,0,1,39x11,41,13,2]}")
        info = {"name": "nested", "tree": tree, "panes": ["%0", "%1", "%2"], "kitty_windows": {}}
        def responses(ids):
            return [subprocess.CompletedProcess([], 0, str(i), "") for i in ids]
        env = {"KILIX_KITTEN": "kitten", "KITTY_LISTEN_ON": "test"}
        with mock.patch.dict(os.environ, env), mock.patch.object(
                subprocess, "run", side_effect=responses([41, 42, 43])) as run:
            bridge._launch_window("@0", info)
        commands = [call.args[0] for call in run.call_args_list]
        self.assertIn("--type=tab", commands[0])
        for command, anchor, location in zip(commands[1:], (41, 42), ("vsplit", "hsplit")):
            self.assertEqual(command[command.index("--match") + 1], f"window_id:{anchor}")
            self.assertEqual(command[command.index("--next-to") + 1], f"id:{anchor}")
            self.assertEqual(command[command.index("--location") + 1], location)
        del info["kitty_windows"]["%1"]
        with mock.patch.dict(os.environ, env), mock.patch.object(
                subprocess, "run", side_effect=responses([44])) as run:
            bridge._launch_window("@0", info)
        command = run.call_args.args[0]
        self.assertEqual(command[command.index("--next-to") + 1], "id:43")
        self.assertEqual(command[command.index("--location") + 1], "hsplit-before")

    def test_last_pane_shrinks_by_the_border_cell(self):
        if CONTROL_ROOT is None or str(CONTROL_ROOT) in ("", "."):
            self.skipTest("kilix_tmux.control_mode is not installed")
        sys.path.insert(0, str(CONTROL_ROOT))
        control = importlib.import_module("kilix_tmux.control_mode")
        side = control.parse_layout("80x24,0,0{40x24,0,0,0,40x24,41,0,1}")
        fitted = NATIVE.assign_tmux_sizes(side, {0: (40, 24), 1: (40, 24)})
        self.assertTrue(control.layout_fits(fitted))
        leaves = list(control.layout_panes(fitted))
        self.assertEqual([(leaf.width, leaf.height) for leaf in leaves], [(40, 24), (39, 24)])
        self.assertEqual((fitted.width, fitted.height), (80, 24))
        stack = control.parse_layout("40x24,0,0[40x12,0,0,2,40x12,0,13,3]")
        nested = control.parse_layout(
            "80x24,0,0{40x24,0,0,0,40x24,40,0[40x12,40,0,2,40x12,40,12,3]}")
        fitted = NATIVE.assign_tmux_sizes(
            nested, {0: (40, 24), 2: (40, 12), 3: (40, 12)})
        self.assertTrue(control.layout_fits(fitted))
        leaves = [(leaf.pane, leaf.width, leaf.height) for leaf in control.layout_panes(fitted)]
        self.assertEqual(leaves, [(0, 40, 24), (2, 39, 12), (3, 39, 11)])
        self.assertTrue(control.layout_fits(NATIVE.assign_tmux_sizes(
            stack, {"%2": (40, 12), "%3": (40, 12)})))


@unittest.skipUnless(CONTROL_ROOT is not None, "kilix_tmux.control_mode is not installed")
class NativeSessionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="kt-native-")
        self.addCleanup(self.temp.cleanup)
        self.sock = os.path.join(self.temp.name, "tmux.sock")
        self.listen = os.path.join(self.temp.name, "bridge.sock")
        self.env = sandbox_env()
        self.env.pop("TMUX", None)
        if CONTROL_ROOT is not None and str(CONTROL_ROOT) not in ("", "."):
            self.env["KILIX_TMUX_MODULE_ROOT"] = str(CONTROL_ROOT)
        self.conf = str(ROOT / "config" / "tmux.conf")
        self.bridge = None
        self.relays = []
        self.addCleanup(self.stop)

    def stop(self):
        for proc, master in self.relays:
            if proc.poll() is None:
                proc.send_signal(signal.SIGTERM)
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
            if proc.stderr is not None:
                proc.stderr.close()
            if master is not None:
                os.close(master)
        self.relays.clear()
        if self.bridge is not None:
            if self.bridge.poll() is None:
                self.bridge.send_signal(signal.SIGTERM)
                try:
                    self.bridge.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.bridge.kill()
            for stream in (self.bridge.stdout, self.bridge.stderr):
                if stream is not None:
                    stream.close()
        subprocess.run(
            ["tmux", "-S", self.sock, "kill-server"],
            env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

    def tmux(self, *args, check=True):
        result = subprocess.run(
            ["tmux", "-S", self.sock, "-f", self.conf, *args],
            env=self.env, capture_output=True,
        )
        if check and result.returncode != 0:
            raise AssertionError(result.stderr.decode("utf-8", "replace"))
        return result

    def start_session(self, script, *, windows=1, split=False):
        path = os.path.join(self.temp.name, "pane.py")
        Path(path).write_text(script)
        command = f"{sys.executable} {path}"
        self.tmux("new-session", "-d", "-s", "kilix-demo", "-x", "80", "-y", "24",
                  command)
        for _ in range(windows - 1):
            self.tmux("new-window", "-d", "-t", "kilix-demo", command)
        if split:
            self.tmux("split-window", "-t", "kilix-demo", "-h", command)

    def start_bridge(self):
        self.bridge = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "config" / "tmux_native.py"),
             "open", "--name", "demo", "--socket", self.sock,
             "--config", self.conf, "--listen", self.listen, "--no-launch"],
            env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        deadline = time.monotonic() + 5
        buf = b""
        while time.monotonic() < deadline:
            if self.bridge.poll() is not None:
                err = self.bridge.stderr.read().decode("utf-8", "replace")
                raise AssertionError(err or "bridge exited")
            ready, _, _ = select.select([self.bridge.stdout], [], [], 0.1)
            if ready:
                buf += os.read(self.bridge.stdout.fileno(), 1024)
                if b"\n" in buf:
                    self.assertIn(b"kilix-demo", buf)
                    return
        raise AssertionError(f"bridge silent: {buf!r}")

    def windows(self):
        result = self.tmux("list-windows", "-F", "#{window_id}")
        return result.stdout.decode().split()

    def panes(self, window):
        result = self.tmux("list-panes", "-t", window, "-F", "#{pane_id}")
        return result.stdout.decode().split()

    def wait_pane_size(self, pane, width, height, timeout=3):
        deadline = time.monotonic() + timeout
        last = ""
        while time.monotonic() < deadline:
            result = self.tmux(
                "display-message", "-p", "-t", pane, "#{pane_width} #{pane_height}")
            last = result.stdout.decode().strip()
            if last.split() == [str(width), str(height)]:
                return
            time.sleep(0.05)
        raise AssertionError(f"{pane} size {last!r}, wanted {width} {height}")

    def wait_pane_count(self, window, count, timeout=3):
        deadline = time.monotonic() + timeout
        last = []
        while time.monotonic() < deadline:
            last = self.panes(window)
            if len(last) == count:
                return last
            time.sleep(0.05)
        raise AssertionError(f"{window} panes {last}, wanted {count}")

    def attach_relay(self, window="", pane="", rows=24, cols=80):
        master, slave = pty.openpty()
        import fcntl
        import termios
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        target = ["--pane", pane] if pane else ["--window", window]
        proc = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "config" / "tmux_native.py"),
             "relay", "--socket", self.listen, *target],
            env=self.env, stdin=slave, stdout=slave, stderr=subprocess.PIPE,
        )
        os.close(slave)
        self.relays.append((proc, master))
        return proc, master

    def read_until(self, master, needle, timeout=3):
        streams = getattr(self, "_streams", None)
        if streams is None:
            streams = {}
            self._streams = streams
        buf = streams.get(master, b"")
        deadline = time.monotonic() + timeout
        while needle not in buf and time.monotonic() < deadline:
            ready, _, _ = select.select([master], [], [], 0.05)
            if ready:
                try:
                    chunk = os.read(master, 65536)
                except OSError:
                    break
                if not chunk:
                    break
                buf += chunk
        streams[master] = buf
        if needle not in buf:
            raise AssertionError(f"missing {needle!r} in {buf!r}")
        return buf

    def test_two_windows_round_trip_resize_detach_and_reattach(self):
        self.start_session(RAW, windows=2)
        left, right = self.windows()
        self.start_bridge()
        _, master_l = self.attach_relay(left, rows=30, cols=90)
        _, master_r = self.attach_relay(right, rows=18, cols=70)
        self.read_until(master_l, b"READY")
        self.read_until(master_r, b"READY")
        os.write(master_l, b"stay-left")
        seen = self.read_until(master_l, b"stay-left")
        self.assertNotIn(b"tmux;", seen)
        os.write(master_l, PASS)
        unwrapped = self.read_until(master_l, UNWRAPPED)
        self.assertNotIn(b"tmux;", unwrapped)
        os.write(master_r, b"stay-right")
        other = self.read_until(master_r, b"stay-right")
        self.assertNotIn(b"stay-left", other)
        time.sleep(0.3)
        size_l = self.tmux("display-message", "-p", "-t", left,
                           "#{pane_width} #{pane_height}")
        size_r = self.tmux("display-message", "-p", "-t", right,
                           "#{pane_width} #{pane_height}")
        self.assertEqual(size_l.stdout.decode().split(), ["90", "30"])
        self.assertEqual(size_r.stdout.decode().split(), ["70", "18"])
        proc_l, master = self.relays[0]
        os.close(master)
        self.relays[0] = (proc_l, None)
        proc_l.wait(timeout=3)
        alive = self.tmux("has-session", "-t", "kilix-demo")
        self.assertEqual(alive.returncode, 0)
        captured = self.tmux("capture-pane", "-p", "-t", left)
        self.assertIn(b"stay-left", captured.stdout)
        _, again = self.attach_relay(left)
        self.read_until(again, b"stay-left")

    def test_tmux_answers_are_dropped_and_graphics_replies_are_forwarded(self):
        self.start_session(QUERIES)
        window = self.windows()[0]
        self.start_bridge()
        _, master = self.attach_relay(window)
        self.read_until(master, b"READY")
        os.write(master, b"GO")
        self.read_until(master, b"\033[c")
        os.write(master, b"\033[?62;9c")
        ans = self.read_until(master, b"\nANS:")
        # The program prints the hex of every byte it was given.
        line = ans.split(b"ANS:", 1)[1].split(b"\n", 1)[0]
        # tmux answers the query itself: ESC[?1;2;4c when built with sixel
        # (Debian), ESC[?1;2c without (FreeBSD's package). Never the outer ?62.
        self.assertTrue(b"1b5b3f313b323b3463" in line or b"1b5b3f313b3263" in line, line)
        self.assertNotIn(b"3f3632", line)
        self.read_until(master, b"\033_Gi=1,a=q")
        os.write(master, b"\033_Gi=1;OK\033\\")
        gfx = self.read_until(master, b"\nGFX:")
        gfx_line = gfx.split(b"GFX:", 1)[1].split(b"\n", 1)[0]
        self.assertIn(b"1b5f47693d313b4f4b1b5c", gfx_line)

    def test_split_panes_round_trip_and_an_outside_resize_sticks(self):
        self.start_session(RAW, split=True)
        window = self.windows()[0]
        left, right = self.panes(window)
        self.start_bridge()
        _, master_l = self.attach_relay(pane=left, rows=20, cols=40)
        _, master_r = self.attach_relay(pane=right, rows=20, cols=36)
        self.read_until(master_l, b"READY")
        self.read_until(master_r, b"READY")
        os.write(master_l, b"AAA")
        os.write(master_r, b"BBB")
        seen_l = self.read_until(master_l, b"AAA")
        seen_r = self.read_until(master_r, b"BBB")
        self.assertNotIn(b"BBB", seen_l)
        self.assertNotIn(b"AAA", seen_r)
        self.wait_pane_size(left, 40, 20)
        self.wait_pane_size(right, 35, 20)
        self.tmux("resize-pane", "-t", right, "-x", "15")
        time.sleep(0.6)
        size = self.tmux(
            "display-message", "-p", "-t", right, "#{pane_width} #{pane_height}")
        self.assertEqual(size.stdout.decode().split()[0], "15")
        proc_l, master = self.relays[0]
        os.close(master)
        self.relays[0] = (proc_l, None)
        proc_l.wait(timeout=3)
        self.assertEqual(len(self.panes(window)), 2)
        self.assertEqual(self.tmux("has-session", "-t", "kilix-demo").returncode, 0)

    def test_split_and_kill_keys_change_panes_and_leave_the_session(self):
        self.start_session(RAW)
        window = self.windows()[0]
        pane = self.panes(window)[0]
        self.start_bridge()
        _, master = self.attach_relay(pane=pane)
        self.read_until(master, b"READY")
        os.write(master, b"\x1b_kilix-native;vsplit\x1b\\")
        self.wait_pane_count(window, 2)
        os.write(master, b"\x1b_kilix-native;kill\x1b\\")
        self.wait_pane_count(window, 1)
        self.assertEqual(self.tmux("has-session", "-t", "kilix-demo").returncode, 0)
        self.assertNotIn(pane, self.panes(window))


class LauncherTests(unittest.TestCase):
    def test_help_offers_native_and_keeps_the_classic_tmux_message(self):
        launcher = ROOT / "kilix"
        text = launcher.read_text()
        self.assertIn(
            "kilix mux: needs tmux (session multiplexing) — not found; apt install tmux",
            text,
        )
        self.assertIn('exec "$_self" serve "$_mux_name"', text)
        env = sandbox_env()
        for args in (["mux", "--help"], ["mux", "--native", "--help"]):
            result = subprocess.run(
                [str(launcher), *args], env=env, capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("mux [--native]", result.stderr)

    def test_native_focus_maps_follow_the_ordinary_split_and_close_maps(self):
        text = (ROOT / "config" / "kitty.conf").read_text()
        wanted = {
            "ctrl+alt+r": "send_text all \\e_kilix-native;vsplit\\e\\\\",
            "ctrl+alt+d": "send_text all \\e_kilix-native;hsplit\\e\\\\",
            "ctrl+shift+enter": "send_text all \\e_kilix-native;split\\e\\\\",
            "ctrl+alt+w": "send_text all \\e_kilix-native;kill\\e\\\\",
        }
        found = {}
        ordinary = {}
        for number, line in enumerate(text.splitlines(), 1):
            words = line.split()
            if not words or words[0] != "map" or "--mode" in words:
                continue
            when = ""
            body = words[1:]
            if body[:1] == ["--when-focus-on"]:
                when, body = body[1], body[2:]
            key = body[0]
            action = " ".join(body[1:])
            if when == "var:kilix_native":
                found[key] = (number, action)
            elif not when and key in wanted:
                ordinary[key] = number
        self.assertEqual(set(found), set(wanted))
        for key, action in wanted.items():
            number, seen = found[key]
            self.assertEqual(seen, action, key)
            self.assertGreater(number, ordinary[key], key)


if __name__ == "__main__":
    unittest.main()
