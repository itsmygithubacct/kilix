"""The Kilix package exposes scripts/zell as the zell command.

The install layout is the arch-all package from debian/rules: the tree under
/usr/share/kilix and the /usr/bin symlinks. The checks below run that installed
command, not the source-tree path.
"""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from _env_support import SYSTEM_PATH, sandbox_env


ROOT = Path(__file__).resolve().parents[1]
TOP = (
    "kilix", "kilix-session", "kilix-settings", "VERSION", "config", "desktop",
    "scripts", "share", "skills", "runtimes", "docs",
)
RULES_LINK = "ln -s ../share/kilix/scripts/zell debian/kilix/usr/bin/zell"


class ZellPackageCommandTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="zell-pkg-")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.dest = self.base / "root"
        self.home = self.base / "home"
        self.gpu = self.base / "gpu"
        self.package = self.base / "package"
        self.legacy = self.base / "legacy"
        self.home.mkdir()
        self.package.mkdir()
        self.legacy.mkdir()
        self.install_package()
        self.env = sandbox_env()
        for key in [key for key in self.env if key.startswith("ZELL_")]:
            del self.env[key]
        self.env.update({
            "HOME": str(self.home),
            "PATH": f"{self.dest / 'usr/bin'}:{SYSTEM_PATH}",
            "GPU_TERMINAL_HOME": str(self.gpu),
            "GPU_TERMINAL_SOURCE_HOME": str(self.base / "sources"),
            "GPU_TERMINAL_SETTINGS_FILE": str(self.base / "settings"),
            "KILIX_STORAGE_HOME": str(self.gpu / "kilix-storage"),
            "KILIX_ZELL_PACKAGE_DIR": str(self.package),
            "KILIX_ZELL_LEGACY_DIR": str(self.legacy),
            "KILIX_ZELL_CACHE": str(self.base / "cache"),
            "ZELL_BIN_DIR": str(self.base / "user-bin"),
            "XDG_CACHE_HOME": str(self.base / "xdg-cache"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "LANG": "C",
        })

    def install_package(self):
        rules = (ROOT / "debian/rules").read_text()
        self.assertIn(RULES_LINK, rules)
        share = self.dest / "usr/share/kilix"
        bindir = self.dest / "usr/bin"
        share.mkdir(parents=True)
        bindir.mkdir(parents=True)
        subprocess.run(["cp", "-a", *TOP, str(share)], cwd=ROOT, check=True, timeout=60)
        subprocess.run(
            ["rm", "-rf", str(share / "config/screensavers"), str(share / "desktop/tests")],
            check=True, timeout=30)
        for gif in (share / "docs").glob("*.gif"):
            gif.unlink()
        (share / "PACKAGED").write_text("deb\n")
        (bindir / "kilix").symlink_to("../share/kilix/kilix")
        (bindir / "kilix-settings").symlink_to("../share/kilix/kilix-settings")
        (bindir / "zell").symlink_to("../share/kilix/scripts/zell")

    def run_command(self, *args, env=None):
        return subprocess.run(
            ["zell", *args],
            capture_output=True, text=True, env=env or self.env, timeout=30)

    def test_installed_command_is_the_script_and_offers_without_installing(self):
        link = self.dest / "usr/bin/zell"
        self.assertEqual(os.readlink(link), "../share/kilix/scripts/zell")
        resolved = link.resolve()
        self.assertEqual(resolved, (self.dest / "usr/share/kilix/scripts/zell").resolve())
        found = subprocess.run(
            ["sh", "-c", "command -v zell"],
            capture_output=True, text=True, env=self.env, timeout=10)
        self.assertEqual(found.returncode, 0, found.stderr)
        self.assertEqual(found.stdout.strip(), str(link))
        offered = self.run_command("--offer")
        self.assertEqual(offered.returncode, 0, offered.stderr)
        self.assertIn("Zell (RPG Desktop) is not installed.", offered.stdout)
        self.assertIn("Size: about 2 GiB of downloads and build space.", offered.stdout)
        self.assertFalse((self.gpu / "kilix/data/desktop-apps/kilix-zell").exists())

    def test_installed_ensure_decline_and_package_path(self):
        missing = self.run_command("--print-path")
        self.assertEqual(missing.returncode, 1, missing.stderr)
        self.assertEqual(missing.stdout, "")
        declined = self.run_command(
            "--ensure", env={**self.env, "KILIX_ZELL_ASSUME_NO": "1"})
        self.assertEqual(declined.returncode, 10, declined.stderr)
        self.assertIn("not installed", declined.stderr)
        self.assertFalse((self.gpu / "kilix/data/desktop-apps/kilix-zell").exists())
        binary = self.package / "zell-neuronte"
        binary.write_text("#!/bin/sh\nexit 0\n")
        binary.chmod(0o755)
        owned = self.run_command("--print-path")
        self.assertEqual(owned.returncode, 0, owned.stderr)
        self.assertEqual(owned.stdout.strip(), str(self.package))
        refused = self.run_command(
            "--reinstall", env={**self.env, "KILIX_ZELL_ASSUME_YES": "1"})
        self.assertEqual(refused.returncode, 0, refused.stderr)
        self.assertIn("apt owns", refused.stderr)
        self.assertFalse((self.base / "cache").exists())


if __name__ == "__main__":
    unittest.main()
