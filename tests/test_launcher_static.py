import json
import os
import pathlib
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

# The suite runs both as `discover -s tests` (bare module names) and as
# `-m unittest tests.<module>` (package), so name this directory explicitly.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _env_support import sandbox_env  # noqa: E402


ROOT = Path(__file__).resolve().parents[1]


class KilixLauncherTests(unittest.TestCase):
    def test_launcher_parses(self):
        subprocess.run(["bash", "-n", "kilix"], cwd=ROOT, check=True)

    def test_telemetry_uses_the_pinned_shared_component(self):
        launcher = (ROOT / "kilix").read_text()
        helper = ROOT / "scripts" / "kilix-telemetry.sh"
        modules = (ROOT / ".gitmodules").read_text()
        subprocess.run(["bash", "-n", str(helper)], cwd=ROOT, check=True)
        self.assertIn("third_party/kilix-telemetry", modules)
        self.assertIn("KILIX_TELEMETRY_RUNTIME", launcher)
        self.assertIn('kilix-telemetry.sh" start', launcher)
        self.assertIn("telemetry)", launcher)
        self.assertEqual(
            subprocess.run(
                ["git", "-C", "third_party/kilix-telemetry", "rev-parse", "HEAD"],
                cwd=ROOT,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip(),
            "751c7bb240396f7554ae583899e02ee3d248784d",
        )

        with tempfile.TemporaryDirectory() as tmp:
            environment = sandbox_env(
                KILIX_TELEMETRY_RUNTIME=str(Path(tmp) / "runtime"))
            result = subprocess.run(
                [str(helper), "snapshot", "--direct", "--no-processes"],
                cwd=ROOT,
                env=environment,
                check=True,
                capture_output=True,
                text=True,
            )
            snapshot = json.loads(result.stdout)
            self.assertGreater(snapshot["system"]["logical_cpus"], 0)

    def test_telemetry_start_does_not_trust_an_exited_writers_record(self):
        helper = ROOT / "scripts" / "kilix-telemetry.sh"
        with tempfile.TemporaryDirectory() as tmp:
            runtime = Path(tmp) / "runtime"
            environment = sandbox_env(KILIX_TELEMETRY_RUNTIME=str(runtime))
            subprocess.run(
                [str(helper), "serve", "--once", "--quiet"],
                cwd=ROOT,
                env=environment,
                check=True,
            )
            stale = subprocess.run(
                [str(helper), "status"],
                cwd=ROOT,
                env=environment,
                capture_output=True,
                text=True,
            )
            self.assertEqual(stale.returncode, 1)

            subprocess.run(
                [str(helper), "start"], cwd=ROOT, env=environment, check=True
            )
            daemon_pid = None
            running = False
            try:
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    status = subprocess.run(
                        [str(helper), "status"],
                        cwd=ROOT,
                        env=environment,
                        capture_output=True,
                        text=True,
                    )
                    if status.returncode == 0:
                        running = True
                        daemon_pid = int(
                            (runtime / "telemetry-v1.lock").read_text().strip()
                        )
                        break
                    time.sleep(0.05)
            finally:
                if daemon_pid is None:
                    try:
                        daemon_pid = int(
                            (runtime / "telemetry-v1.lock").read_text().strip()
                        )
                    except (OSError, ValueError):
                        pass
                if daemon_pid is not None:
                    try:
                        os.kill(daemon_pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
            self.assertTrue(running)

    def test_temps_command_uses_the_unified_utility_installer(self):
        launcher = (ROOT / "kilix").read_text()
        installer = (ROOT / "scripts" / "install-kilix-temps.sh").read_text()
        self.assertIn("temps|temperature|temperatures)", launcher)
        self.assertIn("--install-only", launcher)
        self.assertIn("install-kilix-tui-utils.sh", launcher)
        self.assertIn("KILIX_TUI_UTILS_PREFIX", launcher)
        self.assertIn("install-kilix-tui-utils.sh", installer)
        self.assertNotIn(".kilix-temps-sources", installer)

    def test_memory_command_uses_the_unified_utility_installer(self):
        launcher = (ROOT / "kilix").read_text()
        installer = (
            ROOT / "scripts" / "install-kilix-memory.sh"
        ).read_text()
        self.assertIn("memory|mem|ram)", launcher)
        self.assertIn("--install-only", launcher)
        self.assertIn("install-kilix-tui-utils.sh", launcher)
        self.assertIn("KILIX_TUI_UTILS_PREFIX", launcher)
        self.assertIn("install-kilix-tui-utils.sh", installer)
        self.assertNotIn(".kilix-memory-sources", installer)

    def test_tmux_command_uses_the_pinned_tui_installer(self):
        launcher = (ROOT / "kilix").read_text()
        installer = (ROOT / "scripts" / "install-tmux-tui.sh").read_text()
        rules = (ROOT / "debian" / "rules").read_text()
        control = (ROOT / "debian" / "control").read_text()
        self.assertIn("tmux|tmux-manager|tmux-tui)", launcher)
        self.assertIn("install-tmux-tui.sh", launcher)
        self.assertIn("_kilix_prefer_installed_tmux_tui", launcher)
        self.assertIn("apt install tmux-tui", launcher)
        self.assertIn(
            "kilix mux: needs tmux (session multiplexing) — not found; apt install tmux",
            launcher,
        )
        self.assertIn(
            "needs tmux (session multiplexing) — not found; apt install tmux",
            launcher,
        )
        self.assertIn("TMUX_TUI_REF", installer)
        self.assertIn("TMUX_CLI_REF", installer)
        self.assertIn("--with-tb", installer)
        self.assertIn("rm -f $(K)/scripts/install-tmux-tui.sh", rules)
        self.assertIn("Recommends: kilix-multiplexer, tmux", control)

    def test_bare_tmux_uses_an_installed_manager_or_names_the_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bindir = root / "bin"
            bindir.mkdir()
            stamp = root / "stamp"
            manager = bindir / "tmux-tui"
            manager.write_text(
                "#!/bin/sh\n"
                "printf 'manager:%s\\n' \"$*\" > \"$TMUX_TUI_STAMP\"\n"
                "exit 0\n"
            )
            manager.chmod(0o755)
            env = sandbox_env(
                HOME=str(root / "home"),
                PATH=f"{bindir}:/usr/bin:/bin",
                TMUX_TUI_STAMP=str(stamp),
            )
            env.pop("TMUX", None)
            for command in (("tmux",), ("tmux-manager", "--flag"), ("tmux-tui",)):
                stamp.unlink(missing_ok=True)
                result = subprocess.run(
                    ["bash", str(ROOT / "kilix"), *command],
                    cwd=root,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(stamp.read_text(),
                                 "manager:" + " ".join(command[1:]) + "\n")
                self.assertFalse((root / "home").exists())

            stamp.unlink(missing_ok=True)
            helped = subprocess.run(
                ["bash", str(ROOT / "kilix"), "tmux", "--help"],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(helped.returncode, 0, helped.stderr)
            self.assertIn("type TARGET TEXT --wait SECONDS", helped.stdout)
            self.assertFalse(stamp.exists())

            packaged = root / "packaged-tree"
            packaged.mkdir()
            target = packaged / "kilix"
            target.write_bytes((ROOT / "kilix").read_bytes())
            target.chmod(0o755)
            (packaged / "PACKAGED").write_text("deb\n")
            bare = sandbox_env(
                HOME=str(root / "home"),
                PATH="/usr/bin:/bin",
            )
            bare.pop("TMUX", None)
            for command in (("tmux",), ("tmux-tui",)):
                missing = subprocess.run(
                    ["bash", str(target), *command],
                    cwd=root,
                    env=bare,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                self.assertEqual(missing.returncode, 1, missing.stderr)
                self.assertEqual(missing.stderr.strip(), "apt install tmux-tui")
                self.assertFalse((root / "home").exists())

    def test_games_play_is_advertised_and_host_owned(self):
        """`kilix games play GAME` is a cross-repo contract.

        The TUI desktop and the walkable desktops detect the verb from the
        usage line `kilix games help` prints, so the word `play` appearing
        there is load-bearing, not cosmetic. The launch itself must go
        through the host's own desktop games module with the SDK on the
        path — one implementation of install-and-boot for every desktop.
        """
        launcher = (ROOT / "kilix").read_text()
        self.assertIn("play GAME", launcher)
        self.assertIn('desktop/games.py" "$@"', launcher)
        self.assertIn('PYTHONPATH="$KILIX_HOME/config', launcher)

    def test_power_runs_the_frozen_session_argvs(self):
        """`kilix power` mirrors kilix-tui-utils' privileged.py verbatim.

        Desktops own their confirmation UX; the host owns the argvs. These
        three commands are the frozen contract every desktop's power menu
        runs, so they are pinned as text.
        """
        launcher = (ROOT / "kilix").read_text()
        self.assertIn("power|--power)", launcher)
        self.assertIn('loginctl terminate-session "${XDG_SESSION_ID:-}"',
                      launcher)
        self.assertIn("systemctl reboot", launcher)
        self.assertIn("systemctl poweroff", launcher)

    def test_launcher_alias_reaches_the_catalog_tui(self):
        launcher = (ROOT / "kilix").read_text()
        self.assertIn("launcher|--launcher)", launcher)
        self.assertIn("kilix-launcher", launcher)

    def test_rollout_resume_is_a_verb_resolved_at_the_installed_prefix(self):
        """`kilix rollout-resume` must never fall through to the engine.

        An unknown word after `kilix` becomes the child command of a kitty
        window, spawned from kitty's own PATH — which has never carried
        ~/.local/bin — so the tab died childless with no words. The verb
        resolves the pinned closure's installed path absolutely, the way
        temps and memory do, and a missing tool fails with the path named.
        """
        launcher = (ROOT / "kilix").read_text()
        self.assertIn("rollout-resume|rollout)", launcher)
        self.assertIn("rollout log --pane PANE_ID", launcher)
        self.assertIn(
            '_rollout_installed="${KILIX_TUI_UTILS_PREFIX:-$HOME/.local}'
            '/bin/kilix-rollout-resume"', launcher)
        self.assertIn(
            "kilix rollout-resume: installer did not create "
            "$_rollout_installed", launcher)
        self.assertIn('exec "$_rollout_installed" "$@"', launcher)

    def test_every_tui_utils_verb_execs_the_prefix_path_absolutely(self):
        """The temps/memory pattern, pinned for the whole family.

        No verb that hands off to a kilix-tui-utils tool may exec a bare
        name and trust PATH: desktop launch contexts run without
        ~/.local/bin, and a bare exec there is a corpse, not a launch.
        """
        launcher = (ROOT / "kilix").read_text()
        for tool in ("kilix-temps", "kilix-memory", "kilix-launcher",
                     "kilix-volume", "kilix-rollout-resume"):
            self.assertIn(
                f'"${{KILIX_TUI_UTILS_PREFIX:-$HOME/.local}}/bin/{tool}"',
                launcher, tool)
        # And none of them may resolve through `command -v` alone: the only
        # remaining `command -v kilix-*` sites must all be followed by a
        # prefix fallback (voice tools, bonsai, switch) or be reporting-only.
        self.assertNotIn('command -v kilix-volume', launcher)
        self.assertNotIn('command -v kilix-rollout-resume', launcher)

    def test_switch_and_bonsai_fall_back_to_the_installed_prefix(self):
        launcher = (ROOT / "kilix").read_text()
        self.assertIn(
            '_switch_bin="${KILIX_TUI_UTILS_PREFIX:-$HOME/.local}'
            '/bin/kilix-switch"', launcher)
        self.assertIn('"$_KILIX_BONSAI_PREFIX/bin/kilix-bonsai"', launcher)

    def test_panes_uses_the_guarded_host_launcher(self):
        launcher = (ROOT / "kilix").read_text()
        self.assertIn("panes|pane-center)", launcher)
        self.assertIn('exec python3 -B "$KILIX_HOME/config/pane_center_launch.py" "$@"', launcher)
        self.assertNotIn('exec python3 "$_panes_src"', launcher)

    def test_desktop_provider_knobs_are_wired(self):
        text = (ROOT / "kilix").read_text()
        for provider in ["auto)", "builtin)", "external)", "command|custom)", "none|off|disabled)"]:
            self.assertIn(provider, text)
        self.assertIn("KILIX_DESKTOP_COMMAND", text)
        self.assertIn("KILIX_DESKTOP_NAME", text)
        self.assertIn('sh -c "$KILIX_DESKTOP_COMMAND"', text)
        self.assertIn('--tab-title "${KILIX_DESKTOP_NAME:-desktop}"', text)

    def test_update_supports_kilix_ref(self):
        text = (ROOT / "kilix").read_text()
        self.assertIn('if [ -n "${KILIX_REF:-}" ]; then', text)
        self.assertIn("'FETCH_HEAD^{commit}'", text)
        self.assertIn('-c submodule.recurse=false', text)
        self.assertIn('checkout --detach "$_target"', text)
        self.assertIn('config --local submodule.recurse true', text)
        self.assertIn("status --porcelain --untracked-files=normal", text)
        self.assertIn("KILIX_TRUST_EXISTING_CHECKOUT", text)
        self.assertIn('merge --ff-only "origin/$_branch"', text)
        self.assertIn("fork rebuild failed", text)

    def test_stack_update_walks_the_presence_gated_ladder(self):
        # `kilix update --stack` is the one blessed update surface: the
        # whole-stack script, else pleb, else kilix itself — the same ladder
        # the reference desktop's System menu gates on presence.
        text = (ROOT / "kilix").read_text()
        self.assertIn("--stack)", text)
        self.assertIn("/usr/local/bin/plebian-os-update", text)
        self.assertIn('"$GPU_TERMINAL_SOURCE_HOME/pleb/bin/pleb"', text)
        self.assertIn('"$HOME/pleb/bin/pleb"', text)
        self.assertIn("no stack updater present", text)

    def test_games_play_drives_the_bundled_installer_backend(self):
        # Install-and-boot by id must live host-side, backed by the same
        # content module `kilix install` drives — no kilix-95 checkout, no
        # second installer.
        text = (ROOT / "kilix").read_text()
        self.assertIn("play)", text)
        self.assertIn('exec python3 "$KILIX_HOME/desktop/games.py"', text)
        self.assertIn("play GAME", text)
        self.assertIn("--setup-only", text)

    def test_power_mirrors_the_frozen_privileged_argvs(self):
        # The argv list is a frozen contract shared with kilix-tui-utils'
        # src/kilix_tui/privileged.py power_actions(). It must stay exactly
        # these three commands, and the verb itself must not prompt.
        text = (ROOT / "kilix").read_text()
        self.assertIn("power|--power)", text)
        self.assertIn(
            'exec loginctl terminate-session "${XDG_SESSION_ID:-}"', text)
        self.assertIn("exec systemctl reboot", text)
        self.assertIn("exec systemctl poweroff", text)
        self.assertIn("privileged.py", text)      # names the mirror
        self.assertIn('"power: $_status_power"', text)  # status reports it
        power_case = text.split("power|--power)")[1].split(";;")[0]
        self.assertNotIn("read ", power_case)     # no prompting, ever

    def test_fingerlock_verb_is_host_owned_and_installs_lazily(self):
        # `kilix fingerlock` is the one host-side owner of fingerprint reader
        # access: read-only USB discovery, a lazy Debian install through one
        # fixed apt-get argv run as root, and fprintd over D-Bus behind
        # polkit. Desktops delegate here rather than each shelling out to
        # fprintd-* or apt on their own.
        text = (ROOT / "kilix").read_text()
        self.assertIn("fingerlock|--fingerlock|fingerprint)", text)
        case = text.split("fingerlock|--fingerlock|fingerprint)")[1].split(";;")[0]
        self.assertIn('exec python3 -B "$KILIX_HOME/config/fingerlock.py"', case)
        module = (ROOT / "config" / "fingerlock.py").read_text()
        self.assertIn('INSTALL_ARGV: tuple[str, ...] = ("apt-get", "install", "-y", "--no-install-recommends")',
                      module)
        self.assertIn('PACKAGES: tuple[str, ...] = ("fprintd",)', module)
        self.assertNotIn("PAM_PACKAGES", module)
        self.assertNotIn("--pam", module)
        for action in ("ensure", "status", "doctor", "install", "list", "enroll", "verify", "delete",
                       "init", "passwd", "lock", "unlock", "password", "forget", "agent"):
            self.assertIn(f'subparsers.add_parser("{action}"', module)
        self.assertNotIn("os.open(", module)   # the reader's USB node is never opened
        # The custody agent is a separate root process: the key never comes from
        # anywhere but a passphrase or a verify-match, and it runs hardened.
        agent = (ROOT / "config" / "fingerlock_agent.py").read_text()
        self.assertIn('if session.result != "verify-match":', agent)
        self.assertIn("SO_PEERCRED", agent)
        for hardening in ("NoNewPrivileges=yes", "ProtectHome=yes", "LimitCORE=0", "SocketMode=0600"):
            self.assertIn(hardening, (ROOT / "config" / "fingerlock_install.py").read_text())
        self.assertIn('LOCKER_PACKAGES: tuple[str, ...] = ("python3-nacl",)',
                      (ROOT / "config" / "fingerlock_locker.py").read_text())

    def test_security_password_status_is_machine_readable(self):
        text = (ROOT / "kilix").read_text()
        self.assertIn("security|--security)", text)
        self.assertIn("password-status)", text)
        self.assertIn("/usr/local/sbin/plebian-os-passwd", text)
        for line in ("password: default", "password: not-default",
                     "password: unknown (no plebian-os-passwd helper)"):
            self.assertIn(line, text)

    def test_launcher_alias_uses_the_unified_utility_installer(self):
        # `kilix launcher` opens the catalog TUI with the same
        # install-on-first-use pattern as temps/memory.
        text = (ROOT / "kilix").read_text()
        self.assertIn("launcher|--launcher)", text)
        launcher_case = text.split("launcher|--launcher)")[1]
        self.assertIn("install-kilix-tui-utils.sh", launcher_case)
        self.assertIn("bin/kilix-launcher", launcher_case)
        self.assertIn("--install-only", launcher_case)

    def test_laptop_verb_owns_the_run_registry_contract(self):
        # `kilix laptop list|open PROFILE|status|close PROFILE` is the one
        # host-side implementation of the shared laptop convention; the
        # desktops delegate to it behind a probe. The run registry rules —
        # run/<profile-id>.pid, a real kill(pid, 0) liveness check, stale
        # files deleted on sight — live in config/laptop.py and must stay
        # written down there, because two C desktops and the launcher TUI
        # mirror them.
        text = (ROOT / "kilix").read_text()
        self.assertIn("laptop|--laptop)", text)
        laptop_case = text.split("laptop|--laptop)")[1].split(";;")[0]
        self.assertIn('exec python3 "$KILIX_HOME/config/laptop.py"',
                      laptop_case)
        module = (ROOT / "config" / "laptop.py").read_text()
        self.assertIn("run/<profile-id>.pid", module)
        self.assertIn("os.kill(pid, 0)", module)      # never the file alone
        for token in ("open PROFILE", "close PROFILE", "status", "list"):
            self.assertIn(token, module)

    def test_ls_lists_live_tabs_via_kitty_remote_control(self):
        launcher = (ROOT / "kilix").read_text()
        remote = (ROOT / "config" / "remote.py").read_text()
        # Assert each verb dispatches, not the exact alternation. Written as one
        # literal, this broke the day `pane` and `tab` were added between
        # `fullscreen` and `new-pane` -- which is a legitimate change the test
        # should not have opposed. The verbs that must keep working are the
        # point; their order in the case statement is not.
        dispatch = next(
            line for line in launcher.splitlines()
            if line.strip().startswith("ls|focus|watch|fullscreen|")
            and line.rstrip().endswith(")")
        )
        cases = [tok.strip() for tok in dispatch.strip().rstrip(")").split("|")]
        for verb in ("ls", "focus", "watch", "fullscreen",
                     "new-pane", "split", "new-tab", "new-page"):
            self.assertIn(verb, cases,
                          f"{verb} must keep dispatching; AGENTS.md has taught it")
        for verb in ("pane", "tab"):
            self.assertIn(verb, cases,
                          f"{verb} is the 0.2.1 verb and must dispatch")
        self.assertIn('KILIX_KITTEN="$KITTEN" exec python3 "$KILIX_HOME/config/remote.py"', launcher)
        # The verb keeps the surface -- the flag and the column headings --
        # and the library keeps the engine query.  Asserting each marker where
        # it now lives is what pins the split; asserting the query against
        # remote.py would pass again the moment a transport crept back in.
        self.assertIn('"--panes"', remote)
        self.assertIn('"TAB_ID"', remote)
        self.assertIn('"PANE_ID"', remote)
        panes = (ROOT / "config" / "kilix_sdk" / "panes.py").read_text()
        self.assertIn('_run(["ls"]', panes)
        self.assertIn('"foreground_processes"', panes)
        # And the rule itself: the verbs hold no transport of their own.
        self.assertNotIn("subprocess", remote)
        self.assertNotIn("run_kitten", remote)

    def test_screen_size_command_is_wired(self):
        launcher = (ROOT / "kilix").read_text()
        self.assertIn("screen-size|font-size)", launcher)
        self.assertIn("_kilix_screen_size_cmd", launcher)
        self.assertIn("font_size", launcher)
        self.assertIn("KILIX_CONFIG_DIRECTORY", launcher)
        self.assertIn("set-font-size --all", launcher)
        self.assertIn("load_config_file", launcher)

    def test_runtime_config_is_outside_the_checkout(self):
        launcher = (ROOT / "kilix").read_text()
        settings = (ROOT / "desktop" / "apps" / "settings.py").read_text()
        self.assertIn('KILIX_USER_CONFIG_DIRECTORY="$KILIX_CONFIG_HOME"', launcher)
        self.assertIn("include .kilix-defaults.conf", launcher)
        self.assertIn("_kilix_refresh_managed_link", launcher)
        self.assertNotIn("_kilix_finish_config_migration", launcher)
        self.assertNotIn("_kilix_migrate_directory", launcher)
        self.assertIn('export KILIX_ENV_CONFIG=', launcher)
        self.assertIn('from kilix_sdk.paths import config_dir', settings)
        self.assertIn('KILIX_CACHE_HOME="${KILIX_CACHE_HOME:-$KILIX_STORAGE_HOME/cache}"', launcher)
        self.assertIn('FORK="$KILIX_BUILD_DIRECTORY/current/src/kitty/launcher/kitty"', launcher)

    def test_source_and_provider_storage_are_separate(self):
        launcher = (ROOT / "kilix").read_text()
        settings = (ROOT / "desktop" / "apps" / "settings.py").read_text()
        self.assertIn(
            'GPU_TERMINAL_SOURCE_HOME="${GPU_TERMINAL_SOURCE_HOME:-$HOME/.local/gpu_terminal/sources}"',
            launcher)
        self.assertIn(
            'KILIX95_DIR="${KILIX95_DIR:-$GPU_TERMINAL_SOURCE_HOME/kilix-desktops/kilix-95}"',
            launcher)
        self.assertIn(
            'KILIX95_STORAGE_HOME="${KILIX95_STORAGE_HOME:-$GPU_TERMINAL_HOME/kilix-95}"',
            launcher)
        self.assertIn('--env "KILIX95_DATA_HOME=$KILIX95_DATA_HOME"', launcher)
        self.assertIn(
            'default="~/.local/gpu_terminal/sources/kilix-desktops/kilix-95"', settings)

    def test_runtime_roots_are_not_loaded_from_persisted_config(self):
        launcher = (ROOT / "kilix").read_text()
        loader = launcher.split("_kilix_load_env_file()", 1)[1].split(
            "_kilix_load_env_file \"$KILIX_DEFAULT_CONFIG_DIRECTORY", 1)[0]
        self.assertNotIn("KILIX_STORAGE_HOME|", loader)
        self.assertNotIn("KILIX95_STORAGE_HOME|", loader)
        self.assertIn("_KILIX_ENV_EXPLICIT", loader)
        self.assertIn("[[ ! -v $_key ]]", loader)

    def test_authoritative_provider_contract_is_enforced(self):
        launcher = (ROOT / "kilix").read_text()
        self.assertIn("check-desktop-provider.py", launcher)
        self.assertIn("external authoritative provider", launcher)
        self.assertIn("KILIX95_ALLOW_MUTABLE_REF", launcher)
        self.assertIn("KILIX95_ALLOW_UNPINNED_INSTALL", launcher)
        self.assertIn('fetch --force origin "$KILIX95_REF"', launcher)
        self.assertIn("'FETCH_HEAD^{commit}'", launcher)

    def test_external_provider_gets_pinned_state_library(self):
        launcher = (ROOT / "kilix").read_text()
        helper = (ROOT / "scripts" / "build-state-library.sh").read_text()
        self.assertIn('"$KILIX_HOME/scripts/build-state-library.sh"', launcher)
        self.assertIn('export KILIX_STATE_LIBRARY', launcher)
        self.assertIn('--env "KILIX_STATE_LIBRARY=${KILIX_STATE_LIBRARY:-}"',
                      launcher)
        self.assertIn('third_party/kilix-state', helper)
        self.assertIn('BUILD_DIR="$STATE_BUILD"', helper)

    def test_clickable_chrome_status_items_are_wired(self):
        battery = (ROOT / "src" / "kitty" / "kilix_battery.py").read_text()
        tabbar = (ROOT / "src" / "kitty" / "tab_bar.py").read_text()
        tabs = (ROOT / "src" / "kitty" / "tabs.py").read_text()
        # The engine now keeps the top-bar widgets in their own package: the
        # settings keys and segment producers in providers, the action dispatch
        # in registry. Each assertion below names the file the thing actually
        # lives in rather than searching all of them, so dropping a widget from
        # one place cannot be masked by another still mentioning it.
        chrome = ROOT / "src" / "kitty" / "kilix_chrome"
        providers = (chrome / "providers.py").read_text()
        registry = (chrome / "registry.py").read_text()
        conf = (ROOT / "config" / "kitty.conf").read_text()
        overview = (ROOT / "docs" / "overview.md").read_text()
        cpu = (ROOT / "src" / "kitty" / "kilix_cpu.py").read_text()
        memory = (ROOT / "src" / "kitty" / "kilix_memory.py").read_text()
        titlebar = (ROOT / "src" / "kitty" / "window_title_bar.py").read_text()

        self.assertIn("KILIX_CHROME_CLOCK", providers)
        self.assertIn("KILIX_CHROME_VOLUME", providers)
        self.assertIn("KILIX_CHROME_TEMPERATURE", battery)
        self.assertIn("KILIX_CHROME_NETWORK", providers)
        self.assertIn("KILIX_CHROME_CALENDAR", providers)
        self.assertIn("KILIX_CHROME_CLOCK_FORMAT", providers)
        self.assertIn("clock_segment", providers)
        self.assertIn("clock_segments", providers)
        self.assertIn("CALENDAR_WIDGET_ACTION", battery)
        self.assertIn("DATE_WIDGET_ACTION", battery)
        self.assertIn("VOLUME_WIDGET_ACTION", battery)
        self.assertIn("THERMAL_WIDGET_ACTION", battery)
        self.assertIn("NETWORK_WIDGET_ACTION", battery)
        self.assertIn("volume_segment", providers)
        self.assertIn("thermal_segment", battery)
        self.assertIn("network_segment", providers)
        self.assertIn("ensure_chrome_timers", battery)
        self.assertIn("KILIX_CHROME_BATTERY", battery)
        self.assertIn("KILIX_BATTERY_SUPPLY_DIR", battery)
        # Charging and idle batteries are visible too. Status transitions are
        # exercised by the fork's kitty_tests/kilix_battery.py.
        self.assertIn("BATTERY_TOGGLE_ACTION", battery)
        self.assertIn("kilix_toggle_battery_percent", battery)
        self.assertIn("_BATTERY_SHOW_PERCENT = True", battery)
        self.assertIn("clock_segment", providers)
        self.assertIn("thermal_segment", tabbar)
        self.assertIn("THERMAL_WIDGET_ACTION", registry)
        self.assertIn("kilix_temps_target", registry)
        self.assertIn("Kilix Temps", registry)
        self.assertIn("U+F2C9", conf)
        self.assertIn("thermometer", overview.lower())
        self.assertIn("volume_segment", providers)
        self.assertIn("network_segment", providers)
        self.assertIn("battery_segment", tabbar)
        self.assertIn("right_status_start", tabbar)
        self.assertIn("right_status_width", tabbar)
        self.assertIn("action_at", tabbar)
        self.assertIn("get_options().foreground", tabbar)
        self.assertIn("run_kitten_with_metadata('kilix_clock'", registry)
        # The volume widget opens Kilix Volume, the mixer this stack ships in
        # the shared shell and points at the sink Kilix uses. pulsemixer and
        # alsamixer remain a last resort inside the resolver, not the first
        # thing the widget reaches for.
        self.assertIn("volume_target(", registry)
        self.assertIn("Volume Control", registry)
        battery = (ROOT / "src" / "kitty" / "kilix_battery.py").read_text()
        # The resolver moved into the providers module; kilix_battery keeps the
        # old name pointing at it, so anything importing it from there still
        # works. Assert the alias by name — dropping it is the regression this
        # line is here to catch.
        self.assertIn("kilix_volume_target = volume_target", battery)
        self.assertIn("which('kilix-volume')", providers)
        self.assertIn("which('pulsemixer') or which('alsamixer')", providers)
        self.assertIn("which('nmtui')", registry)
        self.assertIn("Network Connections", registry)
        self.assertTrue((ROOT / "src" / "kittens" / "kilix_clock" / "main.py").is_file())
        self.assertIn("toggle_battery_percent", registry)
        self.assertIn("U+F073", conf)
        self.assertIn("U+F028", conf)
        self.assertIn("U+F1EB", conf)
        self.assertIn("U+F0079", conf)
        self.assertIn("U+F0083", conf)
        self.assertIn("Battery-in-chrome", overview)
        self.assertIn("Date/time-in-chrome", overview)
        self.assertIn("KILIX_CHROME_PANE_CPU_MODE", cpu)
        self.assertIn("pane_cpu_cores", cpu)
        self.assertIn("_PROCESS_CPU_CORES", memory)
        self.assertIn("kilix_telemetry", memory)
        self.assertIn("CPU_LOAD_THRESHOLD = 1.0", cpu)
        self.assertIn("pane_cpu_text", titlebar)
        self.assertIn("pane_resource_text", titlebar)
        self.assertIn("KILIX_CHROME_PANE_MEMORY_MODE", memory)
        system = (ROOT / "src" / "kitty" / "kilix_system_load.py").read_text()
        # The shared key, default and choices the settings surfaces write are
        # the ones the engine reads; literals, so a rename on either side fails.
        self.assertIn("SYSTEM_LOAD_MODE_KEY = 'KILIX_CHROME_SYSTEM_LOAD_MODE'", system)
        self.assertIn("SYSTEM_LOAD_MODE_DEFAULT = 'always'", system)
        self.assertIn("SYSTEM_LOAD_MODES = ('auto', 'always', 'off')", system)
        shared = (ROOT / "config" / "kilix_sdk" / "settings.py").read_text()
        self.assertIn('SYSTEM_LOAD_MODE_KEY = "KILIX_CHROME_SYSTEM_LOAD_MODE"', shared)
        self.assertIn('SYSTEM_LOAD_MODE_DEFAULT = "always"', shared)
        self.assertIn("MEMORY_WIDGET_ACTION", registry)
        self.assertIn("smaps_rollup", memory)
        self.assertIn("pane_memory_segment", memory)
        self.assertIn("MEMORY_WIDGET_ACTION", titlebar)
        self.assertIn("pane_memory_text", titlebar)
        self.assertIn("U+F035B", conf)
        # The GPU widget and pane GPU chip: the engine reads the keys, defaults
        # and choices the settings surfaces write, and its glyph is pinned to
        # the bundled Symbols Nerd Font like the RAM chip's.
        gpu = (ROOT / "src" / "kitty" / "kilix_gpu.py").read_text()
        self.assertIn("SYSTEM_GPU_MODE_KEY = 'KILIX_CHROME_SYSTEM_GPU_MODE'", gpu)
        self.assertIn("SYSTEM_GPU_MODE_DEFAULT = 'always'", gpu)
        self.assertIn("SYSTEM_GPU_MODES = ('auto', 'always', 'off')", gpu)
        self.assertIn("PANE_GPU_MODE_KEY = 'KILIX_CHROME_PANE_GPU_MODE'", gpu)
        self.assertIn("PANE_GPU_MODE_DEFAULT = 'auto'", gpu)
        self.assertIn("PANE_GPU_MODES = ('auto', 'always', 'off')", gpu)
        self.assertIn("PANE_GPU_THRESHOLD = 512 * MIB", gpu)
        self.assertIn("GPU_GLYPH = chr(0xf08ae)", gpu)
        self.assertIn('SYSTEM_GPU_MODE_KEY = "KILIX_CHROME_SYSTEM_GPU_MODE"', shared)
        self.assertIn('SYSTEM_GPU_MODE_DEFAULT = "always"', shared)
        self.assertIn('PANE_GPU_MODE_KEY = "KILIX_CHROME_PANE_GPU_MODE"', shared)
        self.assertIn('PANE_GPU_MODE_DEFAULT = "auto"', shared)
        self.assertIn("system_gpu_bar_segment", system)
        self.assertIn("pane_gpu_text", titlebar)
        self.assertIn("GPU_WIDGET_ACTION", registry)
        self.assertIn("U+F08AE", conf)
        # The idle backoff the docs describe: activity, not "a process is
        # listed", decides it, and it follows the autosuspend delay.
        self.assertIn("_IDLE_BACKOFF_SECONDS = 30.0", gpu)
        self.assertIn("_IDLE_BACKOFF_MAX_SECONDS = 120.0", gpu)
        self.assertIn("_ACTIVITY_TOLERANCE = MIB", gpu)
        self.assertIn("def backoff_seconds(", gpu)
        # docs/pane-chrome.md calls the chip pale blue.
        self.assertIn("GPU_CHIP_RGB = 0xc9e6ff", gpu)
        windows_conf = (ROOT / "windows" / "config" / "kilix.conf").read_text()
        self.assertIn("U+F08AE", windows_conf)

    def test_title_bar_screen_tracks_font_resize(self):
        window = (ROOT / "src" / "kitty" / "window.py").read_text()
        titlebar = (ROOT / "src" / "kitty" / "window_title_bar.py").read_text()
        self.assertIn("self.cell_height = cell_height", titlebar)
        self.assertIn("self._title_bar_screen.cell_width != cell_width", window)
        self.assertIn("self._title_bar_screen.cell_height != cell_height", window)

    def test_software_mouse_cursor_stays_visible_in_inactive_pane(self):
        shader = (ROOT / "src" / "kitty" / "cell_vertex.glsl").read_text()

        # Kitty makes an inactive pane's text cursor transparent. The software
        # mouse pointer shares the cursor drawing path, but must not share that
        # focus-dependent opacity because Kilix hides the native pointer.
        self.assertIn("float has_cursor, has_block_cursor, has_mouse_cursor;", shader)
        self.assertIn(
            "float cell_cursor_opacity = max(cursor_opacity, cell_data.has_mouse_cursor);",
            shader,
        )
        self.assertIn(
            "cell_data.cursor.bg * cell_cursor_opacity, cell_cursor_opacity",
            shader,
        )
        self.assertIn(
            "mix(bg, cell_data.cursor.bg, cell_cursor_opacity)",
            shader,
        )

    def test_fullscreen_is_content_only_and_restores_chrome_on_exit(self):
        state = (ROOT / "src" / "kitty" / "state.c").read_text()
        monitor = (ROOT / "src" / "kitty" / "child-monitor.c").read_text()
        window = (ROOT / "src" / "kitty" / "window.py").read_text()
        tabbar = (ROOT / "src" / "kitty" / "tab_bar.py").read_text()
        pyi = (ROOT / "src" / "kitty" / "fast_data_types.pyi").read_text()
        fork_glfw_tests = (ROOT / "src" / "kitty_tests" / "glfw.py").read_text()
        fork_window_tests = (ROOT / "src" / "kitty_tests" / "window.py").read_text()

        self.assertIn("!is_os_window_fullscreen(os_window) && !OPT(tab_bar_hidden)", state)
        self.assertIn("is_os_window_fullscreen(os_window) || os_window->num_tabs == 0", state)
        self.assertIn("MW(is_os_window_fullscreen, METH_VARARGS)", state)
        self.assertIn("const bool content_only_fullscreen = is_os_window_fullscreen(os_window)", monitor)
        self.assertIn("not is_os_window_fullscreen(self.os_window_id)", window)
        self.assertIn("def is_os_window_fullscreen(os_window_id: int) -> bool", pyi)
        self.assertIn("set_tab_bar_render_data(self.os_window_id, self.screen, 0, 0, 0, 0)", tabbar)
        self.assertIn("test_fullscreen_state_change_relayouts_without_resize", fork_glfw_tests)
        self.assertIn("test_remote_fullscreen_exit_is_not_an_error", fork_glfw_tests)
        self.assertIn("test_title_bar_visibility_restores_after_fullscreen", fork_window_tests)

    def test_clickable_chrome_font_size_buttons_are_local(self):
        titlebar = (ROOT / "src" / "kitty" / "window_title_bar.py").read_text()
        readme = (ROOT / "README.md").read_text()

        self.assertIn("' + ', 'change_font_size current +2.0'", titlebar)
        self.assertIn("' - ', 'change_font_size current -2.0'", titlebar)
        self.assertNotIn("' + ', 'change_font_size all +2.0'", titlebar)
        self.assertNotIn("' - ', 'change_font_size all -2.0'", titlebar)
        self.assertIn("`+` | increase font size for this Kilix window", readme)
        self.assertIn("`-` | decrease font size for this Kilix window", readme)

    def test_page_strip_wraps_after_eight_tabs(self):
        tabbar = (ROOT / "src" / "kitty" / "tab_bar.py").read_text()
        tabs = (ROOT / "src" / "kitty" / "tabs.py").read_text()
        boss = (ROOT / "src" / "kitty" / "boss.py").read_text()
        state = (ROOT / "src" / "kitty" / "state.c").read_text()
        state_h = (ROOT / "src" / "kitty" / "state.h").read_text()
        optdef = (ROOT / "src" / "kitty" / "options" / "definition.py").read_text()
        toc = (ROOT / "src" / "kitty" / "options" / "to-c-generated.h").read_text()

        # Eight tabs per row in both the drawn rows and the reserved bar height;
        # the new-tab button (tab_id -1) is not a tab and never starts a row.
        self.assertRegex(tabbar, r"MAX_TABS_PER_ROW\s*=\s*8\b")
        self.assertIn("is_tab = tab.tab_id >= 0", tabbar)
        self.assertIn("is_tab and visible_items_in_row >= MAX_TABS_PER_ROW", tabbar)
        self.assertIn("visible_items_in_row += int(is_tab)", tabbar)
        self.assertIn("rows = split_tab_bar_rows(data)[:s.lines]", tabbar)
        self.assertIn("def tab_id_at(self, x: int, y: int)", tabbar)
        self.assertIn("def action_at(self, x: int, y: int)", tabbar)
        self.assertNotIn("TAB_CLOSE_ACTION", tabbar)
        self.assertNotIn("kilix_close_active_app_tab", tabbar)
        self.assertNotIn("GLFW_MOUSE_BUTTON_MIDDLE", tabs)
        self.assertIn("#define KILIX_TAB_BAR_TABS_PER_ROW 8", state)
        # The bar height follows the rows tab_bar.py reports drawing (a tab
        # dragged out, a drop placeholder or tab_bar_filter change them), with
        # a tab-count estimate only before the first report.
        self.assertIn("os_window->tab_bar_rows ? os_window->tab_bar_rows : "
                      "tab_bar_rows_for_count(os_window->num_tabs)", state)
        self.assertIn("unsigned tab_bar_rows;", state_h)
        self.assertIn("MW(set_tab_bar_rows, METH_VARARGS)", state)
        self.assertIn("set_tab_bar_rows(self.os_window_id, len(split_tab_bar_rows(data)))", tabs)
        self.assertIn("tab_bar_content_height", state)
        self.assertIn("bool tab_bar_show_new_tab_button", state_h)
        # Match the option's declared facts rather than one line's formatting:
        # upstream reflows these calls, and the pin move to Kitty 0.48.2 turned
        # this exact call multi-line without changing a single argument.
        self.assertRegex(
            optdef,
            r"opt\(\s*'tab_bar_show_new_tab_button',\s*'no',"
            r"\s*option_type='to_bool',\s*ctype='bool',",
        )
        self.assertIn("convert_from_opts_tab_bar_show_new_tab_button", toc)
        self.assertIn("self.tab_bar.tab_id_at(int(x), int(y))", tabs)
        self.assertIn("tm.tab_bar.tab_id_at(x, y)", boss)

    def test_bell_is_quiet_by_default_but_visible_in_chrome(self):
        conf = (ROOT / "config" / "kitty.conf").read_text()
        settings = (ROOT / "desktop" / "apps" / "settings.py").read_text()

        self.assertIn("enable_audio_bell              no", conf)
        self.assertIn("window_alert_on_bell           no", conf)
        # A bell shape, not a dot: the dot on a tab now means "idle".
        self.assertIn('bell_on_tab                    "🕭 "', conf)
        self.assertIn("{fmt.fg.red}{bell_symbol}", conf)
        self.assertIn("{fmt.fg.yellow}{activity_symbol}", conf)
        self.assertIn('tab_title_template             "{index}: {status}{fmt.fg._e0b0ff}{bell_symbol}{fmt.fg.tab}{title}"', conf)
        self.assertIn('K("enable_audio_bell", "Audio bell", "bool", "no")', settings)
        self.assertIn('K("window_alert_on_bell", "Urgency on bell", "bool", "no")', settings)

    def test_runtime_and_shared_settings_are_gui_backed(self):
        launcher = (ROOT / "kilix").read_text()
        settings = (ROOT / "desktop" / "apps" / "settings.py").read_text()
        env_conf = (ROOT / "config" / "kilix.env").read_text()
        shared = (ROOT / "config" / "kilix_sdk" / "settings.py").read_text()
        tui = (ROOT / "kilix-settings").read_text()

        self.assertIn("KILIX_ENV_CONFIG", launcher)
        self.assertIn("kilix.env", launcher)
        self.assertIn("GPU_TERMINAL_SETTINGS_FILE", launcher)
        self.assertIn('python3 "$KILIX_HOME/kilix-settings" --ensure', launcher)
        self.assertIn("KILIX_CHROME_CLOCK|KILIX_CHROME_CLOCK_FORMAT", launcher)
        self.assertIn("KILIX_DESKTOP_PROVIDER|KILIX_DESKTOP_COMMAND", launcher)
        self.assertIn("KILIX_DESKTOP_FLAVOR", launcher)
        self.assertIn("KILIX_RUN_AUTO_FIT|KILIX_NO_PANE", launcher)
        self.assertIn("KILIX_BROWSE_BACKEND", launcher)
        self.assertIn("KILIX_SHELL_INTEGRATION", launcher)
        self.assertIn("KILIX_NO_SOUND|KILIX_XPANE_WM", launcher)
        self.assertIn("SETTING_PAGES", settings)
        for key in (
            "KILIX_CHROME_TEMPERATURE", "KILIX_CHROME_VOLUME", "KILIX_CHROME_NETWORK",
            "KILIX_CHROME_CALENDAR", "KILIX_CHROME_CAMERA", "KILIX_CAMERA_PREVIEW",
            "KILIX_CHROME_CLOCK", "KILIX_CHROME_BATTERY",
            "KILIX_CHROME_BUTTON_SYNCHRONIZE_INPUT",
            "KILIX_CHROME_BUTTON_FONT_INCREASE",
            "KILIX_CHROME_BUTTON_SPLIT_LEFT",
            "KILIX_CHROME_BUTTON_CLOSE",
            "KILIX_DESKTOP_PROVIDER", "KILIX_DESKTOP_FLAVOR", "KILIX95_AUTO_INSTALL",
            "KILIX_RUN_AUTO_FIT", "KILIX_RUN_BROWSER_PROFILE", "KILIX_BROWSE_BACKEND",
            "KILIX_HW", "KILIX_DESKTOP_DIR",
            "KILIX_NO_SOUND", "KILIX_SHELL_INTEGRATION", "KILIX_REF",
        ):
            self.assertIn(key, settings)
        self.assertIn("PANE_CPU_MODE_KEY", settings)
        self.assertIn("PANE_MEMORY_MODE_KEY", settings)
        self.assertIn("PANE_GPU_MODE_KEY", settings)
        self.assertIn("SYSTEM_GPU_MODE_KEY", settings)
        self.assertIn("get_env_key", settings)
        self.assertIn("set_env_key", settings)
        self.assertIn("shared_settings", settings)
        self.assertIn("settings.conf", env_conf)
        self.assertIn("TOP_BAR_TOGGLES", shared)
        self.assertIn("PANE_BUTTON_TOGGLES", shared)
        self.assertIn("curses.wrapper", tui)
        self.assertIn("KILIX_DESKTOP_FLAVOR=xp", env_conf)
        self.assertIn("KILIX_BROWSE_BACKEND=presenter", env_conf)

    def test_browser_prefers_real_browser_before_in_pane_fallback(self):
        launcher = (ROOT / "kilix").read_text()
        policy = (ROOT / "config" / "browser.sh").read_text()
        open_actions = (ROOT / "config" / "open-actions.conf").read_text()
        self.assertIn(
            'if [ "${1:-}" = "open-url" ] || [ "${1:-}" = "browse" ]',
            launcher)
        self.assertLess(
            launcher.index("_kilix_find_real_browser"),
            launcher.index('if [ -z "${KILIX_IN_OVERLAY:-}" ]'))
        self.assertLess(policy.index("google-chrome"),
                        policy.index("chromium-browser"))
        self.assertLess(policy.index("chromium-browser"),
                        policy.index("firefox-esr"))
        self.assertIn('_kilix_exec_real_browser "$_real_browser" "$@"',
                      launcher)
        self.assertIn('-- "$_self" open-url "$@"', launcher)
        self.assertIn("open-actions.conf", launcher)
        self.assertIn("protocol http,https", open_actions)
        self.assertIn("${KILIX_HOME}/kilix open-url $URL", open_actions)
        self.assertIn('_browse_backend=${KILIX_BROWSE_BACKEND:-presenter}', launcher)
        self.assertIn('presenter|python)', launcher)
        self.assertIn('python3 "$KILIX_HOME/config/browse.py"', launcher)
        self.assertIn('KILIX_BROWSE_BACKEND=go requires the built-in browse kitten', launcher)

    def test_focus_watch_and_mux_commands_are_wired(self):
        launcher = (ROOT / "kilix").read_text()
        remote = (ROOT / "config" / "remote.py").read_text()
        shell = (ROOT / "desktop" / "shell.py").read_text()
        self.assertIn('if [ "${1:-}" = "mux" ]; then', launcher)
        self.assertIn('@ --password-file "$KILIX_RC_PASSWORD_FILE"', launcher)
        self.assertIn('launch --type=tab --cwd=current --self', launcher)
        self.assertIn('a|attach)', launcher)
        self.assertIn('-- "$_self" serve "$_mux_name"', launcher)
        self.assertIn('exec "$_self" serve "$_mux_name"', launcher)
        self.assertIn('new-session -A -s "$_session"', launcher)
        # The verb keeps its surface; the engine words moved to the library.
        panes = (ROOT / "config" / "kilix_sdk" / "panes.py").read_text()
        self.assertIn('"focus-tab"', panes)
        self.assertIn('"focus-window"', panes)
        self.assertIn('"get-text"', panes)
        self.assertIn('"resize-os-window", "--self", "--action", "toggle-fullscreen"', panes)
        self.assertIn('def cmd_fullscreen', remote)
        self.assertIn('"--interval"', remote)
        self.assertIn("refusing to watch the current pane", remote)
        self.assertIn('"Mux Terminal"', shell)
        self.assertIn('def open_mux_terminal', shell)

    def test_remote_control_is_policy_restricted(self):
        conf = (ROOT / "config" / "kitty.conf").read_text()
        policy = (ROOT / "config" / "kilix_rc_auth.py").read_text()
        remote = (ROOT / "config" / "remote.py").read_text()
        settings = (ROOT / "desktop" / "apps" / "settings.py").read_text()
        self.assertIn("allow_remote_control           socket", conf)
        self.assertIn('remote_control_password        "" kilix_rc_auth.py', conf)
        self.assertIn('payload.get("self") is True', policy)
        self.assertIn('payload.get("action") == "toggle-fullscreen"', policy)
        self.assertIn("not from_socket", policy)
        # Fullscreen still goes over the tty rather than the socket, because
        # --self over the socket is the socket peer.  That now lives with the
        # rest of the transport, in the library.
        self.assertIn("via_tty=True",
                      (ROOT / "config" / "kilix_sdk" / "panes.py").read_text())
        self.assertIn("_kilix_init_rc_password", (ROOT / "kilix").read_text())
        self.assertIn('"%s" launch ls focus-window focus-tab get-text',
                      (ROOT / "kilix").read_text())
        self.assertNotIn('command == "launch"', policy)
        self.assertNotIn('command == "get-text"', policy)
        self.assertIn('["socket", "password", "no", "yes"]', settings)

    def test_external_kilix95_clone_uses_array(self):
        text = (ROOT / "kilix").read_text()
        self.assertIn("_clone_args=()", text)
        self.assertIn('git clone "${_clone_args[@]}" "$_k95_repo" "$_k95_dir"', text)
        self.assertNotIn("${KILIX95_BRANCH:+", text)

    def test_prebuilt_bootstrap_can_pin_and_verify(self):
        text = (ROOT / "bootstrap.sh").read_text()
        self.assertIn("KILIX_PREBUILT_VERSION", text)
        self.assertIn("KILIX_PREBUILT_SHA256", text)
        self.assertIn(".kitty.txz.sha256", text)
        self.assertIn("sha256sum -c --status", text)

    def test_fork_build_has_no_mutable_default_bundle(self):
        text = (ROOT / "build.sh").read_text()
        self.assertIn("KILIX_BUILD_MODE", text)
        self.assertIn("refusing mutable kitty CI dependency URL", text)
        self.assertNotIn(
            "deps_url=\"${KILIX_KITTY_DEPS_URL:-https://download.calibre-ebook.com",
            text,
        )
        self.assertIn("_sysconfigdata_", text)
        self.assertIn("libfontconfig.so", text)

    def test_build_dependency_installer_covers_pinned_kitty_headers(self):
        text = (ROOT / "scripts" / "install-build-deps.sh").read_text()
        for package in ("libsimde-dev", "libwayland-dev", "wayland-protocols"):
            self.assertIn(package, text)
        # The modules verify() requires, read from the variable it iterates
        # rather than from the file's layout.
        with tempfile.TemporaryDirectory() as home:
            required = subprocess.run(
                ["bash", "-c", 'source "$1"; printf "%s\\n" $PC_DEPS', "_",
                 str(ROOT / "scripts" / "install-build-deps.sh")],
                env=sandbox_env(HOME=home, KILIX_STORAGE_HOME=home + "/kilix"),
                capture_output=True, text=True, check=True).stdout.split()
        for module in ("wayland-client", "wayland-cursor", "wayland-egl",
                       "wayland-protocols"):
            self.assertIn(module, required)
        self.assertIn("#include <simde/x86/avx2.h>", text)
        self.assertIn("KILIX_PYTHON", text)
        self.assertIn("need >= 3.12", text)
        self.assertIn("python3-venv", text)
        self.assertIn("import ensurepip, sys, venv", text)
        self.assertIn("return 1", text)


if __name__ == "__main__":
    unittest.main()


class AgentHelpTests(unittest.TestCase):
    """`kilix --help` is how an agent with no hints learns the CLI.

    In the 2026-09-29 route benchmark it fell through to the engine's 7.6 KB
    option list, which never mentions panes, and discovery cost 3.9x the
    direct commands.
    """

    def run_help(self, *argv):
        with tempfile.TemporaryDirectory() as scratch:
            home = Path(scratch) / "gt"
            result = subprocess.run(
                [str(ROOT / "kilix"), *argv], capture_output=True, text=True,
                timeout=60, check=False,
                env=sandbox_env(GPU_TERMINAL_HOME=str(home),
                                XDG_CONFIG_HOME=str(Path(scratch) / "xdg")))
            # Answered before setup: asking for help never writes a config,
            # least of all the running session's kitty.conf.
            self.assertEqual(list(Path(scratch).iterdir()), [])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        return result.stdout

    def _help_engine(self, with_engine):
        with tempfile.TemporaryDirectory() as scratch:
            home = Path(scratch) / "gt"
            engine = home / "kilix" / "build" / "current" / "src" / "kitty" / "launcher" / "kitty"
            if with_engine:
                engine.parent.mkdir(parents=True)
                engine.write_text("#!/bin/sh\necho \"Usage: kitty [options] $*\"\n")
                engine.chmod(0o755)
            before = sorted(str(q) for q in Path(scratch).rglob("*"))
            result = subprocess.run(
                [str(ROOT / "kilix"), "--help-engine"], capture_output=True, text=True,
                timeout=30, check=False,
                env=sandbox_env(GPU_TERMINAL_HOME=str(home),
                                XDG_CONFIG_HOME=str(Path(scratch) / "xdg")))
            # Answered before setup: nothing is created or rewritten.
            self.assertEqual(sorted(str(q) for q in Path(scratch).rglob("*")), before)
        return result

    def test_help_engine_prints_the_engine_options_and_returns(self):
        """It used to fall through into the launcher as --help and never
        return (token-cost finding 4)."""
        result = self._help_engine(with_engine=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "Usage: kitty [options] --help")

    def test_help_engine_without_a_built_engine_says_so(self):
        result = self._help_engine(with_engine=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("kilix --build", result.stderr)

    def test_help_names_the_agent_commands_within_a_screen(self):
        # The last line names this checkout's own guide, so its length follows
        # wherever the tests run from. Check that the launcher printed exactly
        # this checkout, then measure the budget with the default checkout of
        # an install (GPU_TERMINAL_SOURCE_HOME/kilix in a typical home).
        guide = f"Agent guide: {ROOT}/docs/AGENTS.md\n"
        installed = "Agent guide: /home/pleb/.local/gpu_terminal/sources/kilix/docs/AGENTS.md\n"
        for flag in ("--help", "-h", "help"):
            with self.subTest(flag=flag):
                text = self.run_help(flag)
                self.assertTrue(text.endswith(guide), text[-200:])
                self.assertEqual(text.count(str(ROOT)), 1)
                measured = text[:-len(guide)] + installed
                self.assertLessEqual(len(measured.encode()), 1800)
                self.assertLessEqual(len(text.splitlines()), 30)
                for usage in ("kilix pane right -- bash", "kilix pane list",
                              "kilix pane send TARGET 'TEXT' [--submit]",
                              "kilix pane close [TARGET]", "kilix pane close build",
                              "unique title", "no subcommand --help",
                              "verbs report results",
                              "complete syntax", "kilix new-tab --title Codex",
                              "kilix agent-control", "kilix session --help",
                              "kilix --help-engine"):
                    self.assertIn(usage, text)
                self.assertNotIn("Usage: kitty", text)

    def test_every_pane_verb_in_the_help_exists(self):
        sys.path.insert(0, str(ROOT / "config"))
        import remote  # noqa: PLC0415
        text = self.run_help("--help")
        named = set(re.findall(r"kilix pane (\w+)", text))
        self.assertTrue(named)
        for verb in sorted(named):
            with self.subTest(verb=verb), self.assertRaises(SystemExit) as done, \
                    unittest.mock.patch("sys.stdout"):
                remote.main(["pane", verb, "--help"])
            self.assertEqual(done.exception.code, 0)
