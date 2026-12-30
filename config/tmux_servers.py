"""Write and remove entries in ``${XDG_RUNTIME_DIR}/tmux-servers.d``.

One JSON file per socket. ``tb servers`` reads the same shape: ``label``,
``socket``, ``read_only``, and an optional ``attach`` command. ``program`` is
there only for a server that is not tmux. A missing socket is left for the
reader to skip.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
import tempfile
from pathlib import Path


def registry_dir() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR", "")
    if not base:
        base = f"/run/user/{os.getuid()}"
    return Path(base) / "tmux-servers.d"


def registry_path(socket: str) -> Path:
    name = hashlib.sha256(socket.encode("utf-8")).hexdigest()[:16] + ".json"
    return registry_dir() / name


def require_private(directory: Path) -> None:
    info = directory.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError('tmux server registry must be private and owned')


def register(label: str, socket: str, read_only: bool = False,
             attach: str = "", program: str = "tmux") -> Path:
    if not label or not os.path.isabs(socket):
        raise ValueError("registry entry needs a label and an absolute socket")
    directory = registry_dir()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    require_private(directory)
    payload = {
        "label": label,
        "socket": socket,
        "read_only": bool(read_only),
        "attach": attach,
    }
    if program != "tmux":
        payload["program"] = program
    path = registry_path(socket)
    fd, temporary = tempfile.mkstemp(prefix=".server-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return path


def program_for(socket: str) -> str:
    """The program of the server at this socket. tmux if nobody recorded another."""
    try:
        require_private(registry_dir())
        entry = json.loads(registry_path(socket).read_text(encoding="utf-8"))
        program = entry.get("program", "tmux") if entry.get("socket") == socket else "tmux"
    except (OSError, ValueError, AttributeError):
        return "tmux"
    return program if isinstance(program, str) and program else "tmux"


def unregister(socket: str) -> None:
    path = registry_path(socket)
    try:
        require_private(path.parent)
        path.unlink()
    except FileNotFoundError:
        return


def main(argv: list[str]) -> int:
    if len(argv) >= 3 and argv[0] == "register":
        read_only = "--read-only" in argv[3:]
        attach = ""
        if "--attach" in argv[3:]:
            attach = argv[argv.index("--attach") + 1]
        program = "tmux"
        if "--program" in argv[3:]:
            program = argv[argv.index("--program") + 1]
        register(argv[1], argv[2], read_only=read_only, attach=attach, program=program)
        return 0
    if len(argv) == 2 and argv[0] == "unregister":
        unregister(argv[1])
        return 0
    sys.stderr.write(
        "usage: tmux_servers.py register LABEL SOCKET [--read-only] "
        "[--attach CMD] [--program NAME]\n"
        "       tmux_servers.py unregister SOCKET\n"
    )
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
