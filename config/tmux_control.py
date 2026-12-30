#!/usr/bin/env python3
"""Headless tmux control through the selected kilix-tmux implementation."""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tmux_servers  # noqa: E402


HELP = """usage: kilix tmux --socket /absolute/path [--json] VERB ...

Control only the server at the explicitly supplied socket.
Verbs: list, new, read, send, type, key, rename, close.
Use --help after a verb for its arguments. Targets are exact session names,
session IDs ($N), pane IDs (%N), or numeric NAME:WINDOW.PANE for I/O.
send writes literal text without Enter; type sends text then separate Enter.
send/type accept --text-file FILE (- for stdin); text is preserved, not trimmed.
key TARGET Enter submits an already pending line without retyping it.
Submission does not establish command completion. Reads are bounded.
type TARGET TEXT --wait SECONDS waits for a shell command and reports exit_code.
read TARGET --since CURSOR returns only rows after that cursor.
--max-bytes N caps returned text (256 to 1048576), keeping both ends.

The installed python3-kilix-tmux package is used first. A source checkout
uses third_party/kilix-tmux. KILIX_TMUX_CLI selects an executable.
KILIX_TMUX_MODULE_ROOT selects an import root. Neither selects a socket.
With no arguments, kilix tmux opens the interactive Tmux Manager.
"""


def fail(message: str, args: list[str], exit_code: int = 2) -> int:
    if '--json' in args:
        print(json.dumps({'schema': 'kilix.tmux/v1', 'ok': False,
                          'code': 'EUSAGE' if exit_code == 2 else 'ETMUX',
                          'error': message, 'exit': exit_code}))
    else:
        print(f'kilix tmux: {message}', file=sys.stderr)
    return exit_code


def _packaged() -> bool:
    marker = Path(__file__).resolve().parent.parent / 'PACKAGED'
    return marker.is_file() and not marker.is_symlink()


def _exec_module(module_root: Path, args: list[str]) -> None:
    env = os.environ.copy()
    prefix = str(module_root.resolve())
    current = env.get('PYTHONPATH')
    env['PYTHONPATH'] = prefix if not current else prefix + os.pathsep + current
    os.execve(sys.executable, [sys.executable, '-P', '-B', '-m', 'kilix_tmux', *args], env)


def _installed_kilix_tmux() -> bool:
    """True when dist-packages (or another path) provides the module.

    This script's directory is config/. A leftover copy there must not hide
    the installed package, and it is not itself the installed package.
    """
    script_dir = Path(__file__).resolve().parent
    saved = sys.path[:]
    sys.path[:] = [entry for entry in saved
                   if Path(entry or os.curdir).resolve() != script_dir]
    try:
        spec = importlib.util.find_spec('kilix_tmux')
    finally:
        sys.path[:] = saved
    origin = getattr(spec, 'origin', None) if spec is not None else None
    if not origin:
        return False
    package = Path(origin).resolve().parent
    if package == script_dir / 'kilix_tmux':
        return False
    return (package / '__main__.py').is_file()


def main(args: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if args is None else args)
    if args in (['--help'], ['-h'], []):
        print(HELP, end='')
        return 0
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False,
                                     exit_on_error=False)
    parser.add_argument('--socket')
    try:
        selected, _ = parser.parse_known_args(args)
    except (argparse.ArgumentError, SystemExit):
        return fail('--socket requires an absolute path', args)
    socket = selected.socket
    help_only = '--help' in args or '-h' in args
    if not help_only and (not socket or not os.path.isabs(socket) or '\0' in socket):
        return fail('an explicit absolute --socket is required', args)

    # A server Kilix started with another program needs that program's client.
    if socket and 'KILIX_TMUX_PROGRAM' not in os.environ:
        program = tmux_servers.program_for(socket)
        if program != 'tmux':
            os.environ['KILIX_TMUX_PROGRAM'] = program

    # Overrides select one implementation, never a fallback server. An invalid
    # explicit selection is an error instead of trying a different executable.
    if 'KILIX_TMUX_CLI' in os.environ:
        cli = os.environ['KILIX_TMUX_CLI']
        executable = shutil.which(cli) if cli else None
        if executable is None:
            return fail('KILIX_TMUX_CLI is not executable', args, 7)
        os.execv(executable, [executable, *args])
    if 'KILIX_TMUX_MODULE_ROOT' in os.environ:
        root = os.environ['KILIX_TMUX_MODULE_ROOT']
        module_root = Path(root) if root else Path()
        if (module_root / 'kilix_tmux' / '__main__.py').is_file():
            _exec_module(module_root, args)
        return fail('KILIX_TMUX_MODULE_ROOT does not contain kilix_tmux', args, 7)
    if _installed_kilix_tmux():
        os.execve(sys.executable, [sys.executable, '-P', '-B', '-m', 'kilix_tmux', *args],
                  os.environ.copy())
    pin = Path(__file__).resolve().parent.parent / 'third_party' / 'kilix-tmux'
    if (pin / 'kilix_tmux' / '__main__.py').is_file():
        _exec_module(pin, args)
    if _packaged():
        return fail('apt install python3-kilix-tmux', args, 7)
    return fail('kilix-tmux is unavailable; apt install python3-kilix-tmux '
                'or select KILIX_TMUX_CLI or KILIX_TMUX_MODULE_ROOT', args, 7)


if __name__ == '__main__':
    raise SystemExit(main())
