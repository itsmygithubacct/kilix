"""Tmux targets for the same at-most-once delivery ledger.

Literal text uses ``send-keys -l``. The submit key is ``send-keys Enter``.
The screen is ``capture-pane -p -J -e``. A target names one pane on a tmux
server; it is not a shell command.
"""
from __future__ import annotations

import hashlib
import re
import subprocess

import agent_control as control

TARGET = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:%@+-]{0,127}\Z")
PANE_FORMAT = "#{pane_pid}\t#{pane_current_command}\t#{pane_dead}\t#{pane_width}\t#{pane_current_path}"


class TmuxGone(control.ControlError):
    """The named session or pane is not there."""


def validate_target(value):
    if not isinstance(value, str) or not TARGET.fullmatch(value) or ".." in value:
        raise control.ControlError("tmux target must be one session or pane name")
    return value


def tmux_target(value):
    """Exact tmux session. A bare name is `=name:`.

    tmux 3.5 still prefix-matches `=name` with no colon, and `send-keys`
    does not accept that form. `=name:` matches the session and nothing
    that merely starts with it. A target that already has a colon keeps
    the rest (`=session:window.pane`). Pane and window ids are already exact.
    """
    name = validate_target(value)
    if name[0] in "%@":
        return name
    if ":" in name:
        return "=" + name
    return "=" + name + ":"


def broker_for(target):
    return hashlib.sha256(validate_target(target).encode()).hexdigest()


def pane_number(target):
    """Stable positive pane id that cannot collide with the caller id 1."""
    return 2 + int(hashlib.sha256(validate_target(target).encode()).hexdigest()[:6], 16) % 1_000_000


def default_run(args):
    try:
        completed = subprocess.run(["tmux", *args], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise control.ControlError("tmux did not answer") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        if any(token in detail.lower() for token in ("no server", "can't find", "session not found", "no current")):
            raise TmuxGone("tmux session is gone")
        raise control.ControlError(detail[:200] or "tmux command failed")
    return completed.stdout


class TmuxClient:
    """The delivery client surface, backed by one tmux pane."""

    def __init__(self, target, run=None):
        self.target = validate_target(target)
        self.broker = broker_for(self.target)
        self.pane_id = pane_number(self.target)
        self.caller = 1
        self.deadline = float("inf")
        self._run = run or default_run
        self.command = ["tmux", "--to", "tmux:" + self.target]
        self._info = None

    def inspect(self):
        text = self._run(["list-panes", "-t", tmux_target(self.target), "-F", PANE_FORMAT])
        rows = [line for line in text.splitlines() if line.strip()]
        if len(rows) != 1:
            raise control.ControlError("tmux target must identify exactly one pane")
        pid, command, dead, width, cwd = (rows[0].split("\t") + ["", "", "", "", ""])[:5]
        if dead == "1":
            raise control.ControlError("tmux pane has exited")
        if not pid.isdigit() or int(pid) <= 0:
            raise control.ControlError("tmux pane has no process")
        info = {"pid": int(pid), "command": command or "",
                "width": int(width) if width.isdigit() else 80, "cwd": cwd}
        self._info = info
        return info

    def pane(self):
        info = self.inspect()
        return {"id": self.pane_id, "tab_id": 1, "os_window_id": 1, "tab_title": "tmux",
                "title": info["command"], "cwd": info["cwd"], "layout": "tmux",
                "is_focused": True, "tab_focused": True, "os_window_focused": True,
                "env": {"KITTY_PTY_BROKER_SESSION": self.broker},
                "foreground_processes": [{"pid": info["pid"], "cmdline": [info["command"] or "tmux"]}],
                "lines": 24, "columns": info["width"], "neighbors": {}}

    def snapshot(self):
        pane = self.pane()
        caller = dict(pane)
        caller["id"] = self.caller
        caller["foreground_processes"] = [{"pid": 1, "cmdline": ["kilix"]}]
        return [caller, pane]

    def resolve(self, pane_id, expected=None, input_target=False):
        pane = self.pane()
        if expected is not None and (not control.BROKER.fullmatch(expected) or expected != self.broker):
            raise control.ControlError("pane/broker identity changed; no input or launch attempted")
        if pane_id != self.pane_id:
            raise control.ControlError("pane/broker identity changed; no input or launch attempted")
        if input_target and pane_id == self.caller:
            raise control.ControlError("refusing input into the controlling agent's own pane")
        return pane

    def run(self, args, payload=None):
        if args and args[0] == "get-text":
            return self._run(["capture-pane", "-t", tmux_target(self.target), "-p", "-J", "-e"])
        raise control.ControlError("unsupported tmux screen request")

    def input(self, pane_id, expected, payload):
        self.resolve(pane_id, expected, input_target=True)
        if not isinstance(payload, (bytes, bytearray)) or not 0 < len(payload) <= 1024:
            raise control.ControlError("input exceeds the existing 1024-byte authorization boundary")
        target = tmux_target(self.target)
        if payload == control.KEYS["enter"]:
            self._run(["send-keys", "-t", target, "--", "Enter"])
        elif payload == control.KEYS["tab"]:
            self._run(["send-keys", "-t", target, "--", "Tab"])
        elif payload == control.KEYS["escape"]:
            self._run(["send-keys", "-t", target, "--", "Escape"])
        elif payload == b"\x15":
            self._run(["send-keys", "-t", target, "--", "C-u"])
        else:
            self._run(["send-keys", "-t", target, "-l", "--", payload.decode("utf-8")])
