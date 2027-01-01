"""A pinned component installer must deliver its pin to existing machines too.

The component installers had two paths that disagreed. A first-use download
always landed on the resolved ref; an existing checkout was reinstalled from
whatever it happened to hold, announced as `kilix tui: using existing checkout
at 372559f`. So a moved pin reached every freshly provisioned machine and no
updated one — the update path silently reinstalled the stale tree.

Both paths now resolve the same ref, under the same immutable-SHA validation.
Keeping a checkout as it is stays possible and has to say so in as many words,
because a silent decision is what caused this.
"""
import json
import os
from pathlib import Path
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

# The suite runs both as `discover -s tests` (bare module names) and as
# `-m unittest tests.<module>` (package), so name this directory explicitly.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _env_support import sandbox_env  # noqa: E402



ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"

# These installers replace an existing checkout with renameat2(RENAME_EXCHANGE).
# FreeBSD has none, so there they refuse the update by name and change nothing.
EXCHANGE_INSTALLERS = {"install-kilix-nvr.sh", "install-kilix-object-detect.sh", "install-yolox.sh"}
ATOMIC_EXCHANGE = sys.platform.startswith("linux")

# Every installer with the "existing checkout, sibling repository" shape.
COMPONENTS = (
    ("install-kilix-tui-utils.sh", "KILIX_TUI_UTILS"),
    ("install-kilix-cap.sh", "KILIX_CAP"),
    ("install-kilix-land-desktop.sh", "KILIX_LAND_DESKTOP"),
    ("install-kilix-icewm.sh", "KILIX_ICEWM"),
    ("install-kilix-chawan.sh", "KILIX_CHAWAN"),
    ("install-kilix-mask.sh", "KILIX_MASK"),
    ("install-kilix-rtsp.sh", "KILIX_RTSP"),
    ("install-kilix-nvr.sh", "KILIX_NVR"),
    ("install-kilix-object-detect.sh", "KILIX_LOOK"),
)

GIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "kilix tests",
    "GIT_AUTHOR_EMAIL": "tests@example.invalid",
    "GIT_COMMITTER_NAME": "kilix tests",
    "GIT_COMMITTER_EMAIL": "tests@example.invalid",
}


def git(*argv, cwd=None):
    result = subprocess.run(
        ["git", *argv], cwd=cwd, check=True, text=True, capture_output=True,
        env=sandbox_env(**GIT_IDENTITY))
    return result.stdout.strip()


def stage_installer(name, prefix, ref, destination):
    """The real installer with only its pinned default replaced."""
    body = (SCRIPTS / name).read_text()
    body, count = re.subn(
        r"(?m)^%s_DEFAULT_REF=[0-9a-fA-F]{40}$" % prefix,
        "%s_DEFAULT_REF=%s" % (prefix, ref), body)
    assert count == 1, "no %s_DEFAULT_REF line in %s" % (prefix, name)
    destination.write_text(body)
    destination.chmod(0o755)
    # Installers source the host-portability helpers from beside themselves.
    shutil.copy2(SCRIPTS / "portable.sh", destination.parent / "portable.sh")
    return destination


class ExistingCheckoutTests(unittest.TestCase):
    """Behaviour, against real Git checkouts and real installer scripts."""

    maxDiff = None

    def _origin(self, tmp, payload, ignore):
        """A two-commit component repository: 'old' then 'new'."""
        origin = tmp / "origin"
        origin.mkdir()
        git("init", "-q", "-b", "main", str(origin))
        for name, content in payload.items():
            path = origin / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        # Real component repositories ignore what they build, which is what
        # keeps a built checkout eligible to be moved.
        (origin / ".gitignore").write_text(ignore)
        (origin / "marker").write_text("#!/bin/sh\n# old\n")
        git("add", "-A", cwd=str(origin))
        git("commit", "-qm", "old", cwd=str(origin))
        old = git("rev-parse", "HEAD", cwd=str(origin))
        (origin / "marker").write_text("#!/bin/sh\n# new\n")
        git("commit", "-qam", "new", cwd=str(origin))
        new = git("rev-parse", "HEAD", cwd=str(origin))
        return origin, old, new

    def _checkout(self, tmp, origin, ref, name):
        checkout = tmp / "sources" / "kilix-desktops" / name
        checkout.parent.mkdir(parents=True, exist_ok=True)
        git("clone", "-q", str(origin), str(checkout))
        git("checkout", "-q", "--detach", ref, cwd=str(checkout))
        return checkout

    def _run(self, installer, tmp, checkout, origin, prefix, **extra):
        env = sandbox_env(**{
            "HOME": str(tmp),
            "KILIX_HOME": str(ROOT),
            "GPU_TERMINAL_SOURCE_HOME": str(tmp / "sources"),
            "GPU_TERMINAL_HOME": str(tmp / "gpu_terminal"),
            "%s_DIR" % prefix: str(checkout),
            "%s_REPO" % prefix: str(origin),
            "%s_PREFIX" % prefix: str(tmp / "prefix"),
        })
        env.update(extra)
        return subprocess.run(
            [str(installer)], capture_output=True, text=True, env=env,
            timeout=300)

    def assert_refused_without_exchange(self, result, checkout, old):
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("never replaced non-atomically", result.stderr)
        self.assertIn("mv ", result.stderr)
        self.assertEqual(git("rev-parse", "HEAD", cwd=str(checkout)), old)
        self.assertEqual(list(checkout.parent.glob(".kilix-update.*")), [])

    def _case(self, name, prefix, payload, artifact, ignore, component):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            origin, old, new = self._origin(tmp, payload, ignore)
            checkout = self._checkout(tmp, origin, old, component)
            installer = stage_installer(name, prefix, new, tmp / name)

            forward = self._run(installer, tmp, checkout, origin, prefix)
            if name in EXCHANGE_INSTALLERS and not ATOMIC_EXCHANGE:
                self.assert_refused_without_exchange(forward, checkout, old)
                return
            self.assertEqual(forward.returncode, 0, forward.stderr)
            self.assertEqual(git("rev-parse", "HEAD", cwd=str(checkout)), new)
            self.assertIn("existing checkout advanced", forward.stderr)
            self.assertNotIn("using existing checkout", forward.stderr)
            built = tmp / artifact if artifact.startswith("prefix") else checkout / artifact
            self.assertIn("# new", built.read_text())

            # Second run, nothing left to do: no fetch, no noise about a move.
            again = self._run(installer, tmp, checkout, origin, prefix)
            self.assertEqual(again.returncode, 0, again.stderr)
            self.assertIn("already at the resolved ref", again.stderr)

            # A pin that is older than the machine is legitimate, and loud.
            rewinding = stage_installer(name, prefix, old, tmp / ("back-" + name))
            back = self._run(rewinding, tmp, checkout, origin, prefix)
            self.assertEqual(back.returncode, 0, back.stderr)
            self.assertEqual(git("rev-parse", "HEAD", cwd=str(checkout)), old)
            self.assertIn("REWOUND", back.stderr)

            # And the deliberate opt-out says exactly what it did not do.
            kept = self._run(installer, tmp, checkout, origin, prefix,
                             **{"%s_KEEP_EXISTING_CHECKOUT" % prefix: "1"})
            self.assertEqual(kept.returncode, 0, kept.stderr)
            self.assertEqual(git("rev-parse", "HEAD", cwd=str(checkout)), old)
            self.assertIn("keeping the existing checkout", kept.stderr)
            self.assertIn("NOT installed", kept.stderr)

            # A tree being worked in is kept too — and one uncommitted file
            # must not turn a stack update into a failure.
            (checkout / "work-in-progress").write_text("mine\n")
            dirty = self._run(installer, tmp, checkout, origin, prefix)
            self.assertEqual(dirty.returncode, 0, dirty.stderr)
            self.assertEqual(git("rev-parse", "HEAD", cwd=str(checkout)), old)
            self.assertIn("it has local modifications", dirty.stderr)
            self.assertIn("NOT installed", dirty.stderr)

    def test_kilix_tui_utils_advances_an_existing_checkout(self):
        install_sh = (
            "#!/bin/sh\n"
            "set -eu\n"
            'mkdir -p "$KILIX_TUI_UTILS_PREFIX/bin"\n'
            'cp "$(dirname "$0")/marker" "$KILIX_TUI_UTILS_PREFIX/bin/kilix-tui"\n'
            'chmod +x "$KILIX_TUI_UTILS_PREFIX/bin/kilix-tui"\n'
        )
        self._case("install-kilix-tui-utils.sh", "KILIX_TUI_UTILS",
                   {"install.sh": install_sh}, "prefix/bin/kilix-tui",
                   "", "kilix-tui-utils")

    def test_kilix_cap_advances_an_existing_checkout(self):
        makefile = (
            "all:\n"
            "\tmkdir -p bin\n"
            "\tcp marker bin/kilix-cap\n"
            "\tchmod +x bin/kilix-cap\n"
        )
        self._case("install-kilix-cap.sh", "KILIX_CAP",
                   {"Makefile": makefile}, "bin/kilix-cap",
                   "/bin/\n", "kilix-cap")

    def test_kilix_nvr_advances_an_existing_checkout(self):
        makefile = (
            "all:\n"
            "\tmkdir -p build\n"
            "\tcp marker build/kilix-nvr\n"
            "\tchmod +x build/kilix-nvr\n"
        )
        self._case("install-kilix-nvr.sh", "KILIX_NVR",
                   {"Makefile": makefile}, "build/kilix-nvr",
                   "/build/\n", "kilix-nvr")

    def test_camera_updates_need_only_the_selected_submodule_commits(self):
        for name, prefix in (("kilix-nvr", "KILIX_NVR"), ("kilix-rtsp", "KILIX_RTSP")):
            with self.subTest(component=name):
                self._selected_submodules(name, prefix)

    def _selected_submodules(self, name, prefix):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            makefile = ("all:\n\tmkdir -p build\n"
                        f"\tcp stream/marker build/{name}\n"
                        f"\tchmod +x build/{name}\n")
            origin, _, _ = self._origin(tmp, {"Makefile": makefile}, "/build/\n")
            (tmp / "library").mkdir()
            library, _, _ = self._origin(tmp / "library", {}, "")
            git("-c", "protocol.file.allow=always", "submodule", "add",
                "-q", str(library), "stream", cwd=origin)
            git("commit", "-qm", "installed stream", cwd=origin)
            old = git("rev-parse", "HEAD", cwd=origin)
            checkout = self._checkout(tmp, origin, old, name)
            git("-c", "protocol.file.allow=always", "submodule", "update",
                "--init", cwd=checkout)

            # The intermediate pin is unavailable in the library. The
            # installed revision and the intended replacement both exist.
            git("update-index", "--cacheinfo", "160000", old, "stream", cwd=origin)
            git("commit", "-qm", "obsolete pin", cwd=origin)
            obsolete = git("rev-parse", "HEAD", cwd=origin)
            (library / "marker").write_text("#!/bin/sh\n# selected\n")
            git("commit", "-qam", "selected stream", cwd=library)
            selected = git("rev-parse", "HEAD", cwd=library)
            git("update-index", "--cacheinfo", "160000", selected, "stream", cwd=origin)
            git("commit", "-qm", "current pin", cwd=origin)
            current = git("rev-parse", "HEAD", cwd=origin)

            def update(ref):
                installer = stage_installer(f"install-{name}.sh", prefix,
                                            ref, tmp / "install")
                return self._run(installer, tmp, checkout, origin, prefix,
                                 GIT_ALLOW_PROTOCOL="file")

            result = update(current)
            if f"install-{name}.sh" in EXCHANGE_INSTALLERS and not ATOMIC_EXCHANGE:
                self.assert_refused_without_exchange(result, checkout, old)
                return
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(git("rev-parse", "HEAD", cwd=checkout), current)
            self.assertEqual(git("rev-parse", "HEAD", cwd=checkout / "stream"), selected)
            binary = checkout / "build" / name
            self.assertIn("# selected", binary.read_text())

            # A missing commit at the target itself must still stop the update.
            self.assertNotEqual(update(obsolete).returncode, 0)
            if name == "kilix-nvr":     # it builds an update beside the old one
                self.assertEqual(git("rev-parse", "HEAD", cwd=checkout), current)
            self.assertIn("# selected", binary.read_text())

    def test_camera_failed_update_preserves_installed_source_and_binary(self):
        for component, prefix, binary in (
            ("nvr", "KILIX_NVR", "kilix-nvr"),
            ("object-detect", "KILIX_LOOK", "kilix-look"),
        ):
            with self.subTest(component=component), tempfile.TemporaryDirectory() as td:
                tmp = Path(td).resolve()
                makefile = ("all:\n\tmkdir -p build\n"
                            f"\tcp marker build/{binary}\n"
                            f"\tchmod +x build/{binary}\n")
                origin, old, _ = self._origin(
                    tmp, {"Makefile": makefile}, "/build/\n/local-data/\n")
                checkout = self._checkout(tmp, origin, old, component)
                name = f"install-kilix-{component}.sh"
                installer = stage_installer(name, prefix, old, tmp / name)
                first = self._run(installer, tmp, checkout, origin, prefix)
                self.assertEqual(first.returncode, 0, first.stderr)
                before = (checkout / "build" / binary).read_bytes()
                # The failed build writes an executable before failing: merely
                # restoring HEAD would leave the binary/source pair mismatched.
                (origin / "Makefile").write_text(makefile + "\tfalse\n")
                git("commit", "-qam", "failing update", cwd=origin)
                bad = git("rev-parse", "HEAD", cwd=origin)
                installer = stage_installer(name, prefix, bad, tmp / name)
                failed = self._run(installer, tmp, checkout, origin, prefix)
                self.assertNotEqual(failed.returncode, 0)
                self.assertEqual(git("rev-parse", "HEAD", cwd=checkout), old)
                self.assertEqual((checkout / "build" / binary).read_bytes(), before)
                self.assertEqual(list(checkout.parent.glob(".kilix-update.*")), [])

                # A successful replacement preserves local Git metadata and
                # ignored user data, while rebuilding generated output.
                (checkout / "local-data").mkdir()
                (checkout / "local-data" / "keep").write_text("saved")
                git("branch", "local-saved", old, cwd=checkout)
                (origin / "Makefile").write_text(makefile)
                git("commit", "-qam", "working update", cwd=origin)
                good = git("rev-parse", "HEAD", cwd=origin)
                installer = stage_installer(name, prefix, good, tmp / name)
                # An absolute core.worktree copied from the installed Git
                # config would redirect staging operations into the live tree.
                git("config", "core.worktree", str(checkout), cwd=checkout)
                redirected = self._run(installer, tmp, checkout, origin, prefix)
                self.assertNotEqual(redirected.returncode, 0)
                self.assertEqual(git("rev-parse", "HEAD", cwd=checkout), old)
                self.assertEqual((checkout / "build" / binary).read_bytes(), before)
                git("config", "--unset", "core.worktree", cwd=checkout)
                updated = self._run(installer, tmp, checkout, origin, prefix)
                if not ATOMIC_EXCHANGE:
                    self.assert_refused_without_exchange(updated, checkout, old)
                    self.assertEqual((checkout / "local-data" / "keep").read_text(), "saved")
                    continue
                self.assertEqual(updated.returncode, 0, updated.stderr)
                self.assertEqual(git("rev-parse", "HEAD", cwd=checkout), good)
                self.assertEqual(git("rev-parse", "local-saved", cwd=checkout), old)
                self.assertEqual((checkout / "local-data" / "keep").read_text(), "saved")
                self.assertIn("# new", (checkout / "build" / binary).read_text())
                self.assertEqual(list(checkout.parent.glob(".kilix-update.*")), [])

    def test_kilix_object_advances_an_existing_checkout(self):
        makefile = ("all:\n\tmkdir -p build\n"
                    "\tcp marker build/kilix-look\n"
                    "\tchmod +x build/kilix-look\n")
        self._case("install-kilix-object-detect.sh", "KILIX_LOOK",
                   {"Makefile": makefile}, "build/kilix-look",
                   "/build/\n", "kilix-object-detect")

    def test_kilix_rtsp_advances_an_existing_checkout(self):
        makefile = (
            "all:\n"
            "\tmkdir -p build\n"
            "\tcp marker build/kilix-rtsp\n"
            "\tchmod +x build/kilix-rtsp\n"
        )
        self._case("install-kilix-rtsp.sh", "KILIX_RTSP",
                   {"Makefile": makefile}, "build/kilix-rtsp",
                   "/build/\n", "kilix-rtsp")

    def test_kilix_mask_advances_an_existing_checkout(self):
        makefile = (
            "all:\n"
            "\tmkdir -p build\n"
            "\tcp marker build/kilix-mask\n"
            "\tchmod +x build/kilix-mask\n"
        )
        self._case("install-kilix-mask.sh", "KILIX_MASK",
                   {"Makefile": makefile}, "build/kilix-mask",
                   "/build/\n", "kilix-mask")

    def test_kilix_land_advances_an_existing_checkout(self):
        makefile = (
            "all:\n"
            "\tcp marker kilix-land-desktop\n"
            "\tchmod +x kilix-land-desktop\n"
        )
        self._case("install-kilix-land-desktop.sh", "KILIX_LAND_DESKTOP",
                   {"Makefile": makefile}, "kilix-land-desktop",
                   "/kilix-land-desktop\n", "kilix-land-desktop")

    def test_kilix_icewm_advances_an_existing_checkout(self):
        builder = (
            "#!/bin/sh\n"
            "set -eu\n"
            'mkdir -p "$(dirname "$0")/../bin"\n'
            'cp "$(dirname "$0")/../marker" '
            '"$(dirname "$0")/../bin/kilix-icewm"\n'
            'chmod +x "$(dirname "$0")/../bin/kilix-icewm"\n'
            "printf '/fixture/icewm-session\\n'\n"
        )
        self._case(
            "install-kilix-icewm.sh",
            "KILIX_ICEWM",
            {"scripts/build-icewm.sh": builder},
            "bin/kilix-icewm",
            "/bin/\n",
            "kilix-icewm",
        )


class InstallerShapeTests(unittest.TestCase):
    """Every installer of this shape, including the ones too heavy to build."""

    def test_no_installer_reinstalls_from_an_unresolved_checkout(self):
        for name, prefix in COMPONENTS:
            with self.subTest(installer=name):
                body = (SCRIPTS / name).read_text()
                # The blind-reuse log line, not the history of it in comments.
                self.assertNotIn('log "using existing checkout at', body)
                self.assertIn("advance_existing_checkout() {", body)
                self.assertIn('advance_existing_checkout "', body)
                self.assertIn(
                    'checkout_ref "$staged" "$install_ref"' if prefix in ('KILIX_NVR', 'KILIX_LOOK')
                    else 'checkout_ref "$directory" "$install_ref"', body)
                self.assertIn("%s_KEEP_EXISTING_CHECKOUT" % prefix, body)
                # The opt-out is only acceptable because it is explicit.
                self.assertIn("NOT installed", body)

    def test_the_resolved_ref_still_passes_the_immutable_sha_gate(self):
        for name, prefix in COMPONENTS:
            with self.subTest(installer=name):
                body = (SCRIPTS / name).read_text()
                self.assertRegex(
                    body, r"(?m)^%s_DEFAULT_REF=[0-9a-f]{40}$" % prefix)
                self.assertIn(
                    'if ! [[ "$install_ref" =~ ^[0-9a-fA-F]{40}$ ]]', body)
                self.assertIn("%s_ALLOW_MUTABLE_REF" % prefix, body)


class CatalogPinTests(unittest.TestCase):
    """A catalog install and a host verb must select the same component."""

    def test_tui_utils_pin_matches_the_shared_catalog(self):
        catalog_path = (
            ROOT / "third_party" / "kilix-content" / "src" /
            "kilix_content" / "catalog" / "plebian.json"
        )
        catalog = json.loads(catalog_path.read_text())
        package = next(
            entry for entry in catalog["packages"]
            if entry["id"] == "kilix-tui-utils"
        )
        installer = (SCRIPTS / "install-kilix-tui-utils.sh").read_text()
        match = re.search(
            r"(?m)^KILIX_TUI_UTILS_DEFAULT_REF=([0-9a-f]{40})$",
            installer,
        )
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1), package["source"]["ref"])

    def test_amp_build_carries_the_encodec_flag(self):
        """OD-BN: the Amp build Kilix executes carries ``ENCODEC=1``.

        Amp is catalog content, not a component with a pin of its own, so no
        installer here spells its ref or its build flags, and removing the
        flag from the pinned catalog left this suite's failure set
        byte-identical (C-REPIN-PREP section 4.3). The flag is asserted on every
        route Kilix takes to that build: the shipped catalog bytes, the spec
        the host SDK selects from them, and the selection
        ``install-kilix-amp.py --resolve`` relays to every caller -- so a
        catalog that drops it, a parser that loses it and a relay that
        filters it each fail here.
        """
        catalog_path = (
            ROOT / "third_party" / "kilix-content" / "src" /
            "kilix_content" / "catalog" / "plebian.json"
        )
        catalog = json.loads(catalog_path.read_text())
        shipped = next(
            entry for entry in catalog["content"] if entry["id"] == "kilix-amp"
        )
        sys.path.insert(0, str(ROOT / "config"))
        from kilix_sdk import content

        selected = content.default_catalog().require("kilix-amp")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "absent apps"
            result = subprocess.run(
                [sys.executable, "-B", str(SCRIPTS / "install-kilix-amp.py"),
                 "--resolve", "--content-root", str(root)],
                env=sandbox_env(PYTHONDONTWRITEBYTECODE="1"),
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            relayed = json.loads(result.stdout)
            self.assertFalse(root.exists())
        for route, build in (("shipped catalog", shipped["build"]),
                             ("selected spec", list(selected.build)),
                             ("install-kilix-amp.py --resolve", relayed["build"])):
            with self.subTest(route=route):
                self.assertIn("ENCODEC=1", build)
                self.assertEqual(build[0], "make")
        self.assertEqual(shipped["build"], list(selected.build))
        self.assertEqual(relayed["build"], list(selected.build))

    def test_camera_component_pins_match_the_shared_catalog(self):
        catalog_path = (
            ROOT / "third_party" / "kilix-content" / "src" /
            "kilix_content" / "catalog" / "plebian.json"
        )
        catalog = json.loads(catalog_path.read_text())
        content = {entry["id"]: entry for entry in catalog["content"]}
        expected = (
            ("install-kilix-rtsp.sh", "KILIX_RTSP", "kilix-rtsp"),
            ("install-kilix-nvr.sh", "KILIX_NVR", "kilix-nvr"),
            ("install-kilix-object-detect.sh", "KILIX_LOOK",
             "kilix-object-detect"),
        )

        for installer, prefix, catalog_id in expected:
            with self.subTest(component=catalog_id):
                body = (SCRIPTS / installer).read_text()
                match = re.search(
                    r"(?m)^%s_DEFAULT_REF=([0-9a-f]{40})$" % prefix,
                    body,
                )
                self.assertIsNotNone(match)
                self.assertEqual(
                    match.group(1), content[catalog_id]["source"]["ref"]
                )


if __name__ == "__main__":
    unittest.main()
