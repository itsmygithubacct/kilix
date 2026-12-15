# Development

`./src` is a submodule of the
[kitty fork](https://github.com/itsmygithubacct/kitty/tree/work/0.2.2-rc2-engine)
(branch `work/0.2.2-rc2-engine`). It's a **full fork** — kilix keeps whatever changes make the
best experience. The clickable-button feature is these Python files:

- `kitty/window_title_bar.py` — draws the keyboard and
  `+ - ← ↑ ↓ → ▢ ✕` in each pane title bar, recording which cells map to which
  kitty action and keeping selected keyboard buttons depressed.
- `kitty/kilix_battery.py`, `kitty/tab_bar.py`, and `kittens/kilix_clock/` —
  draw the clickable thermometer/network/date/time status and its Kilix Temps,
  NetworkManager, calendar/date widgets, and read Linux thermal and battery
  status for the colored indicators in the page strip.
- `kitty/tabs.py` — keeps synchronized-input membership per tab and dispatches
  normal button clicks; a keyboard double-click promotes the individual toggle
  to select-all or deselect-all. Its quadrant drag-to-split hit-test uses the
  pane's true diagonals (rejecting drops on a maximized pane).
- `kitty/keys.c` and `kitty/boss.py` — fan unconsumed native key and IME commit
  events out to the selected peers while preserving each terminal's keyboard
  modes.

The buttons reuse kitty's existing window-title-bar → Python click routing. The fork also
carries quality-of-life fixes on top — e.g. `glfw/linux_notify.c` raises the DBus
notification-server probe timeout to silence a spurious "Notify NoReply" warning at
startup. Branch history: clickable chrome, double-fire fix, DBus-warning fix.

`./third_party/kitty-frame-presenter` pins the independently tested Python
presentation library used by the browser, app panes, and desktop provider.
Keep capture, terminal input, and application policy in Kilix; reusable damage,
transport, composition, and pacing changes belong in that module first.

`../kilix-modules/kitty-pty-broker` is the independent C/POSIX pane-lifetime
library. Kilix owns policy—deciding which windows persist, restoring detached
sessions, and confirming destructive close—while the library owns PTYs,
process groups, socket authentication, resize forwarding, and byte-transparent
replay.

`./third_party/kilix-state` pins both the native crash-safe state
implementation and its Python binding. External desktop providers consume the
binding through `kilix_sdk.state`; Kilix builds the shared library into its
private build directory before launching the provider.

**Build / rebuild:** `kilix --build` (or `./build.sh`). Needs Go ≥ 1.26,
Python ≥ 3.12, plus the
system build deps from [Requirements](install.md#requirements). The binary lands at
`~/.local/gpu_terminal/kilix/build/current/src/kitty/launcher/kitty`. The build
uses an exact committed-source snapshot, refuses a dirty `./src`, and records
that commit as `source-id`, so generated objects and binaries never land in
`./src`. Generation cleanup retains any build containing a live executable, so
long-running terminals survive rebuilds; a later successful build or update
reaps the generation after its last process exits. Put a machine-specific
toolchain environment in `~/.local/gpu_terminal/kilix/config/build.env`. Go package
compilation defaults to one job so the fork can build on memory-constrained
systems; set `KILIX_BUILD_JOBS` to a larger positive integer to trade memory for
build speed. Set `KILIX_PYTHON` in `build.env` when Python 3.12+ is installed
outside the normal `PATH`; the build records its library directory in the
launcher so that an isolated interpreter remains usable at runtime.

> **Python edits are live on the next launch — no rebuild needed.** Only C changes
> require `--build`. To rebind the buttons, edit the action strings in
> `src/kitty/window_title_bar.py`.

## Layout

```
~/.local/gpu_terminal/sources/kilix/
├── kilix              # launcher (this is what you run)
├── kilix-settings     # shared chrome/game settings TUI
├── build.sh           # builds the forked kitty in ./src
├── bootstrap.sh       # pulls the prebuilt kitty (fallback engine)
├── config/            # kitty.conf + kilix icons (kitty.app*.png, kilix-512.png)
├── desktop/           # bundled Kilix 95 compatibility provider
├── src/               # tracked kitty fork; remains clean after builds
├── third_party/       # pinned presenter, content, and state libraries
├── README.md
├── LICENSE            # GPLv3 (kitty is GPLv3)
└── .gitignore
```

## Checking that catalog games start

Dedicated game tabs pass `--hold-on-error` to `kilix games play GAME`.
If a terminal game fails, the tab shows its exit status and waits for Enter.
Successful exits close the tab immediately. Direct shell launches retain
the usual exit behavior.

`kilix games play GAME --setup-only` proves that a game fetches and builds,
not that it starts. Before pinning a game, run the launch smoke check:

```sh
python3 scripts/games-launch-smoke.py --setup            # every catalog game
python3 scripts/games-launch-smoke.py kilix-pong pleb-tower --json result.json
python3 scripts/games-launch-smoke.py --via binary       # installed binaries only
python3 scripts/games-launch-smoke.py --setup --start    # also start play
```

Each game runs through `kilix games play GAME` (or, with `--via binary`, as
the installed executable from its own directory, as the launcher does) inside
a pseudo-terminal that answers as a Kitty-protocol terminal: it has a pixel
size and answers graphics, device-attribute, keyboard-flag, size and
cursor queries. The check never opens a Kilix tab: it removes
`KITTY_LISTEN_ON`, so the launcher boots each game in place. A game passes
when it is still running after `--seconds` (default 6) and has drawn. The
check then tries the game's own quit path followed by `q`, `q` and `y`.
Only text games also use Esc and Ctrl+C as fallback exit keys. The check
reports the key and exit status. `--require-clean-quit`
also fails games that do not exit with status 0 on a key or that leave the
alternate screen or keyboard flags set. It uses the current profile; set
`GPU_TERMINAL_HOME` and the XDG directories to check a fresh one.
`tests/test_games_launch_smoke.py` runs the check against stand-in games in
CI.

`--binary-dir DIR` runs `DIR/GAME` from `DIR` instead: the `bin/` wrappers
of a WSL companion generation, built from the archives
`windows/wsl/catalog_sources.materialize` extracts. With no games named, it
checks every game in `DIR/../game-catalog.json`. A game named by its Kilix
catalog id (a wrapper alias) gets that id's quit path.

With `--start`, the smoke check launches each catalog game a second time to
catch hangs after the title screen. `START_KEYS` lists the route into play
for each game. The test uses a temporary home directory and XDG directories
and stubs the audio players. It sends the start sequence and then presses
Right, Left and Right. Each key must produce a fresh image or visible text.
Graphical games also have to stay open on Ctrl+C at the title, during
play and after Esc. Esc must produce a new frame during play. Inspect the
frame to verify that the menu opened. The 1210 × 820
window also exercises the uneven tile width that froze Kilix Solitaire.

Use `--start-keys enter,enter GAME` to try a sequence. When adding a game,
inspect the frames from a fresh profile to confirm that the keys reach
play, then add the sequence under its catalog ID. The WSL wrapper can
supply this ID as an alias.

## Release checklist

A Kilix release or release candidate is the Debian package built from a
`rcN/X.Y.Z` (or release) commit: `debian/make-source.sh OUTDIR`, then
`dpkg-buildpackage -b` in the tree it writes. Plebian-OS media and
`kilix update` install that package from apt, so this is where the games
gate sits. `make-source.sh` refuses to write the tree unless
`scripts/release-gate.py verify --committed` accepts
`release-artifacts/<debian version>/games-smoke.json`.

1. Set the release version in `debian/changelog` and commit. Every later
   change except under `release-artifacts/` needs a new smoke run.
2. On that clean commit, with `third_party/kilix-content` at its pin, and
   outside a Kilix tab (a plain tmux session or a pty is enough):

   ```sh
   python3 scripts/release-gate.py run
   ```

   This is `scripts/games-launch-smoke.py --setup --seconds 8
   --reply-delay-ms 1500 --require-clean-quit --start` over every git game in the
   pinned catalog, through `kilix games play` with the current profile. Each
   installed checkout must be at its catalog pin. Then it builds every WSL
   companion game from its verified archives (`windows/wsl/catalog_sources`
   and `setup.build_games`, cached under `~/.cache/kilix-release-gate`) and
   runs the same check on them with `--binary-dir` and a throwaway HOME. It
   writes the report and exits non-zero if any game failed.
3. Commit the report: `git add release-artifacts && git commit`. That commit
   is the release commit; tag or branch it.
4. Build: `debian/make-source.sh OUT && (cd OUT/kilix-<version> &&
   dpkg-buildpackage -b)`. The tree's `debian/games-gate` records the report
   and its sha256. Publish the report with the release notes.

`verify` accepts a report only if it passed, finished within 14 days
(`--max-age-days`), used at least 8 seconds and a 1500 ms late graphics
answer, and was made on this source. That means the same Kilix commit, or
one whose only later changes are under `release-artifacts/`. It also means
the same kilix-content commit and catalog bytes and the same WSL source pins.
Every catalog game must be listed at its pin, and each must have started,
quit with status 0 on a key and restored the terminal. Every game in the
smoke script's `START_KEYS` must also have been started and kept drawing in
play (`"played": true`), in both halves. `--no-wsl` (on both
`run` and `verify`) leaves out the WSL half; a release report includes it.

A development package of an `UNRELEASED` version that is not a bare release
or RC version (for example `0.2.4~rc2+nvr1`) may be built with
`KILIX_GAMES_GATE=skip`. Its tree then records `skipped` in
`debian/games-gate`. `make-source.sh` refuses the skip for `X.Y.Z`,
`X.Y.Z~rcN` and any version with a distribution other than `UNRELEASED`.

The Windows preview's release path is the `windows-v*` tag workflow. Its
`games` job installs the companion built from the same pinned archives and
runs the smoke check on every game with `--binary-dir`. The native package
and draft-release jobs need that job, and the report is kept as the
`kilix-games-smoke-<sha>` workflow artifact.
