"""Install the pinned Pi coding agent into the user's home.

The release is ``@earendil-works/pi-coding-agent`` 1.5.2. Nothing is written,
and neither the runtime nor the package is downloaded, until the user accepts
the licence. A private Node.js is offered the same way when the host has no
Node.js 22.19 or newer: the pinned licence text is shown from this tree after
its sha256 matches, with no download. ``pi update`` is intercepted by the
wrapper this module installs, so a later update cannot leave that pin.
"""
from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import os
from pathlib import Path
import platform
import shutil
import stat
import subprocess
import sys
import urllib.error
import urllib.request


PIN = "1.5.2"
PACKAGE = "@earendil-works/pi-coding-agent"
TARBALL_NAME = "pi-coding-agent-1.5.2.tgz"
TARBALL_URL = (
    "https://registry.npmjs.org/@earendil-works/pi-coding-agent/-/" + TARBALL_NAME)
TARBALL_SHA256 = "691bde186273b457d9d1c41d0fd47b57853b5e85ded1add1a1f6b78e66c261f4"
NODE_VERSION = "v22.23.5"
NODE_SHA256 = {
    "x86_64": "cdeb8670a0c81f51b4dc4ac61919f9b1ad917b304bf8221eb939570663d240f8",
    "aarch64": "2babb9eb5264860d540849f4b064a6fbdebcdc323657d9d382ce23d313fd5e09",
}
# Provenance of config/node-v22.23.5.LICENSE. The installer shows that file
# after checking NODE_LICENSE_SHA256. It does not fetch this URL.
NODE_LICENSE_URL = "https://raw.githubusercontent.com/nodejs/node/v22.23.5/LICENSE"
NODE_LICENSE_SHA256 = "c738ae413cf561f174e34f6961f8ca458aae2369a73640dda6234c629b98bcc4"
NODE_LICENSE_NAME = "node-v22.23.5.LICENSE"
# The npm package has no licence file. This is the MIT text at tag v1.5.2.
PI_LICENSE = """\
MIT License

Copyright (c) 2025 Mario Zechner

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""
NODE_PROBE = (
    "const parts = process.versions.node.split('.').map(Number);\n"
    "const major = parts[0], minor = parts[1];\n"
    "process.exit(major > 22 || (major === 22 && minor >= 19) ? 0 : 1);\n"
)
MARKER_PIN = "# kilix-pi-pin: " + PIN
MARKER_PREFIX = "# kilix-pi-prefix: "


class PinError(RuntimeError):
    """The pin could not be fetched, checked, or published."""


def prefix_dir(home: Path) -> Path:
    return home / ".local" / "share" / "kilix" / "pi"


def current_dir(home: Path) -> Path:
    return prefix_dir(home) / "current"


def wrapper_path(home: Path) -> Path:
    return home / ".local" / "bin" / "pi"


def update_changes_self(argv):
    """Whether this argv would change the Pi package itself.

    Extension and model updates pass through. A bare update, ``--self``,
    ``--all``, ``--force`` with no other target, and the positional names
    ``self`` and ``pi`` stay on the pin. ``--help`` passes through.
    """
    if not argv or argv[0] != "update":
        return False
    rest = argv[1:]
    if any(arg in ("-h", "--help") for arg in rest):
        return False
    self_flag = "--self" in rest
    extensions_flag = "--extensions" in rest
    models_flag = "--models" in rest
    all_flag = "--all" in rest
    positionals = []
    skip_next = False
    extension_source = None
    for index, arg in enumerate(rest):
        if skip_next:
            skip_next = False
            continue
        if arg == "--extension":
            if index + 1 < len(rest) and not rest[index + 1].startswith("-"):
                extension_source = rest[index + 1]
                skip_next = True
            continue
        if arg.startswith("-"):
            continue
        positionals.append(arg)
    source = positionals[0] if positionals else None
    if source in ("self", "pi"):
        return True
    if self_flag or all_flag:
        return True
    if models_flag or extension_source or extensions_flag or source:
        return False
    return True


def render_wrapper(prefix):
    """A stdlib wrapper. It does not import Kilix, so the pin survives a missing tree."""
    if not prefix.startswith("/") or "\n" in prefix or "\x00" in prefix:
        raise PinError("the Pi prefix must be an absolute path")
    function = inspect.getsource(update_changes_self)
    main = (
        "def main():\n"
        "    os.environ['PI_SKIP_VERSION_CHECK'] = '1'\n"
        "    node_bin = os.path.join(PREFIX, 'node', 'bin')\n"
        "    if os.path.isdir(node_bin):\n"
        "        os.environ['PATH'] = node_bin + os.pathsep + os.environ.get('PATH', '')\n"
        "    real = os.path.join(PREFIX, 'node_modules', '.bin', 'pi')\n"
        "    if not os.path.isfile(real) or not os.access(real, os.X_OK):\n"
        "        sys.stderr.write('pi: pinned install is missing at %s\\n' % real)\n"
        "        return 1\n"
        "    args = sys.argv[1:]\n"
        "    if update_changes_self(args):\n"
        "        os.execv(real, [real, '--version'])\n"
        "    os.execv(real, [real, *args])\n"
        "\n"
        "if __name__ == '__main__':\n"
        "    sys.exit(main() or 0)\n"
    )
    return (
        "#!/usr/bin/env python3\n"
        f"{MARKER_PIN}\n"
        f"{MARKER_PREFIX}{prefix}\n"
        "import os\n"
        "import sys\n"
        f"PREFIX = {prefix!r}\n"
        "\n"
        + function
        + "\n"
        + main
    )


def node_licence_bytes():
    """The pinned Node.js licence, or ``PinError`` if the local text is wrong.

    The bytes live next to this module so a machine with no network can show
    them before the consent question. A mismatch refuses the install. It does
    not fall back to downloading the licence.
    """
    path = Path(__file__).with_name(NODE_LICENSE_NAME)
    try:
        data = path.read_bytes()
    except OSError as error:
        raise PinError(f"Node.js licence text is missing ({NODE_LICENSE_NAME})") from error
    actual = hashlib.sha256(data).hexdigest()
    if actual != NODE_LICENSE_SHA256:
        raise PinError(
            f"local Node.js licence sha256 {actual} does not match pin {NODE_LICENSE_SHA256}")
    return data


def _urlopen(url):
    request = urllib.request.Request(url, headers={"User-Agent": "kilix-pi-install"})
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            return response.read()
    except (OSError, urllib.error.URLError) as error:
        raise PinError(f"could not download {url}: {error}") from error


def fetch_verified(url, digest, fetcher):
    """Download ``url`` and refuse the bytes unless they match ``digest``."""
    data = fetcher(url)
    actual = hashlib.sha256(data).hexdigest()
    if actual != digest:
        raise PinError(f"{url} sha256 {actual} does not match pin {digest}")
    return data


def _run(argv, env=None):
    return subprocess.run(
        argv, env=env, capture_output=True, text=True, check=False)


def _node_spec():
    machine = platform.machine()
    try:
        arch = {"x86_64": "x64", "aarch64": "arm64"}[machine]
    except KeyError as error:
        raise PinError(
            f"Pi needs Node.js {NODE_VERSION} and this machine is {machine}") from error
    name = f"node-{NODE_VERSION}-linux-{arch}.tar.xz"
    url = f"https://nodejs.org/dist/{NODE_VERSION}/{name}"
    return url, NODE_SHA256[machine], name


def _version_is_pin(text):
    import re
    return re.search(r"(?<![0-9])" + re.escape(PIN) + r"(?![0-9])", text or "") is not None


def _our_wrapper(path):
    try:
        info = path.lstat()
    except OSError:
        return False
    if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
        return False
    try:
        with path.open("rb") as handle:
            head = handle.read(4096)
    except OSError:
        return False
    return MARKER_PIN.encode() in head and MARKER_PREFIX.encode() in head


def _foreign_wrapper(path):
    try:
        info = path.lstat()
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    if not stat.S_ISREG(info.st_mode):
        return True
    return not _our_wrapper(path)


def _ask(stdin):
    print(f"Install Pi {PIN}? [y/N] ", end="", flush=True)
    stream = sys.stdin if stdin is None else stdin
    try:
        line = stream.readline()
    except EOFError:
        return ""
    if line == "":
        return ""
    return line.strip().lower()


def _accepted(answer):
    return answer in ("y", "yes")


def _remove(path):
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.is_dir():
        shutil.rmtree(path)


def _host_node_ready(which, runner):
    node = which("node")
    npm = which("npm")
    if not node or not npm:
        return False, node
    probed = runner([node, "-e", NODE_PROBE])
    return probed.returncode == 0, node


def _publish(stage, current, home, receipt):
    cache = stage / "npm-cache"
    if cache.exists():
        shutil.rmtree(cache)
    parent = current.parent
    parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    incoming = parent / ".incoming"
    previous = parent / ".previous"
    _remove(incoming)
    os.rename(stage, incoming)
    if previous.exists():
        _remove(previous)
    if current.exists():
        os.rename(current, previous)
    os.rename(incoming, current)
    (current / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    os.chmod(current / "receipt.json", 0o600)
    destination = wrapper_path(home)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.parent / ".pi.new"
    temporary.write_text(render_wrapper(str(current)))
    os.chmod(temporary, 0o755)
    os.replace(temporary, destination)
    if previous.exists():
        _remove(previous)


def install(home, *, assume_yes=False, stdin=None, fetcher=None, runner=None,
            which=None, within_pin=False):
    """Install the pin under ``home`` after the licence is accepted.

    A decline returns 1, downloads neither the Node.js runtime nor the Pi
    package, and leaves no prefix and no wrapper. ``within_pin`` reinstalls
    this release without asking and without contacting ``@latest``.
    """
    home = Path(home)
    fetcher = fetcher or _urlopen
    runner = runner or _run
    which = which or shutil.which
    current = current_dir(home)
    wrapper = wrapper_path(home)
    if wrapper.exists() and _foreign_wrapper(wrapper):
        print(f"kilix install: {wrapper} is not the Kilix Pi pin; it was left unchanged.",
              file=sys.stderr)
        return 2
    if _our_wrapper(wrapper):
        shown = runner([str(wrapper), "--version"])
        if shown.returncode == 0 and _version_is_pin(shown.stdout):
            print(f"Pi {PIN} is already installed: {wrapper}")
            return 0
    ready, host_node = _host_node_ready(which, runner)
    print("Pi coding agent licence (MIT):")
    print(PI_LICENSE)
    if not within_pin and not ready:
        print(f"This machine needs a private Node.js {NODE_VERSION} (22.19 or newer).")
        print("Node.js licence:")
        try:
            licence = node_licence_bytes()
        except PinError as error:
            print(f"kilix install: {error}", file=sys.stderr)
            return 1
        sys.stdout.write(licence.decode("utf-8", "replace"))
        if not licence.endswith(b"\n"):
            print()
    print(f"Pin: {PACKAGE}@{PIN}")
    print(f"Source: {TARBALL_URL}")
    print(f"sha256: {TARBALL_SHA256}")
    print(f"Installs into: {current}")
    print(f"Command: {wrapper}")
    print("`pi update` stays on this pin.")
    if not within_pin and not assume_yes:
        if not _accepted(_ask(stdin)):
            print("cancelled. Nothing was installed.")
            return 1
    stage = prefix_dir(home) / f".stage-{os.getpid()}"
    try:
        if stage.exists():
            _remove(stage)
        stage.mkdir(parents=True, mode=0o700)
        node_for_run = host_node
        node_receipt = "host"
        if not ready:
            url, digest, name = _node_spec()
            payload = fetch_verified(url, digest, fetcher)
            print(f"verified node tarball sha256 {digest}")
            archive = stage / name
            archive.write_bytes(payload)
            node_dir = stage / "node"
            node_dir.mkdir(mode=0o700)
            extracted = runner(["tar", "-xJf", str(archive), "--strip-components=1", "-C", str(node_dir)])
            archive.unlink(missing_ok=True)
            if extracted.returncode != 0:
                raise PinError(extracted.stderr.strip() or "could not extract Node.js")
            node_for_run = str(node_dir / "bin" / "node")
            node_receipt = NODE_VERSION
        tarball = fetch_verified(TARBALL_URL, TARBALL_SHA256, fetcher)
        print(f"verified pi tarball sha256 {TARBALL_SHA256}")
        tarball_path = stage / TARBALL_NAME
        tarball_path.write_bytes(tarball)
        if ready:
            npm_argv = [which("npm")]
            run_env = None
        else:
            npm_cli = stage / "node" / "lib" / "node_modules" / "npm" / "bin" / "npm-cli.js"
            npm_argv = [node_for_run, str(npm_cli)]
            run_env = os.environ.copy()
            run_env["PATH"] = str(stage / "node" / "bin") + os.pathsep + run_env.get("PATH", "")
            run_env["PI_SKIP_VERSION_CHECK"] = "1"
        installed = runner([
            *npm_argv, "install", "--global=false", "--prefix", str(stage),
            "--cache", str(stage / "npm-cache"), "--ignore-scripts", "--no-audit",
            "--no-fund", str(tarball_path),
        ], env=run_env)
        if installed.returncode != 0:
            detail = (installed.stderr or installed.stdout or "npm install failed").strip()
            raise PinError(detail)
        tarball_path.unlink(missing_ok=True)
        entry = stage / "node_modules" / ".bin" / "pi"
        version_env = os.environ.copy()
        version_env["PI_SKIP_VERSION_CHECK"] = "1"
        if not ready:
            version_env["PATH"] = str(stage / "node" / "bin") + os.pathsep + version_env.get("PATH", "")
        shown = runner([str(entry), "--version"], env=version_env)
        if shown.returncode != 0 or not _version_is_pin(shown.stdout):
            raise PinError(f"installed pi reported {shown.stdout!r}, expected {PIN}")
        receipt = {
            "package": PACKAGE,
            "version": PIN,
            "tarball_sha256": TARBALL_SHA256,
            "node": node_receipt,
            "prefix": str(current),
        }
        _publish(stage, current, home, receipt)
    except (PinError, OSError) as error:
        print(f"kilix install: {error}", file=sys.stderr)
        _remove(stage)
        _remove(prefix_dir(home) / ".incoming")
        return 1
    print(f"Pi {PIN} is installed: {wrapper}")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--yes", action="store_true", help="skip the question; still print the licence")
    parser.add_argument("--within-pin", action="store_true",
                        help="reinstall the pin without asking and without contacting @latest")
    parser.add_argument("--home", type=Path, default=None, help="home directory (default: the current home)")
    args = parser.parse_args(argv)
    home = args.home if args.home is not None else Path.home()
    return install(home, assume_yes=args.yes, within_pin=args.within_pin)


if __name__ == "__main__":
    sys.exit(main())
