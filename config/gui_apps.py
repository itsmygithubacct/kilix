#!/usr/bin/env python3
"""Print safe command names for installed graphical desktop applications.

This is intentionally a catalogue reader, not a launcher.  The Bash profile
still verifies that every printed name is a real PATH command before creating
an alias, and user aliases/functions continue to win.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import shlex
import shutil


TRUE = {"1", "true", "yes", "on"}
SAFE_COMMAND = re.compile(r"[A-Za-z0-9_+.-]+\Z")
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*\Z")

# Aliasing an interpreter, privilege boundary, desktop service, or generic
# dispatcher would change unrelated terminal commands.  Entries using one of
# these wrappers are skipped; /usr/bin/env is handled separately so a desktop
# entry such as `env FOO=1 real-app` can still contribute `real-app`.
WRAPPERS = {
    "bash", "dash", "dbus-launch", "dbus-run-session", "doas", "fish",
    "env", "flatpak", "gio", "gtk-launch", "java", "node", "nohup", "perl",
    "pkexec", "python", "python2", "python3", "ruby", "sh", "snap",
    "sudo", "systemd-run", "xdg-open", "zsh",
}
INFRASTRUCTURE = {
    "X", "Xorg", "Xvfb", "kitty", "kitten", "kilix", "openbox",
    "startx", "xinit",
}


def truthy(value: str) -> bool:
    return value.strip().lower() in TRUE


def application_directories() -> list[Path]:
    data_home = os.environ.get("XDG_DATA_HOME") or os.path.expanduser(
        "~/.local/share")
    raw_data_dirs = os.environ.get("XDG_DATA_DIRS")
    data_dirs = (raw_data_dirs.split(":") if raw_data_dirs is not None
                 else ["/usr/local/share", "/usr/share"])
    roots = [Path(data_home), *(Path(item) for item in data_dirs if item)]
    return [root / "applications" for root in roots]


def read_entry(path: Path) -> dict[str, str]:
    wanted = {
        "Type", "Exec", "TryExec", "Terminal", "Hidden", "NoDisplay",
        "OnlyShowIn", "NotShowIn",
    }
    answer: dict[str, str] = {}
    section = ""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return answer
    for raw in lines:
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
            continue
        if section != "Desktop Entry" or not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if separator and key in wanted and key not in answer:
            answer[key] = value.strip()
    return answer


def executable_from_exec(value: str) -> str | None:
    try:
        words = shlex.split(value, posix=True)
    except ValueError:
        return None
    if not words:
        return None

    executable = words.pop(0)
    if os.path.basename(executable) == "env":
        # Support the common, unambiguous env prefix without mistaking env
        # itself for a graphical application.  Skip entries using an option
        # whose argument rules we cannot safely infer.
        while words:
            word = words.pop(0)
            if word == "--":
                if not words:
                    return None
                executable = words.pop(0)
                break
            if ASSIGNMENT.fullmatch(word):
                continue
            if word in {"-i", "--ignore-environment", "-0", "--null"}:
                continue
            if word.startswith("--unset=") or word.startswith("--chdir="):
                continue
            if word in {"-u", "--unset", "-C", "--chdir"}:
                if not words:
                    return None
                words.pop(0)
                continue
            if word.startswith("-"):
                return None
            executable = word
            break
        else:
            return None
    return executable


def command_name(executable: str | None) -> str | None:
    command = os.path.basename(executable or "")
    if (not SAFE_COMMAND.fullmatch(command) or command in WRAPPERS
            or command in INFRASTRUCTURE):
        return None
    return command


def command_from_exec(value: str) -> str | None:
    return command_name(executable_from_exec(value))


def _desktop_list(value: str) -> set[str]:
    return {item for item in value.split(";") if item}


def current_desktops() -> set[str]:
    raw = (os.environ.get("XDG_CURRENT_DESKTOP")
           or os.environ.get("XDG_SESSION_DESKTOP") or "")
    return {item for item in raw.split(":") if item}


def entry_is_visible(entry: dict[str, str]) -> bool:
    if entry.get("Type") != "Application":
        return False
    if any(truthy(entry.get(key, ""))
           for key in ("Terminal", "Hidden", "NoDisplay")):
        return False
    desktops = current_desktops()
    only = _desktop_list(entry.get("OnlyShowIn", ""))
    blocked = _desktop_list(entry.get("NotShowIn", ""))
    if only and not desktops.intersection(only):
        return False
    if desktops.intersection(blocked):
        return False
    try_exec = entry.get("TryExec", "")
    if try_exec:
        executable = os.path.expanduser(try_exec)
        if os.path.isabs(executable):
            if not (os.path.isfile(executable)
                    and os.access(executable, os.X_OK)):
                return False
        elif shutil.which(executable) is None:
            return False
    return True


def path_links() -> dict[str, set[str]]:
    """Commands that are links to a program outside PATH, by that program.

    Only the first command of a name counts, since that is the one a shell
    runs. Links to a program inside PATH are other names of an ordinary
    command, such as vim, and stay out.
    """
    directories = os.get_exec_path()
    inside = {os.path.realpath(directory) for directory in directories}
    seen: set[str] = set()
    links: dict[str, set[str]] = {}
    for directory in directories:
        try:
            entries = list(os.scandir(directory))
        except OSError:
            continue
        for item in entries:
            # isfile, unlike item.is_file, answers False for a link loop or a
            # link into a private folder.
            if (item.name in seen or not os.path.isfile(item.path)
                    or not os.access(item.path, os.X_OK)):
                continue
            seen.add(item.name)
            if not item.is_symlink():
                continue
            target = os.path.realpath(item.path)
            if os.path.dirname(target) not in inside:
                links.setdefault(target, set()).add(item.name)
    return links


def path_names(executable: str, links: dict[str, set[str]]) -> set[str]:
    """The path_links commands of a menu entry's program.

    Telegram's entry runs /opt/Telegram/Telegram, but people type the
    telegram-desktop link that points to it. An entry that names a link itself
    may choose one of several programs in the same file, so it adds no names.
    """
    if (not os.path.isabs(executable) or os.path.islink(executable)
            or shutil.which(os.path.basename(executable))):
        return set()
    names = links.get(os.path.realpath(executable), set())
    return {name for name in names if SAFE_COMMAND.fullmatch(name)
            and name not in WRAPPERS | INFRASTRUCTURE}


def installed_gui_commands() -> list[str]:
    commands: set[str] = set()
    seen_ids: set[str] = set()
    links: dict[str, set[str]] | None = None
    for directory in application_directories():
        if not directory.is_dir():
            continue
        try:
            paths = sorted(directory.rglob("*.desktop"))
        except OSError:
            continue
        for path in paths:
            try:
                desktop_id = str(path.relative_to(directory)).replace(os.sep, "-")
            except ValueError:
                continue
            # XDG precedence: a user entry (including Hidden=true) suppresses
            # the same desktop id in later system directories.
            if desktop_id in seen_ids:
                continue
            seen_ids.add(desktop_id)
            entry = read_entry(path)
            if not entry_is_visible(entry):
                continue
            executable = executable_from_exec(entry.get("Exec", ""))
            command = command_name(executable)
            if command:
                commands.add(command)
                if links is None and os.path.isabs(executable):
                    links = path_links()
                commands |= path_names(executable, links or {})
    return sorted(commands)


if __name__ == "__main__":
    print(*installed_gui_commands(), sep="\n")
