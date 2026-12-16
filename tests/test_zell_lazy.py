"""Zell installs on first use, and only after the offer is accepted.

Search order is the installer's: an explicit home, the track 12e package,
a complete user runtime, a developer checkout, then the 0.1.1 provisioner.
This host may already have a user runtime and /usr/local/share/kilix-zell,
so every case points those directories at the scratch tree.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _env_support import SYSTEM_PATH, sandbox_env  # noqa: E402


ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "scripts" / "install-kilix-zell.sh"
KILIX = ROOT / "kilix"
ZELL_COMMAND = ROOT / "scripts" / "zell"
SCHEMA = "kilix.zell.runtime/v1"
ZELL_COMMIT = "08cb53ecf1687059d76efd87a20beba4ac97a1b4"


class ZellLazyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="zell-lazy-")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.home = self.base / "home"
        self.gpu = self.base / "gpu"
        self.sources = self.base / "sources"
        self.cache = self.base / "cache"
        self.bindir = self.base / "bin"
        self.package = self.base / "package"
        self.legacy = self.base / "legacy"
        self.home.mkdir()
        # sandbox_env strips the live session. ZELL_* is not one of its
        # prefixes, and this host may already point it at a runtime.
        self.env = sandbox_env()
        for key in [key for key in self.env if key.startswith("ZELL_")]:
            del self.env[key]
        self.env.update({
            "HOME": str(self.home),
            "PATH": SYSTEM_PATH,
            "GPU_TERMINAL_HOME": str(self.gpu),
            "GPU_TERMINAL_SOURCE_HOME": str(self.sources),
            "GPU_TERMINAL_SETTINGS_FILE": str(self.base / "settings"),
            "KILIX_STORAGE_HOME": str(self.gpu / "kilix-storage"),
            "KILIX_ZELL_PACKAGE_DIR": str(self.package),
            "KILIX_ZELL_LEGACY_DIR": str(self.legacy),
            "KILIX_ZELL_CACHE": str(self.cache),
            "ZELL_BIN_DIR": str(self.bindir),
            "XDG_CACHE_HOME": str(self.base / "xdg-cache"),
            "PYTHONDONTWRITEBYTECODE": "1",
        })

    def run_installer(self, *args, env=None, stdin=""):
        kwargs = {
            "capture_output": True,
            "text": True,
            "env": env or self.env,
            "timeout": 30,
        }
        if stdin is None:
            kwargs["stdin"] = subprocess.DEVNULL
        else:
            kwargs["input"] = stdin
        return subprocess.run([str(INSTALLER), *args], **kwargs)

    def user_runtime(self):
        return self.gpu / "kilix" / "data" / "desktop-apps" / "kilix-zell"

    def write_executable(self, path, text="#!/bin/sh\nexit 0\n"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(0o755)

    def write_runtime(self, directory, *, complete=True, symlink_binary=False):
        directory.mkdir(parents=True, exist_ok=True)
        binary = directory / "zell-neuronte"
        if symlink_binary:
            real = directory / "real-zell"
            self.write_executable(real)
            binary.symlink_to(real.name)
        else:
            self.write_executable(binary, "#!/bin/sh\nprintf '%s\\n' 'zell-neuronte 0.1.1'\n")
        if not complete:
            return directory
        (directory / "VERSION").write_text("0.1.1\n")
        (directory / "runtime.json").write_text(json.dumps({
            "schema": SCHEMA,
            "version": "0.1.1",
            "architecture": "x86_64",
            "files": {"zell-neuronte": {"bytes": binary.stat().st_size}},
        }))
        launcher = directory / "bin" / "zell"
        self.write_executable(launcher, "#!/bin/sh\nexit 0\n")
        return directory

    def stage_secrets(self, *, packaged=True, version="0.1.0+packaging1",
                      verify="clean", link=False):
        """Model dpkg and make in a scratch tree with no real service files."""
        root = self.base / "system"
        tools = root / "bin"
        tools.mkdir(parents=True)
        checkout = self.base / "kilix-secrets"
        (checkout / "debian").mkdir(parents=True)
        (checkout / "debian/changelog").write_text(
            "kilix-secrets (0.1.0+packaging1) UNRELEASED; urgency=medium\n"
        )
        if packaged:
            (root / "PACKAGED").write_text("deb\n")
        for name in ("kilix-secrets", "kilix-secretsd"):
            exe = tools / name
            exe.write_text(name + "\n")
            exe.chmod(0o755)
        if link:
            (tools / "kilix-secretsd").unlink()
            (tools / "kilix-secretsd").symlink_to("kilix-secrets")
        for command, body in {
            "dpkg-query": (
                'test "$1" = -W || exit 1\n'
                'case "$3" in\n'
                '  kilix-secrets) echo "installed 0.1.0+packaging1" ;;\n'
                '  libkilix-secrets0) echo "installed $LIB_VERSION" ;;\n'
                '  *) exit 1 ;;\nesac'
            ),
            "dpkg": (
                'test "$*" = "--verify kilix-secrets libkilix-secrets0" || exit 1\n'
                'case "$VERIFY" in changed) echo "binary changed" ;; error) exit 1 ;; esac'
            ),
            "make": 'echo "$*" >"$HOME/compiled"',
        }.items():
            path = tools / command
            path.write_text("#!/bin/sh\nset -eu\n" + body + "\n")
            path.chmod(0o755)
        return subprocess.run(
            ["bash", "-c", 'source "$1"; prepare_secrets "$2" 2 "$3"; '
             'echo "units=${#unit_args[@]}"; printf "%s\n" "${unit_args[@]}"',
             "test", str(INSTALLER), str(checkout), str(root)],
            env={**self.env, "KILIX_HOME": str(root), "LIB_VERSION": version,
                 "VERIFY": verify, "PATH": f"{tools}{os.pathsep}{os.defpath}"},
            capture_output=True, text=True, timeout=30, check=False,
        )

    def test_packaged_secrets_uses_copies_and_leaves_the_service_to_dpkg(self):
        result = self.stage_secrets()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines()[0], "units=0")
        self.assertFalse((self.home / "compiled").exists())
        for name in ("kilix-secrets", "kilix-secretsd"):
            entry = self.base / "kilix-secrets/build" / name
            self.assertEqual(entry.read_bytes(), (name + "\n").encode())
            self.assertTrue(os.access(entry, os.X_OK))
            self.assertFalse(entry.samefile(self.base / "system/bin" / name))

    def test_source_secrets_still_builds_and_installs_the_user_units(self):
        result = self.stage_secrets(packaged=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            "units=2", "--user-unit-dir", str(self.home / ".config/systemd/user"),
        ])
        self.assertEqual((self.home / "compiled").read_text().strip(),
                         f"-s -C {self.base / 'kilix-secrets'} -j2")

    def test_mixed_secrets_versions_stop_before_publication(self):
        result = self.stage_secrets(version="0.1.0+packaging2")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("libkilix-secrets0", result.stderr)
        self.assertFalse((self.base / "kilix-secrets/build").exists())

    def test_verification_findings_are_errors_even_when_dpkg_exits_zero(self):
        result = self.stage_secrets(verify="changed")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("failed verification", result.stderr)
        self.assertFalse((self.base / "kilix-secrets/build").exists())

    def test_execution_failure_during_verification_stops_the_build(self):
        result = self.stage_secrets(verify="error")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("failed verification", result.stderr)
        self.assertFalse((self.base / "kilix-secrets/build").exists())

    def test_a_symlink_cannot_stand_in_for_the_packaged_daemon(self):
        result = self.stage_secrets(link=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unsafe packaged executable", result.stderr)
        self.assertFalse((self.base / "kilix-secrets/build").exists())

    def test_print_path_is_empty_when_nothing_is_installed(self):
        result = self.run_installer("--print-path")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertFalse(self.user_runtime().exists())
        self.assertFalse(self.cache.exists())

    def test_explicit_home_wins_without_a_manifest(self):
        runtime = self.write_runtime(self.base / "explicit", complete=False)
        self.env["ZELL_NEURONTE_HOME"] = str(runtime)
        self.write_runtime(self.user_runtime())
        result = self.run_installer("--print-path")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), str(runtime))

    def test_package_wins_over_a_user_runtime(self):
        package = self.write_runtime(self.package, complete=False)
        user = self.write_runtime(self.user_runtime())
        result = self.run_installer("--print-path")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), str(package))
        self.assertTrue(user.is_dir())

    def test_incomplete_user_runtime_falls_through_to_the_source_checkout(self):
        self.write_runtime(self.user_runtime(), complete=False)
        source = self.write_runtime(
            self.sources / "kilix-apps" / "kilix-zell", complete=False)
        result = self.run_installer("--print-path")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), str(source))

    def test_symlink_executable_is_unsafe(self):
        runtime = self.write_runtime(self.base / "explicit", symlink_binary=True, complete=False)
        self.env["ZELL_NEURONTE_HOME"] = str(runtime)
        result = self.run_installer("--print-path")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("symlink", result.stderr)

    def test_offer_states_the_size_and_licences_and_writes_nothing(self):
        before = sorted(self.base.rglob("*"))
        result = self.run_installer("--offer")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Size: about 2 GiB of downloads and build space.", result.stdout)
        for name in ("Zell", "Neuronte", "libghostty-vt", "kilix-secrets"):
            self.assertIn(name, result.stdout)
        self.assertIn("LGPL-2.1-or-later", result.stdout)
        self.assertIn("libsodium ISC", result.stdout)
        self.assertEqual(sorted(self.base.rglob("*")), before)

    def test_decline_installs_nothing(self):
        for label, kwargs in (
            ("assume-no", {"env": {**self.env, "KILIX_ZELL_ASSUME_NO": "1"}}),
            ("answer-n", {"stdin": "n\n"}),
            ("closed-stdin", {"stdin": None}),
        ):
            with self.subTest(label=label):
                result = self.run_installer("--ensure", **kwargs)
                self.assertEqual(result.returncode, 10, result.stderr)
                self.assertIn("not installed", result.stderr)
                self.assertFalse(self.user_runtime().exists())
                self.assertFalse(self.cache.exists())

    def test_decline_does_not_ask_the_machine(self):
        tools = self.base / "tools"
        tools.mkdir()
        marker = self.base / "uname-called"
        (tools / "uname").write_text(
            "#!/bin/sh\ntouch \"$UNAME_MARKER\"\necho aarch64\n")
        (tools / "uname").chmod(0o755)
        env = {**self.env, "PATH": f"{tools}{os.pathsep}{SYSTEM_PATH}",
               "UNAME_MARKER": str(marker), "KILIX_ZELL_ASSUME_NO": "1"}
        result = self.run_installer("--ensure", env=env)
        self.assertEqual(result.returncode, 10, result.stderr)
        self.assertFalse(marker.exists())

    def test_arm64_refuses_after_a_yes(self):
        tools = self.base / "tools"
        tools.mkdir()
        (tools / "uname").write_text("#!/bin/sh\necho aarch64\n")
        (tools / "uname").chmod(0o755)
        env = {**self.env, "PATH": f"{tools}{os.pathsep}{SYSTEM_PATH}",
               "KILIX_ZELL_ASSUME_YES": "1"}
        result = self.run_installer("--ensure", env=env)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("Zell has no arm64 runtime", result.stderr)
        self.assertFalse(self.user_runtime().exists())

    def test_root_is_refused_after_a_yes(self):
        tools = self.base / "tools"
        tools.mkdir()
        (tools / "id").write_text("#!/bin/sh\nif [ \"$1\" = -u ]; then echo 0; exit 0; fi\nexec /usr/bin/id \"$@\"\n")
        (tools / "id").chmod(0o755)
        env = {**self.env, "PATH": f"{tools}{os.pathsep}{SYSTEM_PATH}",
               "KILIX_ZELL_ASSUME_YES": "1"}
        result = self.run_installer("--ensure", env=env)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("not root", result.stderr)
        self.assertFalse(self.user_runtime().exists())

    def test_fixture_install_then_a_second_start_does_not_fetch(self):
        fixture = self.base / "fixture"
        self.write_runtime(fixture / "runtime")
        tools = self.base / "tools"
        tools.mkdir()
        git_log = self.base / "git.log"
        (tools / "git").write_text("#!/bin/sh\necho called >> \"$GIT_LOG\"\nexit 99\n")
        (tools / "git").chmod(0o755)
        env = {**self.env, "KILIX_ZELL_ALLOW_FIXTURE": "1",
               "KILIX_ZELL_FIXTURE": str(fixture), "KILIX_ZELL_ASSUME_YES": "1"}
        first = self.run_installer("--ensure", env=env)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(first.stdout.strip(), str(self.user_runtime()))
        self.assertTrue((self.user_runtime() / "runtime.json").is_file())
        second_env = {**self.env, "PATH": f"{tools}{os.pathsep}{SYSTEM_PATH}",
                      "GIT_LOG": str(git_log)}
        second = self.run_installer("--ensure", env=second_env)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(second.stdout.strip(), str(self.user_runtime()))
        self.assertFalse(git_log.exists())

    def test_failed_install_leaves_nothing_search_accepts(self):
        fixture = self.base / "fixture"
        self.write_runtime(fixture / "runtime")
        env = {**self.env, "KILIX_ZELL_ALLOW_FIXTURE": "1",
               "KILIX_ZELL_FIXTURE": str(fixture), "KILIX_ZELL_ASSUME_YES": "1",
               "KILIX_ZELL_FAIL_POINT": "partial-dest"}
        failed = self.run_installer("--ensure", env=env)
        self.assertEqual(failed.returncode, 1, failed.stderr)
        self.assertTrue((self.user_runtime() / "zell-neuronte").is_file())
        found = self.run_installer("--print-path")
        self.assertEqual(found.returncode, 1, found.stderr)
        env["KILIX_ZELL_FAIL_POINT"] = "before-publish"
        shutil_parent = self.user_runtime().parent
        before = self.run_installer("--ensure", env=env)
        self.assertEqual(before.returncode, 1, before.stderr)
        siblings = list(shutil_parent.glob(".zell-partial.*"))
        self.assertTrue(siblings)
        found = self.run_installer("--print-path")
        self.assertEqual(found.returncode, 1, found.stderr)

    def test_fixture_replaces_a_partial_runtime(self):
        partial = self.user_runtime()
        self.write_runtime(partial, complete=False)
        fixture = self.base / "fixture"
        self.write_runtime(fixture / "runtime")
        env = {**self.env, "KILIX_ZELL_ALLOW_FIXTURE": "1",
               "KILIX_ZELL_FIXTURE": str(fixture), "KILIX_ZELL_ASSUME_YES": "1"}
        result = self.run_installer("--ensure", env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.user_runtime() / "runtime.json").is_file())
        self.assertFalse(list(self.user_runtime().parent.glob(".zell-partial.*")))

    def test_remove_deletes_the_user_runtime_and_keeps_the_package(self):
        fixture = self.base / "fixture"
        self.write_runtime(fixture / "runtime")
        self.write_runtime(self.package, complete=False)
        env = {**self.env, "KILIX_ZELL_ALLOW_FIXTURE": "1",
               "KILIX_ZELL_FIXTURE": str(fixture), "KILIX_ZELL_ASSUME_YES": "1"}
        installed = self.run_installer("--ensure", env=env)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        unit_dir = self.home / ".config" / "systemd" / "user"
        unit_dir.mkdir(parents=True)
        owned = unit_dir / "kilix-secrets.service"
        owned.write_text(f"ExecStart={self.user_runtime()}/libexec/kilix-secretsd\n")
        other = unit_dir / "kilix-secrets.socket"
        other.write_text("ListenStream=/run/kilix-secrets.socket\n")
        removed = self.run_installer("--remove", env=env)
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertFalse(self.user_runtime().exists())
        self.assertFalse((self.bindir / "zell").exists())
        self.assertFalse(owned.exists())
        self.assertTrue(other.is_file())
        self.assertTrue((self.package / "zell-neuronte").is_file())
        declined = self.run_installer(
            "--remove", env={**self.env, "KILIX_ZELL_ASSUME_NO": "1"})
        self.assertEqual(declined.returncode, 0, declined.stderr)
        self.assertTrue((self.package / "zell-neuronte").is_file())

    def test_reinstall_of_the_package_does_not_replace_it(self):
        package = self.write_runtime(self.package, complete=False)
        env = {**self.env, "KILIX_ZELL_ASSUME_YES": "1"}
        result = self.run_installer("--reinstall", env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), str(package))
        self.assertIn("apt owns", result.stderr)
        self.assertFalse(self.cache.exists())

    def test_print_ref_is_the_pinned_commit(self):
        result = self.run_installer("--print-ref")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), ZELL_COMMIT)

    def test_kilix_and_zell_commands_offer_without_installing(self):
        for command in ([str(KILIX), "zell", "--offer"], [str(ZELL_COMMAND), "--offer"]):
            with self.subTest(command=command[0]):
                result = subprocess.run(
                    command, capture_output=True, text=True, env=self.env, timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("Zell (RPG Desktop) is not installed.", result.stdout)
                self.assertFalse((self.user_runtime() / "zell-neuronte").exists())

    def test_desktop_decline_returns_to_the_desktop(self):
        engine = self.base / "decline-engine" / "bin"
        engine.mkdir(parents=True)
        (engine / "kitty").write_text("#!/bin/sh\nexit 99\n")
        (engine / "kitty").chmod(0o700)
        (engine / "kitten").write_text("#!/bin/sh\nexit 99\n")
        (engine / "kitten").chmod(0o700)
        env = self.env.copy()
        env["KILIX_ZELL_ASSUME_NO"] = "1"
        env["KILIX_PREBUILT_HOME"] = str(engine.parent)
        env["KILIX95_AUTO_INSTALL"] = "0"
        env["KILIX95_DIR"] = str(self.base / "no-desktop")
        result = subprocess.run(
            [str(KILIX), "desktop", "zell"],
            capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Zell was not installed.", result.stderr)
        self.assertFalse((self.user_runtime() / "zell-neuronte").exists())

    def test_desktop_prefers_split_v9_weights(self):
        runtime = self.user_runtime()
        self.write_runtime(runtime)
        weights = runtime / "weights"
        weights.mkdir()
        (weights / "neuronte-split-v4.nrt").write_bytes(b"v4")
        (weights / "neuronte-split-v9.nrt").write_bytes(b"v9")
        engine = self.base / "prebuilt" / "bin"
        engine.mkdir(parents=True)
        (engine / "kitty").write_text("#!/bin/sh\nexit 99\n")
        (engine / "kitty").chmod(0o700)
        trace = self.base / "terminal.jsonl"
        (engine / "kitten").write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "Path(os.environ['TEST_TRACE']).write_text(json.dumps(sys.argv[1:]) + '\\n')\n"
            "if 'ls' in sys.argv:\n"
            "    print('[]')\n"
        )
        (engine / "kitten").chmod(0o700)
        inventory = self.base / "inventory.json"
        inventory.write_text("[]")
        env = self.env.copy()
        env.update({
            "KILIX_PREBUILT_HOME": str(engine.parent),
            "KILIX95_DIR": str(self.base / "providers" / "kilix-95"),
            "KILIX95_AUTO_INSTALL": "0",
            "KILIX95_TRUST_EXISTING_CHECKOUT": "1",
            "KILIX_STATE_LIBRARY": str(self.base / "unused-state-library"),
            "KITTY_LISTEN_ON": "unix:/private-fixture-only",
            "KITTY_WINDOW_ID": "1234",
            "TEST_TRACE": str(trace),
            "TEST_INVENTORY": str(inventory),
        })
        result = subprocess.run(
            [str(KILIX), "desktop", "zell"],
            capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        call = json.loads(trace.read_text())
        self.assertIn("ZELL_NEURONTE_HOME=" + str(runtime), call)
        self.assertIn("ZELL_NEURONTE_WEIGHTS=" + str(weights / "neuronte-split-v9.nrt"), call)


if __name__ == "__main__":
    unittest.main()
