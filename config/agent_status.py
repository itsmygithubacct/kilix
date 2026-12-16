"""Agent status, quiet watch lines, and one-shot dialog answers.

A plain busy/idle flip is not a state change worth printing. A dialog is
answered with its option key. A digit that lands in the composer after the
dialog has already closed is a stray draft and is cleared, not submitted.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import re
import time

import agent_control as control
from agent_delivery import (MESSAGE_ID, ScreenError, composer, dialog_open, ledger,
                            plain_screen, typed_text)
from agent_skills import Conflict

SHELLS = {"bash", "sh", "zsh", "fish", "dash"}
API_ERROR = "API Error: Can't reach the API server"
OPTION = re.compile(r"[1-9][0-9]?\Z")
QUIET = {"busy", "idle"}


def _error_text(screen):
    if API_ERROR in screen:
        return API_ERROR
    if "resource_exhausted" in screen:
        return "resource_exhausted"
    lowered = screen.lower()
    if "high load" in lowered:
        return "high load"
    for marker in ("usage limit", "rate limit"):
        if marker in lowered:
            return marker
    return None


def _busy(screen, agent):
    plain = plain_screen(screen)
    if agent == "grok":
        lines = plain.splitlines()
        tops = [index for index, line in enumerate(lines) if "╭" in line]
        head = lines[:tops[-1]] if tops else lines[-8:]
        return any("[stop]" in line for line in head)
    return "esc to interrupt" in plain.lower()


def observe(screen, agent, *, command=None, alive=True, present=True, transcript=None):
    """One status snapshot. An API error on an idle composer stays idle and is reported."""
    if not present:
        state = "gone"
    else:
        program = Path(command).name if isinstance(command, str) and command else None
        if not alive or program in SHELLS:
            state = "exited"
        else:
            options = dialog_open(screen)
            if options:
                state = "dialog"
            elif _busy(screen, agent):
                state = "busy"
            else:
                state = "idle"
    error = None if not present else _error_text(plain_screen(screen))
    result = {"state": state, "error": error, "dialog": state == "dialog",
              "command": command if state in ("exited", "gone") else None}
    if agent == "claude" and isinstance(transcript, str):
        from agent_log import claude_facts
        model, permission = claude_facts(transcript)
        result["model"] = model
        result["permission_mode"] = permission
    return result


def notable(snapshot):
    state = snapshot.get("state")
    return (None if state in QUIET else state, snapshot.get("error"),
            bool(snapshot.get("dialog")), snapshot.get("model"),
            snapshot.get("permission_mode"))


def format_status(snapshot):
    parts = [snapshot.get("state") or "?"]
    if snapshot.get("error"):
        parts.append("error=" + snapshot["error"])
    if snapshot.get("dialog"):
        parts.append("dialog")
    if snapshot.get("model"):
        parts.append("model=" + snapshot["model"])
    if snapshot.get("permission_mode"):
        parts.append("mode=" + snapshot["permission_mode"])
    if snapshot.get("command") and snapshot.get("state") in ("exited", "gone"):
        parts.append(snapshot["command"])
    return " ".join(parts)


def watch_event(previous, current):
    """One line for a real change. None for a plain busy/idle flip."""
    if current is None:
        return None
    if previous is None:
        return format_status(current)
    if notable(previous) == notable(current):
        return None
    return format_status(current)


def _composer_typed(raw, agent):
    try:
        parsed = composer(raw, agent)
    except ScreenError:
        return None
    return typed_text(parsed)


def answer_dialog(client, args):
    """Send one option key while a numbered dialog is open, or clear a stray digit.

    The option key is not typed once the dialog has closed. A composer that
    then contains only that digit is a stray draft: Ctrl-U clears it once.
    """
    if not OPTION.fullmatch(args.option):
        raise control.ControlError("dialog option must be the option number")
    if not MESSAGE_ID.fullmatch(args.message_id):
        raise control.ControlError("message ID must be 1–64 ASCII letters, digits, dots, underscores or hyphens")
    if not control.BROKER.fullmatch(args.expect_broker):
        raise control.ControlError("invalid expected broker")
    digest = hashlib.sha256((str(args.pane) + "\0" + args.option).encode()).hexdigest()
    previous = getattr(client, "deadline", float("inf"))
    client.deadline = min(previous, time.monotonic() + args.timeout)

    def raw_screen():
        return client.run(["get-text", "--match",
                           f"env:KITTY_PTY_BROKER_SESSION={args.expect_broker}",
                           "--extent", "screen", "--ansi"])

    def agent_name():
        pane = client.resolve(args.pane, args.expect_broker, input_target=True)
        return control.describe(pane)["agent"] or "claude"

    def finish(status):
        return {"schema": control.SCHEMA, "message_id": args.message_id,
                "status": status, "duplicate": False,
                "evidence_level": "screen" if status in ("answered", "cleared") else "uncertain"}

    try:
        with ledger(client, args, kind="agent-dialog") as store:
            record = store.read()
            if record is not None:
                if (record.get("digest") != digest or record.get("message_id") != args.message_id
                        or record.get("option") != args.option):
                    raise control.ControlError("message ID already belongs to a different dialog answer")
                if record.get("phase") in ("answered", "cleared"):
                    return {**finish(record["phase"]), "duplicate": True}
            agent = agent_name()
            raw = raw_screen()
            options = dialog_open(raw)
            if record is not None and record.get("phase") == "intent":
                # The option key was already sent. Do not send it again.
                # A stray digit may be cleared once; a failed clear is not repeated.
                if record.get("clear_sent"):
                    if options or _composer_typed(raw, agent) == args.option:
                        raise control.ControlError("dialog answer is unresolved; no further key sent")
                    record["phase"] = "cleared"
                    store.write(record)
                    return finish("cleared")
                if not options and _composer_typed(raw, agent) == args.option:
                    record["clear_sent"] = True
                    store.write(record)
                    client.input(args.pane, args.expect_broker, b"\x15")
                    if _composer_typed(raw_screen(), agent) == args.option:
                        raise control.ControlError("stray dialog digit remains in the composer; no further key sent")
                    record["phase"] = "cleared"
                    store.write(record)
                    return finish("cleared")
                if options:
                    raise control.ControlError("dialog answer is unresolved; option key was not repeated")
                record["phase"] = "answered"
                store.write(record)
                return finish("answered")
            if options:
                if args.option not in options:
                    raise control.ControlError("that option is not on the open dialog; no key sent")
                record = {"digest": digest, "phase": "intent", "message_id": args.message_id,
                          "option": args.option}
                store.write(record)
                client.input(args.pane, args.expect_broker, args.option.encode())
                raw = raw_screen()
                if dialog_open(raw):
                    raise control.ControlError("dialog still open after its option key; key not repeated")
                if _composer_typed(raw, agent) == args.option:
                    record["clear_sent"] = True
                    store.write(record)
                    client.input(args.pane, args.expect_broker, b"\x15")
                    if _composer_typed(raw_screen(), agent) == args.option:
                        raise control.ControlError("stray dialog digit remains in the composer; no further key sent")
                    record["phase"] = "cleared"
                else:
                    record["phase"] = "answered"
                store.write(record)
                return finish(record["phase"])
            # Already closed: a digit in the composer is stray, never an answer to type.
            if _composer_typed(raw, agent) == args.option:
                record = {"digest": digest, "phase": "intent", "message_id": args.message_id,
                          "option": args.option, "clear_sent": True}
                store.write(record)
                client.input(args.pane, args.expect_broker, b"\x15")
                if _composer_typed(raw_screen(), agent) == args.option:
                    raise control.ControlError("stray dialog digit remains in the composer; no further key sent")
                record["phase"] = "cleared"
                store.write(record)
                return finish("cleared")
            return finish("closed")
    except Conflict as exc:
        raise control.ControlError(str(exc)) from exc
    finally:
        client.deadline = previous


def _failure_kind(exc):
    message = str(exc)
    try:
        from agent_tmux import TmuxGone
    except ImportError:
        TmuxGone = ()
    if isinstance(exc, TmuxGone) or "absent or ambiguous" in message or "session is gone" in message:
        return "gone"
    if "has exited" in message:
        return "exited"
    return None


def _claude_transcript(pid):
    """Text of this process's transcript, or None when it cannot be named."""
    try:
        from agent_log import _read_tail, claude_session_id, claude_transcripts
    except ImportError:
        return None
    try:
        session_id = claude_session_id(pid)
        paths = claude_transcripts(session_id) if session_id else []
        if not paths:
            return None
        return "\n".join(_read_tail(path).decode("utf-8", "replace") for path in paths[:8])
    except (OSError, ValueError, TypeError):
        return None


def collect_status(client, args):
    """One snapshot of a Kilix pane or a tmux target. Missing targets are gone."""
    try:
        pane = client.resolve(args.pane, args.expect_broker)
    except control.ControlError as exc:
        kind = _failure_kind(exc)
        if kind == "gone":
            return observe("", None, present=False)
        if kind == "exited":
            return observe("", None, alive=False)
        raise
    described = control.describe(pane)
    agent = described.get("agent")
    processes = described.get("foreground_processes") or []
    command = processes[0].get("program") if processes else None
    raw = client.run(["get-text", "--match",
                      f"env:KITTY_PTY_BROKER_SESSION={args.expect_broker}",
                      "--extent", "screen", "--ansi"])
    transcript = None
    if agent == "claude":
        pid = next((item.get("pid") for item in processes
                    if type(item.get("pid")) is int and item.get("pid") > 0), None)
        if pid is not None:
            transcript = _claude_transcript(pid)
    snapshot = observe(raw, agent, command=command, transcript=transcript)
    snapshot["agent"] = agent
    snapshot["pane_id"] = pane.get("id")
    return snapshot
