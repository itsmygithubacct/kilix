"""Which program Kilix starts for its tmux features.

tmux, unless the shared setting KILIX_TMUX_PROGRAM names one that behaves like
it: ``kmux``, or an absolute path. The environment variable of the same name
wins over the setting. Replacing tmux is a choice the user makes here. A shell
alias cannot do it, because Kilix starts the program directly.

Two different programs cannot share a server, so each gets a socket of its own.
Sessions of the other program keep running and come back with the old setting.
"""

from __future__ import annotations

import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from kilix_sdk import settings  # noqa: E402

KEY = settings.TMUX_PROGRAM_KEY


def selected(environ=os.environ) -> str:
    """The program to start. ValueError if the environment names a bad one."""
    override = environ.get(KEY, "")
    if override:
        return settings.normalize_tmux_program(override)
    return settings.tmux_program()


def socket_name(program: str) -> str:
    return os.path.basename(program) + ".sock"


def main() -> int:
    try:
        program = selected()
    except ValueError as error:
        sys.stderr.write(f"kilix: {error}\n")
        return 2
    print(program)
    print(socket_name(program))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
