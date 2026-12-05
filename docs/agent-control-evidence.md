# Agent-control evidence

`kilix agent-control deliver` is at most once. The private receipt is written
before the first paste or key. A later call with the same message ID inspects
that receipt. It does not paste again, and it does not press the submit key
again.

Public JSON `status` is the receipt phase. `evidence_level` says what proved
it:

| `status` | `evidence_level` | Meaning |
| --- | --- | --- |
| `pasting` | `staged` | The text was sent. The submit key was not. |
| `submitting` | `uncertain` | The submit key was sent, or was about to be sent, and the result is not proven. |
| `submitted` | `screen` | The composer is empty and the marker is in the visible history. |
| `deferred` | `screen` | Codex accepted a Tab defer (`Queued follow-up`). |
| `confirmed` | `log` | The agent's own user-message log contains `[kilix-message:ID]`. |
| `queued` | `queued` | Claude shows `Press up to edit queued messages`. |
| `uncertain` | `uncertain` | A receipt exists and the attempt is not proven. |

`delivery_verified` is true for `submitted`, `deferred` and `confirmed`. It is
false for `queued`. A queued result is not a failure: the command exits 0.
`queued` is not Codex's `Queued follow-up` defer.

Screen proof stays `submitted` when the log is absent. Confirmation is one
non-blocking read after the screen is proven. A missing log does not add
another wait and does not change a screen-proven delivery.

Claude may collapse a long paste to `❯ [Pasted text #N]`. That exact composer
text is accepted as staged, the submit key is pressed once, and the delivery
becomes `confirmed` only when the log contains the marker. A paste token that
was already on screen before the paste is not ours. If the log never arrives,
status stays `uncertain`, the phase stays `submitting`, and a retry does not
send the text or the key again. A retry may upgrade `submitting` to
`confirmed` or `queued` by observation only.

A ghost suggestion is not typed text. Claude's faint suggestion stays an
occupied composer. Grok's ghost is italic truecolor grey 88,88,88
(`ESC[3;38:2:88:88:88m`), often with a footer offering Tab or Right to accept
it. A ghost-only Grok composer is empty, so delivery types over it. Enter is
not pressed until the typed text, or Claude's paste token, is visible. Tab is
never sent to Grok, and `--mode defer` is refused because Tab would accept the
ghost.

Dialog answers use a separate ledger, `kilix/agent-dialog`. The option key is
the option number, never Enter. If the dialog is already closed and the
composer contains only that digit, Ctrl-U is sent once and the digit must
leave. A dialog that stays open after its option key is not keyed again.

`status` and `watch` report `busy`, `idle`, `dialog`, an error or usage limit,
`exited`, or `gone`. Plain busy/idle flips are not watch lines. The first
observation is printed. For Claude, a single resolved transcript also supplies
`model` and `permission_mode`. An API error on an idle composer stays `idle`
and is reported.

Tmux targets use the same ledger. Literal text is `send-keys -l`, the submit
key is `send-keys Enter`, and the screen is `capture-pane -p -J -e`.

Log confirmation reads the agent files and does not launch an agent.

- Claude: `~/.claude/sessions/<pid>.json` names `sessionId`. The transcript is
  `~/.claude/projects/*/<sessionId>.jsonl`. The project directory follows the
  agent's cwd, and a cwd reached through a symlink is logged under the resolved
  path, so every project directory is searched for that session id.
- Grok: an open `events.jsonl` under `~/.grok/sessions/` for the grok process
  or one of its children names the session directory. The sibling
  `updates.jsonl` is the record. Only `user_message_chunk` text counts.
- Codex: `state_5.sqlite` threads are matched by cwd and start time, read
  only. The rollout's user message is the evidence. Thread title, preview and
  first-message columns are not.

Current Grok agent-host processes do not hold `events.jsonl`. The process or
a child holds `~/.grok/agent-host/sessions/<id>/session.sqlite`. The submitted
prompt is the `prompt` field in `~/.grok/sessions/<cwd>/prompt_history.jsonl`
for that session id. A prompt recorded for a different session does not
confirm. The older open `events.jsonl` and its `updates.jsonl`
`user_message_chunk` text still confirm when that file is the one open.

`resource_exhausted` and `High Load` are errors on an idle screen, as a rate
limit is. Watch prints the change.

A queue phrase finishes an attempt only when the composer is empty and the
message is not already in history. History that contains the message is
submitted, or confirmed when the agent log has it. A queued receipt becomes
confirmed when a later read of that log has the message, and that read sends
no key. A phrase that is still on screen while the draft remains in the
composer leaves the attempt unresolved, and a retry does not report it queued.

A Grok frame may have blanks after the right-hand border. Those blanks and
the border are not typed text.

A tmux target is passed as `=NAME:`. That form matches the session name and
not a longer name that only begins with it.
