import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

# The suite runs both as `discover -s tests` (bare module names) and as
# `-m unittest tests.<module>` (package), so name this directory explicitly.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _env_support import SYSTEM_BASH, sandbox_env  # noqa: E402



ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "config" / "browser.sh"


class BrowserPolicyTests(unittest.TestCase):
    def make_browser(self, directory, name):
        path = Path(directory) / name
        path.write_text(
            "#!/bin/sh\n"
            "printf 'browser=%s\\n' \"${0##*/}\"\n"
            "for argument do\n"
            "  printf 'argument=%s\\n' \"$argument\"\n"
            "done\n"
        )
        path.chmod(0o755)
        return path

    def run_policy(self, directory, *arguments, **overrides):
        script = (
            f'. "{POLICY}"\n'
            '_browser="$(_kilix_find_real_browser)" || exit 90\n'
            '_kilix_exec_real_browser "$_browser" "$@"\n'
        )
        environment = sandbox_env(PATH=str(directory), KILIX_RUN_ALIASES="0")
        environment.update(overrides)
        return subprocess.run(
            [SYSTEM_BASH, "-c", script, "browser-policy-test", *arguments],
            env=environment, text=True, capture_output=True, check=True,
        ).stdout.splitlines()

    def test_pleb_browser_uses_a_pane_without_losing_arguments(self):
        with tempfile.TemporaryDirectory() as directory:
            self.make_browser(directory, "google-chrome")
            self.make_browser(directory, "kilix")
            result = self.run_policy(directory, "https://example.test/a b",
                                     KILIX_HOME=directory, KILIX_RUN_ALIASES="1")
            self.assertEqual(result, ["browser=kilix", "argument=run",
                             f"argument={directory}/google-chrome",
                             "argument=https://example.test/a b"])
            result = self.run_policy(directory, "https://example.test",
                                     KILIX_HOME=directory, KILIX_RUN_ALIASES="1",
                                     KILIX_PRIVATE_XAPP="1")
            self.assertEqual(result[0], "browser=google-chrome")

    def test_preference_order_is_google_then_chromium_then_firefox(self):
        with tempfile.TemporaryDirectory() as directory:
            google = self.make_browser(directory, "google-chrome")
            chromium = self.make_browser(directory, "chromium-browser")
            self.make_browser(directory, "firefox-esr")

            self.assertEqual(
                self.run_policy(directory, "https://example.test")[0],
                "browser=google-chrome",
            )
            google.unlink()
            self.assertEqual(
                self.run_policy(directory, "https://example.test")[0],
                "browser=chromium-browser",
            )
            chromium.unlink()
            self.assertEqual(
                self.run_policy(directory, "https://example.test")[0],
                "browser=firefox-esr",
            )

    def test_chrome_stable_only_install_is_discovered_and_embedded(self):
        with tempfile.TemporaryDirectory() as directory:
            self.make_browser(directory, "google-chrome-stable")
            self.make_browser(directory, "kilix")
            result = self.run_policy(directory, "https://example.test/a b",
                                     KILIX_HOME=directory, KILIX_RUN_ALIASES="1")
            self.assertEqual(result, ["browser=kilix", "argument=run",
                             f"argument={directory}/google-chrome-stable",
                             "argument=https://example.test/a b"])

    def test_debian_chromium_binary_is_discovered(self):
        with tempfile.TemporaryDirectory() as directory:
            self.make_browser(directory, "chromium")
            self.make_browser(directory, "firefox-esr")
            self.assertEqual(self.run_policy(directory, "https://example.test")[0], "browser=chromium")

    def test_browser_from_an_existing_private_pane_uses_the_capture_policy(self):
        with tempfile.TemporaryDirectory() as directory:
            browser = self.make_browser(directory, "firefox-esr")
            browser.write_text("#!/bin/sh\nprintf 'display=%s\\nportal=%s\\ntoolkit=%s\\n' \"$DISPLAY\" \"$WAYLAND_DISPLAY\" \"$GDK_BACKEND\"\n")
            (Path(directory) / "python3").symlink_to(sys.executable)
            output = self.run_policy(directory, "https://example.test", KILIX_HOME=str(ROOT),
                                     KILIX_PRIVATE_XAPP="1", KILIX_PORTAL_HOST_BUS="unix:path=/physical/bus",
                                     DISPLAY=":77", GDK_BACKEND="wayland", WAYLAND_DISPLAY="host-wayland")
            self.assertEqual(output, ["display=:77", "portal=/dev/null", "toolkit=x11"])

    def test_no_supported_browser_signals_the_in_pane_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            script = (
                f'. "{POLICY}"\n'
                'if _kilix_find_real_browser >/dev/null; then exit 1; fi\n'
            )
            environment = sandbox_env(PATH=directory)
            subprocess.run(
                [SYSTEM_BASH, "-c", script],
                env=environment, check=True,
            )

    def test_internal_flags_are_removed_or_translated(self):
        with tempfile.TemporaryDirectory() as directory:
            chrome = self.make_browser(directory, "google-chrome")
            output = self.run_policy(
                directory,
                "--incognito",
                "--no-cursor",
                "https://example.test/private",
            )
            self.assertEqual(
                output,
                [
                    "browser=google-chrome",
                    "argument=--incognito",
                    "argument=https://example.test/private",
                ],
            )

            chrome.unlink()
            self.make_browser(directory, "firefox-esr")
            output = self.run_policy(
                directory,
                "--incognito",
                "--no-cursor",
                "https://example.test/private",
            )
            self.assertEqual(
                output,
                [
                    "browser=firefox-esr",
                    "argument=--private-window",
                    "argument=https://example.test/private",
                ],
            )


if __name__ == "__main__":
    unittest.main()
