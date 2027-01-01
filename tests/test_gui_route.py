"""Execute generated session launchers from a non-interactive shell."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'config'))
import gui_route
sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from _env_support import SYSTEM_PATH, SYSTEM_PYTHON  # noqa: E402


class GuiRoute(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.bin = self.root / 'original commands'
        self.bin.mkdir()
        self.log = self.root / 'argv.json'
        for name in ('kilix', 'firefox', 'evince', 'mpv', 'qemu-system-x86_64',
                     'cheese', 'xterm', 'gparted', 'kilix-amp', 'lxpolkit', 'python3'):
            script = self.bin / name
            script.write_text('#!' + SYSTEM_PYTHON + '\nimport json,os,sys\n'
                              'from pathlib import Path\n'
                              'Path(os.environ["RECORD"]).write_text(json.dumps(sys.argv))\n'
                              'Path(os.environ["RECORD"]+".env").write_text(json.dumps(dict(os.environ)))\n'
                              'raise SystemExit(23)\n')
            script.chmod(0o700)
        self.env = dict(PATH=str(self.bin) + ':' + SYSTEM_PATH, HOME=str(self.root),
                        DISPLAY=':321', RECORD=str(self.log),
                        XDG_DATA_HOME=str(self.root), XDG_DATA_DIRS=str(self.root),
                        KILIX_RUN_ALIASES='1')
        with patch.dict(os.environ, self.env, clear=True), \
                patch.object(gui_route, 'installed_gui_commands',
                             return_value=['python3', 'lxpolkit', 'cheese']):
            self.route = Path(gui_route.prepare(str(self.root), str(self.bin/'kilix')))
        self.env['PATH'] = str(self.route) + ':' + self.env['PATH']

    def run_command(self, command, args=(), **env):
        result = subprocess.run(['/bin/sh', '-c', 'exec "$@"', 'test', command, *args],
                                env={**self.env, **env}, capture_output=True, text=True)
        self.assertEqual(result.returncode, 23, result.stderr)
        return json.loads(self.log.read_text()), result.stderr

    def test_observed_apps_enter_tab_runner(self):
        for command in ('firefox', 'evince', 'mpv', 'cheese', 'xterm', 'gparted', 'kilix-amp'):
            with self.subTest(command=command):
                argv, _ = self.run_command(command, ['a b', ';touch forbidden', '--literal=$HOME'])
                self.assertEqual(argv, [str(self.bin/'kilix'), 'run', str(self.bin/command),
                                        'a b', ';touch forbidden', '--literal=$HOME'])

    def test_private_children_and_opt_out_never_recurse(self):
        for env in ({'KILIX_PRIVATE_XAPP': '1'}, {'KILIX_RUN_ALIASES': '0'}, {'DISPLAY': ''}):
            argv, _ = self.run_command('evince', ['report.pdf'], **env)
            self.assertEqual(argv, [str(self.bin/'evince'), 'report.pdf'])

    def test_terminal_and_headless_uses_remain_direct(self):
        for command, args in [('firefox', ['--headless']), ('evince', ['--version']),
                              ('mpv', ['--vo=kitty', 'movie']),
                              ('qemu-system-x86_64', ['-nographic', '-daemonize']),
                              ('qemu-system-x86_64', ['-display', 'none', '-daemonize']),
                              ('qemu-system-x86_64', ['-vnc', ':1'])]:
            argv, _ = self.run_command(command, args)
            self.assertEqual(argv, [str(self.bin/command), *args])

    def test_graphical_qemu_is_owned_by_tab(self):
        for flag in ('-daemonize', '--daemonize'):
            argv, warning = self.run_command('qemu-system-x86_64',
                                             ['-display', 'gtk', flag, '-pidfile', 'guest.pid'])
            self.assertEqual(argv, [str(self.bin/'kilix'), 'run',
                                   str(self.bin/'qemu-system-x86_64'),
                                   '-display', 'gtk', '-pidfile', 'guest.pid'])
            self.assertIn('closing that tab ends the VM', warning)

    def test_desktop_in_place_guard_does_not_swallow_new_tab(self):
        self.run_command('evince', ['report.pdf'], KILIX_IN_OVERLAY='1')
        env = json.loads(Path(str(self.log)+'.env').read_text())
        self.assertNotIn('KILIX_IN_OVERLAY', env)
        self.run_command('evince', ['report.pdf'], KILIX_IN_OVERLAY='1', KILIX_PRIVATE_XAPP='1')
        env = json.loads(Path(str(self.log)+'.env').read_text())
        self.assertEqual(env['KILIX_IN_OVERLAY'], '1')

    def test_services_and_interpreters_are_not_intercepted(self):
        for command in ('lxpolkit', 'python3'):
            self.assertFalse((self.route/command).exists())

    def test_a_link_to_an_app_outside_path_gets_a_launcher(self):
        app = self.root / 'opt/Telegram/Telegram'
        app.parent.mkdir(parents=True)
        app.write_text('#!/bin/sh\nexit 0\n')
        app.chmod(0o700)
        (self.bin / 'telegram-desktop').symlink_to(app)
        (self.bin / 'unrelated').symlink_to(self.bin / 'mpv')
        (self.bin / 'sh').symlink_to(app)
        entries = self.root / 'applications'
        entries.mkdir()
        entry = entries / 'telegram-desktop.desktop'
        entry.write_text('[Desktop Entry]\nType=Application\nExec=%s -- %%u\nTerminal=false\n' % app)
        environment = {**self.env, 'PATH': str(self.bin) + ':/usr/bin:/bin'}
        with patch.dict(os.environ, environment, clear=True):
            route = Path(gui_route.prepare(str(self.root), str(self.bin/'kilix')))
            self.assertTrue((route/'telegram-desktop').exists())
            self.assertFalse((route/'unrelated').exists())
            self.assertFalse((route/'sh').exists())
            entry.write_text(entry.read_text() + 'NoDisplay=true\n')
            route = Path(gui_route.prepare(str(self.root), str(self.bin/'kilix')))
            self.assertFalse((route/'telegram-desktop').exists())

    def test_only_the_link_a_shell_would_run_gets_a_launcher(self):
        app = self.root / 'opt/Telegram/Telegram'
        app.parent.mkdir(parents=True)
        app.write_text('#!/bin/sh\nexit 0\n')
        app.chmod(0o700)
        late, editor = self.root / 'later on PATH', self.root / 'opt/gvim'
        late.mkdir()
        # The first "listing" on PATH is an ordinary program, not this app.
        (self.bin / 'listing').write_text('#!/bin/sh\nexit 0\n')
        (self.bin / 'listing').chmod(0o700)
        (late / 'listing').symlink_to(app)
        (late / 'telegram-desktop').symlink_to(app)
        # An editor's menu entry names a link to a program on PATH; its other names stay as they are.
        (self.bin / 'editor.real').write_text('#!/bin/sh\nexit 0\n')
        (self.bin / 'editor.real').chmod(0o700)
        (self.bin / 'editor').symlink_to(self.bin / 'editor.real')
        editor.symlink_to(self.bin / 'editor.real')
        # The same outside PATH: the entry's link picks one program of a file with several.
        several, picked = self.root / 'opt/several', self.root / 'opt/window'
        several.write_text('#!/bin/sh\nexit 0\n')
        several.chmod(0o700)
        picked.symlink_to(several)
        (self.bin / 'terminal-one').symlink_to(several)
        entries = self.root / 'applications'
        entries.mkdir()
        for name, program in (('telegram', app), ('gvim', editor), ('window', picked)):
            (entries / f'{name}.desktop').write_text(
                f'[Desktop Entry]\nType=Application\nExec={program}\nTerminal=false\n')
        environment = {**self.env, 'PATH': f'{self.bin}:{late}:/usr/bin:/bin'}
        with patch.dict(os.environ, environment, clear=True):
            route = Path(gui_route.prepare(str(self.root), str(self.bin/'kilix')))
        self.assertTrue((route/'telegram-desktop').exists())
        for name in ('listing', 'editor', 'editor.real', 'terminal-one'):
            self.assertFalse((route/name).exists(), name)

    def test_a_broken_link_on_path_does_not_stop_the_launchers(self):
        app = self.root / 'opt/Telegram/Telegram'
        app.parent.mkdir(parents=True)
        app.write_text('#!/bin/sh\nexit 0\n')
        app.chmod(0o700)
        private = self.root / 'private'
        private.mkdir()
        (private / 'tool').write_text('#!/bin/sh\nexit 0\n')
        (private / 'tool').chmod(0o700)
        for name, target in (('loop', self.bin / 'loop'), ('gone', self.root / 'missing'),
                             ('hidden', private / 'tool'), ('folder', self.root),
                             ('telegram-desktop', app)):
            (self.bin / name).symlink_to(target)
        entries = self.root / 'applications'
        entries.mkdir()
        (entries / 'telegram.desktop').write_text(
            f'[Desktop Entry]\nType=Application\nExec={app}\nTerminal=false\n')
        private.chmod(0)
        self.addCleanup(private.chmod, 0o700)
        environment = {**self.env, 'PATH': f'{self.bin}:/usr/bin:/bin'}
        with patch.dict(os.environ, environment, clear=True):
            route = Path(gui_route.prepare(str(self.root), str(self.bin/'kilix')))
        self.assertTrue((route/'telegram-desktop').exists())
        self.assertTrue((route/'firefox').exists())
        for name in ('loop', 'gone', 'hidden', 'folder'):
            self.assertFalse((route/name).exists(), name)

    def test_exclusion_and_private_modes(self):
        with patch.dict(os.environ, {**self.env, 'PATH': str(self.bin),
                                     'KILIX_RUN_ALIAS_EXCLUDE_APPS': 'evince'}, clear=True), \
                patch.object(gui_route, 'installed_gui_commands', return_value=[]):
            route = Path(gui_route.prepare(str(self.root), str(self.bin/'kilix')))
        self.assertFalse((route/'evince').exists())
        self.assertEqual(route.stat().st_mode & 0o777, 0o700)
        self.assertEqual((route/'mpv').stat().st_mode & 0o777, 0o700)


if __name__ == '__main__':
    unittest.main()
