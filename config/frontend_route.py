"""The current terminal of a pane that outlived the one it was opened in.

The PTY broker keeps a pane's programs running while Kilix restarts. They still
hold the exited terminal's process id, socket, window number, public key and
password file, so their remote control fails, or waits for a reply that never
comes when only some of the five are replaced.

Run as a program, this prints the five current values, one KEY=VALUE per line,
and nothing when the inherited ones still hold. The launcher, the pane tools
and Needle use that form. kilix_sdk.frontend_context decides; it needs proof
that the caller owns the pane, and refuses a shared Codex app-server. A refusal
is one line on standard error and exit status 3.

With --listing, a shared Codex app-server gets the values of the terminal that
holds every Codex client, without KITTY_WINDOW_ID: enough to list the panes.

Window numbers start again with each terminal. Ask before reading a list of
panes or opening a new one, never before a command that names a pane from an
earlier list: that number can belong to another pane now. For the same reason
`kilix @` is not rebound for its caller.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys

if __name__ == "__main__":      # python3 -I leaves the script's folder out
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from kilix_sdk.caller_context import CallerContextError, SharedServerError
from kilix_sdk.frontend_context import listing_environment, refresh

ROUTE = ("KITTY_PID", "KITTY_WINDOW_ID", "KITTY_LISTEN_ON",
         "KITTY_PUBLIC_KEY", "KILIX_RC_PASSWORD_FILE")


def main() -> int:
    environment = dict(os.environ)
    try:
        try:
            if not refresh(environment):
                return 0
        except SharedServerError:
            if sys.argv[1:] != ["--listing"]:
                raise
            environment = listing_environment(environment)
    except CallerContextError as error:
        print(error, file=sys.stderr)
        return 3
    for name in ROUTE:
        if name in environment:
            print(f"{name}={environment[name]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
