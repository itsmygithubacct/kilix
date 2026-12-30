#!/usr/bin/env python3
"""Open a tmux session as Kilix tabs through tmux control mode.

``kilix mux --native NAME`` runs ``open``. One bridge holds the control
client and a private unix socket. Each window is a Kilix tab running
``relay``, which paints ``capture-pane -e``, then copies pane output to
the terminal and keystrokes back. Closing a relay detaches. It does not
kill the tmux window.

One Kilix tab per tmux window, and one relay per pane. Kilix owns the
cell sizes: a pixel border is not a tmux cell, so the last pane on a
split loses a cell and the Kilix pane keeps the spare row or column.
A layout change from another client is shown at that smaller size.

tmux 3.5a, measured on a private socket with ``allow-passthrough on``:
the pane bytes of a query are delivered in ``%output``, and tmux also
answers these itself:

- primary device attributes ``ESC [ c`` → ``ESC [ ? 1 ; 2 ; 4 c``
- secondary device attributes ``ESC [ > c`` → ``ESC [ > 84 ; 0 ; 0 c``
- device status ``ESC [ 5 n`` → ``ESC [ 0 n``
- cursor position ``ESC [ 6 n`` → ``ESC [ row ; col R``
- version ``ESC [ > q`` → ``ESC P > | tmux 3.5a ESC \\``

The relay writes those queries to Kilix, so Kilix answers too. That
second answer is dropped. Tertiary DA, the kitty keyboard query, a
synchronized-output mode query and a kitty graphics query got no tmux
answer; Kilix's reply is forwarded. Passthrough ``ESC P tmux ; ... ESC \\``
is unwrapped first. Queries inside that envelope are not in the drop
list: tmux did not answer them.
"""

from __future__ import annotations

import argparse
import importlib
import os
from pathlib import Path
import re
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import time


KILIX_HOME = Path(__file__).resolve().parents[1]
_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,120}\Z")
_WINDOW = re.compile(r"@[0-9]+\Z")
_PANE = re.compile(r"%[0-9]+\Z")
_TMUX_TAG = b"tmux;"
_FRAME_MAX = 1024 * 1024
_OUT_CAP = 256 * 1024
_REPLY_LIMIT = 0.5
_QUERIES_TMUX_ANSWERS = ("da", "da2", "dsr", "cpr", "xtversion")
_NATIVE_MARK = b"\x1b_kilix-native;"
_NATIVE_ACTIONS = {
    b"vsplit": (b"P", b"h"),
    b"hsplit": (b"P", b"v"),
    b"split": (b"P", b"a"),
    b"kill": (b"X", b""),
}


class NativeError(Exception):
    """The native bridge cannot attach this session."""


class OutputTap:
    """Unwrap passthrough and note queries tmux has already answered.

    Bytes inside ``ESC P tmux; ... ESC \\`` are unwrapped (``ESC ESC`` is
    one ``ESC``) and are not recorded as queries. Other output is copied.
    An incomplete sequence stays buffered until the next chunk or
    ``flush``.
    """

    def __init__(self):
        self.state = "G"
        self.hold = b""

    def feed(self, data):
        if not isinstance(data, (bytes, bytearray)):
            raise NativeError("pane output must be bytes")
        out = bytearray()
        found = []
        for byte in data:
            produced, kinds = self._byte(byte)
            out += produced
            found.extend(kinds)
        return bytes(out), found

    def flush(self):
        """Emit a held introducer that is not inside passthrough."""
        if self.state == "P":
            return b"", []
        blob = self._held_prefix()
        self.state = "G"
        self.hold = b""
        if not blob:
            return b"", []
        return self._replay(blob)

    def _held_prefix(self):
        return {
            "E": b"\x1b",
            "C": b"\x1b[",
            "CG": b"\x1b[>",
            "C5": b"\x1b[5",
            "C6": b"\x1b[6",
            "D": b"\x1bP" + self.hold,
            "PE": b"\x1b",
            "SE": b"\x1b",
        }.get(self.state, b"")

    def _replay(self, blob):
        out = bytearray()
        kinds = []
        for byte in blob:
            produced, found = self._byte(byte)
            out += produced
            kinds.extend(found)
        return bytes(out), kinds

    def _byte(self, byte):
        state = self.state
        if state == "G":
            if byte == 0x1b:
                self.state = "E"
                return b"", []
            return bytes((byte,)), []
        if state == "E":
            if byte == 0x5b:
                self.state = "C"
                return b"", []
            if byte == 0x50:
                self.state = "D"
                self.hold = b""
                return b"", []
            if byte in (0x5d, 0x5f, 0x58, 0x5e):
                self.state = "S"
                return bytes((0x1b, byte)), []
            self.state = "G"
            extra, kinds = self._byte(byte)
            return bytes((0x1b,)) + extra, kinds
        if state == "C":
            self.state = "G"
            if byte == 0x63:
                return b"\x1b[c", ["da"]
            if byte == 0x3e:
                self.state = "CG"
                return b"", []
            if byte == 0x35:
                self.state = "C5"
                return b"", []
            if byte == 0x36:
                self.state = "C6"
                return b"", []
            extra, kinds = self._byte(byte)
            return b"\x1b[" + extra, kinds
        if state == "CG":
            self.state = "G"
            if byte == 0x63:
                return b"\x1b[>c", ["da2"]
            if byte == 0x71:
                return b"\x1b[>q", ["xtversion"]
            extra, kinds = self._byte(byte)
            return b"\x1b[>" + extra, kinds
        if state == "C5":
            self.state = "G"
            if byte == 0x6e:
                return b"\x1b[5n", ["dsr"]
            extra, kinds = self._byte(byte)
            return b"\x1b[5" + extra, kinds
        if state == "C6":
            self.state = "G"
            if byte == 0x6e:
                return b"\x1b[6n", ["cpr"]
            extra, kinds = self._byte(byte)
            return b"\x1b[6" + extra, kinds
        if state == "D":
            self.hold += bytes((byte,))
            if _TMUX_TAG.startswith(self.hold):
                if self.hold == _TMUX_TAG:
                    self.state = "P"
                    self.hold = b""
                return b"", []
            blob = b"\x1bP" + self.hold
            self.hold = b""
            self.state = "G"
            return self._replay(blob)
        if state == "P":
            if byte == 0x1b:
                self.state = "PE"
                return b"", []
            return bytes((byte,)), []
        if state == "PE":
            if byte == 0x1b:
                self.state = "P"
                return b"\x1b", []
            if byte == 0x5c:
                self.state = "G"
                return b"", []
            self.state = "P"
            return bytes((0x1b, byte)), []
        if state == "S":
            if byte == 0x1b:
                self.state = "SE"
            elif byte == 0x07:
                self.state = "G"
            return bytes((byte,)), []
        if state == "SE":
            if byte == 0x5c or byte == 0x07:
                self.state = "G"
                return bytes((byte,)), []
            if byte == 0x1b:
                return b"\x1b", []
            self.state = "S"
            return bytes((0x1b, byte)), []
        self.state = "G"
        return bytes((byte,)), []


class ReplyGate:
    """Drop one outer-terminal reply for each query tmux already answered."""

    def __init__(self, limit=_REPLY_LIMIT):
        self.limit = limit
        self.pending = []
        self.buf = b""

    def expect(self, kind, now):
        if kind not in _QUERIES_TMUX_ANSWERS:
            raise NativeError(f"unknown query kind {kind}")
        self.pending.append((kind, now + self.limit))

    def feed(self, data, now):
        expired = self.expire(now)
        return expired + self._push(data)

    def expire(self, now):
        out = bytearray()
        while self.pending and self.pending[0][1] <= now:
            self.pending.pop(0)
            held = self.buf
            self.buf = b""
            out += self._push(held)
        return bytes(out)

    def _push(self, data):
        self.buf += data
        out = bytearray()
        while self.buf:
            if not self.pending:
                out += self.buf
                self.buf = b""
                break
            verdict, size = match_reply(self.pending[0][0], self.buf)
            if verdict == "need":
                break
            if verdict == "yes":
                self.buf = self.buf[size:]
                self.pending.pop(0)
                continue
            out.append(self.buf[0])
            self.buf = self.buf[1:]
        return bytes(out)


def match_reply(kind, buf):
    """Return ``need``, ``no``, or ``yes`` and the number of bytes consumed."""
    if kind not in _QUERIES_TMUX_ANSWERS:
        return "no", 0
    if not buf:
        return "need", 0
    if buf[0] != 0x1b:
        return "no", 0
    if len(buf) == 1:
        return "need", 0
    if kind == "xtversion":
        return _match_version(buf)
    if buf[1] != 0x5b:
        return "no", 0
    if kind == "da":
        return _match_da(buf)
    if kind == "da2":
        return _match_da2(buf)
    if kind == "dsr":
        return _match_final(buf, b"0123456789;", ord("n"), 16, reject_gt=True)
    if kind == "cpr":
        return _match_cpr(buf)
    return "no", 0


def _match_da(buf):
    if len(buf) > 80:
        return "no", 0
    body = buf[2:]
    if not body:
        return "need", 0
    if body[0] == ord(">"):
        return "no", 0
    start = 1 if body[0] == ord("?") else 0
    return _params_then(buf, body, start, ord("c"), 80)


def _match_da2(buf):
    if len(buf) > 80:
        return "no", 0
    body = buf[2:]
    if not body:
        return "need", 0
    if body[0] != ord(">"):
        return "no", 0
    return _params_then(buf, body, 1, ord("c"), 80)


def _match_final(buf, allowed, final, limit, reject_gt):
    if len(buf) > limit:
        return "no", 0
    body = buf[2:]
    if not body:
        return "need", 0
    if reject_gt and body[0] == ord(">"):
        return "no", 0
    return _params_then(buf, body, 0, final, limit)


def _params_then(buf, body, start, final, limit):
    index = start
    while index < len(body):
        byte = body[index]
        if byte == final:
            return "yes", 2 + index + 1
        if byte not in b"0123456789;":
            return "no", 0
        index += 1
        if 2 + index > limit:
            return "no", 0
    return "need", 0


def _match_cpr(buf):
    if len(buf) > 32:
        return "no", 0
    body = buf[2:]
    if not body:
        return "need", 0
    if body[0] == ord(">") or body[0] == ord("?"):
        return "no", 0
    index = 0
    saw_semi = False
    while index < len(body):
        byte = body[index]
        if byte == ord(";"):
            saw_semi = True
        elif byte == ord("R"):
            if not saw_semi:
                return "no", 0
            return "yes", 2 + index + 1
        elif byte not in b"0123456789":
            return "no", 0
        index += 1
    return "need", 0


def _match_version(buf):
    if not buf.startswith(b"\x1bP"):
        return "no", 0
    if len(buf) < 3:
        return "need", 0
    if buf[2] != ord(">"):
        return "no", 0
    if len(buf) > 240:
        return "no", 0
    end = buf.find(b"\x1b\\")
    if end < 0:
        return "need", 0
    return "yes", end + 2


def encode_frame(kind, payload):
    if not isinstance(kind, (bytes, bytearray)) or len(kind) != 1:
        raise NativeError("frame kind must be one byte")
    if not isinstance(payload, (bytes, bytearray)):
        raise NativeError("frame payload must be bytes")
    if len(payload) > _FRAME_MAX:
        raise NativeError("frame is larger than 1 MiB")
    return bytes(kind) + struct.pack("!I", len(payload)) + bytes(payload)


class FrameReader:
    def __init__(self):
        self.buf = b""

    def feed(self, data):
        self.buf += data
        frames = []
        while len(self.buf) >= 5:
            kind = self.buf[:1]
            length = struct.unpack("!I", self.buf[1:5])[0]
            if length > _FRAME_MAX:
                raise NativeError("frame is larger than 1 MiB")
            if len(self.buf) < 5 + length:
                break
            payload = self.buf[5:5 + length]
            self.buf = self.buf[5 + length:]
            frames.append((kind, payload))
        return frames


def load_control_mode():
    """Import ``kilix_tmux.control_mode`` from the selected tree."""
    root = os.environ.get("KILIX_TMUX_MODULE_ROOT", "")
    if root:
        path = Path(root)
        if not (path / "kilix_tmux" / "control_mode.py").is_file():
            raise NativeError("KILIX_TMUX_MODULE_ROOT has no control_mode.py")
        sys.path.insert(0, str(path.resolve()))
    else:
        try:
            return importlib.import_module("kilix_tmux.control_mode")
        except ImportError:
            pin = KILIX_HOME / "third_party" / "kilix-tmux"
            if not (pin / "kilix_tmux" / "control_mode.py").is_file():
                raise NativeError(
                    "kilix-tmux control_mode.py is not installed") from None
            sys.path.insert(0, str(pin))
    return importlib.import_module("kilix_tmux.control_mode")


def session_name(name):
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise NativeError("session name must be letters, digits, underscore or hyphen")
    return f"kilix-{name}"


def ensure_session(tmux_socket, config, session):
    program = os.environ.get("KILIX_TMUX_PROGRAM") or "tmux"
    env = os.environ.copy()
    env.pop("TMUX", None)
    # The choice is for this server only, not for programs in its panes.
    env.pop("KILIX_TMUX_PROGRAM", None)
    probe = subprocess.run(
        [program, "-S", tmux_socket, "-f", config, "has-session", "-t", session],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    if probe.returncode == 0:
        return
    shell = os.environ.get("SHELL") or "/bin/bash"
    if not shell.startswith("/"):
        shell = "/bin/bash"
    subprocess.run(
        [program, "-S", tmux_socket, "-f", config, "new-session", "-d",
         "-s", session, "-x", "80", "-y", "24",
         "-e", "KILIX_STREAM=1", "-e", f"KILIX_HOME={KILIX_HOME}", shell],
        env=env, check=True,
    )


def _tmux_text(client, line):
    reply = client.command(line)
    if not reply.ok:
        detail = reply.text.strip() or line
        raise NativeError(detail)
    return reply.lines


def list_windows(client):
    windows = []
    for line in _tmux_text(client, r"list-windows -F '#{window_id}	#{window_name}	#{window_panes}'"):
        if not line:
            continue
        text = line.decode("utf-8", "replace")
        window, sep, rest = text.partition("\t")
        name, sep2, count = rest.rpartition("\t")
        if not sep or not sep2 or not _WINDOW.fullmatch(window) or not count.isdigit():
            raise NativeError(f"unexpected list-windows line: {text}")
        windows.append((window, name, int(count)))
    return windows


def list_panes(client, window):
    if not _WINDOW.fullmatch(window):
        raise NativeError("window must be an @id")
    panes = []
    for line in _tmux_text(
            client, f"list-panes -t {window} -F '#{{pane_id}} #{{pane_width}} #{{pane_height}}'"):
        if not line:
            continue
        text = line.decode("ascii", "replace")
        parts = text.split()
        if len(parts) != 3 or not _PANE.fullmatch(parts[0]):
            raise NativeError(f"unexpected list-panes line: {text}")
        panes.append((parts[0], int(parts[1]), int(parts[2])))
    return panes


def read_layout(control, client, window):
    """Parse ``#{window_layout}`` for one window."""
    if not _WINDOW.fullmatch(window):
        raise NativeError("window must be an @id")
    lines = _tmux_text(
        client, "display-message -p -t " + window + " '#{window_layout}'")
    text = b"".join(lines).decode("ascii", "replace").strip()
    if not text:
        raise NativeError(f"window {window} has no layout")
    try:
        return control.parse_layout(text)
    except control.LayoutError as exc:
        raise NativeError(str(exc)) from exc


def _size_table(sizes):
    table = {}
    if not isinstance(sizes, dict):
        raise NativeError("pane sizes must be a dict")
    for key, value in sizes.items():
        if isinstance(key, str):
            if not _PANE.fullmatch(key):
                raise NativeError("pane size key must be a %id")
            number = int(key[1:])
        else:
            number = int(key)
        if (not isinstance(value, tuple) or len(value) != 2
                or isinstance(value[0], bool) or isinstance(value[1], bool)):
            raise NativeError("a pane size is width, height")
        width, height = int(value[0]), int(value[1])
        if width < 1 or height < 1:
            raise NativeError("a pane size must be at least 1")
        table[number] = (width, height)
    return table


def _reported_size(table, node):
    if node.pane is not None and node.pane in table:
        return table[node.pane]
    return max(1, int(node.width)), max(1, int(node.height))


def _shrink_axis(spans, kitty_span):
    """Return child spans that leave one tmux cell per gap inside ``kitty_span``."""
    count = len(spans)
    if count < 2:
        raise NativeError("a split needs at least two children")
    gaps = count - 1
    if kitty_span < count + gaps:
        kitty_span = count + gaps
    target = kitty_span - gaps
    current = [max(1, int(span)) for span in spans]
    extra = sum(current) - target
    index = count - 1
    while extra > 0 and index >= 0:
        room = current[index] - 1
        take = min(room, extra)
        current[index] -= take
        extra -= take
        index -= 1
    if extra > 0:
        raise NativeError("pane sizes leave no cell for a tmux border")
    return current, kitty_span


def _with_origin(node, x, y):
    if not node.children:
        return type(node)(node.width, node.height, x, y, node.pane)
    if node.horizontal:
        built = []
        cursor = x
        for child in node.children:
            built.append(_with_origin(child, cursor, y))
            cursor += child.width + 1
        return type(node)(True, node.width, node.height, x, y, built)
    built = []
    cursor = y
    for child in node.children:
        built.append(_with_origin(child, x, cursor))
        cursor += child.height + 1
    return type(node)(False, node.width, node.height, x, y, built)


def _fit_node(node, table, max_w, max_h):
    if not node.children:
        width, height = _reported_size(table, node)
        if max_w is not None:
            width = min(width, max_w)
        if max_h is not None:
            height = min(height, max_h)
        width = max(1, width)
        height = max(1, height)
        made = type(node)(width, height, node.x, node.y, node.pane)
        return made, width, height
    natural = []
    for child in node.children:
        _, width, height = _fit_node(child, table, None, None)
        natural.append((child, width, height))
    if node.horizontal:
        kitty_w = sum(width for _, width, height in natural)
        kitty_h = min(height for _, width, height in natural)
        if max_w is not None:
            kitty_w = min(kitty_w, max_w)
        if max_h is not None:
            kitty_h = min(kitty_h, max_h)
        spans, kitty_w = _shrink_axis(
            [width for _, width, height in natural], kitty_w)
        children = []
        for (child, _, _), span in zip(natural, spans):
            made, _, _ = _fit_node(child, table, span, kitty_h)
            children.append(made)
    else:
        kitty_h = sum(height for _, width, height in natural)
        kitty_w = min(width for _, width, height in natural)
        if max_w is not None:
            kitty_w = min(kitty_w, max_w)
        if max_h is not None:
            kitty_h = min(kitty_h, max_h)
        spans, kitty_h = _shrink_axis(
            [height for _, width, height in natural], kitty_h)
        children = []
        for (child, _, _), span in zip(natural, spans):
            made, _, _ = _fit_node(child, table, kitty_w, span)
            children.append(made)
    made = type(node)(bool(node.horizontal), kitty_w, kitty_h, 0, 0, children)
    return made, kitty_w, kitty_h


def _layout_fits(node):
    if not node.children:
        return node.width > 0 and node.height > 0 and node.x >= 0 and node.y >= 0
    if any(not _layout_fits(child) for child in node.children):
        return False
    if node.horizontal:
        if any(child.height != node.height for child in node.children):
            return False
        span = sum(child.width + 1 for child in node.children) - 1
        return span == node.width
    if any(child.width != node.width for child in node.children):
        return False
    span = sum(child.height + 1 for child in node.children) - 1
    return span == node.height


def assign_tmux_sizes(node, sizes):
    """Fit Kilix cell sizes into a tmux layout tree.

    ``sizes`` maps a pane id (``%n`` or the number tmux stores) to
    ``(width, height)`` in cells. Those cells already fill the Kilix
    window; the border between them is pixels. tmux takes one cell for
    that border, so the last child on the split axis becomes smaller
    and the Kilix pane keeps a spare row or column.
    """
    if node is None:
        raise NativeError("layout is missing")
    fitted, _, _ = _fit_node(node, _size_table(sizes), None, None)
    placed = _with_origin(fitted, 0, 0)
    if not _layout_fits(placed):
        raise NativeError("fitted layout does not match tmux border rules")
    return placed


def _suffix_prefix(data, marker):
    longest = 0
    limit = min(len(data), len(marker) - 1)
    for size in range(1, limit + 1):
        if marker.startswith(data[-size:]):
            longest = size
    return longest


def scan_native(data):
    """Split relay input into program bytes and native commands.

    Returns ``(commands, forward, hold)``. A command is ``(kind, payload)``:
    ``P`` splits (``h``, ``v``, or ``a``) and ``X`` kills the pane. A
    trailing partial introducer stays in ``hold`` for the next read.
    """
    if not isinstance(data, (bytes, bytearray)):
        raise NativeError("relay input must be bytes")
    commands = []
    forward = bytearray()
    view = bytes(data)
    while view:
        start = view.find(_NATIVE_MARK)
        if start < 0:
            hold = _suffix_prefix(view, _NATIVE_MARK)
            if hold:
                forward += view[:-hold]
                view = view[-hold:]
            else:
                forward += view
                view = b""
            break
        forward += view[:start]
        rest = view[start + len(_NATIVE_MARK):]
        end = rest.find(b"\x1b\\")
        if end < 0:
            view = view[start:]
            break
        mapped = _NATIVE_ACTIONS.get(rest[:end])
        view = rest[end + 2:]
        if mapped is not None:
            commands.append(mapped)
    return commands, bytes(forward), view


def pane_snapshot(client, pane):
    if not _PANE.fullmatch(pane):
        raise NativeError("pane must be a %id")
    screen = b"\n".join(_tmux_text(client, f"capture-pane -e -p -t {pane} -S -200"))
    info = _tmux_text(
        client,
        "display-message -p -t "
        f"{pane} '#{{cursor_x}} #{{cursor_y}} #{{pane_width}} #{{pane_height}}'",
    )
    text = b" ".join(info).decode("ascii", "replace").split()
    if len(text) < 4 or not all(part.isdigit() for part in text[:4]):
        raise NativeError(f"unexpected cursor report: {text}")
    cursor_x, cursor_y, width, height = (int(part) for part in text[:4])
    header = struct.pack("!HHHH", width, height, cursor_x, cursor_y)
    return header + screen


def encode_snapshot_cursor(payload):
    if len(payload) < 8:
        raise NativeError("snapshot is short")
    width, height, cursor_x, cursor_y = struct.unpack("!HHHH", payload[:8])
    screen = payload[8:]
    row = cursor_y + 1
    col = cursor_x + 1
    placed = b"\x1b[H\x1b[2J" + screen + f"\x1b[{row};{col}H".encode("ascii")
    return width, height, placed


class RelayLink:
    def __init__(self, sock, window, pane):
        self.sock = sock
        self.window = window
        self.pane = pane
        self.reader = FrameReader()
        self.queue = []
        self.current = b""
        self.offset = 0
        self.paused = False
        self.need_snapshot = False

    def enqueue(self, frame):
        self.queue.append(frame)

    def queued_bytes(self):
        return len(self.current) - self.offset + sum(len(item) for item in self.queue)

    def pop_current(self):
        if not self.current:
            if not self.queue:
                return False
            self.current = self.queue.pop(0)
            self.offset = 0
        return True


class Bridge:
    """Control client plus one local socket the relays speak."""

    def __init__(self, control, client, tmux_socket, listen, *, launch, pause_after):
        self.control = control
        self.client = client
        self.tmux_socket = tmux_socket
        self.listen_path = listen
        self.launch = launch
        self.pause_after = pause_after
        self.windows = {}
        self.by_pane = {}
        self.links = []
        self._stop = False

    def load_tree(self):
        self.windows.clear()
        for window, name, count in list_windows(self.client):
            self._remember_window(window, name, count)

    def _remember_window(self, window, name, count):
        panes = list_panes(self.client, window)
        if len(panes) != count:
            raise NativeError(f"window {window} pane list does not match")
        tree = read_layout(self.control, self.client, window)
        self.windows[window] = {
            "name": name,
            "panes": [pane for pane, _, _ in panes],
            "tree": tree,
            "kitty_windows": {},
            "reported": {pane: (width, height) for pane, width, height in panes},
            "suppress": [],
        }
        for pane, _, _ in panes:
            self.client.unsubscribe(pane)

    def serve(self):
        directory = os.path.dirname(self.listen_path)
        if directory:
            os.makedirs(directory, mode=0o700, exist_ok=True)
        if os.path.exists(self.listen_path) or os.path.islink(self.listen_path):
            self._replace_stale_socket()
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(self.listen_path)
        os.chmod(self.listen_path, 0o600)
        server.listen(8)
        server.setblocking(False)
        signal.signal(signal.SIGTERM, self._request_stop)
        signal.signal(signal.SIGINT, self._request_stop)
        try:
            self._launch_existing()
            print(f"kilix mux --native: {self.client.session}", flush=True)
            self._loop(server)
        finally:
            server.close()
            for link in list(self.links):
                self._close_link(link)
            try:
                os.unlink(self.listen_path)
            except OSError:
                pass
            self.client.close()

    def _replace_stale_socket(self):
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            probe.settimeout(0.2)
            probe.connect(self.listen_path)
        except (ConnectionRefusedError, FileNotFoundError, OSError):
            try:
                os.unlink(self.listen_path)
            except OSError:
                pass
        else:
            raise NativeError(f"native bridge already listening on {self.listen_path}")
        finally:
            probe.close()

    def _launch_existing(self):
        if not self.launch:
            return
        for window, info in self.windows.items():
            self._launch_window(window, info)

    def _launch_window(self, window, info):
        kitty_windows = info["kitty_windows"]
        tree = info["tree"]

        def representative(node):
            panes = ["%" + str(leaf.pane) for leaf in self.control.layout_panes(node)]
            return next((pane for pane in panes if pane in kitty_windows), panes[0])

        def launch(pane, anchor=None, location=None):
            kitty_windows[pane] = self._launch_pane(
                window, pane, info["name"], only=len(info["panes"]) == 1,
                anchor=kitty_windows[anchor] if anchor else None, location=location)

        def split(node):
            if not node.children:
                return
            panes = [representative(child) for child in node.children]
            present = next(i for i, pane in enumerate(panes) if pane in kitty_windows)
            location = "vsplit" if node.horizontal else "hsplit"
            for i in range(present - 1, -1, -1):
                launch(panes[i], panes[i + 1], location + "-before")
            for i in range(present + 1, len(panes)):
                if panes[i] not in kitty_windows:
                    launch(panes[i], panes[i - 1], location)
            for child in node.children:
                split(child)

        if not any(pane in kitty_windows for pane in info["panes"]):
            launch(representative(tree))
        split(tree)

    def _launch_pane(self, window, pane, name, *, only, anchor, location):
        kitten = os.environ.get("KILIX_KITTEN") or shutil.which("kitten") or ""
        password = os.environ.get("KILIX_RC_PASSWORD_FILE", "")
        if not kitten or not os.environ.get("KITTY_LISTEN_ON"):
            raise NativeError("native mode needs a Kilix pane with remote control")
        title = name or window
        command = [kitten, "@"]
        if password:
            command += ["--password-file", password]
        if anchor is None:
            command += ["launch", "--type=tab", "--cwd=current", "--self",
                        "--tab-title", f"native:{title}",
                        "--var", "kilix_native=1"]
        else:
            command += ["launch", "--type=window", "--match", f"window_id:{anchor}",
                        "--next-to", f"id:{anchor}", "--location", location,
                        "--cwd=current", "--var", "kilix_native=1"]
        module_root = os.environ.get("KILIX_TMUX_MODULE_ROOT", "")
        if module_root:
            command += ["--env", f"KILIX_TMUX_MODULE_ROOT={module_root}"]
        target = ["--window", window] if only else ["--pane", pane]
        command += ["--", sys.executable, "-B", str(Path(__file__).resolve()),
                    "relay", "--socket", self.listen_path, *target]
        result = subprocess.run(command, capture_output=True, text=True, timeout=15)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "could not open a tab").strip()
            raise NativeError(detail)
        window_id = result.stdout.strip()
        if not re.fullmatch(r"[1-9][0-9]*", window_id):
            raise NativeError("Kitty did not return the new window id")
        return window_id

    def _loop(self, server):
        control_fd = self.client._proc.stdout.fileno()
        while not self._stop:
            # command() stashes notifications that arrived with a reply.
            # Those bytes are already off the socket, so the fd will not
            # show readable again until something else happens.
            self._drain_control()
            if self._stop:
                break
            readable = [server, control_fd]
            writable = []
            for link in self.links:
                readable.append(link.sock)
                if link.current or link.queue:
                    writable.append(link.sock)
            try:
                ready_r, ready_w, _ = select.select(readable, writable, [], 0.05)
            except (OSError, ValueError):
                break
            if server in ready_r:
                self._accept(server)
            for link in list(self.links):
                if link.sock in ready_r:
                    self._read_link(link)
                if link.sock in ready_w:
                    self._write_link(link)
            self._resume_ready()
            self._drain_control()

    def _request_stop(self, signum, frame):
        self._stop = True

    def _drain_control(self):
        if self.client._proc.poll() is not None:
            self._stop = True
            return
        try:
            events = self.client.poll(0)
        except self.control.ControlModeError:
            self._stop = True
            return
        for event in events:
            self._on_event(event)

    def _on_event(self, event):
        output = self.control.Output
        paused = self.control.PanePaused
        added = self.control.WindowAdded
        closed = self.control.WindowClosed
        layout = self.control.LayoutChange
        if isinstance(event, output):
            self._forward_output(event.pane, event.data)
        elif isinstance(event, layout):
            self._on_layout(event)
        elif isinstance(event, paused):
            link = self.by_pane.get(event.pane)
            if link is not None:
                link.paused = True
                link.need_snapshot = True
                link.queue.clear()
        elif isinstance(event, added):
            self._window_added(event.window)
        elif isinstance(event, closed):
            self._window_closed(event.window)

    def _forward_output(self, pane, data):
        link = self.by_pane.get(pane)
        if link is None or link.paused:
            return
        view = data
        while view:
            part = view[:32768]
            view = view[32768:]
            link.enqueue(encode_frame(b"O", part))
        if link.queued_bytes() > _OUT_CAP:
            self._overflow(link)

    def _overflow(self, link):
        if link.current and link.offset < len(link.current):
            link.queue.clear()
        else:
            link.queue.clear()
            link.current = b""
            link.offset = 0
        link.paused = True
        link.need_snapshot = True
        try:
            self.client.pause(link.pane)
        except self.control.ControlModeError:
            pass

    def _resume_ready(self):
        for link in list(self.links):
            if not link.need_snapshot or link.queue or link.current:
                continue
            try:
                if link.paused:
                    self.client.resume(link.pane)
                frame = encode_frame(b"S", pane_snapshot(self.client, link.pane))
            except self.control.ControlModeError:
                continue
            link.paused = False
            link.need_snapshot = False
            link.enqueue(frame)
            self.client.subscribe(link.pane)

    def _window_added(self, window):
        if window in self.windows:
            return
        try:
            rows = [row for row in list_windows(self.client) if row[0] == window]
        except NativeError:
            return
        if not rows:
            return
        _, name, count = rows[0]
        try:
            self._remember_window(window, name, count)
        except NativeError:
            return
        if self.launch:
            self._launch_window(window, self.windows[window])

    def _window_closed(self, window):
        info = self.windows.pop(window, None)
        if info is None:
            return
        for pane in info["panes"]:
            link = self.by_pane.get(pane)
            if link is not None:
                self._close_link(link)

    def _on_layout(self, event):
        info = self.windows.get(event.window)
        if info is None:
            return
        mark = self._leaf_mark(event.tree)
        if mark in info["suppress"]:
            info["tree"] = event.tree
            return
        info["suppress"].clear()
        self._sync_panes(event.window, event.tree)
        for leaf in self.control.layout_panes(event.tree):
            if leaf.pane is None:
                continue
            link = self.by_pane.get(f"%{leaf.pane}")
            if link is None:
                continue
            link.enqueue(encode_frame(
                b"L", f"{leaf.width} {leaf.height}".encode("ascii")))

    def _sync_panes(self, window, tree):
        info = self.windows[window]
        leaves = list(self.control.layout_panes(tree))
        info["tree"] = tree
        if not leaves or any(leaf.pane is None for leaf in leaves):
            return
        new_ids = [f"%{leaf.pane}" for leaf in leaves]
        old_ids = list(info["panes"])
        info["panes"] = new_ids
        for pane in new_ids:
            if pane in old_ids:
                continue
            info["reported"].pop(pane, None)
            if self.by_pane.get(pane) is not None:
                continue
            try:
                self.client.unsubscribe(pane)
            except self.control.ControlModeError:
                pass
        for pane in old_ids:
            if pane in new_ids:
                continue
            info["reported"].pop(pane, None)
            info["kitty_windows"].pop(pane, None)
            link = self.by_pane.get(pane)
            if link is not None:
                self._close_link(link)
        if self.launch:
            self._launch_window(window, info)

    def _accept(self, server):
        try:
            sock, _ = server.accept()
        except OSError:
            return
        sock.setblocking(False)
        link = RelayLink(sock, "", "")
        self.links.append(link)

    def _read_link(self, link):
        try:
            data = link.sock.recv(65536)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            self._close_link(link)
            return
        if not data:
            self._close_link(link)
            return
        try:
            frames = link.reader.feed(data)
        except NativeError:
            self._close_link(link)
            return
        for kind, payload in frames:
            self._on_frame(link, kind, payload)

    def _on_frame(self, link, kind, payload):
        if kind == b"H":
            self._hello(link, payload)
        elif kind == b"K":
            if link.pane:
                try:
                    self.client.send_bytes(link.pane, payload)
                except self.control.ControlModeError:
                    pass
        elif kind == b"Z":
            self._resize(link, payload)
        elif kind == b"P":
            self._split(link, payload)
        elif kind == b"X":
            self._kill(link)
        elif kind == b"D":
            self._close_link(link)

    def _hello(self, link, payload):
        text = payload.decode("utf-8", "replace").strip()
        window = ""
        pane = ""
        if text.startswith("window="):
            window = text[len("window="):]
        elif text.startswith("pane="):
            pane = text[len("pane="):]
        else:
            self._reject(link, "hello must be window=@id or pane=%id")
            return
        if window:
            if not _WINDOW.fullmatch(window) or window not in self.windows:
                self._reject(link, f"unknown window {window}")
                return
            info = self.windows[window]
            if len(info["panes"]) != 1:
                self._reject(
                    link,
                    f"window {window} has {len(info['panes'])} panes; relay one pane")
                return
            pane = info["panes"][0]
            if self.by_pane.get(pane) is not None:
                self._reject(link, f"window {window} already has a relay")
                return
        elif not _PANE.fullmatch(pane):
            self._reject(link, "pane must be a %id")
            return
        else:
            window = self._window_of(pane)
            if window is None:
                self._reject(link, f"unknown pane {pane}")
                return
            if self.by_pane.get(pane) is not None:
                self._reject(link, f"pane {pane} already has a relay")
                return
        link.window = window
        link.pane = pane
        self.by_pane[pane] = link
        try:
            link.enqueue(encode_frame(b"S", pane_snapshot(self.client, pane)))
            self.client.subscribe(pane)
        except (NativeError, self.control.ControlModeError) as exc:
            self._reject(link, str(exc))

    def _window_of(self, pane):
        for window, info in self.windows.items():
            if pane in info["panes"]:
                return window
        return None

    def _resize(self, link, payload):
        if not link.window or not link.pane:
            return
        parts = payload.decode("ascii", "replace").split()
        if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
            return
        width, height = int(parts[0]), int(parts[1])
        if width < 1 or height < 1:
            return
        info = self.windows.get(link.window)
        if info is None:
            return
        info["reported"][link.pane] = (width, height)
        if len(info["panes"]) == 1:
            try:
                self.client.set_size(width, height, link.window)
            except self.control.ControlModeError:
                pass
            try:
                self.client.command(
                    f"resize-window -t {link.window} -x {width} -y {height}")
            except self.control.ControlModeError:
                return
            return
        self._apply_reported(link.window)

    def _apply_reported(self, window):
        info = self.windows.get(window)
        if info is None or info.get("tree") is None or len(info["panes"]) < 2:
            return
        sizes = {}
        for pane in info["panes"]:
            if pane not in info["reported"]:
                return
            sizes[pane] = info["reported"][pane]
        try:
            fitted = assign_tmux_sizes(info["tree"], sizes)
            self.client.apply_layout(window, fitted)
        except (NativeError, self.control.ControlModeError, self.control.LayoutError):
            return
        info["suppress"].append(self._leaf_mark(fitted))
        del info["suppress"][:-4]

    def _leaf_mark(self, tree):
        return tuple(
            (leaf.pane, leaf.width, leaf.height)
            for leaf in self.control.layout_panes(tree))

    def _split(self, link, payload):
        if not link.pane:
            return
        direction = payload.strip()
        if direction not in (b"h", b"v", b"a"):
            return
        command = f"split-window -t {link.pane}"
        if direction == b"h":
            command += " -h"
        elif direction == b"v":
            command += " -v"
        try:
            self.client.command(command)
        except self.control.ControlModeError:
            pass

    def _kill(self, link):
        if not link.pane:
            return
        try:
            self.client.command(f"kill-pane -t {link.pane}")
        except self.control.ControlModeError:
            pass

    def _reject(self, link, message):
        try:
            link.sock.setblocking(True)
            link.sock.sendall(encode_frame(b"E", message.encode("utf-8")))
        except OSError:
            pass
        self._close_link(link)

    def _write_link(self, link):
        while link.pop_current():
            try:
                sent = link.sock.send(link.current[link.offset:])
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                self._close_link(link)
                return
            if sent <= 0:
                self._close_link(link)
                return
            link.offset += sent
            if link.offset >= len(link.current):
                link.current = b""
                link.offset = 0
            else:
                return

    def _close_link(self, link):
        if link in self.links:
            self.links.remove(link)
        if link.pane and self.by_pane.get(link.pane) is link:
            self.by_pane.pop(link.pane, None)
            try:
                self.client.unsubscribe(link.pane)
            except self.control.ControlModeError:
                pass
        try:
            link.sock.close()
        except OSError:
            pass


def open_session(name, tmux_socket, config, listen, *, launch, pause_after):
    if not os.path.isabs(tmux_socket):
        raise NativeError("socket must be an absolute path")
    if not os.path.isabs(config):
        raise NativeError("config must be an absolute path")
    session = session_name(name)
    if not listen:
        listen = os.path.join(os.path.dirname(tmux_socket), f"native-{name}.sock")
    if not os.path.isabs(listen):
        raise NativeError("listen socket must be an absolute path")
    ensure_session(tmux_socket, config, session)
    control = load_control_mode()
    client = control.ControlClient(tmux_socket, session, pause_after=pause_after)
    try:
        bridge = Bridge(control, client, tmux_socket, listen, launch=launch,
                        pause_after=pause_after)
        bridge.load_tree()
    except Exception:
        client.close()
        raise
    bridge.serve()
    return 0


def _winsize(fd):
    import fcntl
    import termios
    raw = fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\0" * 8)
    rows, cols, _, _ = struct.unpack("HHHH", raw)
    return cols, rows


def run_relay(sock_path, *, window="", pane="", stdin=None, stdout=None):
    """Copy one tmux pane to this process's terminal."""
    source = stdin if stdin is not None else sys.stdin
    sink = stdout if stdout is not None else sys.stdout
    in_fd = source.fileno()
    out = sink.buffer if hasattr(sink, "buffer") else sink
    if source.isatty():
        import tty
        tty.setraw(in_fd)
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    connection.connect(sock_path)
    if window:
        hello = f"window={window}".encode("ascii")
    elif pane:
        hello = f"pane={pane}".encode("ascii")
    else:
        raise NativeError("relay needs a window or a pane")
    connection.sendall(encode_frame(b"H", hello))
    if source.isatty():
        cols, rows = _winsize(in_fd)
        if cols > 0 and rows > 0:
            connection.sendall(encode_frame(b"Z", f"{cols} {rows}".encode("ascii")))
    reader = FrameReader()
    tap = OutputTap()
    gate = ReplyGate()
    resized = []
    held = b""

    def on_resize(signum, frame):
        resized.append(True)

    if source.isatty():
        signal.signal(signal.SIGWINCH, on_resize)
    try:
        while True:
            now = time.monotonic()
            pending = gate.expire(now)
            if pending:
                connection.sendall(encode_frame(b"K", pending))
            watch = [connection, in_fd]
            try:
                ready, _, _ = select.select(watch, [], [], 0.05)
            except (OSError, ValueError):
                break
            if resized:
                resized.clear()
                cols, rows = _winsize(in_fd)
                connection.sendall(encode_frame(b"Z", f"{cols} {rows}".encode("ascii")))
            if connection in ready:
                try:
                    data = connection.recv(65536)
                except (BlockingIOError, InterruptedError):
                    data = b""
                if not data and connection in ready:
                    break
                for kind, payload in reader.feed(data):
                    if kind == b"E":
                        sys.stderr.write(payload.decode("utf-8", "replace") + "\n")
                        return 1
                    if kind == b"L":
                        # Another client changed the layout. Show tmux's
                        # smaller size instead of pushing Kilix's cells back.
                        continue
                    if kind not in (b"S", b"O"):
                        continue
                    body = payload
                    if kind == b"S":
                        _, _, placed = encode_snapshot_cursor(payload)
                        body = placed
                    clean, queries = tap.feed(body)
                    if clean:
                        out.write(clean)
                        out.flush()
                    for query in queries:
                        gate.expect(query, time.monotonic())
            if in_fd in ready:
                try:
                    keys = os.read(in_fd, 4096)
                except OSError:
                    break
                if not keys:
                    break
                commands, keys, held = scan_native(held + keys)
                for kind, payload in commands:
                    connection.sendall(encode_frame(kind, payload))
                forward = gate.feed(keys, time.monotonic())
                if forward:
                    connection.sendall(encode_frame(b"K", forward))
    finally:
        try:
            connection.sendall(encode_frame(b"D", b""))
        except OSError:
            pass
        connection.close()
    return 0


def parser():
    root = argparse.ArgumentParser(prog="kilix mux --native")
    commands = root.add_subparsers(dest="command", required=True)
    opened = commands.add_parser("open", help="attach a session as native tabs")
    opened.add_argument("--name", required=True)
    opened.add_argument("--socket", required=True)
    opened.add_argument("--config", required=True)
    opened.add_argument("--listen", default="")
    opened.add_argument("--no-launch", action="store_true")
    opened.add_argument("--pause-after", type=int, default=3)
    relay = commands.add_parser("relay", help="paint one window in this terminal")
    relay.add_argument("--socket", required=True)
    target = relay.add_mutually_exclusive_group(required=True)
    target.add_argument("--window")
    target.add_argument("--pane")
    return root


def main(argv):
    args = parser().parse_args(argv)
    try:
        if args.command == "open":
            return open_session(
                args.name, args.socket, args.config, args.listen,
                launch=not args.no_launch, pause_after=args.pause_after)
        return run_relay(args.socket, window=args.window or "", pane=args.pane or "")
    except NativeError as exc:
        print(f"kilix mux --native: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        name = type(exc).__name__
        if name in ("ControlModeError", "ProtocolError", "LayoutError"):
            print(f"kilix mux --native: {exc}", file=sys.stderr)
            return 1
        raise


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
