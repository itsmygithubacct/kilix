"""Offline tests for the optional desktop media game packages."""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from _env_support import sandbox_env

ROOT = Path(__file__).resolve().parents[1]
PACKAGER = ROOT / "debian" / "game-releases.py"
HAS_CONTENT = (ROOT / "third_party/kilix-content/src/kilix_content").is_dir()


class GamePackages(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.substvars = self.root / "kilix-native.substvars"

    def invoke(self, *args, preinstall="0", arch="amd64"):
        env = sandbox_env(KILIX_PREINSTALL_GAMES=preinstall, DEB_HOST_ARCH=arch)
        return subprocess.run([sys.executable, "-I", "-B", PACKAGER, *args],
                              cwd=self.root, capture_output=True, text=True, env=env)

    def test_normal_build_drops_stale_games_and_keeps_other_dependencies(self):
        self.substvars.write_text("kilix:GameDepends=old\nshlibs:Depends=libc6\n")
        result = self.invoke("dependencies", self.substvars)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.substvars.read_text(), "shlibs:Depends=libc6\nkilix:GameDepends=\n")

    def test_bad_option_never_changes_dependencies(self):
        result = self.invoke("dependencies", self.substvars, preinstall="maybe")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must be 0 or 1", result.stderr)
        self.assertFalse(self.substvars.exists())

    @unittest.skipUnless(shutil.which("dpkg-architecture"), "requires dpkg-dev")
    def test_unsupported_architecture_is_rejected(self):
        result = self.invoke("dependencies", self.substvars, preinstall="1", arch="arm64")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("require amd64", result.stderr)
        self.assertFalse(self.substvars.exists())

    @unittest.skipUnless(HAS_CONTENT and shutil.which("dpkg-architecture"),
                         "requires pinned Content and dpkg-dev")
    def test_media_depends_on_both_exact_versions_once(self):
        for _ in range(2):
            result = self.invoke("dependencies", self.substvars, preinstall="1")
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.substvars.read_text(),
                         "kilix:GameDepends=kilix-billiards (= 0.3.3-1), "
                         "kilix-pinball (= 1.0.2-1)\n")

    @unittest.skipUnless(HAS_CONTENT, "requires pinned Content")
    def test_bad_cache_cannot_become_a_game_package(self):
        dest = self.root / "packages"
        payload = self.root / "kilix-billiards-0.3.3-linux-x86_64-terminal.tar.gz"
        for size, message in ((1, "invalid game input"), (9253562, "incorrect download")):
            with payload.open("wb") as stream:
                stream.truncate(size)
            result = self.invoke("build", dest, "--cache", self.root)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(message, result.stderr)
            self.assertEqual(list(dest.iterdir()), [])
