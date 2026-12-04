# Client startup and initialization

The helper starts interactive `codex`, `claude`, `kimi`, `grok` or
`qwen-omp` (the sizer's selection when this hardware is assigned, otherwise
`omp --model qwen3.8-max` unless `--model` is given) directly,
with an optional `--model MODEL` (never starting with `-`).
- OMP hardware selection: before starting qwen-omp, Kilix asks its pinned
  `plebian-model-sizer recommend omp`. When the sizer selects a configuration
  (one NVIDIA GPU of about 6 GB: `llama.cpp/qwen3.5-4b-q4_k_m` at context
  32,768 with `read`, `bash`, `edit` and `write`), Kilix writes
  `~/.omp/agent/config.yml`, `SYSTEM.md` and `models.yml` when none of them
  exists, never overwrites one, and passes neither `--model qwen3.8-max` nor a
  `--tools` list. The model is served on `127.0.0.1:18084` by
  `kilix llama serve --model-id qwen3.5-4b-q4km --port 18084` after
  `kilix models install qwen3.5-4b-q4km`. With no sizer, or no selection for
  the hardware, the flags below apply unchanged.
- Approvals: a client's approval-skip flag is added only with
  `--coding-yolo`, and then only when Kilix's coding-yolo setting is on.
  Otherwise omp, which approves every tool by default, is started with
  `--approval-mode=always-ask` and a `--tools` allow-list containing only the
  tools omp 18.3.2 loads under its default configuration, minus `task`.
  Omp 18.3.2's task executor forces `tools.approvalMode: yolo` for its child
  agents, irrespective of the parent's approval mode; removing `task` is the
  supported command-line restriction that closes that path.
- A launch prompt is passed only with `--prompt`: one line whose first
  non-space character is never `/`, `!`, `#`, `@`, or `-`. Every one-word
  prompt is refused for every client, because the
  whole positional argv item could be a listed or hidden subcommand (`claude
  rc`, `codex cloud-tasks`, `grok share`). Multi-word prompts are additionally
  checked against subcommands read from `--help`. An omp prompt has no
  `@file` words.
- `--resume ID` resumes that session id.
- `--trust-folder` records the client's own trust for exactly `--cwd`
  first: claude's config under its own lock, codex's `config.toml` (checked
  before it is replaced), grok's own `--trust`; a symlinked or malformed file
  is left alone. Grok's installed folder-trust implementation records the git
  worktree/repository root when launched inside a repository (and covers its
  subdirectories, but not a nested checkout); outside Git it records the
  launch directory. Consequently Grok trust is refused when `--cwd` is below
  a Git repository root (the caller's `GIT_*` environment is ignored for this check, and a directory inside a jj workspace must be the workspace root); use the repository root itself, or a directory outside
  every repository.

It changes no other global setting. `--agent-arg` is a per-client allow-list,
and every value is one literal, self-contained argv item (not a shell
expression): Grok accepts `--effort=LEVEL`; qwen-omp accepts
`--thinking=LEVEL`; Claude, Codex, and Kimi accept none. Directory-widening
arguments are deliberately unavailable, and Codex 0.157 has no `--effort`.
All other values are refused.

| Client | Startup detail |
| --- | --- |
| Codex | `--model` selects this launch's model; the working directory comes from the pane launch. Do not use `codex exec` when an interactive coding session was requested. |
| Claude Code | `--model` is launch-scoped. Avoid `-p`/`--print`, which exits after a response. Don't replace user prompts with `--system-prompt`. |
| Kimi Code | `--model` takes a configured alias. Current `-p`/`--prompt` is non-interactive, so start the TUI first and submit initialization after it is ready. Legacy kimi-cli flags differ. The helper refuses `--prompt` and `--resume` for kimi. |
| Grok Build | `--model`/`-m`; `--resume ID`; a positional launch prompt; `--always-approve` is its approval skip; `--trust` records its own folder trust. |
| qwen-omp | `omp --model qwen3.8-max`; `--resume=ID`; positional messages; `--auto-approve` is its approval skip. Without yolo, `--approval-mode=always-ask` and an explicit default-enabled tool list without `task` prevent its always-yolo task subagents. Optional-by-default `github`, `security_scan`, checkpoint/context-management, autolearn/skill, and memory tools are omitted because omp removes them from its registry and rejects them in `--tools`; so are `ast_grep`, `find`, `ask` and `ida`, which omp 18.3.2 itself rejects in `--tools` outside a UI or without the matching install. The list was proven against omp 18.3.2 with a scratch HOME: `omp -p --tools=<list>` passes tool validation and stops only at the missing API key. `--allow-home` when started in `~`; no folder-trust prompt. |

Use the same post-startup initialization sequence for all three: inspect the
foreground client and UI, resolve any user-owned login/trust choices, submit
the initialization, then verify acknowledgement. A caller's approval policy
does not grant permission to disable the new session's own approvals.

For a long prompt, create a private file using the coding agent's file-editing
tool in a user-approved workspace or task-state directory. Keep it out of
commits and publication. Its path must be readable from the target session;
do not assume container/remote paths refer to the same filesystem. A short
bootstrap can say: “Read /absolute/path/initial.txt as my initialization prompt
and carry out that task.” Preserve the exact original file contents and verify
that it was read. Do not include credentials in the bootstrap or process argv.

When resuming a specific old conversation was explicitly requested, first
confirm its identity and absence of a conflicting live owner. Consult that
client's installed resume help; never substitute `--continue`/`--last` for a
specific session ID. Reporting a new session as a resumed conversation is an
error even if it uses the same directory and model.

Official references, checked 2026-09-08:

- [Codex models](https://learn.chatgpt.com/docs/models)
- [Claude CLI](https://code.claude.com/docs/en/cli-reference)
- [Kimi CLI](https://www.kimi.com/code/docs/en/kimi-code-cli/reference/kimi-command.html)
