import curses
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'config'))
from kilix_sdk import settings  # noqa: E402
import kilix_widget_settings as widgets  # noqa: E402


class Screen:
    def __init__(self, keys, size=(22, 80)):
        self.keys, self.size, self.frames, self.lines = iter(keys), size, [], {}

    def getmaxyx(self): return self.size
    def keypad(self, value): pass
    def timeout(self, value): pass
    def erase(self): self.lines = {}
    def addnstr(self, y, x, text, n, attr): self.lines[y] = text[:n]
    def refresh(self): self.frames.append(dict(self.lines))
    def getch(self): return next(self.keys)


class WidgetSettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'settings.conf'
        self.env = patch.dict(os.environ, {'GPU_TERMINAL_SETTINGS_FILE': str(self.path)}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_weather_validation_and_leading_zero_persist_through_cli(self):
        settings.update({'KILIX_WEATHER_ZIP': '00501', 'KILIX_WEATHER_TIME': '06:45',
                         'KILIX_WEATHER_REFRESH': 'daily'})
        self.path.write_text(self.path.read_text() + '# keep\nUNRELATED=retained\n')
        before = self.path.read_bytes()
        for key, value in [('KILIX_WEATHER_ZIP', '90210-1234'), ('KILIX_WEATHER_ZIP', '１２３４５'),
                           ('KILIX_WEATHER_ZIP', '1234'), ('KILIX_WEATHER_ZIP', '12345\nBAD=1'),
                           ('KILIX_WEATHER_TIME', '24:00'), ('KILIX_WEATHER_TIME', '7:00'),
                           ('KILIX_WEATHER_REFRESH', '1'), ('KILIX_WEATHER_REQUEST', '-1')]:
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                settings.update({key: value})
            self.assertEqual(self.path.read_bytes(), before)
        result = subprocess.run([sys.executable, str(ROOT / 'kilix-settings'), '--set',
                                 'weather_refresh=30', '--print'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('KILIX_WEATHER_ZIP=00501', result.stdout)
        self.assertIn('UNRELATED=retained', self.path.read_text())
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_menus_describe_real_metrics_and_separate_input_and_output(self):
        values = settings.load()
        notes, entries = widgets.menu('system', values)
        self.assertIn('not GPU use', ' '.join(notes))
        self.assertEqual({e.key for e in entries if e.key},
                         {settings.SYSTEM_LOAD_MODE_KEY, settings.PANE_CPU_MODE_KEY, settings.PANE_MEMORY_MODE_KEY})
        notes, entries = widgets.menu('gpu', values)
        self.assertEqual(widgets.TITLES['gpu'], 'GPU')
        self.assertIn('shown asleep and not read', ' '.join(notes))
        self.assertIn('every 30 s', ' '.join(notes))
        self.assertIn('shows held, also in auto', ' '.join(notes))
        self.assertIn('separate sampler', ' '.join(notes))
        self.assertNotIn('never woken', ' '.join(notes))
        self.assertIn('512 MiB', ' '.join(notes))
        self.assertEqual({e.key for e in entries if e.key},
                         {settings.SYSTEM_GPU_MODE_KEY, settings.PANE_GPU_MODE_KEY})
        self.assertTrue(any(e.label == '[x] Top-bar GPU: always' for e in entries))
        self.assertIn('Pane GPU display: auto', [e.label for e in entries])
        notes, entries = widgets.menu('speech', values)
        self.assertIn('Speech output engine:', ' '.join(notes))
        self.assertEqual(entries[0].action, 'tts')
        settings.update({settings.VOICE_STT_ENGINE_KEY: 'whistle'})
        notes, entries = widgets.menu('microphone', settings.load())
        self.assertIn('Model: whistle', ' '.join(notes))
        self.assertEqual([e.action for e in entries[:3]], ['microphone', 'models', 'dictation'])

    def test_established_routes_and_missing_network_manager(self):
        self.assertEqual(widgets.tool_argv('models')[1:], ['stt', '--section', 'models'])
        self.assertEqual(widgets.tool_argv('microphone')[1:], ['stt', '--section', 'microphone'])
        self.assertEqual(widgets.tool_argv('temps')[1:], ['temps'])
        with patch.object(widgets.shutil, 'which', side_effect=lambda name: '/fixture/' + name if name == 'nmtui' else None):
            self.assertEqual(widgets.tool_argv('network'), ['/fixture/nmtui'])
        with patch.object(widgets.shutil, 'which', return_value=None), self.assertRaises(FileNotFoundError):
            widgets.tool_argv('network')

    @patch.object(curses, 'mousemask')
    @patch.object(curses, 'curs_set')
    def test_temperature_selection_and_cancelled_zip_edit(self, *_):
        settings.update({'KILIX_WEATHER_ZIP': '00501', settings.TEMPERATURE_UNIT_KEY: 'fahrenheit'})
        screen = Screen([10, 27])
        self.assertEqual(widgets._run(screen, 'temperature'), 0)
        self.assertEqual(settings.temperature_unit(), 'celsius')
        screen = Screen([10, 21, ord('1'), 27, 27])
        self.assertEqual(widgets._run(screen, 'weather'), 0)
        self.assertEqual(settings.load()['KILIX_WEATHER_ZIP'], '00501')
        self.assertEqual(settings.load()['KILIX_WEATHER_REFRESH'], '60')

    @patch.object(curses, 'mousemask')
    @patch.object(curses, 'curs_set')
    def test_zip_edit_rejects_bad_value_then_saves_and_keeps_schedule(self, *_):
        settings.update({'KILIX_WEATHER_REFRESH': 'daily', 'KILIX_WEATHER_TIME': '08:30'})
        screen = Screen([10, ord('x'), 10, 21, *map(ord, '00501'), 10, 27])
        self.assertEqual(widgets._run(screen, 'weather'), 0)
        values = settings.load()
        self.assertEqual(values['KILIX_WEATHER_ZIP'], '00501')
        self.assertEqual(values['KILIX_WEATHER_REFRESH'], 'daily')
        self.assertEqual(values['KILIX_WEATHER_TIME'], '08:30')

    @patch.object(curses, 'mousemask')
    @patch.object(curses, 'curs_set')
    def test_scrolling_and_tiny_window_have_only_visible_mouse_targets(self, *_):
        settings.ensure_file()
        screen = Screen([curses.KEY_END, 27], (8, 60))
        widgets._run(screen, 'weather')
        self.assertTrue(any('Show weather' in line for line in screen.frames[-1].values()))
        before = self.path.read_bytes()
        screen = Screen([curses.KEY_MOUSE, 10, 27], (2, 20))
        with patch.object(curses, 'getmouse', return_value=(0, 2, 3, 0, curses.BUTTON1_RELEASED)):
            widgets._run(screen, 'temperature')
        self.assertEqual(self.path.read_bytes(), before)

    def test_nmcli_escaped_fields_are_not_split_inside_connection_name(self):
        self.assertEqual(widgets.split_nmcli(r'wlan0:wifi:connected:Lab\: guest\\net'),
                         ['wlan0', 'wifi', 'connected', 'Lab: guest\\net'])


@unittest.skipUnless((ROOT / 'src/kitty/kilix_chrome/camera.py').is_file(), 'needs the matching engine')
class CameraMenuTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'settings.conf'
        self.use(patch.dict(os.environ, {'GPU_TERMINAL_SETTINGS_FILE': str(self.path),
                                         'DISPLAY': ':fixture'}, clear=True))
        self.use(patch.dict(sys.modules))
        import kilix_camera
        self.module = kilix_camera
        self.menu = kilix_camera.CameraMenu()
        self.addCleanup(self.menu.close)
        camera = kilix_camera.camera
        self.blocked = self.path.parent / 'disabled'
        self.use(patch.object(camera, 'DISABLED', self.blocked))
        self.use(patch.object(camera, 'INCOMPLETE', self.path.parent / 'incomplete'))
        self.first = camera.Camera('Desk camera', '/dev/video0', 'uvcvideo', 'USB', 'a' * 64, True)
        self.second = camera.Camera('Webcam', '/dev/video2', 'uvcvideo', 'USB', 'b' * 64, True)
        self.scan = self.use(patch.object(camera, 'cameras', return_value=(self.first,)))
        self.which = self.use(patch.object(shutil, 'which', return_value='/usr/bin/ffplay'))
        self.spawn = self.use(patch.object(subprocess, 'Popen'))
        self.child = self.spawn.return_value
        self.child.poll.return_value = None

    def use(self, override):
        result = override.start()
        self.addCleanup(override.stop)
        return result

    def test_details_toggle_refresh_and_hide_never_capture(self):
        notes, entries = widgets.menu('camera', settings.load(), self.menu)
        self.assertIn('Desk camera', notes[0])
        self.assertEqual([x.action for x in entries],
                         ['details', 'disable', 'start', 'switch', 'refresh', 'hide', 'deny-preview'])
        self.menu.activate('details')
        self.assertIn('uvcvideo', self.menu.rows()[0][1])
        self.menu.activate('deny-preview')
        self.assertFalse(settings.enabled('KILIX_CAMERA_PREVIEW'))
        self.assertTrue(settings.enabled('KILIX_CHROME_CAMERA'))
        self.assertEqual(self.menu.rows()[1][1][1], 'disable')
        self.assertFalse(self.blocked.exists())
        with self.assertRaisesRegex(ValueError, 'Allow Kilix previews'):
            self.menu.activate('start')
        self.menu.activate('allow-preview')
        self.menu.activate('hide')
        self.assertFalse(settings.enabled('KILIX_CHROME_CAMERA'))
        self.assertTrue(settings.enabled('KILIX_CAMERA_PREVIEW'))
        self.menu.activate('show')
        self.scan.return_value = ()
        self.menu.activate('refresh')
        self.assertIn('No local camera', self.menu.rows()[0][0])
        self.assertEqual(self.menu.rows()[1][2][0], 'Preview unavailable')
        with self.assertRaisesRegex(ValueError, 'No camera'):
            self.menu.activate('start')
        self.spawn.assert_not_called()

    def test_explicit_silent_preview_and_stop(self):
        self.menu.rows()
        self.menu.activate('start')
        argv, = self.spawn.call_args.args
        self.assertEqual(argv[:5], ['/usr/bin/setpriv', '--pdeathsig', 'KILL', '--', '/usr/bin/ffplay'])
        self.assertEqual(argv[-4:], ['-f', 'v4l2', '-i', '/dev/video0'])
        self.assertIn('-an', argv)
        self.assertNotIn('shell', self.spawn.call_args.kwargs)
        self.assertEqual(self.menu.rows()[1][2][1], 'stop')
        self.menu.activate('stop')
        self.menu.close()
        self.child.terminate.assert_called_once_with()
        self.child.wait.assert_called_once_with(timeout=1)
        self.child.kill.assert_not_called()

    def test_disabling_hiding_and_unplugging_end_capture(self):
        for action in ('deny-preview', 'hide', 'unplug', 'external', 'system'):
            with self.subTest(action=action):
                self.blocked.unlink(missing_ok=True)
                settings.update({'KILIX_CHROME_CAMERA': True, 'KILIX_CAMERA_PREVIEW': True})
                self.scan.return_value = (self.first,)
                self.menu.refresh(force=True)
                self.menu.activate('start')
                self.child.terminate.reset_mock()
                if action == 'unplug':
                    self.scan.return_value = (self.second,)
                    self.menu.refresh(force=True)
                elif action == 'external':
                    settings.update({'KILIX_CAMERA_PREVIEW': False})
                    self.menu.rows()
                elif action == 'system':
                    self.blocked.touch()
                    self.menu.rows()
                else:
                    self.menu.activate(action)
                self.child.terminate.assert_called_once_with()
                self.assertIsNone(self.menu.preview)

    def test_administrator_switch_and_local_preference_are_independent(self):
        def apply(action):
            self.blocked.touch() if action == 'disable' else self.blocked.unlink()
            return True
        self.menu.rows()
        self.menu.activate('start')
        with patch.object(self.module, 'request_access', side_effect=apply) as authorize:
            self.menu.activate('disable')
            self.child.terminate.assert_called_once_with()
            self.assertTrue(settings.enabled('KILIX_CAMERA_PREVIEW'))
            self.assertEqual(self.menu.rows()[1][1], ('Enable cameras for all apps…', 'enable'))
            self.menu.activate('allow-preview')
            with self.assertRaisesRegex(ValueError, 'Administrator'):
                self.menu.activate('start')
            self.scan.return_value = ()
            self.menu.activate('refresh')
            self.menu.activate('enable')
            self.assertFalse(self.blocked.exists())
            self.assertEqual([c.args for c in authorize.call_args_list], [('disable',), ('enable',)])
        self.spawn.assert_called_once()

    def test_authorization_only_runs_fixed_helper_in_terminal(self):
        from types import SimpleNamespace
        import stat
        self.use(patch.object(Path, 'lstat', return_value=SimpleNamespace(st_mode=stat.S_IFREG | 0o755, st_uid=0)))
        self.use(patch.object(sys, 'stdin'))
        self.use(patch.object(sys, 'stdout'))
        for key in ('def_prog_mode', 'flushinp', 'endwin'):
            self.use(patch.object(curses, key))
        restored = self.use(patch.object(curses, 'reset_prog_mode'))
        answer = self.use(patch('builtins.input', return_value='n'))
        run = self.use(patch.object(subprocess, 'run'))
        self.assertIn('cancelled', self.menu.activate('disable'))
        run.assert_not_called()
        answer.return_value = 'yes'
        run.return_value.returncode = 1
        with self.assertRaisesRegex(ValueError, 'denied'):
            self.menu.activate('disable')
        run.assert_called_once_with(['/usr/bin/sudo', '-k', '--', '/usr/libexec/plebian-os/camera-access', 'disable'])
        self.assertFalse(self.blocked.exists())
        run.return_value.returncode = 0
        with self.assertRaisesRegex(ValueError, 'denied'):
            self.menu.activate('disable')  # A zero exit alone is insufficient.
        run.side_effect = KeyboardInterrupt
        self.assertIn('cancelled', self.menu.activate('disable'))
        self.assertEqual(restored.call_count, 4)
        self.spawn.assert_not_called()

    def test_missing_or_untrusted_helper_and_invalid_action_never_prompt(self):
        from types import SimpleNamespace
        import stat
        helper = self.use(patch.object(self.module, 'ACCESS_HELPER'))
        helper.lstat.side_effect = FileNotFoundError
        with self.assertRaisesRegex(ValueError, 'plebian-os-tools'):
            self.menu.activate('disable')
        helper.lstat.side_effect = None
        for mode, uid in [(0o775, 0), (0o755, 1000), (0o757, 0)]:
            helper.lstat.return_value = SimpleNamespace(st_mode=stat.S_IFREG | mode, st_uid=uid)
            with self.assertRaisesRegex(ValueError, 'ownership'):
                self.menu.activate('enable')
        with self.assertRaisesRegex(ValueError, 'Invalid'):
            self.module.request_access('disable /dev/video0')
        self.spawn.assert_not_called()

    def test_failed_attempt_is_visible_and_retryable(self):
        self.module.camera.INCOMPLETE.touch()
        self.assertIn('incomplete', self.menu.rows()[0][-1])
        self.assertEqual(self.menu.rows()[1][-1][1], 'enable')
        self.blocked.touch()
        self.assertEqual(self.menu.rows()[1][-1][1], 'disable')
        self.assertEqual(self.menu.rows()[1][1][1], 'enable')

    def test_incomplete_system_change_stops_preview_until_repaired(self):
        self.menu.rows()
        self.menu.activate('start')
        self.module.camera.INCOMPLETE.touch()
        self.assertEqual(self.menu.rows()[1][2][0], 'Preview unavailable')
        self.child.terminate.assert_called_once_with()
        with self.assertRaisesRegex(ValueError, 'Retry'):
            self.menu.activate('start')
        self.module.camera.INCOMPLETE.unlink()
        self.assertEqual(self.menu.rows()[1][2][0], 'Start preview')
        self.assertIsNone(self.menu.preview)
        self.spawn.assert_called_once()

    def test_switch_remembers_device_without_reopening_preview(self):
        self.scan.return_value = (self.first, self.second)
        self.menu.rows()
        self.menu.activate('start')
        self.menu.activate('switch')
        self.assertEqual(self.menu.current, self.second)
        self.child.terminate.assert_called_once_with()
        self.spawn.assert_called_once()
        self.assertIn(self.second.key, self.path.read_text())
        self.assertNotIn(self.second.node, self.path.read_text())
        self.assertIsNone(self.menu.preview)

    def test_changed_device_permissions_player_and_desktop(self):
        from dataclasses import replace
        self.menu.rows()
        self.scan.return_value = (replace(self.second, node=self.first.node),)
        with self.assertRaisesRegex(ValueError, 'Camera changed'):
            self.menu.activate('start')
        self.scan.return_value = (replace(self.first, accessible=False),)
        self.menu.activate('refresh')
        self.assertEqual(self.menu.rows()[1][2][0], 'Preview unavailable')
        with self.assertRaisesRegex(ValueError, 'permissions'):
            self.menu.activate('start')
        self.scan.return_value = (self.first,)
        self.menu.activate('refresh')
        self.which.return_value = None
        with self.assertRaisesRegex(ValueError, 'ffmpeg'):
            self.menu.activate('start')
        del os.environ['DISPLAY']
        with self.assertRaisesRegex(ValueError, 'desktop session'):
            self.menu.activate('start')
        self.spawn.assert_not_called()

    def test_busy_camera_and_unresponsive_player(self):
        self.menu.rows()
        self.menu.activate('start')
        self.child.poll.return_value = 1
        self.assertIn('Preview failed', self.menu.rows()[0][3])
        self.assertIsNone(self.menu.preview)
        self.child.poll.return_value = None
        self.menu.activate('start')
        self.child.wait.side_effect = [subprocess.TimeoutExpired('ffplay', 1), 0]
        self.menu.close()
        self.child.kill.assert_called_once_with()
        self.assertEqual(self.child.wait.call_count, 2)

    @patch.object(curses, 'mousemask')
    @patch.object(curses, 'curs_set')
    def test_mouse_keyboard_and_escape(self, *_):
        screen = Screen([curses.KEY_MOUSE, curses.KEY_DOWN, 10, 10, curses.KEY_DOWN, 10, 27])
        def apply(action):
            self.blocked.touch() if action == 'disable' else self.blocked.unlink()
            return True
        with patch.object(curses, 'getmouse', return_value=(0, 4, 7, 0, curses.BUTTON1_RELEASED)), \
                patch.object(self.module, 'request_access', side_effect=apply):
            self.assertEqual(widgets._run(screen, 'camera'), 0)
        self.assertTrue(any('uvcvideo' in line for line in screen.frames[1].values()))
        self.assertTrue(any('Enable cameras for all apps' in line for line in screen.frames[3].values()))
        self.assertTrue(any('Stop preview' in line for line in screen.frames[-1].values()))
        self.spawn.assert_called_once()
        self.child.terminate.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
