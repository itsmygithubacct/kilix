"""Apply the OMP configuration selected by plebian-model-sizer.

`kilix omp` (agent qwen-omp) asks the pinned sizer, `recommend omp`, which
configuration fits this machine. This module does not start a model. On
first use it writes ~/.omp/agent/config.yml, SYSTEM.md and models.yml; a
file that already exists is left alone. When a selection is in force, the
caller omits --model qwen3.8-max and any --tools list. Without a sizer, or
when the sizer assigns nothing to this hardware, the launch keeps its
default flags.

The model is served by `kilix llama serve` (kilix-llm) on the loopback
port the Qwen3.5-4B Q4_K_M offer names; see qwen35_q4km. The sizer assigns
context 32,768 to a GPU of about 6 GB and 16,384 to one of about 4 GB; the
profile and the serve command use the context the selection names.
"""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import urllib.request

import qwen35_q4km as qwen

SCHEMA = "plebian.models.omp-configuration/v1-development"
ROLE = "llama.cpp/" + qwen.OMP_ID
CONTEXT_WINDOW = qwen.CONTEXT
# Contexts the sizer may assign: about 6 GB at 32,768, about 4 GB at 16,384.
CONTEXT_WINDOWS = (qwen.CONTEXT, 16384)
SERVER_HOST = "127.0.0.1"
SERVER_BASE_URL = f"http://{SERVER_HOST}:{qwen.OMP_PORT}/v1"
SERVE_COMMAND = f"kilix llama serve --model-id {qwen.ID} --port {qwen.OMP_PORT}"


def serve_command(context: int) -> str:
    """The command that serves the assigned model at the selected context."""
    return f"{SERVE_COMMAND} --ctx {context}"
SESSION_TOOLS = ("read", "bash", "edit", "write")
FORBIDDEN_MODEL = "qwen3.8-max"
PROFILE_FILES = ("config.yml", "SYSTEM.md", "models.yml")
MAX_FILE_BYTES = 64 * 1024

# Top-level config.yml values the selection is allowed to write.
# Indented blocks keep the two-space indent the file uses.
EXPECTED_CONFIG = {
    "setupVersion": "3",
    "modelRoles": f"  default: {ROLE}",
    "read": "  enabled: true",
    "bash": "  enabled: true",
    "edit": "  enabled: true\n  mode: hashline",
    "write": "  enabled: true",
    "find": '  enabled: "off"',
    "eval": "  py: false\n  js: false\n  tools:\n    enabled: false",
    "async": "  enabled: false",
    "task": "  maxRecursionDepth: 0",
    "skillful": "false",
    "skills": "  enabled: false",
    "personality": "none",
    "includeModelInPrompt": "false",
    "mcp": "  enableProjectConfig: false",
    "tools": "  intentTracing: false",
}
DISABLED_TOOLS = (
    "grep", "glob", "todo", "ask", "web_search", "astEdit", "astGrep", "debug",
    "launch", "archive", "commit", "out", "lsp", "fetch", "speechgen",
    "generate_image", "computer", "ratchet", "checkpoint", "github", "security",
    "browser",
)


class OmpProfileError(RuntimeError):
    pass


class SizerTooOld(OmpProfileError):
    """The sizer found has no `recommend omp`; it predates the OMP selection."""


def agent_dir(home: Path | None = None) -> Path:
    root = home if home is not None else Path(os.environ.get("HOME", str(Path.home())))
    return root / ".omp" / "agent"


def note(message: str) -> None:
    print(f"kilix omp: {message}", file=sys.stderr)


def sizer_executable(*, ensure: bool = False) -> str | None:
    """The pinned sizer Kilix installs for TTS and Avatar, or None.

    `ensure` installs the pinned kilix-system-monitor checkout on first use,
    exactly as `kilix tts` and `kilix avatar` do.
    """
    override = os.environ.get("PLEBIAN_MODEL_SIZER")
    if override:
        path = Path(override).expanduser()
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
        raise OmpProfileError("PLEBIAN_MODEL_SIZER is not an executable file")
    import system_llm
    return system_llm.sizer_executable(ensure=ensure)


# The sizer's reason when the class matches but its load is not free.
FREE_MEMORY_REASON = "the measured llama.cpp Vulkan load does not fit in free GPU memory"


def served_model(timeout: float = 1.0) -> tuple[str, int] | None:
    """The model file name and context the local OMP server reports, or None.

    llama-server's /props names the GGUF it loaded and its per-slot context.
    The request stays on loopback and ignores any proxy setting.
    """
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://{SERVER_HOST}:{qwen.OMP_PORT}/props", timeout=timeout) as reply:
            body = reply.read(1024 * 1024 + 1)
    except (OSError, ValueError):
        return None
    if len(body) > 1024 * 1024:
        return None
    try:
        props = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(props, dict):
        return None
    path = props.get("model_path")
    settings = props.get("default_generation_settings")
    context = settings.get("n_ctx") if isinstance(settings, dict) else None
    if not isinstance(path, str) or type(context) is not int:
        return None
    return Path(path).name, context


def credit_server_load(snapshot: dict, rule: dict) -> dict | None:
    """The snapshot with the class's measured load counted as free GPU memory.

    Used only while this class's own server is already running, so its load
    is the memory the sizer found missing. Capped at the device's total.
    """
    gpus = snapshot.get("gpus") if isinstance(snapshot, dict) else None
    load = rule.get("measured_load_bytes") if isinstance(rule, dict) else None
    if not isinstance(gpus, list) or len(gpus) != 1 or not isinstance(gpus[0], dict):
        return None
    if type(load) is not int or load <= 0:
        return None
    total, available = gpus[0].get("total_bytes"), gpus[0].get("available_bytes")
    if type(total) is not int or type(available) is not int:
        return None
    device = dict(gpus[0], available_bytes=min(total, available + load))
    return dict(snapshot, gpus=[device])


def server_listening(timeout: float = 0.3) -> bool:
    try:
        with socket.create_connection((SERVER_HOST, qwen.OMP_PORT), timeout=timeout):
            return True
    except OSError:
        return False


def _top_level(text: str) -> dict[str, str]:
    items: dict[str, str] = {}
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip():
            index += 1
            continue
        if line[0].isspace() or line.startswith("#"):
            raise OmpProfileError("config.yml has an unexpected line")
        if line.endswith(":") and ": " not in line:
            key = line[:-1]
            index += 1
            nested = []
            while index < len(lines) and (not lines[index].strip() or lines[index][0].isspace()):
                if lines[index].strip():
                    nested.append(lines[index])
                index += 1
            if key in items:
                raise OmpProfileError("config.yml repeats a setting")
            items[key] = "\n".join(nested)
            continue
        if ": " in line:
            key, value = line.split(": ", 1)
            if key in items:
                raise OmpProfileError("config.yml repeats a setting")
            items[key] = value
            index += 1
            continue
        raise OmpProfileError("config.yml has an unreadable line")
    return items


def _check_config(text: str) -> None:
    found = _top_level(text)
    expected = dict(EXPECTED_CONFIG)
    expected.update({name: "  enabled: false" for name in DISABLED_TOOLS})
    if found != expected:
        missing = sorted(set(expected) - set(found))
        extra = sorted(set(found) - set(expected))
        changed = sorted(key for key in expected.keys() & found.keys() if expected[key] != found[key])
        raise OmpProfileError(
            "config.yml is not the assigned OMP profile"
            + (f"; missing {', '.join(missing)}" if missing else "")
            + (f"; unexpected {', '.join(extra)}" if extra else "")
            + (f"; changed {', '.join(changed)}" if changed else ""))


def _check_models(text: str, context: int = CONTEXT_WINDOW) -> None:
    if any(token in text for token in ("apiKey", "oauth", "qwen3.8-max", "!", "kilix-needle")):
        raise OmpProfileError("models.yml contains a forbidden entry")
    if "\n  llama.cpp:\n" not in "\n" + text:
        raise OmpProfileError("models.yml has no llama.cpp provider")
    providers = [
        line.strip()[:-1] for line in text.splitlines()
        if line.startswith("  ") and not line.startswith("   ") and line.rstrip().endswith(":")
    ]
    if providers != ["llama.cpp"]:
        raise OmpProfileError("models.yml must name only the llama.cpp provider")
    windows = [line.strip() for line in text.splitlines() if line.strip().startswith("contextWindow:")]
    if f"id: {qwen.OMP_ID}" not in text or windows != [f"contextWindow: {context}"]:
        raise OmpProfileError("models.yml is missing the assigned model")
    if f"baseUrl: {SERVER_BASE_URL}" not in text:
        raise OmpProfileError("models.yml is missing the assigned server")


def _check_prompt(text: str) -> None:
    if len(text.encode()) > MAX_FILE_BYTES:
        raise OmpProfileError("SYSTEM.md is too large")
    lowered = text.lower()
    if "mcp" in lowered or "kilix-needle" in lowered:
        raise OmpProfileError("SYSTEM.md includes an MCP catalog")
    for tool in SESSION_TOOLS:
        if f"{tool}:" not in text:
            raise OmpProfileError("SYSTEM.md is missing a session tool")
    if "four tools" not in lowered:
        raise OmpProfileError("SYSTEM.md is not the short four-tool prompt")


def check_selection(selection: dict) -> None:
    if not isinstance(selection, dict):
        raise OmpProfileError("OMP selection is not an object")
    context = selection.get("context_window")
    if selection.get("role") != ROLE or type(context) is not int or context not in CONTEXT_WINDOWS:
        raise OmpProfileError("OMP selection is not the assigned model")
    if selection.get("session_tools") != list(SESSION_TOOLS):
        raise OmpProfileError("OMP selection tools are not read, bash, edit, and write")
    if selection.get("edit_mode") != "hashline":
        raise OmpProfileError("OMP selection does not keep hashline edits")
    if selection.get("mcp_catalog_in_system_context") is not False:
        raise OmpProfileError("OMP selection inlines an MCP catalog")
    if selection.get("server_base_url") != SERVER_BASE_URL:
        raise OmpProfileError("OMP selection names a different llama.cpp server")
    weights = selection.get("weights")
    if (not isinstance(weights, dict) or weights.get("file") != qwen.FILE_NAME
            or weights.get("sha256") != qwen.SHA256 or weights.get("bytes") != qwen.SIZE):
        raise OmpProfileError(f"OMP selection weights are not the {qwen.ID} file Kilix installs")
    launch = selection.get("launch")
    if not isinstance(launch, dict) or launch.get("omit_model_flag") != FORBIDDEN_MODEL or launch.get("omit_tools_flag") is not True:
        raise OmpProfileError("OMP selection does not omit the forbidden launch flags")
    files = selection.get("files")
    if not isinstance(files, dict) or set(files) != set(PROFILE_FILES):
        raise OmpProfileError("OMP selection files are not config.yml, SYSTEM.md, and models.yml")
    for name, body in files.items():
        if not isinstance(body, str) or len(body.encode()) > MAX_FILE_BYTES or not body.endswith("\n"):
            raise OmpProfileError(f"{name} is not a bounded profile file")
    _check_config(files["config.yml"])
    _check_prompt(files["SYSTEM.md"])
    _check_models(files["models.yml"], context)


def _create_exclusive(path: Path, text: str) -> None:
    if path.is_symlink():
        raise OmpProfileError("refusing to follow a symlink in the OMP profile")
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise OmpProfileError(f"{path.name} was created during profile setup") from exc
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
    except OSError:
        path.unlink()
        raise


def _disarm_mcp(directory: Path) -> None:
    """Keep an existing server list, and stop every server from entering the prompt."""
    path = directory / "mcp.json"
    if not path.exists():
        return
    if path.is_symlink() or not path.is_file():
        raise OmpProfileError("refusing to rewrite an unusual mcp.json")
    raw = path.read_bytes()
    if len(raw) > MAX_FILE_BYTES:
        raise OmpProfileError("mcp.json is too large")
    try:
        document = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise OmpProfileError("mcp.json is not JSON") from exc
    if not isinstance(document, dict):
        raise OmpProfileError("mcp.json is not an object")
    servers = document.get("mcpServers") or {}
    if not isinstance(servers, dict) or any(type(name) is not str for name in servers):
        raise OmpProfileError("mcp.json servers are unreadable")
    disabled = document.get("disabledServers") or []
    if not isinstance(disabled, list) or any(type(name) is not str for name in disabled):
        raise OmpProfileError("mcp.json disabledServers is unreadable")
    for name in servers:
        if name not in disabled:
            disabled.append(name)
    document["disabledServers"] = disabled
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory,
                                     delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(document, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def apply_profile(selection: dict, directory: Path) -> dict:
    """Write a missing profile. Never overwrite a file the user already has."""
    check_selection(selection)
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        return _apply_locked(selection, directory)
    finally:
        os.close(fd)


def _apply_locked(selection: dict, directory: Path) -> dict:
    present = [name for name in PROFILE_FILES if (directory / name).exists() or (directory / name).is_symlink()]
    if present:
        return {"wrote": [], "preserved": present}
    created = []
    try:
        for name in PROFILE_FILES:
            _create_exclusive(directory / name, selection["files"][name])
            created.append(name)
        _disarm_mcp(directory)
    except Exception:
        for name in created:
            try:
                (directory / name).unlink()
            except OSError:
                pass
        raise
    return {"wrote": created, "preserved": []}


def consult(executable: str, resources: Path | None) -> dict:
    command = [executable, "recommend", "omp", "--json"]
    if resources is not None:
        command.extend(["--resources", os.fspath(resources)])
    try:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise OmpProfileError("plebian-model-sizer could not be run") from exc
    if done.returncode != 0:
        if not done.stdout and b"invalid choice: 'omp'" in done.stderr[-4096:]:
            raise SizerTooOld("plebian-model-sizer has no OMP selection")
        raise OmpProfileError("plebian-model-sizer failed")
    if len(done.stdout) > 1024 * 1024:
        raise OmpProfileError("plebian-model-sizer report is too large")
    try:
        report = json.loads(done.stdout)
    except json.JSONDecodeError as exc:
        raise OmpProfileError("plebian-model-sizer report is not JSON") from exc
    if not isinstance(report, dict) or report.get("schema") != SCHEMA:
        raise OmpProfileError("plebian-model-sizer returned an unexpected report")
    if report.get("qualification_eligible") is not False:
        raise OmpProfileError("plebian-model-sizer report claims qualification")
    return report


def take_snapshot(executable: str) -> dict:
    """The sizer's live resource snapshot."""
    try:
        done = subprocess.run([executable, "snapshot", "--json"], stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise OmpProfileError("plebian-model-sizer could not be run") from exc
    if done.returncode != 0 or len(done.stdout) > 1024 * 1024:
        raise OmpProfileError("plebian-model-sizer snapshot failed")
    try:
        snapshot = json.loads(done.stdout)
    except json.JSONDecodeError as exc:
        raise OmpProfileError("plebian-model-sizer snapshot is not JSON") from exc
    if not isinstance(snapshot, dict):
        raise OmpProfileError("plebian-model-sizer snapshot is not an object")
    return snapshot


def consult_crediting_server(executable: str, report: dict) -> tuple[dict, bool]:
    """Ask again with the running OMP server's load counted as free.

    The server `kilix omp` needs holds the very memory the sizer checks for,
    so once it runs the live answer is no selection. When the only objection
    is free memory and the server on the OMP port has loaded the pinned
    weights at the class's context, the sizer decides again on a snapshot
    where that load is free. Anything else keeps the first answer.
    """
    rule = report.get("hardware_class_rule")
    if report.get("selection") is not None or report.get("reason") != FREE_MEMORY_REASON \
            or not isinstance(rule, dict):
        return report, False
    if served_model() != (qwen.FILE_NAME, rule.get("context_window")):
        return report, False
    credited = credit_server_load(take_snapshot(executable), rule)
    if credited is None:
        return report, False
    with tempfile.TemporaryDirectory(prefix="kilix-omp-") as directory:
        path = Path(directory) / "resources.json"
        path.write_text(json.dumps(credited))
        second = consult(executable, path)
    if second.get("selection") is None:
        return report, False
    return second, True


def _differs(selection: dict, directory: Path, names: list[str]) -> list[str]:
    changed = []
    for name in names:
        try:
            same = (directory / name).read_text() == selection["files"][name]
        except (OSError, UnicodeError):
            same = False
        if not same:
            changed.append(name)
    return changed


def selection_for_launch(*, write: bool, home: Path | None = None) -> dict | None:
    """The assigned selection, or None when this hardware has no assignment.

    A missing sizer means no class was assigned. A sizer that fails is an
    error: the launch must not guess between the assigned profile and the
    old qwen3.8-max flags. `write` is false for a dry run, which neither
    installs the sizer nor writes a profile.
    """
    executable = sizer_executable(ensure=write)
    if executable is None:
        if write:
            note("plebian-model-sizer is unavailable")
        return None
    resources = os.environ.get("PLEBIAN_OMP_RESOURCES")
    try:
        report = consult(executable, Path(resources) if resources else None)
    except SizerTooOld:
        if write:
            note(f"{executable} predates the OMP selection")
        return None
    credited = False
    if not resources:
        report, credited = consult_crediting_server(executable, report)
    selection = report.get("selection")
    if selection is None:
        if write:
            reason = report.get("reason")
            reason = reason if isinstance(reason, str) and len(reason) <= 200 else "no assignment"
            note(f"no local configuration for this hardware ({reason})")
        return None
    check_selection(selection)
    if write:
        if credited:
            note(f"counted the {ROLE} server already running at {SERVER_BASE_URL} "
                 f"(context {selection['context_window']}) as free GPU memory")
        directory = agent_dir(home)
        result = apply_profile(selection, directory)
        changed = _differs(selection, directory, result["preserved"])
        if changed:
            note(f"kept your existing {', '.join(changed)} in {directory}; the sizer's "
                 f"{ROLE} profile was not written over them")
        if not server_listening():
            note(f"nothing is listening at {SERVER_BASE_URL} for {ROLE} "
                 f"(context {selection['context_window']}). Install it with `{qwen.INSTALL}` "
                 f"and serve it with `{serve_command(selection['context_window'])}`. "
                 f"If it asks for a device, add `--device` with the NVIDIA GPU "
                 f"`kilix llama devices` lists")
    return selection


def launch_direct(args: list[str]) -> int:
    """Launch the literal kilix omp command in its new terminal pane."""
    from agent_control import ASK_FLAGS, DEFAULT_MODELS

    executable = shutil.which("omp")
    if executable is None:
        note("OMP is not installed or is missing from PATH")
        return 127
    argv = [executable]
    if args not in (["--help"], ["-h"], ["--version"]):
        selection = selection_for_launch(write=True)
        # Print is a model turn too. Keep an explicit native model, tool or
        # approval configuration intact when callers supply their own options.
        options = {arg.partition("=")[0] for arg in args}
        controls = {"--model", "--models", "--provider", "--tools", "--no-tools",
                    "--approval-mode", "--auto-approve", "--allow-home"}
        default_turn = not args or (args[0] in ("--print", "-p") and options.isdisjoint(controls))
        if default_turn:
            if selection is None:
                argv.extend(["--model", DEFAULT_MODELS["qwen-omp"], *ASK_FLAGS["qwen-omp"]])
            else:
                argv.extend(flag for flag in ASK_FLAGS["qwen-omp"] if not flag.startswith("--tools="))
            if Path.cwd() == Path.home():
                argv.append("--allow-home")
    os.execv(executable, [*argv, *args])


if __name__ == "__main__":
    try:
        sys.exit(launch_direct(sys.argv[1:]))
    except (OmpProfileError, OSError) as error:
        note(str(error))
        sys.exit(1)
