"""kilix omp applies plebian-model-sizer's OMP selection, and keeps its old
flags when the sizer assigns nothing to the hardware."""
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "config"))
from _env_support import sandbox_env
import agent_control as control
import omp_hardware
import qwen35_q4km as qwen

FIXTURES = ROOT / "tests" / "fixtures"
SELECTED = FIXTURES / "omp-sizer-6gb-selected.json"
SELECTED_4GB = FIXTURES / "omp-sizer-4gb-selected.json"
UNASSIGNED = FIXTURES / "omp-sizer-8gb-none.json"
LEGACY = ["--model", "qwen3.8-max", "--approval-mode=always-ask",
          "--tools=" + ",".join(control.OMP_NON_YOLO_TOOLS)]
MIB = 1024 ** 2


def snapshot(total_mib, free_mib):
    return {
        "schema": "plebian.models.resources/v1-development",
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "architecture": "x86_64",
        "ram_total_bytes": 32 * 1024 ** 3,
        "ram_available_bytes": 16 * 1024 ** 3,
        "cgroup_status": "unlimited",
        "cuda_device_mapping": "single-unmasked-gpu-zero",
        "disk_available_bytes": 10 * 1024 ** 3,
        "gpus": [{"index": 0, "backend": "cuda",
                  "total_bytes": total_mib * MIB, "available_bytes": free_mib * MIB}],
    }


class OmpLaunchTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="kilix-omp-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.home = self.root / "home"
        self.cwd = self.root / "work"
        self.home.mkdir()
        self.cwd.mkdir()
        self.calls = self.root / "sizer-calls"
        home_env = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        home_env.start()
        self.addCleanup(home_env.stop)
        for name in ("PLEBIAN_MODEL_SIZER", "PLEBIAN_OMP_RESOURCES"):
            os.environ.pop(name, None)
        listening = mock.patch.object(omp_hardware, "server_listening", return_value=True)
        self.listening = listening.start()
        self.addCleanup(listening.stop)
        served = mock.patch.object(omp_hardware, "served_model", return_value=None)
        self.served = served.start()
        self.addCleanup(served.stop)
        self.stderr = io.StringIO()
        redirect = mock.patch.object(sys, "stderr", self.stderr)
        redirect.start()
        self.addCleanup(redirect.stop)

    def fake_sizer(self, report=None, *, code=0):
        """A sizer that logs its arguments and prints one canned report."""
        script = self.root / "plebian-model-sizer"
        body = f"cat '{report}'\n" if report else ""
        script.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$*\" >> '{self.calls}'\n{body}exit {code}\n")
        script.chmod(0o700)
        os.environ["PLEBIAN_MODEL_SIZER"] = str(script)
        return script

    def busy_sizer(self, selected=SELECTED_4GB, *, total_mib=4096, free_mib=980):
        """A sizer on a GPU whose free memory is held by the running server.

        Live it finds the class but not the free memory. Given a snapshot it
        selects only when that snapshot frees the class's measured load.
        """
        canned = json.loads(Path(selected).read_text())
        refused = dict(canned, selection=None, hardware_class=None,
                       reason=omp_hardware.FREE_MEMORY_REASON,
                       gpu=dict(canned["gpu"], available_bytes=free_mib * MIB))
        load = canned["hardware_class_rule"]["measured_load_bytes"]
        data = self.root / "busy"
        data.mkdir()
        (data / "selected.json").write_text(json.dumps(canned))
        (data / "refused.json").write_text(json.dumps(refused))
        (data / "snapshot.json").write_text(json.dumps(snapshot(total_mib, free_mib)))
        script = self.root / "plebian-model-sizer"
        script.write_text(f"""#!{sys.executable}
import json, sys
from pathlib import Path
args = sys.argv[1:]
with open({str(self.calls)!r}, "a") as log:
    log.write(" ".join(args) + "\\n")
data = Path({str(data)!r})
if args[:1] == ["snapshot"]:
    print((data / "snapshot.json").read_text())
elif "--resources" in args:
    resources = json.loads(Path(args[args.index("--resources") + 1]).read_text())
    free = resources["gpus"][0]["available_bytes"]
    print((data / ("selected.json" if free >= {load} else "refused.json")).read_text())
else:
    print((data / "refused.json").read_text())
""")
        script.chmod(0o700)
        os.environ["PLEBIAN_MODEL_SIZER"] = str(script)
        return script

    def sizer_calls(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def test_the_running_four_gigabyte_server_is_counted_as_free_memory(self):
        self.busy_sizer()
        self.served.return_value = (qwen.FILE_NAME, 16384)
        self.assertEqual(self.argv(), ["/bin/omp", "--approval-mode=always-ask"])
        selection = json.loads(SELECTED_4GB.read_text())["selection"]
        for name in ("config.yml", "SYSTEM.md", "models.yml"):
            self.assertEqual((self.agent_dir / name).read_text(), selection["files"][name], name)
        calls = self.sizer_calls()
        self.assertEqual(calls[0], "recommend omp --json")
        self.assertEqual(calls[1], "snapshot --json")
        self.assertTrue(calls[2].startswith("recommend omp --json --resources "), calls)
        self.assertEqual(len(calls), 3)
        message = self.stderr.getvalue()
        self.assertIn("counted the llama.cpp/qwen3.5-4b-q4_k_m server already running", message)
        self.assertIn("(context 16384) as free GPU memory", message)
        self.assertNotIn("no local configuration", message)

    def test_the_running_six_gigabyte_server_is_counted_as_free_memory(self):
        self.busy_sizer(SELECTED, total_mib=6144, free_mib=2800)
        self.served.return_value = (qwen.FILE_NAME, 32768)
        self.assertEqual(self.argv(), ["/bin/omp", "--approval-mode=always-ask"])
        self.assertIn("contextWindow: 32768\n", (self.agent_dir / "models.yml").read_text())

    def test_a_server_with_other_weights_or_context_is_not_counted(self):
        for served in (("other.gguf", 16384), (qwen.FILE_NAME, 32768), None):
            with self.subTest(served=served):
                if self.calls.exists():
                    self.calls.unlink()
                shutil.rmtree(self.root / "busy", ignore_errors=True)
                self.stderr.truncate(0)
                self.stderr.seek(0)
                self.busy_sizer()
                self.served.return_value = served
                self.assertEqual(self.argv(), ["/bin/omp", *LEGACY])
                self.assertFalse((self.home / ".omp").exists())
                self.assertEqual(self.sizer_calls(), ["recommend omp --json"])
                self.assertIn("no local configuration for this hardware (the measured llama.cpp "
                              "Vulkan load does not fit in free GPU memory)", self.stderr.getvalue())

    def test_a_short_gpu_is_not_rescued_when_the_credit_is_not_enough(self):
        self.busy_sizer(total_mib=4096, free_mib=980)
        self.served.return_value = (qwen.FILE_NAME, 16384)
        with mock.patch.object(omp_hardware, "credit_server_load",
                               side_effect=lambda snap, rule: snap):
            self.assertEqual(self.argv(), ["/bin/omp", *LEGACY])
        self.assertFalse((self.home / ".omp").exists())
        self.assertIn("free GPU memory)", self.stderr.getvalue())

    def test_a_provided_snapshot_is_never_credited(self):
        self.busy_sizer()
        self.served.return_value = (qwen.FILE_NAME, 16384)
        provided = self.root / "provided.json"
        provided.write_text(json.dumps(snapshot(4096, 980)))
        os.environ["PLEBIAN_OMP_RESOURCES"] = str(provided)
        self.assertEqual(self.argv(), ["/bin/omp", *LEGACY])
        self.assertEqual(self.sizer_calls(), [f"recommend omp --json --resources {provided}"])
        self.served.assert_not_called()

    def test_an_assignment_or_other_refusal_never_asks_the_server(self):
        for fixture in (SELECTED_4GB, UNASSIGNED):
            with self.subTest(fixture=fixture.name):
                self.fake_sizer(fixture)
                self.argv()
                self.served.assert_not_called()

    def test_credit_is_capped_at_the_device_total_and_refuses_odd_snapshots(self):
        rule = {"measured_load_bytes": 3440 * MIB}
        credited = omp_hardware.credit_server_load(snapshot(4096, 980), rule)
        self.assertEqual(credited["gpus"][0]["available_bytes"], 4096 * MIB)
        credited = omp_hardware.credit_server_load(snapshot(6144, 600), rule)
        self.assertEqual(credited["gpus"][0]["available_bytes"], 4040 * MIB)
        two = snapshot(4096, 980)
        two["gpus"] = two["gpus"] * 2
        for bad, bad_rule in ((two, rule), (snapshot(4096, 980), {}),
                              (snapshot(4096, 980), {"measured_load_bytes": True}),
                              ({"gpus": [{"total_bytes": 1.0, "available_bytes": 0}]}, rule)):
            self.assertIsNone(omp_hardware.credit_server_load(bad, bad_rule))
        original = snapshot(4096, 980)
        omp_hardware.credit_server_load(original, rule)
        self.assertEqual(original["gpus"][0]["available_bytes"], 980 * MIB)

    def args(self, *extra, agent="qwen-omp"):
        return control.parser().parse_args([
            "new-tab", "1", "--own-tab", "--expect-broker", "a" * 16,
            "--agent", agent, "--title", "t", "--cwd", str(self.cwd), *extra])

    def argv(self, *extra, agent="qwen-omp"):
        return control.agent_argv(self.args(*extra, agent=agent), "/bin/omp", self.cwd)

    @property
    def agent_dir(self):
        return self.home / ".omp" / "agent"

    def test_selection_writes_the_profile_and_omits_model_and_tools(self):
        self.fake_sizer(SELECTED)
        argv = self.argv()
        self.assertEqual(argv, ["/bin/omp", "--approval-mode=always-ask"])
        self.assertEqual(self.calls.read_text(), "recommend omp --json\n")
        selection = json.loads(SELECTED.read_text())["selection"]
        for name in ("config.yml", "SYSTEM.md", "models.yml"):
            path = self.agent_dir / name
            self.assertEqual(path.read_text(), selection["files"][name], name)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600, name)
        config = (self.agent_dir / "config.yml").read_text()
        self.assertIn("default: llama.cpp/qwen3.5-4b-q4_k_m", config)
        self.assertIn("edit:\n  enabled: true\n  mode: hashline\n", config)
        self.assertIn("mcp:\n  enableProjectConfig: false\n", config)
        models = (self.agent_dir / "models.yml").read_text()
        self.assertIn("contextWindow: 32768", models)
        self.assertIn(f"baseUrl: http://127.0.0.1:{qwen.OMP_PORT}/v1", models)
        self.assertNotIn("qwen3.8-max", models)
        self.assertFalse((self.agent_dir / "mcp.json").exists())
        self.assertEqual(self.stderr.getvalue(), "")
        self.assertEqual(self.argv(), argv)

    def test_four_gigabyte_selection_writes_the_16384_profile(self):
        self.fake_sizer(SELECTED_4GB)
        self.assertEqual(self.argv(), ["/bin/omp", "--approval-mode=always-ask"])
        selection = json.loads(SELECTED_4GB.read_text())["selection"]
        self.assertEqual(selection["context_window"], 16384)
        for name in ("config.yml", "SYSTEM.md", "models.yml"):
            self.assertEqual((self.agent_dir / name).read_text(), selection["files"][name], name)
        models = (self.agent_dir / "models.yml").read_text()
        self.assertIn("contextWindow: 16384\n", models)
        self.assertNotIn("32768", models)
        self.assertEqual(self.stderr.getvalue(), "")

    def test_a_context_the_sizer_does_not_assign_is_refused(self):
        for context in (8192, 32769, "16384", None):
            with self.subTest(context=context):
                selection = json.loads(SELECTED_4GB.read_text())["selection"]
                selection["context_window"] = context
                with self.assertRaisesRegex(omp_hardware.OmpProfileError, "assigned model"):
                    omp_hardware.check_selection(selection)

    def test_models_yml_must_name_the_selected_context(self):
        small = json.loads(SELECTED_4GB.read_text())["selection"]
        large = json.loads(SELECTED.read_text())["selection"]
        omp_hardware.check_selection(small)
        omp_hardware.check_selection(large)
        small["files"]["models.yml"] = large["files"]["models.yml"]
        with self.assertRaisesRegex(omp_hardware.OmpProfileError, "assigned model"):
            omp_hardware.check_selection(small)
        doubled = json.loads(SELECTED_4GB.read_text())["selection"]
        doubled["files"]["models.yml"] = doubled["files"]["models.yml"].replace(
            "contextWindow: 16384\n", "contextWindow: 16384\n        contextWindow: 32768\n")
        with self.assertRaisesRegex(omp_hardware.OmpProfileError, "assigned model"):
            omp_hardware.check_selection(doubled)

    def test_literal_kilix_omp_uses_the_sizer_inside_its_terminal(self):
        engine = self.root / "engine"
        binary_dir = engine / "bin"
        binary_dir.mkdir(parents=True)
        # Mirror kitty's boundary: consume frontend options, then run the
        # remaining literal command as the child of the new terminal.
        kitty = binary_dir / "kitty"
        kitty.write_text("#!/bin/sh\nwhile [ \"$1\" = --class ] || [ \"$1\" = --config ] "
                         "|| [ \"$1\" = -o ]; do shift 2; done\nexec \"$@\"\n")
        kitty.chmod(0o755)
        client = binary_dir / "omp"
        client.write_text("#!/usr/bin/python3\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n")
        client.chmod(0o755)
        custom = ["--model", "custom", "-p", "a single argument"]
        output = ["--print", "--mode=json", "one literal operand"]
        for fixture, operands, expected in (
                (UNASSIGNED, [], LEGACY),
                (UNASSIGNED, output, [*LEGACY, *output]),
                (SELECTED, [], ["--approval-mode=always-ask"]),
                (SELECTED, output, ["--approval-mode=always-ask", *output]),
                (SELECTED, custom, custom),
                (SELECTED_4GB, output, ["--approval-mode=always-ask", *output])):
            with self.subTest(fixture=fixture.name, operands=operands):
                sizer = self.fake_sizer(fixture)
                previous = self.calls.read_text() if self.calls.exists() else ""
                child_env = sandbox_env(
                    HOME=str(self.home), PATH=f"{binary_dir}:/usr/bin:/bin",
                    KILIX_STORAGE_HOME=str(self.home / ".local/gpu_terminal/kilix"),
                    KILIX_PTY_BROKER="0", KILIX_TELEMETRY_DISABLE="1",
                    KILIX_PACKAGED_ENGINE_HOME=str(engine), PLEBIAN_MODEL_SIZER=str(sizer))
                result = subprocess.run([ROOT / "kilix", "omp", *operands], cwd=self.cwd,
                                        env=child_env, capture_output=True, text=True,
                                        stdin=subprocess.DEVNULL, timeout=60)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), expected)
                self.assertEqual(self.calls.read_text(), previous + "recommend omp --json\n")
                self.assertEqual((self.agent_dir / "models.yml").exists(), fixture != UNASSIGNED)

    def test_unassigned_hardware_keeps_the_old_flags_and_writes_nothing(self):
        self.fake_sizer(UNASSIGNED)
        self.assertEqual(self.argv(), ["/bin/omp", *LEGACY])
        self.assertFalse((self.home / ".omp").exists())
        self.assertIn("no OMP configuration is assigned for this hardware", self.stderr.getvalue())

    def test_without_a_sizer_the_launch_keeps_the_old_flags(self):
        with mock.patch("system_llm.sizer_executable", return_value=None) as resolve:
            self.assertEqual(self.argv(), ["/bin/omp", *LEGACY])
        resolve.assert_called_once_with(ensure=True)
        self.assertFalse((self.home / ".omp").exists())
        self.assertIn("plebian-model-sizer is unavailable", self.stderr.getvalue())

    def test_the_pinned_sizer_is_installed_on_first_use_but_not_by_a_dry_run(self):
        script = self.fake_sizer(SELECTED)
        os.environ.pop("PLEBIAN_MODEL_SIZER")
        with mock.patch("system_llm.sizer_executable", return_value=str(script)) as resolve:
            self.argv("--dry-run")
            resolve.assert_called_once_with(ensure=False)
            self.assertFalse((self.home / ".omp").exists())
            self.argv()
            resolve.assert_called_with(ensure=True)
        self.assertTrue((self.agent_dir / "config.yml").is_file())

    def test_a_failing_sizer_stops_the_launch(self):
        self.fake_sizer(code=2)
        with self.assertRaisesRegex(control.ControlError, "plebian-model-sizer failed"):
            self.argv()
        self.assertFalse((self.home / ".omp").exists())

    def test_a_sizer_older_than_the_omp_selection_keeps_the_old_flags(self):
        script = self.fake_sizer(code=2)
        script.write_text(
            "#!/bin/sh\n"
            "echo \"plebian-model-sizer recommend: error: argument domain: invalid choice: 'omp' "
            "(choose from help-llm, avatar-chat, voice, runtime)\" >&2\nexit 2\n")
        self.assertEqual(self.argv(), ["/bin/omp", *LEGACY])
        self.assertIn("predates the OMP selection", self.stderr.getvalue())
        self.assertFalse((self.home / ".omp").exists())

    def test_a_report_for_other_weights_is_refused(self):
        report = json.loads(SELECTED.read_text())
        report["selection"]["weights"]["sha256"] = "0" * 64
        changed = self.root / "changed.json"
        changed.write_text(json.dumps(report))
        self.fake_sizer(changed)
        with self.assertRaisesRegex(control.ControlError, "weights"):
            self.argv()
        self.assertFalse((self.home / ".omp").exists())

    def test_an_existing_profile_is_kept_and_named(self):
        self.fake_sizer(SELECTED)
        self.agent_dir.mkdir(parents=True)
        (self.agent_dir / "SYSTEM.md").write_text("user prompt\n")
        argv = self.argv()
        self.assertEqual((self.agent_dir / "SYSTEM.md").read_text(), "user prompt\n")
        self.assertFalse((self.agent_dir / "config.yml").exists())
        self.assertEqual(argv, ["/bin/omp", "--approval-mode=always-ask"])
        self.assertIn("kept your existing SYSTEM.md", self.stderr.getvalue())

    def test_a_profile_kilix_wrote_before_is_silent(self):
        self.fake_sizer(SELECTED)
        self.argv()
        self.argv()
        self.assertEqual(self.stderr.getvalue(), "")

    def test_a_missing_server_is_named_with_the_command_that_serves_it(self):
        self.fake_sizer(SELECTED)
        self.listening.return_value = False
        self.argv()
        message = self.stderr.getvalue()
        self.assertIn(f"127.0.0.1:{qwen.OMP_PORT}", message)
        self.assertIn("kilix models install qwen3.5-4b-q4km", message)
        self.assertIn(f"kilix llama serve --model-id qwen3.5-4b-q4km --port {qwen.OMP_PORT} "
                      "--ctx 32768", message)
        self.assertIn("(context 32768)", message)
        self.assertIn("add `--device` with the NVIDIA GPU `kilix llama devices` lists", message)

    def test_a_missing_four_gigabyte_server_is_served_at_16384(self):
        self.fake_sizer(SELECTED_4GB)
        self.listening.return_value = False
        self.argv()
        message = self.stderr.getvalue()
        self.assertIn(f"kilix llama serve --model-id qwen3.5-4b-q4km --port {qwen.OMP_PORT} "
                      "--ctx 16384", message)
        self.assertIn("(context 16384)", message)

    def test_existing_mcp_servers_are_disabled_on_first_use(self):
        self.fake_sizer(SELECTED)
        self.agent_dir.mkdir(parents=True)
        (self.agent_dir / "mcp.json").write_text(json.dumps({
            "mcpServers": {"kilix-needle": {"command": "kilix-needle", "args": ["mcp"]}},
            "disabledServers": [],
        }))
        self.argv()
        document = json.loads((self.agent_dir / "mcp.json").read_text())
        self.assertEqual(document["disabledServers"], ["kilix-needle"])
        self.assertEqual(document["mcpServers"]["kilix-needle"]["command"], "kilix-needle")

    def test_existing_mcp_scratch_file_is_preserved(self):
        self.fake_sizer(SELECTED)
        self.agent_dir.mkdir(parents=True)
        (self.agent_dir / "mcp.json").write_text("{}")
        scratch = self.agent_dir / "mcp.json.tmp"
        scratch.write_text("unfinished user edit")
        self.argv()
        self.assertEqual(scratch.read_text(), "unfinished user edit")

    def test_profile_creation_collision_keeps_the_other_file(self):
        selection = json.loads(SELECTED.read_text())["selection"]
        self.agent_dir.mkdir(parents=True)
        create = omp_hardware._create_exclusive

        def concurrent_create(path, body):
            if path.name == "SYSTEM.md":
                path.write_text("user prompt")
            create(path, body)

        with mock.patch.object(omp_hardware, "_create_exclusive", side_effect=concurrent_create):
            with self.assertRaisesRegex(omp_hardware.OmpProfileError, "created during profile setup"):
                omp_hardware.apply_profile(selection, self.agent_dir)
        self.assertEqual((self.agent_dir / "SYSTEM.md").read_text(), "user prompt")
        self.assertFalse((self.agent_dir / "config.yml").exists())

    def test_a_bad_mcp_file_rolls_back_the_new_profile(self):
        selection = json.loads(SELECTED.read_text())["selection"]
        self.agent_dir.mkdir(parents=True)
        (self.agent_dir / "mcp.json").write_text("{")
        with self.assertRaises(omp_hardware.OmpProfileError):
            omp_hardware.apply_profile(selection, self.agent_dir)
        for name in ("config.yml", "SYSTEM.md", "models.yml"):
            self.assertFalse((self.agent_dir / name).exists(), name)

    def test_explicit_models(self):
        self.fake_sizer(SELECTED)
        argv = self.argv("--model", "qwen3.7-max")
        self.assertEqual(argv[1:3], ["--model", "qwen3.7-max"])
        self.assertFalse(any(item.startswith("--tools") for item in argv))
        self.assertNotIn("--model", self.argv("--model", "qwen3.8-max"))

    def test_dry_run_does_not_write(self):
        self.fake_sizer(SELECTED)
        self.assertEqual(self.argv("--dry-run"), ["/bin/omp", "--approval-mode=always-ask"])
        self.assertFalse((self.home / ".omp").exists())

    def test_yolo_auto_approves_without_a_tools_list(self):
        self.fake_sizer(SELECTED)
        settings = mock.Mock()
        settings.coding_yolo.return_value = True
        module = mock.Mock(settings=settings)
        with mock.patch.dict(sys.modules, {"kilix_sdk": module, "kilix_sdk.settings": settings}):
            self.assertEqual(self.argv("--coding-yolo"), ["/bin/omp", "--auto-approve"])

    def test_other_agents_never_consult_the_sizer(self):
        self.fake_sizer(code=2)
        others = [agent for agent in control.AGENTS if agent not in ("qwen-omp", "pi")]
        self.assertEqual(len(others), 4)
        for agent in others:
            args = self.args(agent=agent)
            with mock.patch.object(control, "client_subcommands", return_value=frozenset()):
                control.agent_argv(args, f"/bin/{agent}", self.cwd)
        self.assertFalse(self.calls.exists())
        self.assertFalse((self.home / ".omp").exists())


@unittest.skipUnless(os.environ.get("KILIX_OMP_SIZER_TEST_SOURCE"),
                     "set KILIX_OMP_SIZER_TEST_SOURCE to a kilix-system-monitor checkout")
class PinnedSizerContractTests(unittest.TestCase):
    """The real `recommend omp`, on snapshots of named GPUs."""

    def recommend(self, total_mib, free_mib):
        return self.recommend_snapshot(snapshot(total_mib, free_mib))

    def recommend_snapshot(self, resources):
        source = Path(os.environ["KILIX_OMP_SIZER_TEST_SOURCE"])
        sizer = source / "components/plebian-model-sizer/plebian-model-sizer"
        with tempfile.TemporaryDirectory(prefix="kilix-omp-sizer-") as directory:
            path = Path(directory) / "snapshot.json"
            path.write_text(json.dumps(resources))
            done = subprocess.run([shutil.which("python3") or sys.executable, str(sizer),
                                   "recommend", "omp", "--resources", str(path), "--json"],
                                  capture_output=True, timeout=60,
                                  env=sandbox_env(HOME=directory))
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_six_gigabyte_quadro_rtx_3000_gets_the_profile_kilix_accepts(self):
        report = self.recommend(6144, 5000)
        omp_hardware.check_selection(report["selection"])
        self.assertEqual(report["selection"]["role"], "llama.cpp/qwen3.5-4b-q4_k_m")
        self.assertEqual(report["selection"]["context_window"], 32768)
        self.assertEqual(report["selection"]["session_tools"], ["read", "bash", "edit", "write"])
        canned = json.loads(SELECTED.read_text())
        self.assertEqual(report["selection"], canned["selection"])

    def test_four_gigabyte_quadro_m2000m_gets_the_16384_profile_kilix_accepts(self):
        report = self.recommend(4096, 4020)
        omp_hardware.check_selection(report["selection"])
        self.assertEqual(report["hardware_class"], "nvidia-about-4gb")
        self.assertEqual(report["selection"]["context_window"], 16384)
        canned = json.loads(SELECTED_4GB.read_text())
        self.assertEqual(report["selection"], canned["selection"])

    def test_a_busy_gpu_is_selected_once_its_own_server_load_is_credited(self):
        for total, free, context, canned in ((4096, 980, 16384, SELECTED_4GB),
                                             (6144, 2800, 32768, SELECTED)):
            with self.subTest(total=total):
                refused = self.recommend(total, free)
                self.assertIsNone(refused["selection"])
                self.assertEqual(refused["reason"], omp_hardware.FREE_MEMORY_REASON)
                self.assertEqual(refused["hardware_class_rule"]["context_window"], context)
                credited = omp_hardware.credit_server_load(snapshot(total, free),
                                                           refused["hardware_class_rule"])
                report = self.recommend_snapshot(credited)
                omp_hardware.check_selection(report["selection"])
                self.assertEqual(report["selection"], json.loads(canned.read_text())["selection"])

    def test_eight_gigabyte_gpu_is_unassigned(self):
        report = self.recommend(8192, 7400)
        self.assertIsNone(report["selection"])
        self.assertEqual(report["reason"], "no OMP configuration is assigned for this hardware")


if __name__ == "__main__":
    unittest.main()
