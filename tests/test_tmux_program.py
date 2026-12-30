"""The tmux program setting: tmux by default, another one only by the user's choice."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'config'))
sys.path.insert(0, str(ROOT / 'third_party' / 'kilix-tmux'))
import tmux_control  # noqa: E402
import tmux_native  # noqa: E402
import tmux_program  # noqa: E402
import tmux_servers  # noqa: E402
from kilix_sdk import settings  # noqa: E402
from kilix_tmux import control  # noqa: E402

FAKE = '''#!/bin/sh
printf '%s|' "$(basename "$0")" "$@" >> "$FAKE_LOG"
echo "env=${KILIX_TMUX_PROGRAM-unset}" >> "$FAKE_LOG"
'''


class TmuxProgramTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.settings = self.root / 'settings.conf'
        self.log = self.root / 'log'
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.environment = {
            'HOME': str(self.root), 'FAKE_LOG': str(self.log), 'SHELL': '/bin/sh',
            'PATH': f'{self.bin}:/usr/bin:/bin', 'XDG_RUNTIME_DIR': str(self.root),
            'GPU_TERMINAL_SETTINGS_FILE': str(self.settings),
            'KILIX_PACKAGED_ENGINE_HOME': str(self.root / 'engine'),
        }
        patcher = patch.dict(os.environ, self.environment, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake(self, name):
        path = self.bin / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(FAKE)
        path.chmod(0o755)
        return str(path)

    def choose(self, value):
        settings.update({settings.TMUX_PROGRAM_KEY: value})

    def kilix(self, *args):
        for name in ('kitty', 'kitten'):  # the launcher wants an engine before anything else
            self.fake(f'../engine/bin/{name}')
        return subprocess.run([str(ROOT / 'kilix'), *args], capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=60)

    def test_tmux_is_the_default(self):
        self.assertEqual(tmux_program.selected(), 'tmux')
        self.assertEqual(tmux_program.socket_name('tmux'), 'tmux.sock')

    def test_setting_and_environment(self):
        self.choose('kmux')
        self.assertEqual(tmux_program.selected(), 'kmux')
        self.assertEqual(tmux_program.selected({'KILIX_TMUX_PROGRAM': '/opt/x/kmux-dev'}), '/opt/x/kmux-dev')
        self.assertEqual(tmux_program.socket_name('/opt/x/kmux-dev'), 'kmux-dev.sock')

    def test_bad_values_are_refused_and_a_damaged_file_means_tmux(self):
        for bad in ('', 'screen', 'kmux -L x', '../kmux', '/tmp/', '/tmp/a b/$(x)', '/tmp/k\nmux'):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.choose(bad)
        self.settings.write_text('KILIX_TMUX_PROGRAM=rm -rf\n')
        self.assertEqual(settings.tmux_program(), 'tmux')

    def test_settings_command(self):
        command = [sys.executable, str(ROOT / 'kilix-settings')]
        subprocess.run([*command, '--set', 'tmux_program=kmux'], check=True, capture_output=True)
        self.assertIn('KILIX_TMUX_PROGRAM=kmux\n', self.settings.read_text())
        refused = subprocess.run([*command, '--set', 'tmux_program=screen'], capture_output=True, text=True)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('tmux, kmux, or an absolute path', refused.stderr)

    def test_launcher_starts_the_chosen_program_on_its_own_socket(self):
        self.fake('tmux')
        self.fake('kmux')
        for program in ('tmux', 'kmux'):
            with self.subTest(program):
                self.choose(program)
                self.log.write_text('')
                result = self.kilix('attach', 'work')
                self.assertEqual(result.returncode, 0, result.stderr)
                line = self.log.read_text()
                self.assertTrue(line.startswith(f'{program}|-S|'), line)
                self.assertIn(f'/tmux/{program}.sock|attach-session|-t|kilix-work|', line)

    def test_serve_records_another_program_and_keeps_the_choice_out_of_panes(self):
        self.fake('kmux')
        self.choose('kmux')
        result = self.kilix('serve', 'work')
        self.assertEqual(result.returncode, 0, result.stderr)
        line = self.log.read_text()
        self.assertIn('|new-session|-A|-s|kilix-work|', line)
        self.assertTrue(line.endswith('env=unset\n'), line)
        entry, = (self.root / 'tmux-servers.d').glob('*.json')
        record = json.loads(entry.read_text())
        self.assertEqual(record['program'], 'kmux')
        self.assertEqual(tmux_servers.program_for(record['socket']), 'kmux')
        self.assertEqual(tmux_servers.program_for('/nowhere/else.sock'), 'tmux')

    def test_missing_program_is_named(self):
        self.choose('/opt/missing/kmux')
        result = self.kilix('serve')
        self.assertEqual(result.returncode, 1)
        self.assertIn('/opt/missing/kmux not found', result.stderr)
        self.assertIn('kilix settings', result.stderr)

    def test_native_mode_starts_the_server_with_the_program(self):
        with patch.dict(os.environ, {'KILIX_TMUX_PROGRAM': 'kmux'}), \
                patch.object(tmux_native.subprocess, 'run') as run:
            run.return_value.returncode = 1
            tmux_native.ensure_session('/s', '/c', 'kilix-x')
        self.assertEqual([call.args[0][0] for call in run.call_args_list], ['kmux', 'kmux'])
        self.assertNotIn('KILIX_TMUX_PROGRAM', run.call_args_list[1].kwargs['env'])

    def test_control_uses_the_program_recorded_for_the_server(self):
        socket = str(self.root / 'kmux.sock')
        tmux_servers.register('Kilix sessions', socket, program='kmux')
        for path, expected in ((socket, 'kmux'), (str(self.root / 'other.sock'), 'tmux')):
            with self.subTest(expected), patch.dict(os.environ, {'KILIX_TMUX_CLI': '/bin/true'}), \
                    patch.object(tmux_control.os, 'execv', side_effect=SystemExit):
                os.environ.pop('KILIX_TMUX_PROGRAM', None)
                with self.assertRaises(SystemExit):
                    tmux_control.main(['--socket', path, 'list'])
                self.assertEqual(control.tmux_program(), expected)


if __name__ == '__main__':
    unittest.main()
