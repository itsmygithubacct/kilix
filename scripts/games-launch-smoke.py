#!/usr/bin/env python3
"""Launch smoke check for the catalog games: do they actually start?

`kilix games play GAME --setup-only` proves a game fetches and builds. It
does not prove the game starts: a game that builds but exits at once (a bad
data path, a renderer it cannot open, a terminal probe that gives up) still
passes setup. This check starts each game the way the launcher does and
watches it for a few seconds inside a pseudo-terminal that answers like a
Kitty-protocol terminal:

* the pty has a pixel size, so games that need a pixel grid get one;
* graphics queries (``a=q``), primary device attributes, the Kitty keyboard
  flag query, window/cell size reports, cursor position, synchronized-output
  mode, XTVERSION, colour and terminfo queries are answered as Kitty would;
* shared-memory frames are unlinked, as Kitty does after reading them.

A game passes when it is still running after ``--seconds`` and has drawn
(sent image data, a screenful of text, or a small text menu on the
alternate screen). Then the quit keys are sent one
by one (encoded for whatever Kitty keyboard flags the game pushed) and the
exit status is recorded: ``clean`` means it exited with status 0 on a key.

Two ways to start a game:

``--via launcher`` (default)
    runs ``kilix games play GAME`` itself, with ``KITTY_LISTEN_ON`` removed
    so the launcher boots the game in place instead of opening a tab;
``--via binary``
    runs the installed executable from the selected profile directly, with
    the launcher's working directory (the executable's directory).

``--binary-dir DIR``
    runs ``DIR/GAME`` from ``DIR``: the WSL companion's game wrappers
    (``bin/`` of a generation built from the archives
    ``windows/wsl/catalog_sources.materialize`` extracts). With no games
    named, it checks every game in ``DIR/../game-catalog.json``.

Neither opens a Kilix tab or window. ``--setup`` first runs
``kilix games play GAME --setup-only`` (fetch and build if needed).

``--start``
    also starts play in every game with a known way in from its title
    (``START_KEYS``): a second run of the installed binary (or the
    ``--binary-dir`` wrapper) with a throwaway HOME and XDG directories, so
    no real save or setting is read or written, and with the audio players
    stubbed out. It sends the start keys, lets the game settle, then sends a
    few harmless keys and requires a new frame after each one: a game that
    stops drawing once play begins fails. Graphical games must also stay open
    on Ctrl+C and draw after Esc during play. The run uses a window whose pixel
    width is not a multiple of 32, a size that has hidden frame bugs before.

Exit status: 0 when every selected game started (and, with
``--require-clean-quit``, quit cleanly; with ``--start``, kept drawing in
play); 1 otherwise.
"""
from __future__ import annotations

import argparse
import base64
import errno
import fcntl
import json
import os
import pty
import re
import select
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

# This checkout's launcher, whatever KILIX_HOME the calling shell exported
# (the `kilix` script resets KILIX_HOME to its own directory too).
KILIX_HOME = Path(__file__).resolve().parents[1]

ROWS, COLS = 50, 160
SCREEN_GLYPHS, MENU_GLYPHS = 200, 40
CELL_W, CELL_H = 10, 20
# Try Q, a second Q to confirm, then Y for a yes/no prompt.
# Esc belongs in specific menu paths. Only text games use Ctrl+C to exit.
DEFAULT_QUIT_KEYS = ("q", "q", "y")
TEXT_GAMES = {"solitaire", "tictactoe-tui"}
# Games that quit only from a menu: the keys that reach and accept "Quit".
# The defaults are still tried after these.
# (The quit paths verified for the 0.2.4 launch fixes.)
QUIT_KEYS: dict[str, tuple[str, ...]] = {
    "kilix-pong": ("esc", "enter"),
    "kitty-brokeout": ("esc", "enter"),
    "bashed-earth": ("esc", "enter"),
    "joustix": ("esc", "enter"),
    "terminal-lander": ("esc", "enter"),
    "tictactoe-gfx": ("esc", "enter", "up", "enter"),
    "kilix-hangman": ("ctrl-q", "up", "enter"),
    "screemage-nukem-dingie-gerbils": ("q", "left", "enter"),
    "chumrunner": ("esc", "left", "enter"),
    # Esc opens the pause menu on the title; its fourth row is Exit game.
    "pleb-tower": ("esc", "down", "down", "down", "enter"),
}

# Checked from fresh profiles by inspecting the frames or text output.
# Use catalog IDs here. The WSL wrappers supply aliases for their IDs.
START_KEYS: dict[str, tuple[str, ...]] = {
    "solitaire": ("d",),                                # Deal from the stock
    "tictactoe-tui": ("enter", "enter"),                # Play, place the first mark
    "kilix-solitaire": ("enter",),                       # New Klondike
    "kilix-minesweeper": ("enter", "enter"),             # New survey, open first tile
    "kilix-pinball": ("enter",),                         # Start game
    "kilix-pong": ("enter",),                            # Play
    "kitty-brokeout": ("enter", "enter"),                # Play, launch the ball
    "joustix": ("enter",),                               # Launch
    "kilix-jpak": ("enter",),                            # New game
    "kilix-fishtank": ("enter",),                        # Reef Rush
    "super-kilix": ("enter",),                           # Run the Driftway
    "terminal-lander": ("enter",),                       # Launch
    "kilix-lights": ("enter", "enter"),                  # Campaign, first room
    "kilix-billiards": ("enter", "enter"),               # Play 8-ball, Start
    "kilix-hangman": ("enter", "enter"),                 # Classic, Start
    "kilix-land": ("enter", "enter"),                    # Start, first hero
    # Right dismisses the timed intro and leaves the menu selection unchanged
    # if the intro has already finished. Then start a Standard journey.
    "kilix-fantasy": ("right", "enter", "enter"),
    "legend-of-kilix": ("enter", "enter", "c"),          # Journey, slot 1, close cinematic
    "pleb-tower": ("enter", "enter", "enter"),           # Deploy, Holdout, first map
    "bashed-earth": ("enter", "enter", "enter", "enter"),  # First battle, finish shopping
    "kilix-rancher": ("down", "enter", "enter"),         # New Ranch, keep the name
    "chess-bash": ("enter", "enter", "up", "enter"),    # Quick Battle, Begin battle
    "pleb-plant-grower": ("enter", "enter", "enter", "enter"),  # Tend plant, choose plant and pot
    # Enter Story, choose a hero and a stage, then dismiss the stage card.
    "screemage-nukem-dingie-gerbils": ("enter", "enter", "enter", "enter", "enter"),
    # Accept the party names and preferences to reach Maple Loop.
    "pleb-bound": ("enter", "enter", "enter", "enter", "enter", "enter", "enter", "enter"),
    # Create a runner and advance through the opening pages to the street.
    "chumrunner": ("enter", "enter", "enter", "enter", "enter", "enter", "enter"),
    "tictactoe-gfx": ("enter", "down", "down", "down", "down", "enter"),  # New game, Start
}
# Sent once play has begun: each must be followed by a new frame.
PROBE_KEYS = ("right", "left", "right")
# The play run only waits until something happens, so on a busy machine it
# is slower rather than wrong: how long a title, a reaction to a start key
# and a frame after a probe key may take.
PLAY_TITLE_WAIT = 20.0
PLAY_REACT_WAIT = 5.0
# The play run's window: 1210 x 820 pixels, not a multiple of 32 either way.
PLAY_ROWS, PLAY_COLS = 41, 121
# Audio players the SDK mixer tries; the play run finds stubs that fail.
AUDIO_PLAYERS = ("pacat", "paplay", "pw-play", "pw-cat", "aplay")

_KEY_CODES = {"esc": 27, "enter": 13, "tab": 9, "ctrl-c": 99, "ctrl-q": 113}
_LEGACY = {"esc": b"\x1b", "enter": b"\r", "tab": b"\t", "ctrl-c": b"\x03", "ctrl-q": b"\x11"}
_ARROWS = {"up": b"A", "down": b"B", "right": b"C", "left": b"D"}
_APC = re.compile(rb"\x1b_G([^;\x1b]*)(?:;([^\x1b]*))?\x1b\\")
_CSI = re.compile(rb"\x1b\[([?>=<]?)([0-9;:$]*)([ -/]*)([@-~])")
_OSC = re.compile(rb"\x1b\]([0-9]+);([^\x07\x1b]*)(?:\x07|\x1b\\)")
_DCS = re.compile(rb"\x1bP([^\x1b]*)\x1b\\")
# A visible ASCII glyph or the lead byte of a UTF-8 one (block art, box rules).
_VISIBLE = re.compile(rb"[\x21-\x7e\xc2-\xf4]")


class FakeKittyTerminal:
    """The terminal side of a pty: answers the queries Kitty would answer."""

    def __init__(self, master: int, *, first_graphics_delay: float = 0.0,
                 rows: int = ROWS, cols: int = COLS):
        self.master = master
        self.rows, self.cols = rows, cols
        # Replies wait in order, as a real terminal answers them; the first
        # graphics answer (and so everything after it) can be held back to
        # reproduce a slow terminal.
        self.queue: list[tuple[float, bytes]] = []
        self.first_graphics_delay = first_graphics_delay
        self.pending = b""
        self.keyboard_stack: list[int] = [0]
        self.images = 0
        self.visible = 0
        self.alternate_screen = False
        self.application_cursor = False
        self.output = bytearray()

    @property
    def keyboard_flags(self) -> int:
        return self.keyboard_stack[-1]

    @property
    def frames(self) -> int:
        """Anything drawn so far: images and image edits, or visible text."""
        return self.images + self.visible

    @property
    def drew(self) -> bool:
        # Image data, a screenful of text, or a small text menu on the
        # alternate screen (a curses title such as tictactoe-tui's first-run
        # PLAY/QUIT menu). A hung "Loading..." stays below MENU_GLYPHS.
        return (self.images > 0 or self.visible >= SCREEN_GLYPHS
                or self.alternate_screen and self.visible >= MENU_GLYPHS)

    def reply(self, data: bytes, delay: float = 0.0) -> None:
        due = time.monotonic() + delay
        if self.queue:
            due = max(due, self.queue[-1][0])
        self.queue.append((due, data))
        self.flush()

    def flush(self) -> None:
        now = time.monotonic()
        while self.queue and self.queue[0][0] <= now:
            _, data = self.queue.pop(0)
            try:
                os.write(self.master, data)
            except OSError:
                pass

    def feed(self, data: bytes) -> None:
        self.output += data
        if len(self.output) > 65536:
            del self.output[:-32768]
        buffer = self.pending + data
        consumed = 0
        index = 0
        while True:
            start = buffer.find(b"\x1b", index)
            if start < 0:
                self.visible += len(_VISIBLE.findall(buffer[index:]))
                consumed = len(buffer)
                break
            self.visible += len(_VISIBLE.findall(buffer[index:start]))
            end = self._sequence(buffer, start)
            if end is None:
                # Incomplete sequence: keep it for the next read, but never
                # let a runaway (unterminated) one grow without bound.
                consumed = start if len(buffer) - start < 1 << 22 else len(buffer)
                break
            index = consumed = end
        self.pending = buffer[consumed:]

    def _sequence(self, buffer: bytes, start: int) -> int | None:
        kind = buffer[start + 1:start + 2]
        if not kind:
            return None
        if kind == b"_":
            end = buffer.find(b"\x1b\\", start)
            if end < 0:
                return None
            match = _APC.match(buffer, start, end + 2)
            if match:
                self._graphics(match.group(1), match.group(2) or b"")
            return end + 2
        if kind in (b"]", b"P"):
            ends = [i for i in (buffer.find(b"\x07", start), buffer.find(b"\x1b\\", start + 1))
                    if i >= 0]
            if not ends:
                return None
            end = min(ends)
            stop = end + (1 if buffer[end:end + 1] == b"\x07" else 2)
            chunk = buffer[start:stop]
            if kind == b"]":
                match = _OSC.match(chunk)
                if match and match.group(2) == b"?":
                    self._osc_query(int(match.group(1)))
            else:
                match = _DCS.match(chunk)
                if match and match.group(1).startswith(b"+q"):
                    self.reply(b"\x1bP0+r\x1b\\")
            return stop
        if kind == b"[":
            match = _CSI.match(buffer, start)
            if not match:
                tail = buffer[start + 2:]
                return None if len(tail) < 64 and not re.search(rb"[@-~]", tail) else start + 2
            self._csi(*match.groups())
            return match.end()
        return start + 2

    def _graphics(self, control: bytes, payload: bytes) -> None:
        params = {}
        for item in control.split(b","):
            key, _, value = item.partition(b"=")
            params[key] = value
        action = params.get(b"a", b"t")
        image = params.get(b"i", b"")
        quiet = params.get(b"q", b"0")
        medium = params.get(b"t", b"d")
        if medium == b"s" and payload and params.get(b"m", b"0") == b"0":
            # Kitty unlinks a shared-memory frame once it has read it.
            try:
                name = base64.b64decode(payload).decode().lstrip("/")
                if name and "/" not in name:
                    os.unlink(os.path.join("/dev/shm", name))
            except (ValueError, UnicodeError, OSError):
                pass
        if action == b"q":
            if image:
                answer = b"OK" if medium == b"d" else b"EINVAL:unsupported medium"
                delay, self.first_graphics_delay = self.first_graphics_delay, 0.0
                self.reply(b"\x1b_Gi=" + image + b";" + answer + b"\x1b\\", delay)
            return
        if action in (b"T", b"t", b"f", b"p"):
            if action != b"p":
                self.images += 1
            if image and quiet == b"0" and params.get(b"m", b"0") == b"0":
                self.reply(b"\x1b_Gi=" + image + b";OK\x1b\\")

    def _osc_query(self, number: int) -> None:
        colours = {10: b"ffff/ffff/ffff", 11: b"0000/0000/0000", 12: b"ffff/ffff/ffff"}
        if number in colours:
            self.reply(b"\x1b]%d;rgb:%s\x1b\\" % (number, colours[number]))

    def _csi(self, private: bytes, params: bytes, intermediate: bytes, final: bytes) -> None:
        if final == b"c" and private in (b"", b"?") and params in (b"", b"0"):
            self.reply(b"\x1b[?62;c")
        elif final == b"c" and private == b">":
            self.reply(b"\x1b[>1;4000;29c")
        elif final == b"u" and private == b"?":
            self.reply(b"\x1b[?%du" % self.keyboard_flags)
        elif final == b"u" and private == b">":
            self.keyboard_stack.append(int(params or b"0"))
            del self.keyboard_stack[:-16]
        elif final == b"u" and private == b"<":
            for _ in range(int(params or b"1")):
                if len(self.keyboard_stack) > 1:
                    self.keyboard_stack.pop()
        elif final == b"u" and private == b"=":
            fields = (params.split(b";") + [b"1"])[:2]
            flags, mode = int(fields[0] or b"0"), int(fields[1] or b"1")
            current = self.keyboard_flags
            self.keyboard_stack[-1] = (flags if mode == 1 else current | flags
                                       if mode == 2 else current & ~flags)
        elif final == b"t" and not private:
            report = {b"14": b"\x1b[4;%d;%dt" % (self.rows * CELL_H, self.cols * CELL_W),
                      b"16": b"\x1b[6;%d;%dt" % (CELL_H, CELL_W),
                      b"18": b"\x1b[8;%d;%dt" % (self.rows, self.cols)}.get(params)
            if report:
                self.reply(report)
        elif final == b"n" and not private and params == b"6":
            self.reply(b"\x1b[1;1R")
        elif final == b"n" and not private and params == b"5":
            self.reply(b"\x1b[0n")
        elif final == b"n" and private == b"?" and params == b"996":
            self.reply(b"\x1b[?997;1n")
        elif final == b"p" and intermediate == b"$" or params.endswith(b"$") and final == b"p":
            mode = params.rstrip(b"$")
            self.reply(b"\x1b[%s%s;%d$y" % (private, mode, 2 if mode in (b"2026", b"2027") else 0))
        elif final == b"q" and private == b">":
            self.reply(b"\x1bP>|kitty(0.40.0)\x1b\\")
        elif final in (b"h", b"l") and private == b"?":
            for mode in params.split(b";"):
                if mode == b"1":
                    self.application_cursor = final == b"h"
                elif mode in (b"1049", b"47", b"1047"):
                    self.alternate_screen = final == b"h"

    def key(self, name: str, *, release: bool = True) -> bytes:
        flags = self.keyboard_flags
        if name in _ARROWS:
            final = _ARROWS[name]
            if self.application_cursor and not flags:  # curses keypad mode
                return b"\x1bO" + final
            if flags & 2 and release:
                return b"\x1b[" + final + b"\x1b[1;1:3" + final
            return b"\x1b[" + final
        if name in _KEY_CODES:
            code = _KEY_CODES[name]
            mods = 5 if name.startswith("ctrl-") else 1
            legacy = _LEGACY[name]
            escaped = flags & 1 and name != "enter" or flags & 8
        else:
            code, mods, legacy = ord(name), 1, name.encode()
            escaped = flags & 8
        if not escaped:
            return legacy
        press = b"\x1b[%du" % code if mods == 1 else b"\x1b[%d;%du" % (code, mods)
        if flags & 2 and release:
            return press + b"\x1b[%d;%d:3u" % (code, mods)
        return press


@dataclass
class Result:
    game: str
    via: str
    started: bool = False
    drew: bool = False
    images: int = 0
    exit_status: int | None = None
    early_exit: bool = False
    quit_key: str = ""
    clean: bool = False
    restored_screen: bool = True
    seconds: float = 0.0
    note: str = ""
    tail: str = ""
    argv: list[str] = field(default_factory=list)
    # --start: None when the game was not played (no start keys, or not
    # asked), else whether it kept drawing once play began.
    played: bool | None = None
    start_keys: list[str] = field(default_factory=list)
    play_note: str = ""


def _set_size(fd: int, rows: int = ROWS, cols: int = COLS) -> None:
    fcntl.ioctl(fd, termios.TIOCSWINSZ,
                struct.pack("HHHH", rows, cols, cols * CELL_W, rows * CELL_H))


def _pump(terminal: FakeKittyTerminal, master: int, seconds: float, pid: int) -> int | None:
    """Serve the terminal until ``seconds`` pass or the child exits."""
    deadline = time.monotonic() + seconds
    while True:
        done, status = os.waitpid(pid, os.WNOHANG)
        if done:
            _drain(terminal, master)
            return os.waitstatus_to_exitcode(status)
        terminal.flush()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        ready, _, _ = select.select([master], [], [], min(remaining, 0.05))
        if ready:
            try:
                data = os.read(master, 1 << 16)
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                data = b""
            if data:
                terminal.feed(data)
            else:
                time.sleep(0.02)


def _drain(terminal: FakeKittyTerminal, master: int) -> None:
    while True:
        ready, _, _ = select.select([master], [], [], 0.05)
        if not ready:
            return
        try:
            data = os.read(master, 1 << 16)
        except OSError:
            return
        if not data:
            return
        terminal.feed(data)


def _readable_tail(output: bytes) -> str:
    text = re.sub(rb"\x1b_G[^\x1b]*\x1b\\", b"", bytes(output[-16384:]))
    text = re.sub(rb"\x1b\[[0-9;?<>=:$ ]*[@-~]|\x1b[\]P][^\x07\x1b]*(\x07|\x1b\\)|\x1b.", b"", text)
    lines = [line.strip() for line in text.decode("utf-8", "replace").splitlines()]
    return "\n".join(line for line in lines if line)[-600:]


def smoke(game: str, argv: list[str], *, cwd: str | None, env: dict[str, str],
          seconds: float, quit_keys: tuple[str, ...], via: str,
          reply_delay: float = 0.0) -> Result:
    result = Result(game=game, via=via, argv=list(argv))
    started_at = time.monotonic()
    pid, master = pty.fork()
    if pid == 0:  # child: the pty is its controlling terminal
        try:
            _set_size(0)
            if cwd:
                os.chdir(cwd)
            os.execvpe(argv[0], argv, env)
        except BaseException as exc:  # noqa: BLE001 - report and leave the child
            os.write(2, f"games-launch-smoke: cannot start {argv[0]}: {exc}\n".encode())
        os._exit(127)
    terminal = FakeKittyTerminal(master, first_graphics_delay=reply_delay)
    try:
        status = _pump(terminal, master, seconds, pid)
        result.drew, result.images = terminal.drew, terminal.images
        if status is not None:
            result.exit_status, result.early_exit = status, True
            result.note = "exited before the title screen"
            return result
        result.started = terminal.drew
        if not terminal.drew:
            result.note = "still running but drew nothing"
        for name in quit_keys:
            terminal.reply(terminal.key(name))
            status = _pump(terminal, master, 2.0, pid)
            if status is not None:
                result.exit_status, result.quit_key = status, name
                result.clean = status == 0
                break
        else:
            os.killpg(pid, signal.SIGTERM) if _same_group(pid) else os.kill(pid, signal.SIGTERM)
            status = _pump(terminal, master, 5.0, pid)
            if status is None:
                os.kill(pid, signal.SIGKILL)
                _, raw = os.waitpid(pid, 0)
                status = os.waitstatus_to_exitcode(raw)
            result.exit_status = status
            result.note = (result.note + "; " if result.note else "") + \
                "no quit key ended it (" + ", ".join(quit_keys) + "); terminated"
        result.restored_screen = not terminal.alternate_screen and terminal.keyboard_flags == 0
        if result.clean and not result.restored_screen:
            result.note = (result.note + "; " if result.note else "") + \
                "left the alternate screen or keyboard flags set"
        return result
    finally:
        result.drew, result.images = terminal.drew, terminal.images
        result.seconds = round(time.monotonic() - started_at, 2)
        result.tail = _readable_tail(bytes(terminal.output))
        try:
            os.kill(pid, 0)
        except OSError:
            pass
        else:
            try:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
            except OSError:
                pass
        os.close(master)


def _stop(pid: int, terminal: FakeKittyTerminal, master: int) -> None:
    """End a game whatever state it is in (the play run grades no quit path)."""
    try:
        done, _ = os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        return              # already reaped
    if done:
        return
    for sig, wait in ((signal.SIGTERM, 3.0), (signal.SIGKILL, 2.0)):
        try:
            os.killpg(pid, sig) if _same_group(pid) else os.kill(pid, sig)
        except OSError:
            return
        if _pump(terminal, master, wait, pid) is not None:
            return
    try:
        os.waitpid(pid, 0)
    except OSError:
        pass


def play_environment(env: dict[str, str], scratch: Path) -> dict[str, str]:
    """``env`` with a throwaway HOME and XDG directories, and no audio."""
    home = scratch / "home"
    stubs = scratch / "no-audio"
    stubs.mkdir(parents=True, exist_ok=True)
    for name in AUDIO_PLAYERS:
        stub = stubs / name
        stub.write_text("#!/bin/sh\nexit 1\n")
        stub.chmod(0o755)
    play = dict(env, HOME=str(home), PATH=os.pathsep.join([str(stubs), env.get("PATH", os.defpath)]))
    for name, sub in (("XDG_DATA_HOME", "data"), ("XDG_CONFIG_HOME", "config"),
                      ("XDG_STATE_HOME", "state"), ("XDG_CACHE_HOME", "cache")):
        (home / sub).mkdir(parents=True, exist_ok=True)
        play[name] = str(home / sub)
    return play


def play(result: Result, argv: list[str], *, cwd: str | None, env: dict[str, str],
         seconds: float, start_keys: tuple[str, ...],
         probe_keys: tuple[str, ...] = PROBE_KEYS, check_menu: bool = False) -> Result:
    """Start play from the title and check that the game keeps drawing.

    ``env`` should already be a throwaway profile (see ``play_environment``).
    Sets ``result.played`` and, when it fails, ``result.play_note``."""
    result.start_keys = list(start_keys)
    result.played = False
    pid, master = pty.fork()
    if pid == 0:  # child: the pty is its controlling terminal
        try:
            _set_size(0, PLAY_ROWS, PLAY_COLS)
            if cwd:
                os.chdir(cwd)
            os.execvpe(argv[0], argv, env)
        except BaseException as exc:  # noqa: BLE001 - report and leave the child
            os.write(2, f"games-launch-smoke: cannot start {argv[0]}: {exc}\n".encode())
        os._exit(127)
    terminal = FakeKittyTerminal(master, rows=PLAY_ROWS, cols=PLAY_COLS)

    def react(limit: float) -> int | None:
        """Pump until a new frame (or ``limit`` seconds); the exit status if it exits."""
        mark, end, status = terminal.frames, time.monotonic() + limit, None
        while status is None and terminal.frames == mark and time.monotonic() < end:
            status = _pump(terminal, master, 0.1, pid)
        return status

    def interrupt_keeps_running(where: str) -> bool:
        # An ignored chord need not trigger a redraw on a static screen.
        terminal.reply(terminal.key("ctrl-c"))
        status = _pump(terminal, master, 0.5, pid)
        if status is None:
            return True
        result.play_note = f"exited ({status}) on ctrl-c {where}"
        return False

    try:
        deadline = time.monotonic() + max(seconds, PLAY_TITLE_WAIT)
        status = None
        while status is None and not terminal.drew and time.monotonic() < deadline:
            status = _pump(terminal, master, 0.25, pid)
        if status is None and terminal.drew:
            status = _pump(terminal, master, 2.0, pid)     # let the title settle
        if status is not None or not terminal.drew:
            result.play_note = (f"exited ({status}) before its title" if status is not None
                                else "drew no title")
            return result
        if check_menu and not interrupt_keeps_running("at the title"):
            return result
        for key in start_keys:
            terminal.reply(terminal.key(key))
            status = react(PLAY_REACT_WAIT)
            if status is None:
                status = _pump(terminal, master, 1.2, pid)     # let the screen settle
            if status is not None:
                result.play_note = f"exited ({status}) after start key {key!r}"
                return result
        status = _pump(terminal, master, 2.0, pid)         # the first moments of play
        if status is not None:
            result.play_note = f"exited ({status}) as play began"
            return result
        if check_menu:
            if not interrupt_keeps_running("in play"):
                return result
            probe_keys += ("esc",)
        for key in probe_keys:
            mark = terminal.frames
            terminal.reply(terminal.key(key))
            status = react(PLAY_REACT_WAIT)
            if status is not None:
                result.play_note = f"exited ({status}) in play after {key!r}"
                return result
            if terminal.frames == mark:
                result.play_note = (f"the picture froze in play: nothing drawn after {key!r} "
                                    f"(start keys {', '.join(start_keys)})")
                return result
        if check_menu and not interrupt_keeps_running("after esc"):
            return result
        result.played = True
        return result
    finally:
        _stop(pid, terminal, master)
        os.close(master)


def _same_group(pid: int) -> bool:
    try:
        return os.getpgid(pid) == pid
    except OSError:
        return False


def catalog_games(kilix_home: Path) -> list[str]:
    sys.path.insert(0, str(kilix_home / "config"))
    from kilix_sdk import content  # noqa: PLC0415 - after the path is set

    return [spec.content_id for spec in content.default_catalog()
            if spec.kind == "game" and spec.source_type == "git"]


def installed_binary(kilix_home: Path, game: str) -> str | None:
    sys.path.insert(0, str(kilix_home / "desktop"))
    sys.path.insert(0, str(kilix_home / "config"))
    import games  # noqa: PLC0415 - the launcher's own module

    # The launcher's own lookup: the configured installation, else the
    # managed one below the profile's games directory.
    spec = games.CONTENT_CATALOG.require(game)
    return (games._catalog_ready(game)  # noqa: SLF001
            or games.kilix_content.Installer(games._content_root(spec)).ready(spec))  # noqa: SLF001


def wsl_catalog(binary_dir: Path) -> list[dict]:
    """The game catalog a WSL companion generation was built with."""
    path = binary_dir.parent / "game-catalog.json"
    return json.loads(path.read_text()) if path.is_file() else []


def start_keys_for(game: str, aliases: tuple[str, ...] = ()) -> tuple[str, ...]:
    """A game's way from its title into play (by id, then alias); empty if unknown."""
    for name in (game, *aliases):
        if name in START_KEYS:
            return START_KEYS[name]
    return ()


def check_menu_for(game: str, aliases: tuple[str, ...] = ()) -> bool:
    """Check graphical controls only for known catalog games, including WSL aliases."""
    return any(name in START_KEYS and name not in TEXT_GAMES for name in (game, *aliases))


def quit_keys_for(game: str, aliases: tuple[str, ...] = ()) -> tuple[str, ...]:
    """A game's own quit path (looked up by id, then by any alias), then the defaults."""
    for name in (game, *aliases):
        if name in TEXT_GAMES:
            return DEFAULT_QUIT_KEYS + ("esc", "ctrl-c")
        if name in QUIT_KEYS:
            return QUIT_KEYS[name] + DEFAULT_QUIT_KEYS
    return DEFAULT_QUIT_KEYS


def launch_environment() -> dict[str, str]:
    env = dict(os.environ)
    # Without a remote-control socket the launcher boots in place; it never
    # opens a tab from here.
    for name in ("KITTY_LISTEN_ON", "KITTY_WINDOW_ID", "TMUX", "TMUX_PANE"):
        env.pop(name, None)
    env.update(TERM="xterm-kitty", COLORTERM="truecolor")
    return env


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("games", nargs="*", help="catalog ids (default: every catalog game)")
    parser.add_argument("--via", choices=("launcher", "binary"), default="launcher")
    parser.add_argument("--binary-dir", type=Path,
                        help="run DIR/GAME from DIR (a WSL companion generation's bin/)")
    parser.add_argument("--setup", action="store_true",
                        help="run `kilix games play GAME --setup-only` first")
    parser.add_argument("--seconds", type=float, default=6.0,
                        help="how long a game must keep running before it counts as started")
    parser.add_argument("--quit-keys", default="",
                        help="comma-separated keys to try (q, esc, y, enter, ctrl-c, ...)")
    parser.add_argument("--require-clean-quit", action="store_true")
    parser.add_argument("--start", action="store_true",
                        help="also start play (START_KEYS) in a throwaway profile and "
                             "check the game keeps drawing")
    parser.add_argument("--start-keys", default="",
                        help="comma-separated keys from the title into play, for the named "
                             "games (implies --start)")
    parser.add_argument("--reply-delay-ms", type=int, default=0,
                        help="hold the first graphics answer back this long, like a "
                             "terminal tab that is still opening")
    parser.add_argument("--json", type=Path, help="write the results here")
    args = parser.parse_args(argv)
    if args.start_keys:
        if not args.games:
            parser.error("--start-keys: name the games it is for")
        args.start = True

    aliases: dict[str, tuple[str, ...]] = {}
    if args.binary_dir:
        if args.setup:
            parser.error("--setup builds through the launcher; --binary-dir runs a built generation")
        args.binary_dir = args.binary_dir.resolve()
        args.via = "binary-dir"
        for entry in wsl_catalog(args.binary_dir):
            names = (entry["name"], *entry.get("aliases", ()))
            for name in names:
                aliases[name] = names
        games = args.games or [entry["name"] for entry in wsl_catalog(args.binary_dir)]
        if not games:
            parser.error("--binary-dir: name the games, or give a bin/ beside game-catalog.json")
    else:
        games = args.games or catalog_games(KILIX_HOME)
    env = launch_environment()
    env["KILIX_HOME"] = str(KILIX_HOME)
    kilix = str(KILIX_HOME / "kilix")
    results = []
    for game in games:
        if args.setup:
            setup = subprocess.run([kilix, "games", "play", game, "--setup-only"], env=env,
                                   stdin=subprocess.DEVNULL, capture_output=True, text=True)
            if setup.returncode:
                result = Result(game=game, via=args.via, exit_status=setup.returncode,
                                note="setup failed", tail=(setup.stderr or setup.stdout)[-600:])
                results.append(result)
                print(f"{game:32} SETUP FAILED ({setup.returncode})", flush=True)
                continue
        if args.binary_dir:
            binary = args.binary_dir / game
            if not os.access(binary, os.X_OK):
                results.append(Result(game=game, via=args.via, note="not installed"))
                print(f"{game:32} NOT INSTALLED in {args.binary_dir}", flush=True)
                continue
            command, cwd = [str(binary)], str(args.binary_dir)
        elif args.via == "launcher":
            command, cwd = [kilix, "games", "play", game], None
        else:
            binary = installed_binary(KILIX_HOME, game)
            if not binary:
                results.append(Result(game=game, via=args.via, note="not installed"))
                print(f"{game:32} NOT INSTALLED (run with --setup)", flush=True)
                continue
            command, cwd = [binary], os.path.dirname(binary)
        keys = tuple(k for k in args.quit_keys.split(",") if k) or \
            quit_keys_for(game, aliases.get(game, ()))
        result = smoke(game, command, cwd=cwd, env=env, seconds=args.seconds,
                       quit_keys=keys, via=args.via,
                       reply_delay=args.reply_delay_ms / 1000)
        start = tuple(k for k in args.start_keys.split(",") if k) or \
            start_keys_for(game, aliases.get(game, ()))
        if args.start and start and result.started:
            if args.binary_dir or args.via == "binary":
                play_command, play_cwd = command, cwd
            else:
                binary = installed_binary(KILIX_HOME, game)
                play_command, play_cwd = ([binary], os.path.dirname(binary)) if binary else (None, None)
            if play_command is None:
                result.played, result.start_keys = False, list(start)
                result.play_note = "not installed"
            else:
                with tempfile.TemporaryDirectory(prefix="games-play-") as scratch:
                    play(result, play_command, cwd=play_cwd,
                         env=play_environment(env, Path(scratch)),
                         seconds=args.seconds, start_keys=start,
                         check_menu=check_menu_for(game, aliases.get(game, ())))
        results.append(result)
        verdict = "STARTED" if result.started else "FAILED"
        quit_text = (f"quit with {result.quit_key!r} -> {result.exit_status}" if result.quit_key
                     else f"exit {result.exit_status}")
        play_text = ("" if result.played is None else
                     "  played after " + ",".join(result.start_keys) if result.played else
                     f"  PLAY FAILED: {result.play_note}")
        print(f"{game:32} {verdict:8} images={result.images:<5} {quit_text}"
              + (f"  [{result.note}]" if result.note else "") + play_text, flush=True)
        if not result.started and result.tail:
            print("    " + result.tail.replace("\n", "\n    "), flush=True)
    if args.json:
        args.json.write_text(json.dumps([asdict(r) for r in results], indent=2) + "\n")
    if not results:
        print("games-launch-smoke: no games were checked", file=sys.stderr)
        return 1
    failed = [r for r in results if not r.started
              or (args.require_clean_quit and not (r.clean and r.restored_screen))
              or r.played is False]
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
