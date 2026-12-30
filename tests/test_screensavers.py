"""The terminal screensavers, each run in a pseudo-terminal that plays Kilix."""
import base64
import fcntl
import os
import pty
import re
import select
import shutil
import signal
import struct
import subprocess
import tempfile
import termios
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SAVERS = ROOT / "config/screensavers"
LIBRARY = ROOT / "third_party/kitty-framebuffer"
NAMES = ("flames", "matrix")
CAN_BUILD = bool(shutil.which("cc")) and (LIBRARY / "src/kitty_framebuffer.c").is_file()


class Terminal:
    """A child on a pseudo-terminal. With pictures, it answers what is asked at
    the start and reads every shared-memory picture, as Kilix does."""

    def __init__(self, command, pictures=True, rows=12, columns=40, wait=0, tmux=False):
        self.pictures, self.output, self.frames, self.asked, self.told = pictures, b"", [], 0, False
        self.quiet_until = time.monotonic() + wait
        ready, go = os.pipe()
        self.child, self.fd = pty.fork()
        if self.child == 0:
            os.read(ready, 1)
            for name in ("TMUX", "KITTYFB_TRANSPORT", "KITTYFB_SKIP_PROBE"):
                os.environ.pop(name, None)
            if tmux:
                os.environ["TMUX"] = "/tmp/tmux-1000/default,1,0"
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("4H", rows, columns, columns * 9, rows * 18))
            os.execv(command[0], command)
        self.before = termios.tcgetattr(self.fd)
        os.write(go, b"x")
        os.close(ready)
        os.close(go)

    def resize(self, rows, columns):
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("4H", rows, columns, columns * 9, rows * 18))

    def type(self, data):
        os.write(self.fd, data)

    def pump(self, seconds, until=None):
        """Read for a time, or until "until" has come or the child has gone."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if not select.select([self.fd], [], [], 0.02)[0]:
                self.answer()
                continue
            try:
                data = os.read(self.fd, 65536)
            except OSError:
                return True
            if not data:
                return True
            self.output += data
            self.answer()
            if until and until in self.output:
                return True
        return False

    def answer(self):
        if time.monotonic() < self.quiet_until:
            return
        start = self.asked
        for match in re.finditer(rb"\x1b_G([^;\x1b]*);([^\x1b]*)\x1b\\", self.output[start:]):
            self.asked = start + match.end()
            keys = dict(k.split(b"=") for k in match[1].split(b",") if b"=" in k)
            if not self.pictures:
                continue
            if keys.get(b"t") == b"s":
                path = Path("/dev/shm") / base64.b64decode(match[2]).decode().lstrip("/")
                try:
                    data = path.read_bytes()
                    path.unlink()
                except FileNotFoundError:   # the program has ended and tidied up
                    continue
                if keys.get(b"a") == b"T":
                    self.frames.append((keys, data))
            if keys.get(b"a") == b"q":
                self.type(b"\x1b_Gi=" + keys[b"i"] + b";OK\x1b\\")
        if b"\x1b[c" in self.output and not self.told:
            self.told = True
            self.type(b"\x1b[?62;4c")

    def everything(self):
        """All that a child writes which ends by itself."""
        parts = []
        while select.select([self.fd], [], [], 20)[0]:
            try:
                parts.append(os.read(self.fd, 65536))
            except OSError:
                break
        return b"".join(parts)

    def ended(self, seconds=3):
        """The exit status, or None when the child is still there."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.pump(0.05)
            pid, status = os.waitpid(self.child, os.WNOHANG)
            if pid:
                self.child = 0
                return os.waitstatus_to_exitcode(status)
        return None

    def close(self):
        if self.child:
            os.kill(self.child, signal.SIGKILL)
            os.waitpid(self.child, 0)
        os.close(self.fd)


@unittest.skipUnless(CAN_BUILD, "needs a C compiler and the kitty-framebuffer submodule")
class ScreensaverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.folder.cleanup)
        building = [subprocess.Popen(
            ["cc", "-O2", "-Wall", "-Wextra", "-Werror", "-pthread", f"-I{LIBRARY}/include",
             "-o", f"{cls.folder.name}/{name}", str(SAVERS / f"{name}.c"),
             str(LIBRARY / "src/kitty_framebuffer.c"), "-lz"]) for name in NAMES]
        if any([compiler.wait() for compiler in building]):
            raise RuntimeError("the screensavers do not compile")

    def start(self, name, *args, **options):
        terminal = Terminal([f"{self.folder.name}/{name}", *args], **options)
        self.addCleanup(terminal.close)
        return terminal

    def shared(self, terminal):
        if not terminal.frames:
            self.skipTest("no shared memory here")

    def test_a_frame_is_one_small_picture(self):
        for name, height in (("flames", 12 * 2 * 4), ("matrix", 12 * 2)):
            with self.subTest(name):
                terminal = self.start(name, "--seed", "3")
                terminal.pump(1.2)
                self.shared(terminal)
                self.assertGreater(len(terminal.frames), 12)
                keys, data = terminal.frames[-1]
                self.assertEqual((keys[b"c"], keys[b"r"]), (b"40", b"12"))
                self.assertEqual((int(keys[b"s"]), int(keys[b"v"])), (160, height))
                self.assertEqual(len(data), 160 * height * int(keys[b"f"]) // 8)
                self.assertGreater(len(set(data)), 3)

    def test_the_flames_send_no_text(self):
        terminal = self.start("flames")
        terminal.pump(1)
        self.shared(terminal)
        self.assertNotIn("▀".encode(), terminal.output)

    def test_any_key_ends_it_and_gives_the_terminal_back(self):
        keys = (b"x", b" ", b"\r", b"\x1b", b"\x1b[A", b"\x03")
        # All at the same time, as each takes a moment to start.
        running = [(name, pictures, key, self.start(name, *([] if pictures else ["--characters"]), pictures=pictures))
                   for name in NAMES for pictures in (True, False) for key in keys]
        for name, pictures, key, terminal in running:
            with self.subTest(name=name, pictures=pictures, key=key):
                self.assertTrue(terminal.pump(3, b"\x1b[?2026l"))
                self.assertNotEqual(termios.tcgetattr(terminal.fd)[3], terminal.before[3])
                terminal.type(key)
                self.assertEqual(terminal.ended(), 0)
                self.assertIn(b"\x1b[?1049l", terminal.output)
                self.assertIn(b"\x1b[?25h", terminal.output)
                self.assertEqual(termios.tcgetattr(terminal.fd)[3], terminal.before[3])

    def test_everything_drawn_stays_on_the_screen(self):
        """Characters are placed one run at a time, and no run passes the edge."""
        part = re.compile(r"\x1b\[(\d+);(\d+)H|\x1b_[^\x1b]*\x1b\\\\|\x1b\[[?\d;]*[a-zA-Z]|([^\x1b])")
        sizes = ((1, 1), (3, 9), (24, 80), (42, 151))
        running = [(name, rows, columns, self.start(name, "--characters", "--seed", "7", "--frames", "260",
                                                    pictures=False, rows=rows, columns=columns))
                   for name in NAMES for rows, columns in sizes]
        for name, rows, columns, terminal in running:
            with self.subTest(name=name, rows=rows, columns=columns):
                text = terminal.everything().decode()
                self.assertEqual(terminal.ended(), 0)
                self.assertEqual(part.sub("", text), "")
                row = column = lowest = widest = 0
                for piece in part.finditer(text):
                    if piece[1]:
                        row, column = int(piece[1]), int(piece[2])
                    elif piece[3]:
                        self.assertTrue(1 <= row <= rows and 1 <= column <= columns, (row, column))
                        lowest, widest = max(lowest, row), max(widest, column)
                        column += 1
                self.assertEqual((lowest, widest), (rows, columns))

    def test_a_late_answer_is_not_a_key(self):
        for name in NAMES:
            with self.subTest(name):
                terminal = self.start(name, "--characters", pictures=False)
                self.assertTrue(terminal.pump(3, b"\x1b[?2026l"))
                terminal.type(b"\x1b_Gi=31;OK\x1b\\\x1b[?62;4c")
                self.assertIsNone(terminal.ended(0.3))

    def test_a_slow_terminal_still_gets_pictures(self):
        running = [self.start(name, wait=2) for name in NAMES]
        for terminal in running:
            terminal.pump(3)
            self.shared(terminal)
            self.assertNotIn("▀".encode(), terminal.output)

    def test_tmux_is_not_asked(self):
        for name in NAMES:
            with self.subTest(name):
                terminal = self.start(name, tmux=True)
                self.assertTrue(terminal.pump(3, b"\x1b[?2026l"))
                self.assertNotIn(b"\x1b_G", terminal.output)

    def test_a_terminal_without_pictures_gets_characters(self):
        for name, sign in (("flames", "▀"), ("matrix", "ｱ")):
            with self.subTest(name):
                terminal = self.start(name, pictures=False)
                self.assertTrue(terminal.pump(6, sign.encode()))
                self.assertNotIn(b"a=T", terminal.output)

    def test_it_ends_with_the_window(self):
        for name in NAMES:
            for number in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT):
                with self.subTest(name=name, signal=number):
                    terminal = self.start(name)
                    self.assertTrue(terminal.pump(3, b"\x1b[?2026l"))
                    os.kill(terminal.child, number)
                    self.assertEqual(terminal.ended(), 0)

    def test_the_size_may_change(self):
        for name in NAMES:
            with self.subTest(name):
                terminal = self.start(name)
                terminal.pump(0.4)
                self.shared(terminal)
                for rows, columns in ((30, 90), (1, 1), (3, 200), (12, 40)):
                    terminal.resize(rows, columns)
                    terminal.pump(0.3)
                    keys, _ = terminal.frames[-1]
                    self.assertEqual((int(keys[b"c"]), int(keys[b"r"])), (columns, rows))
                self.assertIsNone(terminal.ended(0.1))

    def test_nothing_is_left_in_shared_memory(self):
        before = set(os.listdir("/dev/shm")) if os.path.isdir("/dev/shm") else set()
        terminal = self.start("flames")
        terminal.pump(0.5)
        self.shared(terminal)
        child = terminal.child
        terminal.type(b"q")
        self.assertEqual(terminal.ended(), 0)
        left = {n for n in set(os.listdir("/dev/shm")) - before if f"-{child}-" in n}
        self.assertEqual(left, set())


if __name__ == "__main__":
    unittest.main()
