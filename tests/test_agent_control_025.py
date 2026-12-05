"""Failure cases for Grok, tmux, log confirmation, queue, dialog and status.

Each case asserts the behavior that baseline delivery does not have. Recorded
screens and fixture logs stand in for live agents.
"""
import contextlib
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "config"))
import agent_control as control
import agent_delivery as delivery
from test_agent_control import TARGET_BROKER, FakeClient
from test_agent_delivery import ClaudeTerminal, Clock, claude_screen

GHOST = "\x1b[3;38:2:88:88:88m"
SESSION = "sess0123456789ab"


def grok_screen(value=None, *, busy=False, ghost=False, history=""):
    if ghost:
        body = GHOST + (value or "accept this suggestion") + "\x1b[23m"
    elif value is None:
        body = " "
    else:
        body = " " + value
    spinner = "[stop] working\n" if busy else "\n"
    return (history + "\n" + spinner + "╭──\n❯" + body +
            "\n╰ Grok example · agent\nTab/→:accept suggestion\n")


def proc_stat(pid, ppid, ticks):
    # Field 22 of /proc/pid/stat is starttime, index 19 after the comm ") ".
    return f"{pid} (agent) S {ppid} 0 0 0 -1 0 0 0 0 0 0 0 0 20 0 1 0 0 {ticks}\n"


class GrokTerminal(ClaudeTerminal):
    """A Grok composer that keeps its ghost after a paste."""

    def __init__(self):
        super().__init__()
        self.panes[1]["foreground_processes"][0]["cmdline"] = ["/usr/bin/grok"]
        self.current = grok_screen(ghost=True)

    def run(self, args, payload=None):
        self.calls.append((args, payload))
        if args[0] == "get-text":
            self.reads += 1
            return self.current
        if args[0] == "send-text" and payload not in (b"\r", b"\t"):
            self.wire = payload.decode()
        return ""


class ScreenClient(FakeClient):
    def __init__(self, screens, program="/bin/claude"):
        super().__init__()
        self.command = ["kitten", "@", "--to", "unix:@private-delivery-test"]
        self.screens = list(screens)
        self.panes[1]["foreground_processes"][0]["cmdline"] = [program]

    def run(self, args, payload=None):
        self.calls.append((args, payload))
        if args and args[0] == "get-text":
            if not self.screens:
                return ""
            return self.screens.pop(0)
        return ""

    @property
    def inputs(self):
        return [payload for _, payload in self.calls if payload is not None]


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / "home"
        self.proc = self.root / "proc"
        self.home.mkdir()
        self.proc.mkdir()
        self.env = mock.patch.dict(os.environ, {
            "XDG_STATE_HOME": str(self.root / "state"),
            "KILIX_LOG_HOME": str(self.home),
            "KILIX_PROC_ROOT": str(self.proc),
            "CODEX_HOME": str(self.home / ".codex"),
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.clock = Clock()
        for name in ("monotonic", "sleep"):
            patch = mock.patch.object(delivery.time, name, getattr(self.clock, name))
            patch.start()
            self.addCleanup(patch.stop)

    def deliver(self, client, **kwargs):
        text = kwargs.pop("text", "Read the note.")
        message_id = kwargs.pop("message_id", "task-1")
        mode = kwargs.pop("mode", "steer")
        argv = ["deliver", "2", "--expect-broker", TARGET_BROKER, "--message-id", message_id,
                "--text", text, "--timeout", "1", "--mode", mode]
        return delivery.deliver(client, control.parser().parse_args(argv))

    def plant_claude(self, text, *, project="resolved-cwd", session=SESSION, pid=123):
        session_dir = self.home / ".claude" / "sessions"
        session_dir.mkdir(parents=True, exist_ok=True)
        (session_dir / f"{pid}.json").write_text(json.dumps({
            "pid": pid, "sessionId": session,
            "permissionMode": "bypassPermissions",
        }))
        project_dir = self.home / ".claude" / "projects" / project
        project_dir.mkdir(parents=True, exist_ok=True)
        path = project_dir / f"{session}.jsonl"
        path.write_text(json.dumps({
            "type": "assistant", "permissionMode": "bypassPermissions",
            "message": {"model": "example-model", "content": []},
        }) + "\n" + json.dumps({
            "type": "user",
            "message": {"role": "user", "content": [{"type": "text", "text": text}]},
        }) + "\n")
        return path

    def test_ghost_enter_is_uncertain_and_does_not_submit(self):
        client = GrokTerminal()
        wire = b"[kilix-message:task-1] Read the note."
        result = self.deliver(client)
        self.assertEqual(result["status"], "uncertain")
        self.assertIn(wire, client.inputs)
        self.assertNotIn(b"\r", client.inputs)
        self.assertNotIn(b"\t", client.inputs)
        again = self.deliver(client)
        self.assertEqual(again["status"], "uncertain")
        self.assertIn("unresolved", again["error"])
        self.assertEqual(client.inputs, [wire])

    def test_grok_defer_sends_nothing(self):
        client = GrokTerminal()
        result = self.deliver(client, mode="defer")
        self.assertEqual(result["status"], "blocked")
        self.assertIn("Tab", result["error"])
        self.assertEqual(client.inputs, [])

    def test_ghost_text_is_not_typed(self):
        ghost = delivery.composer(grok_screen(ghost=True), "grok")
        self.assertTrue(ghost["empty"])
        self.assertTrue(ghost["ghost"])
        self.assertIsNone(ghost["wire_text"])
        self.assertEqual(delivery.typed_text(ghost), "")
        self.assertTrue(delivery.composer(grok_screen(busy=True), "grok")["busy"])
        faint = delivery.composer(claude_screen("\x1b[2mfinish the rename\x1b[22m"), "claude")
        self.assertFalse(faint["empty"])
        self.assertIsNone(faint["wire_text"])
        self.assertEqual(delivery.typed_text(faint), "")

    def test_paste_collapse_confirms_from_the_log_only(self):
        marker = "[kilix-message:task-1] Read the note."
        self.plant_claude(marker, project="resolved-cwd")
        (self.home / ".claude" / "projects" / "symlink-cwd").mkdir(parents=True)
        client = ClaudeTerminal()

        def collapse(terminal):
            terminal.current = claude_screen("[Pasted text #1]", footer=terminal.footer)

        def hide_marker(terminal):
            terminal.history = "turn continues"
            terminal.current = claude_screen(history=terminal.history, footer=terminal.footer)

        client.on_paste = collapse
        client.on_submit = hide_marker
        result = self.deliver(client)
        self.assertEqual(result["status"], "confirmed")
        self.assertEqual(result["evidence_level"], "log")
        self.assertTrue(result["delivery_verified"])
        self.assertEqual(client.inputs, [marker.encode(), b"\r"])
        self.assertNotIn(marker, client.current)

    def test_paste_collapse_without_a_log_is_uncertain_and_not_resent(self):
        client = ClaudeTerminal()
        client.on_paste = lambda terminal: setattr(
            terminal, "current", claude_screen("[Pasted text #1]", footer=terminal.footer))
        client.on_submit = lambda terminal: setattr(
            terminal, "current", claude_screen(history="turn continues", footer=terminal.footer))
        result = self.deliver(client)
        self.assertEqual(result["status"], "uncertain")
        self.assertEqual(client.inputs, [b"[kilix-message:task-1] Read the note.", b"\r"])
        again = self.deliver(client)
        self.assertEqual(again["status"], "uncertain")
        self.assertIn("unresolved", again["error"])
        self.assertEqual(len(client.inputs), 2)
        self.plant_claude("[kilix-message:task-1] Read the note.")
        upgraded = self.deliver(client)
        self.assertEqual(upgraded["status"], "confirmed")
        self.assertTrue(upgraded["duplicate"] or upgraded["evidence_level"] == "log")
        self.assertEqual(len(client.inputs), 2)

    def test_preexisting_paste_token_is_not_ours(self):
        client = ClaudeTerminal()
        client.current = claude_screen("[Pasted text #1]")
        result = self.deliver(client)
        self.assertEqual(result["status"], "blocked")
        self.assertIn("already visible without a receipt", result["error"])
        self.assertEqual(client.inputs, [])

    def test_busy_claude_queue_is_not_delivery(self):
        footer = "  ⏵⏵ bypass permissions on (shift+tab to cycle) · esc to interrupt"
        client = ClaudeTerminal(footer=footer)
        client.current = claude_screen(footer=footer)

        def queued(terminal):
            terminal.history = "Press up to edit queued messages\n❯ " + terminal.wire
            terminal.current = claude_screen(history=terminal.history, footer=footer)

        client.on_submit = queued
        result = self.deliver(client)
        # The marker is in history, so the visible phrase is not a queue.
        self.assertEqual(result["status"], "submitted")
        self.assertEqual(result["evidence_level"], "screen")
        self.assertTrue(result["delivery_verified"])
        output, errors = io.StringIO(), io.StringIO()
        with mock.patch.object(control, "Client", return_value=client), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = control.main(["deliver", "2", "--expect-broker", TARGET_BROKER,
                                 "--message-id", "task-1", "--text", "Read the note.",
                                 "--timeout", "1"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output.getvalue())["status"], "submitted")

    def test_transcript_under_another_projects_dir_confirms(self):
        import agent_log
        marker = "[kilix-message:other-1] Read the note."
        self.plant_claude("unrelated", project="symlink-cwd", session="other0123456789")
        self.plant_claude(marker, project="resolved-cwd", session=SESSION)
        self.assertTrue(agent_log.confirms("claude", 123, marker))
        self.assertFalse(agent_log.confirms("claude", 123, "missing marker"))
        paths = agent_log.claude_transcripts(SESSION)
        self.assertEqual(len(paths), 1)
        self.assertIn("resolved-cwd", str(paths[0]))

    def test_api_error_stays_idle_and_watch_is_quiet(self):
        import agent_status
        idle = agent_status.observe(claude_screen(), "claude")
        self.assertEqual(idle["state"], "idle")
        self.assertIsNone(idle["error"])
        busy = agent_status.observe(
            claude_screen(footer="  ⏵⏵ bypass permissions on (shift+tab to cycle) · esc to interrupt"),
            "claude")
        self.assertEqual(busy["state"], "busy")
        self.assertIsNone(agent_status.watch_event(busy, idle))
        errored = agent_status.observe(
            claude_screen() + "API Error: Can't reach the API server\n", "claude")
        self.assertEqual(errored["state"], "idle")
        self.assertEqual(errored["error"], "API Error: Can't reach the API server")
        self.assertIsNotNone(agent_status.watch_event(idle, errored))
        self.assertIsNotNone(agent_status.watch_event(None, idle))
        self.plant_claude("hello")
        client = ScreenClient([claude_screen() + "API Error: Can't reach the API server\n"])
        args = control.parser().parse_args(["status", "2", "--expect-broker", TARGET_BROKER])
        snapshot = agent_status.collect_status(client, args)
        self.assertEqual(snapshot["state"], "idle")
        self.assertEqual(snapshot["error"], "API Error: Can't reach the API server")
        self.assertEqual(snapshot["model"], "example-model")
        self.assertEqual(snapshot["permission_mode"], "bypassPermissions")
        output = io.StringIO()
        with mock.patch.object(control, "Client", return_value=client), \
                contextlib.redirect_stdout(output):
            client.screens.append(claude_screen() + "API Error: Can't reach the API server\n")
            self.assertEqual(control.main(
                ["status", "2", "--expect-broker", TARGET_BROKER]), 0)
        reported = json.loads(output.getvalue())
        self.assertEqual(reported["state"], "idle")
        self.assertEqual(reported["error"], "API Error: Can't reach the API server")

    def test_dialog_option_key_and_stray_clear(self):
        import agent_status
        dialog = "1. Keep the change\n2. Stop here\nEnter to select\n" + claude_screen()

        def answer(screens, message_id):
            argv = ["answer", "2", "--expect-broker", TARGET_BROKER,
                    "--message-id", message_id, "--option", "1", "--timeout", "1"]
            client = ScreenClient(screens)
            result = agent_status.answer_dialog(client, control.parser().parse_args(argv))
            return client, result

        client, result = answer([dialog, claude_screen()], "dialog-open")
        self.assertEqual(result["status"], "answered")
        self.assertEqual(client.inputs, [b"1"])
        self.assertNotIn(b"\r", client.inputs)

        stuck = ScreenClient([dialog, dialog, dialog])
        args = control.parser().parse_args([
            "answer", "2", "--expect-broker", TARGET_BROKER,
            "--message-id", "dialog-stuck", "--option", "1", "--timeout", "1"])
        with self.assertRaisesRegex(control.ControlError, "not repeated"):
            agent_status.answer_dialog(stuck, args)
        with self.assertRaisesRegex(control.ControlError, "not repeated"):
            agent_status.answer_dialog(stuck, args)
        self.assertEqual(stuck.inputs, [b"1"])

        stray, cleared = answer([claude_screen("1"), claude_screen()], "dialog-stray")
        self.assertEqual(cleared["status"], "cleared")
        self.assertEqual(stray.inputs, [b"\x15"])
        self.assertNotIn(b"1", stray.inputs)

    def test_tmux_delivery_is_at_most_once(self):
        import agent_tmux
        calls = []
        phase = {"value": "empty"}
        wire = {"value": None}

        def run(args):
            calls.append(list(args))
            if args[0] == "list-panes":
                return "123\tclaude\t0\t120\t/tmp/work\n"
            if args[0] == "capture-pane":
                self.assertEqual(args, ["capture-pane", "-t", "=agent025:", "-p", "-J", "-e"])
                if phase["value"] == "empty":
                    return claude_screen()
                if phase["value"] == "pasted":
                    return claude_screen(wire["value"])
                return claude_screen(history="❯ " + wire["value"])
            if args[0] == "send-keys" and "-l" in args:
                self.assertEqual(args[:5], ["send-keys", "-t", "=agent025:", "-l", "--"])
                wire["value"] = args[-1]
                phase["value"] = "pasted"
                return ""
            if args[-1] == "Enter":
                self.assertEqual(args, ["send-keys", "-t", "=agent025:", "--", "Enter"])
                phase["value"] = "sent"
                return ""
            raise AssertionError(args)

        client = agent_tmux.TmuxClient("agent025", run=run)
        argv = ["deliver", "--tmux", "agent025", "--message-id", "task-1",
                "--text", "Read the note.", "--timeout", "1"]
        parsed = control.parser().parse_args(argv)
        parsed.pane = client.pane_id
        parsed.expect_broker = client.broker
        result = delivery.deliver(client, parsed)
        self.assertEqual(result["status"], "submitted")
        sent = [item for item in calls if item[0] == "send-keys"]
        self.assertEqual(len(sent), 2)
        again = delivery.deliver(client, parsed)
        self.assertTrue(again["duplicate"])
        self.assertEqual([item for item in calls if item[0] == "send-keys"], sent)
        dead = agent_tmux.TmuxClient("dead025", run=lambda args: "9\tclaude\t1\t80\t/tmp\n")
        snapshot = __import__("agent_status").collect_status(
            dead, control.parser().parse_args(
                ["status", "--tmux", "dead025", "--expect-broker", dead.broker]))
        self.assertEqual(snapshot["state"], "exited")

    def test_codex_rollout_matches_cwd_and_start_only(self):
        import agent_log
        pid = 123
        proc = self.proc / str(pid)
        proc.mkdir()
        (proc / "stat").write_text(proc_stat(pid, 1, 100))
        (proc / "cwd").symlink_to(self.root / "work")
        (self.root / "work").mkdir()
        (self.proc / "stat").write_text("btime 1700000000\n")
        started = agent_log.unix_start(pid)
        self.assertIsNotNone(started)
        home = self.home / ".codex"
        home.mkdir(parents=True)
        rollout = home / "sessions" / "rollout.jsonl"
        rollout.parent.mkdir()
        decoy = home / "sessions" / "decoy.jsonl"
        needle = "[kilix-message:codex-1] Read the note."
        rollout.write_text(json.dumps({
            "type": "response_item",
            "payload": {"role": "user", "content": [{"type": "input_text", "text": needle}]},
        }) + "\n")
        decoy.write_text(json.dumps({
            "type": "response_item",
            "payload": {"role": "user", "content": [{"type": "input_text", "text": needle}]},
        }) + "\n")
        database = home / "state_5.sqlite"
        connection = sqlite3.connect(database)
        connection.execute(
            "create table threads (rollout_path text, created_at real, cwd text, "
            "title text, first_user_message text, preview text)")
        connection.execute(
            "insert into threads values (?, ?, ?, ?, ?, ?)",
            (str(decoy), started, "/elsewhere", needle, needle, needle))
        connection.commit()
        self.assertFalse(agent_log.confirms("codex", pid, needle))
        connection.execute(
            "insert into threads values (?, ?, ?, ?, ?, ?)",
            (str(rollout), started + 1, str(self.root / "work"), "other title", "", ""))
        connection.execute(
            "insert into threads values (?, ?, ?, ?, ?, ?)",
            (str(decoy), started, str(self.root / "work"), needle, needle, needle))
        connection.commit()
        self.assertIsNone(agent_log.codex_rollout(str(self.root / "work"), started, database))
        connection.execute("delete from threads where rollout_path = ?", (str(decoy),))
        connection.commit()
        connection.close()
        self.assertTrue(agent_log.confirms("codex", pid, needle))

    def test_grok_log_comes_from_the_open_events_fd(self):
        import agent_log
        parent, child = 50, 51
        for pid, ppid in ((parent, 1), (child, parent)):
            directory = self.proc / str(pid)
            directory.mkdir()
            (directory / "stat").write_text(proc_stat(pid, ppid, 100))
        session = self.home / ".grok" / "sessions" / "encoded-cwd" / "0123456789abcdef"
        session.mkdir(parents=True)
        (session / "events.jsonl").write_text("")
        needle = "[kilix-message:grok-1] Read the note."
        (session / "updates.jsonl").write_text(json.dumps({
            "method": "session/update",
            "params": {"update": {"sessionUpdate": "agent_message_chunk",
                                  "content": {"text": needle}}},
        }) + "\n")
        fd_dir = self.proc / str(child) / "fd"
        fd_dir.mkdir()
        (fd_dir / "3").symlink_to(session / "events.jsonl")
        self.assertFalse(agent_log.confirms("grok", parent, needle))
        with (session / "updates.jsonl").open("a") as stream:
            stream.write(json.dumps({
                "method": "session/update",
                "params": {"update": {"sessionUpdate": "user_message_chunk",
                                      "content": {"text": needle}}},
            }) + "\n")
        self.assertTrue(agent_log.confirms("grok", parent, needle))

    def test_action_receipt_records_confirmed_and_queued(self):
        import agent_actions as actions
        request = {"schema": actions.SCHEMA, "operation_id": "task-1", "operation": "agent.deliver",
                   "source": {"pane_id": 1, "broker": "a" * 16},
                   "target": {"pane_id": 2, "broker": TARGET_BROKER},
                   "params": {"text": "Read the note."}, "timeout": 1, "dry_run": False}
        confirmed = actions.finish(request, {
            "status": "confirmed", "delivery_verified": True,
            "verification": "claude-screen-v1", "verified_at": 1.0, "evidence_level": "log"})
        self.assertTrue(confirmed["delivery_verified"])
        self.assertEqual(confirmed["evidence"]["level"], "log")
        actions.validate_record({"digest": "a" * 64, "phase": "final", "receipt": confirmed}, "task-1")
        queued = actions.finish(request, {
            "status": "queued", "delivery_verified": False,
            "verification": "claude-screen-v1", "verified_at": 2, "evidence_level": "queued"})
        self.assertEqual(queued["status"], "queued")
        self.assertFalse(queued["delivery_verified"])
        self.assertEqual(queued["evidence"]["level"], "queued")
        actions.validate_record({"digest": "b" * 64, "phase": "final", "receipt": queued}, "task-1")
        older = actions.finish(request, {
            "status": "submitted", "delivery_verified": True,
            "verification": "claude-screen-v1", "verified_at": 3})
        self.assertNotIn("level", older["evidence"])
        actions.validate_record({"digest": "c" * 64, "phase": "final", "receipt": older}, "task-1")
        broken = json.loads(json.dumps(confirmed))
        broken["evidence"].pop("level")
        with self.assertRaises(control.ControlError):
            actions.validate_record({"digest": "d" * 64, "phase": "final", "receipt": broken}, "task-1")

    def test_bordered_grok_box_is_empty_until_text_is_typed(self):
        def box(value):
            body = value.ljust(30)
            return ("╭" + "─" * 34 + "╮\n"
                    "│ ❯ " + body + "│\n"
                    "╰ Grok 4.7 · agent          ╯\n")

        empty = delivery.composer(box(""), "grok")
        self.assertTrue(empty["empty"])
        self.assertIsNone(empty["wire_text"])
        typed = delivery.composer(box("hello"), "grok")
        self.assertEqual(typed["wire_text"], "hello")
        self.assertFalse(typed["empty"])

    def test_grok_log_comes_from_the_open_session_sqlite(self):
        import agent_log
        parent, child = 60, 61
        for pid, ppid in ((parent, 1), (child, parent)):
            directory = self.proc / str(pid)
            directory.mkdir()
            (directory / "stat").write_text(proc_stat(pid, ppid, 200))
        session_id = "hostsess01234567"
        sqlite_dir = self.home / ".grok" / "agent-host" / "sessions" / session_id
        sqlite_dir.mkdir(parents=True)
        (sqlite_dir / "session.sqlite").write_bytes(b"")
        fd_dir = self.proc / str(child) / "fd"
        fd_dir.mkdir()
        (fd_dir / "4").symlink_to(sqlite_dir / "session.sqlite")
        history = self.home / ".grok" / "sessions" / "encoded-cwd" / "prompt_history.jsonl"
        history.parent.mkdir(parents=True)
        needle = "[kilix-message:grok-now] Read the note."
        other = "other0123456789"
        history.write_text(json.dumps({
            "prompt": needle, "session_id": other, "timestamp": 1, "is_bash": False,
        }) + "\n" + json.dumps({
            "prompt": "unrelated", "session_id": session_id, "timestamp": 2, "is_bash": False,
        }) + "\n")
        self.assertFalse(agent_log.confirms("grok", parent, needle))
        with history.open("a") as stream:
            stream.write(json.dumps({
                "prompt": needle, "session_id": session_id, "timestamp": 3, "is_bash": False,
            }) + "\n")
        self.assertTrue(agent_log.confirms("grok", parent, needle))

    def test_resource_exhausted_and_high_load_are_errors(self):
        import agent_status
        frame = "\n╭────────╮\n│ ❯       │\n╰ Grok 4.7 · agent ╯\n"
        idle = agent_status.observe(frame, "grok")
        self.assertEqual(idle["state"], "idle")
        self.assertIsNone(idle["error"])
        limited = agent_status.observe("Rate limited\n" + frame, "grok")
        self.assertEqual(limited["error"], "rate limit")
        high = agent_status.observe("High Load\n" + frame, "grok")
        exhausted = agent_status.observe(
            "Provider Error: [resource_exhausted] Error\n" + frame, "grok")
        self.assertEqual(high["state"], "idle")
        self.assertEqual(exhausted["state"], "idle")
        self.assertTrue(high["error"])
        self.assertTrue(exhausted["error"])
        self.assertIsNotNone(agent_status.watch_event(idle, high))
        self.assertIsNotNone(agent_status.watch_event(idle, exhausted))

    def test_stale_queue_phrase_does_not_finish_a_visible_draft(self):
        footer = "  ⏵⏵ bypass permissions on (shift+tab to cycle) · esc to interrupt"
        phrase = "Press up to edit queued messages"
        client = ClaudeTerminal(footer=footer)
        client.current = claude_screen(history=phrase, footer=footer)

        def keep_draft(terminal):
            terminal.current = claude_screen(terminal.wire, history=phrase, footer=footer)

        client.on_submit = keep_draft
        result = self.deliver(client)
        self.assertNotEqual(result["status"], "queued")
        self.assertIn(result["status"], ("uncertain", "pasting", "submitting"))
        self.assertEqual(client.inputs, [b"[kilix-message:task-1] Read the note.", b"\r"])
        again = self.deliver(client)
        self.assertNotEqual(again["status"], "queued")
        self.assertEqual(len(client.inputs), 2)

    def test_dialog_clear_on_retry_reports_cleared(self):
        import agent_status
        client = ScreenClient([claude_screen("1"), claude_screen("1"), claude_screen()])
        args = control.parser().parse_args([
            "answer", "2", "--expect-broker", TARGET_BROKER,
            "--message-id", "dialog-retry", "--option", "1", "--timeout", "1"])
        with self.assertRaisesRegex(control.ControlError, "remains"):
            agent_status.answer_dialog(client, args)
        self.assertEqual(client.inputs, [b"\x15"])
        result = agent_status.answer_dialog(client, args)
        self.assertEqual(result["status"], "cleared")
        self.assertEqual(client.inputs, [b"\x15"])

    def test_tmux_unique_prefix_does_not_type_the_longer_session(self):
        import subprocess
        import agent_tmux
        socket = "ac025r1"
        marker = "ONLY-PREFIX-R1"

        def tmux(*args):
            return subprocess.run(["tmux", "-L", socket, *args],
                                  capture_output=True, text=True, timeout=5)

        self.addCleanup(lambda: tmux("kill-server"))
        long_name = "ac025r1other"
        exact = "ac025r1exact"
        self.assertEqual(tmux("new-session", "-d", "-s", long_name).returncode, 0)
        self.assertEqual(tmux("new-session", "-d", "-s", exact).returncode, 0)

        def run(args):
            completed = tmux(*args)
            if completed.returncode != 0:
                detail = (completed.stderr or completed.stdout or "").strip()
                if any(token in detail.lower() for token in (
                        "no server", "can't find", "session not found", "no current")):
                    raise agent_tmux.TmuxGone("tmux session is gone")
                raise control.ControlError(detail[:200] or "tmux command failed")
            return completed.stdout

        client = agent_tmux.TmuxClient("ac025r1oth", run=run)
        try:
            client.input(client.pane_id, client.broker, marker.encode())
        except control.ControlError:
            pass
        longer = tmux("capture-pane", "-t", long_name, "-p")
        untouched = tmux("capture-pane", "-t", exact, "-p")
        self.assertNotIn(marker, longer.stdout)
        self.assertNotIn(marker, untouched.stdout)

    def test_r2_grok_border_trailing_blanks_are_not_typed(self):
        def box(value):
            body = value.ljust(30)
            # The saved frame has blanks after the right-hand border.
            return ("╭" + "─" * 34 + "╮\n"
                    "│ ❯ " + body + "│  \n"
                    "╰ Grok 4.7 · agent          ╯\n")

        empty = delivery.composer(box(""), "grok")
        self.assertTrue(empty["empty"])
        self.assertIsNone(empty["wire_text"])
        typed = delivery.composer(box("hello"), "grok")
        self.assertEqual(typed["wire_text"], "hello")
        self.assertFalse(typed["empty"])

    def test_r2_marker_in_history_is_submitted_not_queued(self):
        footer = "  ⏵⏵ bypass permissions on (shift+tab to cycle) · esc to interrupt"
        phrase = "Press up to edit queued messages"
        client = ClaudeTerminal(footer=footer)
        client.current = claude_screen(footer=footer)

        def landed(terminal):
            terminal.history = phrase + "\n❯ " + terminal.wire
            terminal.current = claude_screen(history=terminal.history, footer=footer)

        client.on_submit = landed
        result = self.deliver(client)
        self.assertEqual(result["status"], "submitted")
        self.assertEqual(result["evidence_level"], "screen")
        self.assertTrue(result["delivery_verified"])
        self.assertNotEqual(result["status"], "queued")
        self.assertEqual(client.inputs, [b"[kilix-message:task-1] Read the note.", b"\r"])

    def test_r2_marker_in_history_confirms_when_the_log_has_it(self):
        footer = "  ⏵⏵ bypass permissions on (shift+tab to cycle) · esc to interrupt"
        phrase = "Press up to edit queued messages"
        self.plant_claude("[kilix-message:task-1] Read the note.")
        client = ClaudeTerminal(footer=footer)
        client.current = claude_screen(footer=footer)

        def landed(terminal):
            terminal.history = phrase + "\n❯ " + terminal.wire
            terminal.current = claude_screen(history=terminal.history, footer=footer)

        client.on_submit = landed
        result = self.deliver(client)
        self.assertEqual(result["status"], "confirmed")
        self.assertEqual(result["evidence_level"], "log")
        self.assertTrue(result["delivery_verified"])
        self.assertEqual(client.inputs, [b"[kilix-message:task-1] Read the note.", b"\r"])

    def test_r2_queued_receipt_confirms_from_the_log_without_a_key(self):
        footer = "  ⏵⏵ bypass permissions on (shift+tab to cycle) · esc to interrupt"
        phrase = "Press up to edit queued messages"
        client = ClaudeTerminal(footer=footer)
        client.current = claude_screen(history=phrase, footer=footer)

        def hold(terminal):
            terminal.history = phrase
            terminal.current = claude_screen(history=terminal.history, footer=footer)

        client.on_submit = hold
        result = self.deliver(client)
        self.assertEqual(result["status"], "queued")
        self.assertEqual(client.inputs, [b"[kilix-message:task-1] Read the note.", b"\r"])
        again = self.deliver(client)
        self.assertEqual(again["status"], "queued")
        self.assertEqual(len(client.inputs), 2)
        self.plant_claude("[kilix-message:task-1] Read the note.")
        upgraded = self.deliver(client)
        self.assertEqual(upgraded["status"], "confirmed")
        self.assertEqual(upgraded["evidence_level"], "log")
        self.assertTrue(upgraded["delivery_verified"])
        self.assertEqual(len(client.inputs), 2)


if __name__ == "__main__":
    unittest.main()
