"""Read-only confirmation from an agent's own session log.

Screen evidence can show that a submit key was sent. These readers look for the
same text in the agent log and never launch an agent. A missing or ambiguous
log is not confirmation and is not a reason to send the message again.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sqlite3
import stat
from urllib.parse import quote

SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{7,127}\Z")
READ_LIMIT = 2_000_000
CODEX_SLACK = 120


def _home(home):
    return Path(home or os.environ.get("KILIX_LOG_HOME") or Path.home())


def _proc(proc_root):
    return Path(proc_root or os.environ.get("KILIX_PROC_ROOT") or "/proc")


def _read_tail(path):
    try:
        info = path.stat()
    except OSError:
        return b""
    if not stat.S_ISREG(info.st_mode) or info.st_size > 64 * READ_LIMIT:
        return b""
    with path.open("rb") as stream:
        if info.st_size > READ_LIMIT:
            stream.seek(info.st_size - READ_LIMIT)
            stream.readline()
        return stream.read(READ_LIMIT + 1)


def _under(path, root):
    try:
        path.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return False
    return True


def starttime(pid, proc_root=None):
    """Clock-tick start field from a process stat, or None when it cannot be read."""
    path = _proc(proc_root) / str(pid) / "stat"
    try:
        text = path.read_text()
    except (OSError, UnicodeError):
        return None
    try:
        rest = text.rsplit(") ", 1)[1].split()
        value = rest[19]
    except IndexError:
        return None
    return value if value.isdigit() else None


def process_cwd(pid, proc_root=None):
    link = _proc(proc_root) / str(pid) / "cwd"
    try:
        return os.path.realpath(link)
    except OSError:
        return None


def unix_start(pid, proc_root=None):
    ticks = starttime(pid, proc_root)
    if ticks is None:
        return None
    stat_path = _proc(proc_root) / "stat"
    try:
        lines = stat_path.read_text().splitlines()
    except (OSError, UnicodeError):
        return None
    btime = next((line.split()[1] for line in lines if line.startswith("btime ")), None)
    if not btime or not btime.isdigit():
        return None
    try:
        hz = os.sysconf("SC_CLK_TCK") or 100
    except (OSError, ValueError):
        hz = 100
    return int(btime) + int(ticks) / hz


def _records(raw):
    for line in raw.decode("utf-8", "replace").splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            yield record


def claude_user_text(raw):
    parts = []
    for record in _records(raw):
        if record.get("type") != "user":
            continue
        message = record.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            for item in content:
                if isinstance(item, str):
                    parts.append(item)
                elif isinstance(item, dict) and isinstance(item.get("text"), str):
                    parts.append(item["text"])
    return "\n".join(parts)


# Session ids from the sqlite lookup that produced the file grok_user_text is
# about to read. Empty means the older updates.jsonl path, which has no prompt rows.
_open_grok_sessions = ()


def grok_user_text(raw):
    parts = []
    allowed = set(_open_grok_sessions)
    for record in _records(raw):
        params = record.get("params")
        update = params.get("update") if isinstance(params, dict) else None
        if isinstance(update, dict) and update.get("sessionUpdate") == "user_message_chunk":
            content = update.get("content")
            if isinstance(content, dict) and isinstance(content.get("text"), str):
                parts.append(content["text"])
            continue
        if record.get("is_bash") is True or record.get("session_id") not in allowed:
            continue
        prompt = record.get("prompt")
        if isinstance(prompt, str):
            parts.append(prompt)
    return "".join(parts)


def codex_user_text(raw):
    parts = []
    for record in _records(raw):
        payload = record.get("payload") if record.get("type") == "response_item" else None
        if not isinstance(payload, dict) or payload.get("role") != "user":
            continue
        content = payload.get("content")
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            for item in content:
                if isinstance(item, dict) and isinstance(item.get("text"), str):
                    parts.append(item["text"])
    return "\n".join(parts)


def claude_session_id(pid, *, home=None, proc_root=None):
    """Session id for this process, refusing a reused pid when /proc disagrees."""
    path = _home(home) / ".claude" / "sessions" / f"{pid}.json"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > 1_000_000:
            return None
        try:
            record = json.loads(stream.read(1_000_001))
        except ValueError:
            return None
    if not isinstance(record, dict) or record.get("pid") != pid:
        return None
    session_id = record.get("sessionId")
    if not isinstance(session_id, str) or not SESSION_ID.fullmatch(session_id):
        return None
    actual = starttime(pid, proc_root)
    if actual is not None and str(record.get("procStart")) != actual:
        return None
    return session_id


def claude_transcripts(session_id, *, home=None):
    """Every project transcript for this session, including a resolved-cwd directory."""
    if not isinstance(session_id, str) or not SESSION_ID.fullmatch(session_id):
        return []
    root = _home(home) / ".claude" / "projects"
    if not root.is_dir():
        return []
    found = []
    try:
        children = list(root.iterdir())
    except OSError:
        return []
    for directory in children:
        try:
            if not directory.is_dir():
                continue
        except OSError:
            continue
        candidate = directory / f"{session_id}.jsonl"
        if candidate.is_file() and _under(candidate, root):
            found.append(candidate)
    return found


def _descendants(pid, proc_root):
    root = _proc(proc_root)
    children = {}
    try:
        entries = list(root.iterdir())
    except OSError:
        return []
    for entry in entries[:4096]:
        if not entry.name.isdigit():
            continue
        ticks = starttime(int(entry.name), proc_root)
        if ticks is None:
            continue
        try:
            rest = (entry / "stat").read_text().rsplit(") ", 1)[1].split()
            parent = int(rest[1])
        except (OSError, UnicodeError, IndexError, ValueError):
            continue
        children.setdefault(parent, []).append(int(entry.name))
    found, queue = [], [pid]
    while queue and len(found) < 64:
        current = queue.pop()
        for child in children.get(current, []):
            if child not in found:
                found.append(child)
                queue.append(child)
    return found


def _fd_targets(pid, proc_root):
    fd_dir = _proc(proc_root) / str(pid) / "fd"
    try:
        links = list(fd_dir.iterdir())
    except OSError:
        return []
    found = []
    for link in links[:256]:
        try:
            found.append(os.readlink(link))
        except OSError:
            continue
    return found


def _grok_sqlite_ids(pid, *, home=None, proc_root=None):
    """Session ids named by an open agent-host session.sqlite of this process or a child."""
    root = _home(home) / ".grok" / "agent-host" / "sessions"
    found = []
    for candidate in (pid, *_descendants(pid, proc_root)):
        for target in _fd_targets(candidate, proc_root):
            if not target.endswith("/session.sqlite") or "/.grok/agent-host/sessions/" not in target:
                continue
            path = Path(target)
            session_id = path.parent.name
            if not SESSION_ID.fullmatch(session_id) or not _under(path, root):
                continue
            if session_id not in found:
                found.append(session_id)
    return found


def _prompt_history(session_ids, *, home=None):
    """prompt_history.jsonl under ~/.grok/sessions that names one of these sessions."""
    root = _home(home) / ".grok" / "sessions"
    wanted = set(session_ids)
    try:
        children = list(root.iterdir())
    except OSError:
        return None
    for directory in children[:4096]:
        candidate = directory / "prompt_history.jsonl"
        try:
            if not candidate.is_file() or not _under(candidate, root):
                continue
        except OSError:
            continue
        for record in _records(_read_tail(candidate)):
            if record.get("session_id") in wanted:
                return candidate
    return None


def grok_updates(pid, *, home=None, proc_root=None):
    """Log file for this grok process.

    The older layout is an open events.jsonl under ~/.grok/sessions/ and its
    sibling updates.jsonl. Current agent-host processes hold
    ~/.grok/agent-host/sessions/<id>/session.sqlite instead. Their prompts are
    prompt_history.jsonl records for that session id.
    """
    global _open_grok_sessions
    _open_grok_sessions = ()
    sessions = _home(home) / ".grok" / "sessions"
    if sessions.is_dir():
        for candidate in (pid, *_descendants(pid, proc_root)):
            for target in _fd_targets(candidate, proc_root):
                if not target.endswith("/events.jsonl") or "/.grok/sessions/" not in target:
                    continue
                updates = Path(target).with_name("updates.jsonl")
                if updates.is_file() and _under(updates, sessions):
                    return updates
    session_ids = _grok_sqlite_ids(pid, home=home, proc_root=proc_root)
    history = _prompt_history(session_ids, home=home) if session_ids else None
    if history is None:
        return None
    _open_grok_sessions = tuple(session_ids)
    return history


def codex_rollout(cwd, started, db_path, *, slack=CODEX_SLACK):
    """Rollout path for the thread with this cwd whose start is nearest `started`.

    Read-only. Two threads the same distance apart are ambiguous and match nothing.
    """
    if not isinstance(cwd, str) or not cwd or type(started) not in (int, float):
        return None
    path = Path(db_path)
    if not path.is_file():
        return None
    try:
        wanted = os.path.realpath(cwd)
    except OSError:
        return None
    uri = "file:" + quote(str(path), safe="/:") + "?mode=ro"
    try:
        connection = sqlite3.connect(uri, uri=True)
    except sqlite3.Error:
        return None
    try:
        try:
            rows = connection.execute(
                "select rollout_path, created_at, cwd from threads")
        except sqlite3.Error:
            return None
        matches = []
        for rollout, created, thread_cwd in rows:
            if not isinstance(rollout, str) or type(created) not in (int, float):
                continue
            if not isinstance(thread_cwd, str):
                continue
            try:
                if os.path.realpath(thread_cwd) != wanted:
                    continue
            except OSError:
                continue
            delta = abs(float(created) - float(started))
            if delta <= slack:
                matches.append((delta, rollout))
    finally:
        connection.close()
    if not matches:
        return None
    matches.sort(key=lambda item: item[0])
    if len(matches) > 1 and matches[1][0] - matches[0][0] < 2:
        return None
    rollout = Path(matches[0][1])
    root = path.parent
    if not rollout.is_file() or not _under(rollout, root):
        return None
    return rollout


def claude_facts(text):
    """Latest model and permission mode recorded in a transcript."""
    model = permission = None
    if not isinstance(text, str):
        return model, permission
    for line in text.splitlines()[-4000:]:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict):
            continue
        if record.get("type") == "assistant":
            message = record.get("message")
            if isinstance(message, dict) and isinstance(message.get("model"), str):
                model = message["model"]
        if isinstance(record.get("permissionMode"), str):
            permission = record["permissionMode"]
    return model, permission


def confirms(agent, pid, needle, *, home=None, proc_root=None, codex_home=None):
    """True only when this process's own log contains needle in a user message."""
    if type(pid) is not int or pid <= 0 or not isinstance(needle, str) or not needle:
        return False
    try:
        if agent == "claude":
            session_id = claude_session_id(pid, home=home, proc_root=proc_root)
            if session_id is None:
                return False
            return any(needle in claude_user_text(_read_tail(path))
                       for path in claude_transcripts(session_id, home=home))
        if agent == "grok":
            updates = grok_updates(pid, home=home, proc_root=proc_root)
            return updates is not None and needle in grok_user_text(_read_tail(updates))
        if agent == "codex":
            cwd = process_cwd(pid, proc_root)
            started = unix_start(pid, proc_root)
            root = Path(codex_home or os.environ.get("CODEX_HOME") or (_home(home) / ".codex"))
            rollout = codex_rollout(cwd, started, root / "state_5.sqlite")
            return rollout is not None and needle in codex_user_text(_read_tail(rollout))
    except (OSError, ValueError, TypeError, sqlite3.Error):
        return False
    return False
