"""Open the already selected app command in one owned tab."""
import os
import sys

from kilix_sdk.caller_context import CallerContextError
from kilix_sdk.frontend_context import refresh
from launch_transport import literal_launch


def current_password_file(inherited: str) -> str:
    """Rebind a pane that outlived its terminal; return the password file to use.

    A shell kept by the PTY broker still names the exited terminal's socket,
    window and public key, so the launch would fail or wait for a reply that
    never comes.
    """
    try:
        if refresh():
            return os.environ["KILIX_RC_PASSWORD_FILE"]
    except CallerContextError:
        # Ownership cannot be proved from tmux, for example. That must not stop
        # a launch through a terminal that is still running, so keep the route.
        pass
    return inherited


def main() -> None:
    kitten, password, title, launcher, *arguments = sys.argv[1:]
    password = current_password_file(password)
    argv, environment, _ = literal_launch(
        [launcher, "run", *arguments],
        {"KILIX_IN_OVERLAY": "1", "KILIX_STREAM": os.environ.get("KILIX_STREAM", ""),
         "KILIX_RUN_READY_FILE": os.environ.get("KILIX_RUN_READY_FILE", "")})
    # Titles are display text; the target's path/argv remain exact in the envelope.
    title = title.encode("utf-8", "replace").decode("utf-8")
    command = [kitten, "@", "--password-file", password,
               "launch", "--type=tab", "--cwd=current", "--self", "--tab-title", title]
    for key, value in environment.items():
        command += ["--env", f"{key}={value}"]
    os.execv(kitten, [*command, "--", *argv])


if __name__ == "__main__":
    main()
