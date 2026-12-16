"""Pi's first-use install stays on the pinned release and writes nothing on decline."""
import hashlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "config"))

import pi_install  # noqa: E402


class Done:
    def __init__(self, code=0, out="", err=""):
        self.returncode = code
        self.stdout = out
        self.stderr = err


def _which_ready(name):
    return f"/usr/bin/{name}"


class FetchTests(unittest.TestCase):
    def test_fetch_verified_rejects_a_mismatch(self):
        with self.assertRaises(pi_install.PinError):
            pi_install.fetch_verified("https://example.invalid/pi", "ab" * 32, lambda url: b"nope")

    def test_fetch_verified_accepts_a_match(self):
        data = b"pinned-bytes"
        digest = hashlib.sha256(data).hexdigest()
        self.assertEqual(pi_install.fetch_verified("https://example.invalid/pi", digest,
                                                   lambda url: data), data)

    def test_local_node_licence_matches_the_pin(self):
        data = pi_install.node_licence_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(), pi_install.NODE_LICENSE_SHA256)
        self.assertTrue(data.startswith(b"Node.js is licensed for use as follows:\n"))


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="kilix-pi-home-")
        self.addCleanup(self.directory.cleanup)
        self.home = Path(self.directory.name)

    def _empty(self):
        return list(self.home.rglob("*"))

    def _decline(self, *, runner, which, stdin="n\n"):
        def fetcher(url):
            raise AssertionError(f"fetched {url}")

        out, err = io.StringIO(), io.StringIO()
        with context_redirect(out, err):
            code = pi_install.install(
                self.home, stdin=io.StringIO(stdin), fetcher=fetcher, runner=runner,
                which=which)
        return code, out.getvalue(), err.getvalue()

    def test_decline_with_a_supported_node_fetches_nothing_and_writes_nothing(self):
        def runner(argv, env=None):
            if len(argv) > 1 and argv[1] == "-e":
                return Done(0)
            raise AssertionError(argv)

        code, out, err = self._decline(runner=runner, which=_which_ready)
        self.assertEqual(code, 1)
        self.assertIn("cancelled. Nothing was installed.", out)
        self.assertIn("MIT License", out)
        self.assertIn("Pin: @earendil-works/pi-coding-agent@1.5.2", out)
        self.assertNotIn("private Node.js", out)
        self.assertLess(out.index("MIT License"), out.index("Install Pi"))
        self.assertEqual(self._empty(), [])
        self.assertEqual(err, "")

    def test_supported_node_decline_does_not_need_the_node_licence_file(self):
        def runner(argv, env=None):
            if len(argv) > 1 and argv[1] == "-e":
                return Done(0)
            raise AssertionError(argv)

        with mock.patch.object(pi_install, "NODE_LICENSE_NAME", "missing-node.LICENSE"):
            code, out, err = self._decline(runner=runner, which=_which_ready)
        self.assertEqual(code, 1)
        self.assertIn("cancelled. Nothing was installed.", out)
        self.assertEqual(err, "")
        self.assertEqual(self._empty(), [])

    def _missing_or_old_decline(self, which, runner):
        asked = []

        class Stdin:
            def readline(self):
                asked.append(True)
                return "n\n"

        def fetcher(url):
            raise AssertionError(f"fetched {url}")

        out, err = io.StringIO(), io.StringIO()
        with context_redirect(out, err):
            code = pi_install.install(
                self.home, stdin=Stdin(), fetcher=fetcher, runner=runner, which=which)
        text = out.getvalue()
        self.assertEqual(code, 1)
        self.assertEqual(asked, [True])
        self.assertIn("Node.js is licensed for use as follows:", text)
        self.assertIn("Pin: @earendil-works/pi-coding-agent@1.5.2", text)
        self.assertIn("cancelled. Nothing was installed.", text)
        self.assertLess(text.index("Node.js is licensed for use as follows:"),
                        text.index("Install Pi"))
        self.assertLess(text.index("Install Pi"), text.index("cancelled. Nothing was installed."))
        self.assertNotIn(pi_install.NODE_LICENSE_URL, text)
        self.assertEqual(err.getvalue(), "")
        self.assertEqual(self._empty(), [])

    def test_decline_with_a_missing_node_shows_the_local_licence_and_fetches_nothing(self):
        def runner(argv, env=None):
            raise AssertionError(argv)

        self._missing_or_old_decline(lambda name: None, runner)

    def test_decline_with_an_old_node_shows_the_local_licence_and_fetches_nothing(self):
        def runner(argv, env=None):
            if len(argv) > 1 and argv[1] == "-e":
                return Done(1)
            raise AssertionError(argv)

        self._missing_or_old_decline(_which_ready, runner)

    def test_missing_node_eof_is_not_acceptance(self):
        def fetcher(url):
            raise AssertionError(f"fetched {url}")

        out, err = io.StringIO(), io.StringIO()
        with context_redirect(out, err):
            code = pi_install.install(
                self.home, stdin=io.StringIO(""), fetcher=fetcher, runner=lambda *a, **k: Done(1),
                which=lambda name: None)
        self.assertEqual(code, 1)
        self.assertIn("cancelled. Nothing was installed.", out.getvalue())
        self.assertIn("Node.js is licensed for use as follows:", out.getvalue())
        self.assertEqual(self._empty(), [])
        self.assertEqual(err.getvalue(), "")

    def test_a_bad_local_node_licence_downloads_nothing_and_does_not_ask(self):
        def fetcher(url):
            raise AssertionError(f"fetched {url}")

        class Stdin:
            def readline(self):
                raise AssertionError("asked without a verified licence")

        err = io.StringIO()
        with mock.patch.object(pi_install, "NODE_LICENSE_SHA256", "ab" * 32), \
                context_redirect(io.StringIO(), err):
            code = pi_install.install(
                self.home, stdin=Stdin(), fetcher=fetcher, runner=lambda *a, **k: Done(1),
                which=lambda name: None)
        self.assertEqual(code, 1)
        self.assertIn("does not match pin", err.getvalue())
        self.assertEqual(self._empty(), [])

    def test_a_missing_local_node_licence_downloads_nothing_and_does_not_ask(self):
        def fetcher(url):
            raise AssertionError(f"fetched {url}")

        class Stdin:
            def readline(self):
                raise AssertionError("asked without a verified licence")

        err = io.StringIO()
        with mock.patch.object(pi_install, "NODE_LICENSE_NAME", "missing-node.LICENSE"), \
                context_redirect(io.StringIO(), err):
            code = pi_install.install(
                self.home, stdin=Stdin(), fetcher=fetcher, runner=lambda *a, **k: Done(1),
                which=lambda name: None)
        self.assertEqual(code, 1)
        self.assertIn("missing", err.getvalue())
        self.assertEqual(self._empty(), [])

    @unittest.skipUnless(sys.platform.startswith("linux"),
                         'Node.js publishes Linux tarballs only; pi install refuses elsewhere (pi_install._node_spec)')
    def test_missing_node_downloads_only_after_an_explicit_yes(self):
        events = []

        class Stdin:
            def readline(self):
                events.append("ask")
                return "y\n"

        def fetcher(url):
            events.append(url)
            raise pi_install.PinError("stopped before any payload was kept")

        err = io.StringIO()
        with context_redirect(io.StringIO(), err):
            code = pi_install.install(
                self.home, stdin=Stdin(), fetcher=fetcher, runner=lambda *a, **k: Done(1),
                which=lambda name: None)
        node_url, _digest, _name = pi_install._node_spec()
        self.assertEqual(code, 1)
        self.assertEqual(events, ["ask", node_url])
        self.assertNotIn(pi_install.NODE_LICENSE_URL, events)
        self.assertIn("stopped before any payload was kept", err.getvalue())
        self.assertFalse(pi_install.wrapper_path(self.home).exists())
        self.assertFalse(pi_install.current_dir(self.home).exists())
        self.assertFalse(any(path.name.endswith(".tar.xz") or path.name.endswith(".tgz")
                             for path in self.home.rglob("*")))

    @unittest.skipUnless(sys.platform.startswith("linux"),
                         'Node.js publishes Linux tarballs only; pi install refuses elsewhere (pi_install._node_spec)')
    def test_assume_yes_shows_the_node_licence_before_the_runtime_download(self):
        events = []

        def fetcher(url):
            events.append(url)
            raise pi_install.PinError("stopped before any payload was kept")

        out = io.StringIO()
        with context_redirect(out, io.StringIO()):
            code = pi_install.install(
                self.home, assume_yes=True, fetcher=fetcher, runner=lambda *a, **k: Done(1),
                which=lambda name: None)
        node_url, _digest, _name = pi_install._node_spec()
        text = out.getvalue()
        self.assertEqual(code, 1)
        self.assertEqual(events, [node_url])
        self.assertIn("Node.js is licensed for use as follows:", text)
        self.assertIn("MIT License", text)
        self.assertNotIn("Install Pi", text)
        self.assertLess(text.index("Node.js is licensed for use as follows:"),
                        text.index("Pin:"))
        self.assertFalse(pi_install.wrapper_path(self.home).exists())

    def test_accept_publishes_the_pinned_tarball_and_a_second_run_does_not_fetch(self):
        seen = []

        def fetch_verified(url, digest, fetcher):
            seen.append((url, digest))
            self.assertNotIn("latest", url)
            return b"tarball-bytes"

        def runner(argv, env=None):
            if len(argv) > 1 and argv[1] == "-e":
                return Done(0)
            if "install" in argv:
                self.assertIn("--ignore-scripts", argv)
                self.assertNotIn("@latest", " ".join(argv))
                prefix = Path(argv[argv.index("--prefix") + 1])
                self.assertTrue(str(prefix).endswith(f".stage-{os.getpid()}") or
                                prefix.name.startswith(".stage-"))
                tarball = argv[-1]
                self.assertTrue(tarball.endswith(pi_install.TARBALL_NAME))
                bindir = prefix / "node_modules" / ".bin"
                bindir.mkdir(parents=True)
                script = bindir / "pi"
                script.write_text("#!/bin/sh\nprintf '1.5.2\\n'\n")
                script.chmod(0o755)
                (prefix / "npm-cache").mkdir()
                return Done(0)
            if argv[-1] == "--version":
                return Done(0, "1.5.2\n")
            raise AssertionError(argv)

        out = io.StringIO()
        with mock.patch.object(pi_install, "fetch_verified", side_effect=fetch_verified), \
                context_redirect(out, io.StringIO()):
            code = pi_install.install(
                self.home, stdin=io.StringIO("y\n"), runner=runner, which=_which_ready)
        self.assertEqual(code, 0, out.getvalue())
        self.assertEqual(seen, [(pi_install.TARBALL_URL, pi_install.TARBALL_SHA256)])
        wrapper = pi_install.wrapper_path(self.home)
        self.assertIn(pi_install.MARKER_PIN, wrapper.read_text())
        self.assertIn(pi_install.MARKER_PREFIX, wrapper.read_text())
        receipt = (pi_install.current_dir(self.home) / "receipt.json").read_text()
        self.assertIn('"version": "1.5.2"', receipt)
        self.assertFalse((pi_install.current_dir(self.home) / "npm-cache").exists())
        seen.clear()

        def runner_again(argv, env=None):
            self.assertEqual(argv[0], str(wrapper))
            self.assertEqual(argv[1:], ["--version"])
            return Done(0, "1.5.2\n")

        with mock.patch.object(pi_install, "fetch_verified", side_effect=AssertionError("refetch")), \
                context_redirect(io.StringIO(), io.StringIO()):
            again = pi_install.install(
                self.home, stdin=io.StringIO(""), runner=runner_again, which=_which_ready)
        self.assertEqual(again, 0)
        self.assertEqual(seen, [])

    def test_npm_failure_does_not_publish_the_wrapper(self):
        def fetch_verified(url, digest, fetcher):
            return b"tarball-bytes"

        def runner(argv, env=None):
            if len(argv) > 1 and argv[1] == "-e":
                return Done(0)
            if "install" in argv:
                return Done(1, "", "npm failed")
            raise AssertionError(argv)

        err = io.StringIO()
        with mock.patch.object(pi_install, "fetch_verified", side_effect=fetch_verified), \
                context_redirect(io.StringIO(), err):
            code = pi_install.install(
                self.home, stdin=io.StringIO("yes\n"), runner=runner, which=_which_ready)
        self.assertEqual(code, 1)
        self.assertIn("npm failed", err.getvalue())
        self.assertFalse(pi_install.wrapper_path(self.home).exists())
        self.assertFalse(pi_install.current_dir(self.home).exists())

    def test_a_wrong_version_is_not_published(self):
        def fetch_verified(url, digest, fetcher):
            return b"tarball-bytes"

        def runner(argv, env=None):
            if len(argv) > 1 and argv[1] == "-e":
                return Done(0)
            if "install" in argv:
                return Done(0)
            if argv[-1] == "--version":
                return Done(0, "1.6.0\n")
            raise AssertionError(argv)

        with mock.patch.object(pi_install, "fetch_verified", side_effect=fetch_verified), \
                context_redirect(io.StringIO(), io.StringIO()):
            code = pi_install.install(
                self.home, assume_yes=True, runner=runner, which=_which_ready)
        self.assertEqual(code, 1)
        self.assertFalse(pi_install.wrapper_path(self.home).exists())

    def test_within_pin_reinstalls_without_asking_or_contacting_latest(self):
        def fetch_verified(url, digest, fetcher):
            self.assertEqual(url, pi_install.TARBALL_URL)
            self.assertNotIn("latest", url)
            return b"tarball-bytes"

        def runner(argv, env=None):
            if len(argv) > 1 and argv[1] == "-e":
                return Done(0)
            if "install" in argv:
                return Done(0)
            if argv[-1] == "--version":
                return Done(0, "1.5.2\n")
            raise AssertionError(argv)

        class Stdin:
            def readline(self):
                raise AssertionError("within_pin asked")

        with mock.patch.object(pi_install, "fetch_verified", side_effect=fetch_verified), \
                context_redirect(io.StringIO(), io.StringIO()):
            code = pi_install.install(
                self.home, stdin=Stdin(), runner=runner, which=_which_ready, within_pin=True)
        self.assertEqual(code, 0)
        self.assertIn(pi_install.MARKER_PIN, pi_install.wrapper_path(self.home).read_text())

    def test_a_foreign_pi_is_not_overwritten(self):
        wrapper = pi_install.wrapper_path(self.home)
        wrapper.parent.mkdir(parents=True)
        wrapper.write_text("#!/bin/sh\necho foreign\n")
        wrapper.chmod(0o755)

        def fetcher(url):
            raise AssertionError(url)

        code = pi_install.install(self.home, assume_yes=True, fetcher=fetcher, which=_which_ready)
        self.assertEqual(code, 2)
        self.assertIn("foreign", wrapper.read_text())

    def test_kilix_install_dispatches_pi_to_this_module(self):
        import install as installer
        agent = next(item for item in installer.AGENTS if item["id"] == "pi")
        self.assertEqual(agent["command"], "pi")
        self.assertEqual(agent["update"], ("pi", "update"))
        with mock.patch.object(pi_install, "install", return_value=0) as install:
            code = installer._install_agent(agent, assume_yes=True)
        self.assertEqual(code, 0)
        install.assert_called_once()
        self.assertTrue(install.call_args.kwargs["assume_yes"])


class WrapperTests(unittest.TestCase):
    def test_self_update_execs_the_pinned_binary_as_version(self):
        with tempfile.TemporaryDirectory(prefix="kilix-pi-wrap-") as temporary:
            prefix = Path(temporary) / "current"
            real_dir = prefix / "node_modules" / ".bin"
            node_bin = prefix / "node" / "bin"
            real_dir.mkdir(parents=True)
            node_bin.mkdir(parents=True)
            node = node_bin / "node"
            node.write_text("#!/bin/sh\nexit 0\n")
            node.chmod(0o755)
            real = real_dir / "pi"
            real.write_text(
                "#!/bin/sh\n"
                "printf 'SKIP=%s\\n' \"$PI_SKIP_VERSION_CHECK\"\n"
                "printf 'PATH=%s\\n' \"$PATH\"\n"
                "printf 'ARGS=%s\\n' \"$*\"\n")
            real.chmod(0o755)
            wrapper = Path(temporary) / "pi"
            wrapper.write_text(pi_install.render_wrapper(str(prefix)))
            wrapper.chmod(0o755)

            def run(*args):
                done = subprocess.run([str(wrapper), *args], capture_output=True, text=True, check=False)
                self.assertEqual(done.returncode, 0, done.stderr)
                return done.stdout

            for args in (("update",), ("update", "--self"), ("update", "--all"),
                         ("update", "--force"), ("update", "self"), ("update", "pi"),
                         ("update", "--extensions", "--self")):
                self.assertIn("ARGS=--version", run(*args), args)
            self.assertIn("ARGS=update --extensions left-pad",
                          run("update", "--extensions", "left-pad"))
            self.assertIn("ARGS=update --extension left-pad",
                          run("update", "--extension", "left-pad"))
            self.assertIn("ARGS=update --models", run("update", "--models"))
            self.assertIn("ARGS=update --help", run("update", "--help"))
            shown = run("--version")
            self.assertIn("SKIP=1", shown)
            self.assertIn("ARGS=--version", shown)
            path = next(line for line in shown.splitlines() if line.startswith("PATH="))
            self.assertTrue(path.startswith("PATH=" + str(node_bin)))

    def test_update_classification_matches_the_pin_rule(self):
        self.assertFalse(pi_install.update_changes_self(["--version"]))
        self.assertTrue(pi_install.update_changes_self(["update"]))
        self.assertFalse(pi_install.update_changes_self(["update", "--extensions"]))
        self.assertTrue(pi_install.update_changes_self(["update", "--extensions", "--all"]))
        self.assertFalse(pi_install.update_changes_self(["update", "some-extension"]))


class context_redirect:
    def __init__(self, out, err):
        self.out = out
        self.err = err
        self._out = None
        self._err = None

    def __enter__(self):
        self._out = mock.patch("sys.stdout", self.out)
        self._err = mock.patch("sys.stderr", self.err)
        self._out.start()
        self._err.start()
        return self

    def __exit__(self, *exc):
        self._out.stop()
        self._err.stop()


if __name__ == "__main__":
    unittest.main()
