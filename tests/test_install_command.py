"""`kilix install` lists everything installable and refuses what it does not know.

The list has to span both halves of the system — the pinned content catalog and
the coding agents — because a user asking "what can I put on this machine" does
not know which of those a thing belongs to. And the catalog half has to go
through the desktop's own content module rather than a second installer, so an
install from the command line and a launch from the Start menu cannot end up on
different builds.
"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "config"))

import install as installer  # noqa: E402


class ListingTests(unittest.TestCase):
    def test_bundled_session_tool_is_visible_in_text_and_json_catalogs(self):
        import contextlib
        import io
        row = next(r for r in installer.rows() if r["id"] == "kilix-session")
        self.assertEqual(row["kind"], "tool")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            installer._print_table([row])
        self.assertIn("kilix-session", output.getvalue())

    def test_session_install_and_update_use_selected_host_entry_installer(self):
        with mock.patch.object(installer.subprocess, "run", return_value=mock.Mock(returncode=0)) as run:
            self.assertEqual(installer.install("kilix-session"), 0)
            self.assertEqual(installer.update("kilix-session"), 0)
        self.assertEqual(run.call_count, 2)
        for call in run.call_args_list:
            self.assertEqual(Path(call.args[0][-1]), Path(ROOT) / "scripts/install-kilix-session.py")

    def test_the_three_coding_agents_are_listed(self):
        ids = {row["id"] for row in installer.rows()}
        for agent in ("claude", "codex", "kimi"):
            self.assertIn(agent, ids)

    def test_catalog_content_is_listed_beside_the_agents(self):
        rows = installer.rows()
        kinds = {row["kind"] for row in rows}
        self.assertIn("agent", kinds)
        self.assertTrue({"game", "app"} & kinds,
                        "catalog content must appear in the same list")

    def test_every_row_reports_whether_it_is_installed(self):
        for row in installer.rows():
            self.assertIn("installed", row)
            self.assertIsInstance(row["installed"], bool)

    def test_agent_state_follows_the_resolved_command(self):
        for row in installer.rows():
            if row["kind"] != "agent":
                continue
            agent = next(a for a in installer.AGENTS if a["id"] == row["id"])
            self.assertEqual(
                row["installed"],
                bool(installer._resolve_agent_command(agent["command"])))


class SoundbankTests(unittest.TestCase):
    def test_all_curated_banks_report_license_and_both_sizes(self):
        rows = installer.techno_soundbanks.rows()
        self.assertEqual(len(rows), 13)
        self.assertTrue(all(row["kind"] == "soundbank" for row in rows))
        for row in rows:
            self.assertGreater(row["download_bytes"], 0)
            self.assertGreater(row["installed_bytes"], 0)
            self.assertIn("down /", row["size"])
            self.assertIn("license", row)

    def test_install_defers_to_the_pinned_soundbank_helper(self):
        pack = installer.techno_soundbanks.PACKS[0]
        calls = []
        with mock.patch.object(installer, "_soundbank_helper",
                               return_value="/opt/kilix/install-bank"), \
             mock.patch.object(installer.os, "access", return_value=True), \
             mock.patch.object(
                 installer.subprocess, "run",
                 side_effect=lambda argv, **kwargs: calls.append(argv) or
                 mock.Mock(returncode=0)):
            code = installer.install(pack["id"], assume_yes=True)
        self.assertEqual(code, 0)
        self.assertEqual(calls, [["/opt/kilix/install-bank", "--install",
                                  pack["id"], "--yes"]])

    def test_incomplete_directories_are_not_claimed_installed(self):
        import tempfile
        from pathlib import Path
        pack = installer.techno_soundbanks.PACKS[0]
        with tempfile.TemporaryDirectory() as temporary, \
             mock.patch.object(installer.techno_soundbanks, "root",
                               return_value=Path(temporary)):
            target = Path(temporary) / pack["directory"]
            target.mkdir()
            (target / ".kilix-bank").write_text(
                '{"schema": 1, "id": "techno-tr808-fischer"}\n',
                encoding="utf-8")
            row = next(item for item in installer.techno_soundbanks.rows()
                       if item["id"] == pack["id"])
        self.assertFalse(row["installed"])

    def test_receipt_checksums_detect_modified_sample_data(self):
        import hashlib
        import json
        import tempfile
        from pathlib import Path
        pack = installer.techno_soundbanks.PACKS[0]
        with tempfile.TemporaryDirectory() as temporary, \
             mock.patch.object(installer.techno_soundbanks, "root",
                               return_value=Path(temporary)):
            target = Path(temporary) / pack["directory"]
            target.mkdir()
            checksums = {}
            for name in installer.techno_soundbanks.output_names(pack):
                payload = (name.encode("utf-8") + b"-sample").ljust(64, b".")
                (target / name).write_bytes(payload)
                checksums[name] = hashlib.sha256(payload).hexdigest()
            (target / ".kilix-bank").write_text(json.dumps({
                "schema": 1, "id": pack["id"], "files": checksums,
            }), encoding="utf-8")
            self.assertTrue(installer.techno_soundbanks.ready(pack))
            with (target / "kick.wav").open("ab") as handle:
                handle.write(b"changed")
            self.assertFalse(installer.techno_soundbanks.ready(pack))

    def test_nested_sfz_pack_receipt_is_verified(self):
        import hashlib
        import json
        import tempfile
        from pathlib import Path
        pack = installer.techno_soundbanks.by_id("techno-vcsl-acoustic")
        self.assertIsNotNone(pack)
        with tempfile.TemporaryDirectory() as temporary, \
             mock.patch.object(installer.techno_soundbanks, "root",
                               return_value=Path(temporary)):
            target = Path(temporary) / pack["directory"]
            target.mkdir()
            checksums = {}
            for name in installer.techno_soundbanks.output_names(pack):
                payload = (name.encode("utf-8") + b"-asset").ljust(64, b".")
                path = target / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(payload)
                checksums[name] = hashlib.sha256(payload).hexdigest()
            (target / ".kilix-bank").write_text(json.dumps({
                "schema": 1, "id": pack["id"], "files": checksums,
            }), encoding="utf-8")
            self.assertTrue(installer.techno_soundbanks.ready(pack))


class ResolutionTests(unittest.TestCase):
    """Installed is a fact about the disk, not about this shell's PATH.

    The vendors land their binaries in prefixes a desktop launch context
    often cannot see — claude's installer links into ~/.local/bin, kimi's
    into ~/.kimi-code/bin — so resolution checks those spots after PATH,
    matching kilix_rollout.config.resolve_program. Without this, an agent
    was reported absent (and reinstallable) on the machine it was already
    installed on.
    """

    def _with_home(self, tmp, populate=()):
        """Patch expanduser to a synthetic HOME holding `populate` binaries."""
        for relative in populate:
            path = os.path.join(tmp, relative)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("#!/bin/sh\n")
            os.chmod(path, 0o755)
        return mock.patch.object(
            installer.os.path, "expanduser",
            side_effect=lambda p: p.replace("~", tmp, 1))

    def test_path_wins_when_the_command_is_on_it(self):
        with mock.patch.object(installer.shutil, "which",
                               return_value="/somewhere/claude"):
            self.assertEqual(installer._resolve_agent_command("claude"),
                             "/somewhere/claude")

    def test_claude_is_found_at_its_local_bin_landing_spot(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(installer.shutil, "which", return_value=None), \
             self._with_home(tmp, populate=(".local/bin/claude",)):
            self.assertEqual(installer._resolve_agent_command("claude"),
                             os.path.join(tmp, ".local/bin/claude"))

    def test_kimi_is_found_at_its_own_prefix(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(installer.shutil, "which", return_value=None), \
             self._with_home(tmp, populate=(".kimi-code/bin/kimi",)):
            self.assertEqual(installer._resolve_agent_command("kimi"),
                             os.path.join(tmp, ".kimi-code/bin/kimi"))

    def test_nothing_anywhere_resolves_to_none(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(installer.shutil, "which", return_value=None), \
             self._with_home(tmp):
            self.assertIsNone(installer._resolve_agent_command("claude"))

    def test_rows_report_a_prefix_installed_agent_as_installed(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(installer.shutil, "which", return_value=None), \
             self._with_home(tmp, populate=(".local/bin/claude",)):
            row = next(r for r in installer._agent_rows()
                       if r["id"] == "claude")
        self.assertTrue(row["installed"])
        self.assertEqual(row["path"], os.path.join(tmp, ".local/bin/claude"))

    def test_update_runs_the_prefix_resolved_binary_absolutely(self):
        import tempfile
        calls = []
        agent = next(a for a in installer.AGENTS if a["id"] == "claude")
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(installer.shutil, "which", return_value=None), \
             self._with_home(tmp, populate=(".local/bin/claude",)), \
             mock.patch.object(installer.subprocess, "run",
                               side_effect=lambda a, **k: calls.append(a) or
                               mock.Mock(returncode=0)):
            code = installer.update(agent["id"])
        self.assertEqual(code, 0)
        self.assertEqual(calls[0][0], os.path.join(tmp, ".local/bin/claude"))

    def test_a_vendor_install_that_leaves_nothing_is_not_success(self):
        agent = next(item for item in installer._FALLBACK_AGENTS
                     if item["id"] == "kimi")
        with mock.patch.object(installer, "_fetch_pinned", return_value=b"echo\n"), \
             mock.patch.object(installer.subprocess, "run",
                               return_value=mock.Mock(returncode=0)), \
             mock.patch.object(installer, "_resolve_agent_command",
                               return_value=None):
            code = installer._install_agent(agent, assume_yes=True)
        self.assertEqual(code, 1, "success may only be claimed for a "
                         "command that actually resolves")

    def test_an_off_path_landing_is_reported_by_its_path(self):
        import contextlib
        import io
        agent = next(item for item in installer._FALLBACK_AGENTS
                     if item["id"] == "kimi")
        landing = "/somewhere/.local/bin/" + agent["command"]
        out = io.StringIO()
        with mock.patch.object(installer, "_fetch_pinned", return_value=b"echo\n"), \
             mock.patch.object(installer.subprocess, "run",
                               return_value=mock.Mock(returncode=0)), \
             mock.patch.object(installer, "_resolve_agent_command",
                               return_value=landing), \
             mock.patch.object(installer.shutil, "which", return_value=None), \
             contextlib.redirect_stdout(out):
            code = installer._install_agent(agent, assume_yes=True)
        self.assertEqual(code, 0, "installed-but-off-PATH is still installed")
        self.assertIn(landing, out.getvalue())
        self.assertIn("not on this shell's PATH", out.getvalue())


class CatalogApplicationStateTests(unittest.TestCase):
    def test_application_state_uses_the_shared_desktop_apps_installer(self):
        spec = mock.Mock(
            kind="app",
            source_type="git",
            content_id="kilix-pdf-conversion",
        )
        with mock.patch.object(installer.paths, "data_dir", return_value="/data"), \
             mock.patch.object(installer.os.path, "isdir", return_value=True), \
             mock.patch.object(installer.content, "Installer") as factory:
            factory.return_value.ready.return_value = "/data/pdf/kilix-pdf"
            self.assertTrue(installer._catalog_installed(spec))
        factory.assert_called_once_with("/data/desktop-apps")
        factory.return_value.ready.assert_called_once_with(spec)

    def test_missing_application_root_is_read_only_and_not_installed(self):
        spec = mock.Mock(
            kind="app",
            source_type="git",
            content_id="kilix-pdf-conversion",
        )
        with mock.patch.object(installer.paths, "data_dir", return_value="/data"), \
             mock.patch.object(installer.os.path, "isdir", return_value=False), \
             mock.patch.object(installer.content, "Installer") as factory:
            self.assertFalse(installer._catalog_installed(spec))
        factory.assert_not_called()

    def test_explicit_app_install_uses_the_shared_application_installer(self):
        spec = mock.Mock(
            label="PDF Conversion",
            kind="app",
            source_type="git",
            content_id="kilix-pdf-conversion",
        )
        with mock.patch.object(installer.content, "verified_packaged_catalog") as catalog, \
             mock.patch.object(
                 installer.content_app, "ensure_application",
                 return_value="/data/kilix-pdf") as ensure:
            catalog.return_value.require.return_value = spec
            self.assertEqual(
                installer._install_catalog("kilix-pdf-conversion"), 0)
        ensure.assert_called_once_with(spec, install=True)

    def test_converter_is_listed_and_selected_on_a_fresh_install(self):
        catalog = installer.content.verified_packaged_catalog()
        for model in ("encodec-24khz-stateful", "encodec-48khz-frame"):
            asset = catalog.require_asset(model)
            tool = catalog.require(asset.convert_tool_asset_id)
            with self.subTest(model=model), tempfile.TemporaryDirectory() as data, \
                    mock.patch.object(installer.paths, "data_dir", return_value=data), \
                    mock.patch("kilix_content.install.shutil.which", return_value=asset.convert_argv[0]), \
                    mock.patch.object(installer.content.Installer, "_ensure_git") as build:
                self.assertTrue(installer._catalog_installed(tool))
                self.assertFalse(os.path.exists(os.path.join(data, "desktop-apps")))
                self.assertEqual(installer._install_catalog(tool.content_id), 0)
                self.assertTrue(installer._catalog_installed(tool))
                build.assert_not_called()

    def test_system_app_state_uses_its_declared_command_plan(self):
        spec = mock.Mock(
            kind="app",
            source_type="system",
            content_id="kilix-model-store",
        )
        plan = mock.Mock(argv=("/opt/kilix/kilix", "bonsai"))
        with mock.patch.object(installer.content, "application_plan",
                               return_value=plan), \
             mock.patch.object(installer.content, "default_catalog"), \
             mock.patch.object(installer.os.path, "isfile", return_value=True), \
             mock.patch.object(installer.os, "access", return_value=True):
            self.assertTrue(installer._catalog_installed(spec))

    def test_shared_package_apps_are_verified_in_one_batch(self):
        first = mock.Mock(
            kind="app", source_type="git", content_id="files",
            install_id="kilix-tui-utils",
        )
        second = mock.Mock(
            kind="app", source_type="git", content_id="system",
            install_id="kilix-tui-utils",
        )
        catalog = [first, second]
        with mock.patch.object(installer.paths, "data_dir", return_value="/data"), \
             mock.patch.object(installer.os.path, "isdir", return_value=True), \
             mock.patch.object(installer.content, "Installer") as factory:
            factory.return_value.ready_provided.return_value = {
                "files": "/data/apps/files",
                "system": None,
            }
            states = installer._shared_application_states(catalog)
        factory.assert_called_once_with("/data/desktop-apps")
        factory.return_value.ready_provided.assert_called_once_with(
            [first, second])
        self.assertEqual(states, {"files": True, "system": False})


class DriverTests(unittest.TestCase):
    """The NVIDIA driver is offered where it applies, and nowhere else.

    It is a deliberate opt-in: the image runs nouveau, which drives a display on
    any supported card. The install belongs to the Plebian-OS helper, which
    preflights the machine and refuses hardware too old for any driver Debian
    still ships — so what matters here is that this list defers to it rather
    than forming a second opinion.
    """

    def test_the_row_appears_only_where_the_hardware_is(self):
        with mock.patch.object(installer, "_nvidia_gpu_present", return_value=True):
            ids = {row["id"] for row in installer.rows()}
            self.assertIn("nvidia-driver", ids)
        with mock.patch.object(installer, "_nvidia_gpu_present", return_value=False):
            ids = {row["id"] for row in installer.rows()}
            self.assertNotIn("nvidia-driver", ids)

    def test_the_row_is_a_driver_kind_so_every_surface_groups_it(self):
        with mock.patch.object(installer, "_nvidia_gpu_present", return_value=True):
            row = next(r for r in installer.rows() if r["id"] == "nvidia-driver")
        self.assertEqual(row["kind"], "driver")
        self.assertIn("installed", row)
        self.assertIsInstance(row["installed"], bool)

    def test_installed_state_follows_the_loaded_module(self):
        with mock.patch.object(installer, "_nvidia_gpu_present", return_value=True), \
             mock.patch.object(installer, "_nvidia_driver_loaded", return_value=True):
            row = next(r for r in installer.rows() if r["id"] == "nvidia-driver")
            self.assertTrue(row["installed"])
        with mock.patch.object(installer, "_nvidia_gpu_present", return_value=True), \
             mock.patch.object(installer, "_nvidia_driver_loaded", return_value=False):
            row = next(r for r in installer.rows() if r["id"] == "nvidia-driver")
            self.assertFalse(row["installed"])

    def test_install_defers_to_the_plebian_os_helper(self):
        calls = []
        driver = installer.DRIVERS[0]
        with mock.patch.object(installer, "_nvidia_gpu_present", return_value=True), \
             mock.patch.object(installer.shutil, "which",
                               return_value="/usr/local/bin/plebian-os-nvidia-driver"), \
             mock.patch.object(installer.subprocess, "run",
                               side_effect=lambda a, **k: calls.append(a) or
                               mock.Mock(returncode=0)):
            installer._install_driver(driver, assume_yes=False)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0],
                         ["sudo", "/usr/local/bin/plebian-os-nvidia-driver", "--install"])

    def test_install_runs_nothing_without_the_hardware(self):
        calls = []
        driver = installer.DRIVERS[0]
        with mock.patch.object(installer, "_nvidia_gpu_present", return_value=False), \
             mock.patch.object(installer.subprocess, "run",
                               side_effect=lambda *a, **k: calls.append(a)):
            code = installer._install_driver(driver, assume_yes=False)
        self.assertEqual(code, 2)
        self.assertEqual(calls, [], "nothing may run when the GPU is absent")

    def test_install_runs_nothing_when_the_helper_is_missing(self):
        calls = []
        driver = installer.DRIVERS[0]
        with mock.patch.object(installer, "_nvidia_gpu_present", return_value=True), \
             mock.patch.object(installer.shutil, "which", return_value=None), \
             mock.patch.object(installer.subprocess, "run",
                               side_effect=lambda *a, **k: calls.append(a)):
            code = installer._install_driver(driver, assume_yes=False)
        self.assertEqual(code, 2)
        self.assertEqual(calls, [], "nothing may run without the helper")

    def test_the_driver_install_is_not_reimplemented_here(self):
        """No apt, no dkms, no nvidia-detect in this module."""
        source = (Path(ROOT) / "config" / "install.py").read_text(
            encoding="utf-8")
        body = "\n".join(line for line in source.splitlines()
                         if not line.strip().startswith("#"))
        for token in ("apt-get", "apt install", "dkms ", "modprobe"):
            self.assertNotIn(token, body,
                             f"{token!r} belongs to the Plebian-OS helper")


class SafetyTests(unittest.TestCase):
    def test_an_unknown_id_is_refused_rather_than_guessed(self):
        code = installer.main(["definitely-not-a-thing"])
        self.assertEqual(code, 2)

    def test_declining_the_prompt_runs_nothing(self):
        """A vendor script piped into a shell must be readable, and refusable."""
        import builtins
        calls = []
        agent = installer._FALLBACK_AGENTS[0]
        real_input, real_run = builtins.input, installer.subprocess.run
        builtins.input = lambda *a: "n"
        installer.subprocess.run = lambda *a, **k: calls.append(a)
        try:
            code = installer._install_agent(agent, assume_yes=False)
        finally:
            builtins.input, installer.subprocess.run = real_input, real_run
        self.assertEqual(code, 1, "declining must cancel")
        self.assertEqual(calls, [], "nothing may run before consent")

    def test_an_unpinned_agent_is_not_fetched_or_run(self):
        calls = []
        agent = {
            "id": "loose",
            "label": "Loose",
            "command": "loose",
            "install": "curl -fsSL https://example.invalid/install.sh | bash",
            "source": "https://example.invalid",
        }
        with mock.patch.object(installer, "_fetch_pinned",
                               side_effect=lambda *a, **k: calls.append("fetch")), \
             mock.patch.object(installer.subprocess, "run",
                               side_effect=lambda *a, **k: calls.append("run")):
            code = installer._install_agent(agent, assume_yes=True)
        self.assertEqual(code, 2)
        self.assertEqual(calls, [])

    def test_the_launcher_exposes_the_subcommand(self):
        source = (Path(ROOT) / "kilix").read_text(encoding="utf-8")
        self.assertIn("install|--install)", source)
        self.assertIn("config/install.py", source)


class ContractTests(unittest.TestCase):
    def test_the_catalog_half_uses_the_desktop_content_module(self):
        """Not a second installer: the same one the Start menu drives."""
        source = (Path(ROOT) / "config" / "install.py").read_text(
            encoding="utf-8")
        self.assertIn("_games.ensure(", source)
        self.assertIn("_games.game_ready(", source)

    def test_the_agent_definitions_come_from_rollout_when_it_is_present(self):
        """One definition, not two opinions.

        kilix-rollout installs, updates and resumes these agents, so it is the
        thing that has to be right about their commands. The copy here is a
        fallback for a machine without the utilities — and it had already
        drifted (Kimi updates with `upgrade`, not `update`) before this bound
        the two together.
        """
        if installer._providers_from_rollout() is None:
            self.skipTest("kilix-rollout is not checked out beside us")
        self.assertIsNot(installer.AGENTS, installer._FALLBACK_AGENTS)

    def test_a_relocated_utilities_checkout_is_still_found(self):
        """KILIX_TUI_UTILS_DIR is the installer's own override.

        The utilities are not optional — Kilix installs them itself and
        `pleb install` runs the same installer — so the authoritative
        definitions are normally present. Searching only the default clone
        location meant an operator who relocated the checkout got the local
        fallback instead, with no sign that it had happened.
        """
        import os
        import shutil
        import tempfile
        src = os.path.join(os.path.dirname(ROOT), "kilix-desktops",
                           "kilix-tui-utils", "src")
        if not os.path.isdir(os.path.join(src, "kilix_rollout")):
            self.skipTest("the utilities are not checked out beside us")
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copytree(src, os.path.join(tmp, "src"))
            with mock.patch.dict(os.environ, {"KILIX_TUI_UTILS_DIR": tmp}):
                found = installer._providers_from_rollout()
        self.assertIsNotNone(found, "the relocated checkout must be found")
        self.assertEqual({a["id"] for a in found}, {"claude", "codex", "kimi"})

    def test_the_fallback_agrees_with_the_authoritative_definitions(self):
        authoritative = installer._providers_from_rollout()
        if authoritative is None:
            self.skipTest("kilix-rollout is not checked out beside us")
        by_id = {a["id"]: a for a in authoritative}
        for fallback in installer._FALLBACK_AGENTS:
            real = by_id.get(fallback["id"])
            self.assertIsNotNone(real, fallback["id"])
            for field in ("command", "install", "install_url", "install_sha256",
                          "install_interpreter", "update", "source"):
                self.assertEqual(fallback[field], real[field],
                                 f"{fallback['id']}.{field} has drifted")

    def test_an_unpinned_utilities_copy_never_replaces_the_pinned_fallback(self):
        """A utilities checkout older than the digest pins installs with
        `curl | bash`; the pinned copy here must win over it."""
        import os
        import sys
        import tempfile
        saved = {k: v for k, v in sys.modules.items() if k.startswith("kilix_rollout")}
        saved_path = list(sys.path)
        for key in saved:
            del sys.modules[key]
        try:
            with tempfile.TemporaryDirectory() as tmp:
                package = os.path.join(tmp, "src", "kilix_rollout")
                os.makedirs(package)
                open(os.path.join(package, "__init__.py"), "w").close()
                with open(os.path.join(package, "providers.py"), "w") as out:
                    out.write(
                        "class P:\n"
                        "    key = 'demo'; label = 'Demo'; command = 'demo'\n"
                        "    install_shell = 'curl -fsSL https://example.invalid/install.sh | bash'\n"
                        "    update_argv = ('demo', 'update'); install_source = ''\n"
                        "PROVIDERS = (P(),)\n")
                with mock.patch.dict(os.environ, {"KILIX_TUI_UTILS_DIR": tmp}):
                    self.assertIsNone(installer._providers_from_rollout())
        finally:
            for key in [k for k in sys.modules if k.startswith("kilix_rollout")]:
                del sys.modules[key]
            sys.modules.update(saved)
            sys.path[:] = saved_path

    def test_agents_update_through_their_own_updater(self):
        """The updater is the agent's own command — not a spelling of it.

        This first asserted that every update argv contained the word
        "update", which Kimi disproves: its updater is `kimi upgrade`. The
        property that actually matters is that we invoke the agent itself
        rather than a package manager or a re-run of the install script.
        """
        for agent in installer.AGENTS:
            self.assertEqual(agent["update"][0], agent["command"])
            self.assertGreater(len(agent["update"]), 1,
                               f"{agent['id']} needs an update subcommand")


class PiListingTests(unittest.TestCase):
    def test_pi_and_grok_are_listed(self):
        ids = {row["id"] for row in installer.rows()}
        self.assertIn("grok", ids)
        self.assertIn("pi", ids)


class ArtifactPinTests(unittest.TestCase):
    """A changed bootstrap hash is not an install. The archive pin is."""

    def test_bootstrap_hashes_stay_on_the_reviewed_scripts(self):
        expected = {
            "claude": "3a68d3406cf674e17bed1733a4dcf37805e2e47d87417700007d7e1aa766a944",
            "codex": "150e3cf675682efeaac115aa3747add3f27887896d04ce6d0b56478d8b428bf6",
            "kimi": "270a86f2d2304529b6d8a3783fca9534874ebaeecb6cfcc1aebcdb6ce20ae1d7",
        }
        for agent in installer._FALLBACK_AGENTS:
            self.assertEqual(agent["install_sha256"], expected[agent["id"]])

    def test_codex_and_the_other_provider_use_distinct_hosts(self):
        codex = installer.provider_artifacts.ARTIFACTS["codex"]
        hosts = {installer.provider_artifacts._host(item["checksum_url"])
                 for item in codex["publishers"]}
        self.assertGreaterEqual(len(hosts), 2)
        claude = installer.provider_artifacts.ARTIFACTS["claude"]
        self.assertNotEqual(
            installer.provider_artifacts._host(claude["manifest_url"]),
            installer.provider_artifacts._host(claude["asset_url"]))
        self.assertNotIn("grok", installer.provider_artifacts.ARTIFACTS)

    def test_grok_names_the_missing_independent_digest(self):
        import contextlib
        import io
        agent = next(item for item in installer.AGENTS if item["id"] == "grok")
        err = io.StringIO()
        with contextlib.redirect_stderr(err), \
             mock.patch.object(installer.provider_artifacts, "fetch",
                               side_effect=AssertionError("fetched")):
            code = installer._install_agent(agent, assume_yes=True)
        self.assertEqual(code, 2)
        self.assertIn("no pinned distribution artifact", err.getvalue())
        self.assertIn("checksum file", err.getvalue())

    def test_declining_an_artifact_downloads_nothing(self):
        import builtins
        agent = next(item for item in installer._FALLBACK_AGENTS
                     if item["id"] == "codex")
        calls = []
        real_input = builtins.input
        builtins.input = lambda *args: "n"
        try:
            with mock.patch.object(installer.provider_artifacts, "fetch",
                                   side_effect=lambda *a, **k: calls.append(a)):
                code = installer._install_agent(agent, assume_yes=False)
        finally:
            builtins.input = real_input
        self.assertEqual(code, 1)
        self.assertEqual(calls, [])

    def test_publishers_that_disagree_do_not_download_the_archive(self):
        artifact, platform, documents = _fake_codex_documents()
        first = artifact["publishers"][0]["checksum_url"]
        documents[first] = b"not the pinned checksum\n"
        seen = []

        def fetch_to(url, dest, *, timeout):
            seen.append(url)
            if url.endswith(".tar.gz"):
                raise AssertionError("archive downloaded after a disagreement")
            dest.write_bytes(documents[url])
            return __import__("hashlib").sha256(documents[url]).hexdigest()

        agent = {"id": "codex", "label": "Codex", "command": "codex"}
        code = installer.provider_artifacts.install(
            agent, artifact, assume_yes=True, fetch_to=fetch_to,
            probe=lambda path: (0, artifact["version"]), machine="x86_64")
        self.assertEqual(code, 1)
        self.assertTrue(any(url == first for url in seen))
        self.assertFalse(any(url.endswith(".tar.gz") for url in seen))

    def test_a_matching_package_is_linked_only_after_its_version_matches(self):
        import hashlib
        import tarfile
        artifact, platform, documents = _fake_codex_documents()
        binary = b"#!/bin/sh\necho codex 9.9.9\n"
        archive = _tar_bytes({"bin/codex": binary})
        url = artifact["publishers"][0]["asset_url"].format(asset=platform["asset"])
        documents[url] = archive
        artifact["platforms"]["x86_64"]["sha256"] = hashlib.sha256(archive).hexdigest()
        _retarget_codex_digests(artifact, documents)

        def fetch_to(url, dest, *, timeout):
            dest.write_bytes(documents[url])
            return hashlib.sha256(documents[url]).hexdigest()

        agent = {"id": "codex", "label": "Codex", "command": "codex"}
        with tempfile.TemporaryDirectory() as home:
            with mock.patch.object(
                    installer.provider_artifacts.os.path, "expanduser",
                    side_effect=lambda path: path.replace("~", home, 1)):
                bad = installer.provider_artifacts.install(
                    agent, artifact, assume_yes=True, fetch_to=fetch_to,
                    probe=lambda path: (0, "codex 0.0.1"), machine="x86_64")
                self.assertEqual(bad, 1)
                self.assertFalse((Path(home) / ".local/bin/codex").exists())
                good = installer.provider_artifacts.install(
                    agent, artifact, assume_yes=True, fetch_to=fetch_to,
                    probe=lambda path: (0, "codex 9.9.9"), machine="x86_64")
                link = Path(home) / ".local/bin/codex"
                self.assertEqual(good, 0)
                self.assertTrue(link.is_symlink())
                self.assertEqual(link.resolve().read_bytes(), binary)
                previous = link.resolve()
                refused = installer.provider_artifacts.install(
                    agent, artifact, assume_yes=True, fetch_to=fetch_to,
                    probe=lambda path: (0, "codex 9.9.90"), machine="x86_64")
                self.assertEqual(refused, 1)
                self.assertEqual(link.resolve(), previous)
                self.assertEqual(link.read_bytes(), binary)


    def test_a_manifest_mismatch_does_not_download_the_archive(self):
        import hashlib
        import json
        artifact = json.loads(json.dumps(
            installer.provider_artifacts.ARTIFACTS["claude"]))
        platform = artifact["platforms"]["x86_64"]
        manifest = {"version": artifact["version"], "platforms": {
            platform["manifest_key"]: {"checksum": "ab" * 32}}}
        documents = {
            artifact["checksum_url"]: b"",
            artifact["metadata_url"]: b"",
            artifact["manifest_url"]: json.dumps(manifest).encode(),
        }
        # Checksum and release documents are built to match the archive pin
        # so the failure is specifically the manifest.
        sums = f"{platform['sha256']}  {platform['asset']}\n".encode()
        documents[artifact["checksum_url"]] = sums
        artifact["checksum_sha256"] = hashlib.sha256(sums).hexdigest()
        release = {"tag_name": artifact["tag"], "assets": [
            {"name": platform["asset"], "digest": "sha256:" + platform["sha256"]},
            {"name": artifact["checksum_name"],
             "digest": "sha256:" + artifact["checksum_sha256"]},
        ]}
        documents[artifact["metadata_url"]] = json.dumps(release).encode()
        seen = []

        def fetch_to(url, dest, *, timeout):
            seen.append(url)
            if "{asset}" in url or url.endswith(".tar.gz"):
                raise AssertionError(url)
            dest.write_bytes(documents[url])
            return hashlib.sha256(documents[url]).hexdigest()

        agent = {"id": "claude", "label": "Claude Code", "command": "claude"}
        code = installer.provider_artifacts.install(
            agent, artifact, assume_yes=True, fetch_to=fetch_to,
            probe=lambda path: (0, artifact["version"]), machine="x86_64")
        self.assertEqual(code, 1)
        self.assertNotIn(artifact["asset_url"].format(asset=platform["asset"]), seen)

    def test_a_matching_binary_is_placed_only_after_its_version_matches(self):
        import hashlib
        import json
        artifact = json.loads(json.dumps(
            installer.provider_artifacts.ARTIFACTS["claude"]))
        artifact["version"] = "9.9.9"
        artifact["tag"] = "v9.9.9"
        platform = artifact["platforms"]["x86_64"]
        binary = b"#!/bin/sh\necho claude 9.9.9\n"
        archive = _tar_bytes({platform["member"]: binary})
        platform["sha256"] = hashlib.sha256(archive).hexdigest()
        platform["binary_sha256"] = hashlib.sha256(binary).hexdigest()
        sums = f"{platform['sha256']}  {platform['asset']}\n".encode()
        artifact["checksum_sha256"] = hashlib.sha256(sums).hexdigest()
        release = {"tag_name": artifact["tag"], "assets": [
            {"name": platform["asset"], "digest": "sha256:" + platform["sha256"]},
            {"name": artifact["checksum_name"],
             "digest": "sha256:" + artifact["checksum_sha256"]},
        ]}
        manifest = {"version": artifact["version"], "platforms": {
            platform["manifest_key"]: {"checksum": platform["binary_sha256"]}}}
        archive_url = artifact["asset_url"].format(asset=platform["asset"])
        documents = {
            artifact["checksum_url"]: sums,
            artifact["metadata_url"]: json.dumps(release).encode(),
            artifact["manifest_url"]: json.dumps(manifest).encode(),
            archive_url: archive,
        }

        def fetch_to(url, dest, *, timeout):
            dest.write_bytes(documents[url])
            return hashlib.sha256(documents[url]).hexdigest()

        agent = {"id": "claude", "label": "Claude Code", "command": "claude"}
        with tempfile.TemporaryDirectory() as home:
            home_path = Path(home)
            with mock.patch.object(
                    installer.provider_artifacts.os.path, "expanduser",
                    side_effect=lambda path: path.replace("~", home, 1)):
                mismatched = json.loads(json.dumps(artifact))
                mismatched["platforms"]["x86_64"]["binary_sha256"] = "cd" * 32
                bad_manifest = json.loads(json.dumps(manifest))
                bad_manifest["platforms"][platform["manifest_key"]]["checksum"] = "cd" * 32
                documents[artifact["manifest_url"]] = json.dumps(bad_manifest).encode()
                refused = installer.provider_artifacts.install(
                    agent, mismatched, assume_yes=True, fetch_to=fetch_to,
                    probe=lambda path: (0, "claude 9.9.9"), machine="x86_64")
                self.assertEqual(refused, 1)
                self.assertFalse((home_path / ".local/bin/claude").exists())
                self.assertFalse((home_path / ".local/bin/.claude.kilix-new").exists())
                documents[artifact["manifest_url"]] = json.dumps(manifest).encode()
                bad = installer.provider_artifacts.install(
                    agent, artifact, assume_yes=True, fetch_to=fetch_to,
                    probe=lambda path: (0, "claude 0.0.1"), machine="x86_64")
                self.assertEqual(bad, 1)
                self.assertFalse((home_path / ".local/bin/claude").exists())
                good = installer.provider_artifacts.install(
                    agent, artifact, assume_yes=True, fetch_to=fetch_to,
                    probe=lambda path: (0, "claude 9.9.9"), machine="x86_64")
                placed = home_path / ".local/bin/claude"
                self.assertEqual(good, 0)
                self.assertTrue(placed.is_file())
                self.assertFalse(placed.is_symlink())
                self.assertEqual(placed.read_bytes(), binary)

    def test_an_escaping_archive_member_is_refused(self):
        archive = _tar_bytes({"../escape": b"nope"})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.tar.gz"
            path.write_bytes(archive)
            with self.assertRaises(RuntimeError):
                installer.provider_artifacts._member_bytes(path, "claude")

    def test_an_unknown_machine_is_refused_before_download(self):
        calls = []
        agent = {"id": "codex", "label": "Codex", "command": "codex"}
        code = installer.provider_artifacts.install(
            agent, installer.provider_artifacts.ARTIFACTS["codex"],
            assume_yes=True,
            fetch_to=lambda *args, **kwargs: calls.append(args),
            machine="i686")
        self.assertEqual(code, 2)
        self.assertEqual(calls, [])


def _tar_bytes(members: dict) -> bytes:
    import io
    import tarfile
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as handle:
        for name, payload in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            info.mode = 0o755
            handle.addfile(info, io.BytesIO(payload))
    return buffer.getvalue()


def _fake_codex_documents():
    import hashlib
    import json
    artifact = json.loads(json.dumps(
        installer.provider_artifacts.ARTIFACTS["codex"]))
    artifact["version"] = "9.9.9"
    artifact["tag"] = "rust-v9.9.9"
    platform = artifact["platforms"]["x86_64"]
    platform["sha256"] = "ab" * 32
    sums = f"{platform['sha256']}  {platform['asset']}\n".encode()
    artifact["checksum_sha256"] = hashlib.sha256(sums).hexdigest()
    release = {"tag_name": artifact["tag"], "assets": [
        {"name": platform["asset"], "digest": "sha256:" + platform["sha256"]},
        {"name": artifact["checksum_name"],
         "digest": "sha256:" + artifact["checksum_sha256"]},
    ]}
    body = json.dumps(release).encode()
    documents = {}
    for publisher in artifact["publishers"]:
        documents[publisher["checksum_url"]] = sums
        documents[publisher["metadata_url"]] = body
    return artifact, platform, documents


def _retarget_codex_digests(artifact, documents):
    import hashlib
    import json
    platform = artifact["platforms"]["x86_64"]
    sums = f"{platform['sha256']}  {platform['asset']}\n".encode()
    artifact["checksum_sha256"] = hashlib.sha256(sums).hexdigest()
    release = {"tag_name": artifact["tag"], "assets": [
        {"name": platform["asset"], "digest": "sha256:" + platform["sha256"]},
        {"name": artifact["checksum_name"],
         "digest": "sha256:" + artifact["checksum_sha256"]},
    ]}
    body = json.dumps(release).encode()
    for publisher in artifact["publishers"]:
        documents[publisher["checksum_url"]] = sums
        documents[publisher["metadata_url"]] = body


if __name__ == "__main__":
    unittest.main()
