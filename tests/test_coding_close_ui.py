"""Pure close-dialog controls; no native engine or owner pane is launched."""
import ast
import importlib.util
import json
import os
import tempfile
from pathlib import Path
import sys
from types import SimpleNamespace, ModuleType
import unittest
from unittest.mock import Mock, patch

SOURCE = Path(__file__).resolve().parents[1] / 'src/kitty/coding_close.py'
spec = importlib.util.spec_from_file_location('kitty.coding_close_fixture', SOURCE)
ui = importlib.util.module_from_spec(spec); spec.loader.exec_module(ui)

class CloseUITests(unittest.TestCase):
    # coding-pane handoff is Linux-only (coding_launch.wrapper, coding_close.client_registry)
    LINUX_ONLY = {
        'test_detects_four_clients_and_interpreter_paths',
        'test_registry_is_shared_with_managed_launch',
        'test_plain_close_needs_no_broker_helper_or_log',
        'test_nonbroker_transfer_refuses_but_plain_close_remains_available',
        'test_cancel_and_stale_callback_do_not_prepare_or_close',
        'test_preparation_receipt_arm_close_commit_order_and_duplicate_click',
        'test_pi_interpreter_path_is_recognised',
    }

    def setUp(self):
        if self._testMethodName in self.LINUX_ONLY and not sys.platform.startswith('linux'):
            self.skipTest('coding-pane handoff is Linux-only (coding_launch.wrapper, coding_close.client_registry)')
        environment = patch.dict(os.environ, {'KILIX_HOME': str(SOURCE.parents[2])})
        environment.start()
        self.addCleanup(environment.stop)


    def window(self, argv):
        child = SimpleNamespace(is_pty_brokered=True, foreground_processes=[{'pid': 123, 'cmdline': argv, 'cwd': '/fixture'}])
        row = {'id': 1, 'foreground_processes': child.foreground_processes,
               'env': {'KITTY_PTY_BROKER_SESSION': 'fixture'}}
        return SimpleNamespace(id=1, child=child, as_dict=lambda: row)

    def test_detects_four_clients_and_interpreter_paths(self):
        for argv in (['codex'], ['claude'], ['grok'], ['omp'],
                     ['/usr/local/bin/codex'], ['/home/pleb/.local/bin/claude'],
                     ['/home/pleb/.local/bin/grok'], ['/home/pleb/.local/bin/omp'],
                     ['node', '/usr/local/lib/node_modules/@openai/codex/bin/codex.js'],
                     ['node', '/opt/node_modules/@anthropic-ai/claude-code/cli.js']):
            self.assertTrue(ui.is_coding(self.window(argv)), argv)
        for argv in (['bash', '-c', 'codex'], ['python3', 'script.py', 'claude'], ['vim', 'grok'],
                     ['/home/claude/bin/vim'], ['/opt/codex/tools/editor'],
                     ['/opt/grok/bin/bash'], ['/opt/omp/bin/editor'],
                     ['node', '/opt/grok/dist/cli.js'], ['node', '/opt/codex/bin/editor.js'],
                     ['node', '/opt/node_modules/@openai/codex/bin/editor.js'],
                     ['node', '-e', '/opt/node_modules/@openai/codex/bin/codex.js'],
                     ['python3', '/opt/node_modules/@openai/codex/bin/codex.js'],
                     ['node', '/opt/node_modules/@openai/codex/bin/../bin/codex.js']):
            self.assertFalse(ui.is_coding(self.window(argv)), argv)

    def test_registry_is_shared_with_managed_launch(self):
        sys.path.insert(0, str(SOURCE.parents[2] / 'config'))
        self.addCleanup(sys.path.remove, str(SOURCE.parents[2] / 'config'))
        from coding_launch import PROVIDERS
        self.assertEqual(set(PROVIDERS.values()), {item['id'] for item in ui.client_registry()})

    def test_invalid_missing_oversized_and_nonregular_registry_refuses(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {'KILIX_HOME': temp}):
            root = Path(temp); (root / 'config').mkdir()
            path = root / 'config/coding_clients.json'
            self.assertFalse(ui.is_coding(self.window(['codex'])))
            for contents in ('{', 'x' * 16385, '[' * 1100 + ']' * 1100, '{"schema":"wrong","clients":[]}'):
                path.write_text(contents)
                self.assertFalse(ui.is_coding(self.window(['codex'])))
            valid = json.loads((SOURCE.parents[2] / 'config/coding_clients.json').read_text())
            valid['clients'][0]['executable_names'] = ['../codex']
            path.write_text(json.dumps(valid))
            self.assertFalse(ui.is_coding(self.window(['codex'])))
            path.unlink(); path.symlink_to(SOURCE.parents[2] / 'config/coding_clients.json')
            self.assertFalse(ui.is_coding(self.window(['codex'])))
            path.unlink(); os.mkfifo(path)
            self.assertFalse(ui.is_coding(self.window(['codex'])))

    def test_boss_pane_and_single_pane_tab_routes_intercept_before_destruction(self):
        # Execute the actual routing methods without loading the native UI library.
        module = ast.parse((SOURCE.parent / 'boss.py').read_text())
        boss_class = next(n for n in module.body if isinstance(n, ast.ClassDef) and n.name == 'Boss')
        names = {'kilix_close_persistent_window', 'close_window_with_confirmation', 'confirm_tab_close'}
        methods = [n for n in boss_class.body if isinstance(n, ast.FunctionDef) and n.name in names]
        for method in methods:
            method.decorator_list = []
        namespace = {}
        unit = ast.Module(body=[ast.ImportFrom(module='__future__', names=[ast.alias(name='annotations')], level=0), *methods], type_ignores=[])
        exec(compile(ast.fix_missing_locations(unit), 'boss-routing-fixture', 'exec'), namespace)
        window = self.window(['codex'])
        calls = []
        boss = SimpleNamespace(window_for_dispatch=window, active_window=window,
                               confirm_desktop_close=Mock(return_value=False),
                               confirm_coding_close=lambda w: calls.append(w) or True,
                               confirm_qemu_close=lambda w: self.fail('coding pane fell through'))
        class SinglePane:
            active_window = window
            def __len__(self): return 1
        for name in names:
            namespace[name](boss, SinglePane()) if name == 'confirm_tab_close' else namespace[name](boss)
        self.assertEqual(calls, [window, window, window])
        self.assertEqual(boss.confirm_desktop_close.call_count, 3)

    def test_plain_close_needs_no_broker_helper_or_log(self):
        for brokered in (True, False):
            window = self.window(['codex'])
            window.child.is_pty_brokered = brokered
            calls = []
            boss = SimpleNamespace(window_id_map={1: window},
                choose=lambda *a, **k: calls.append(a),
                close_window_explicitly_with_error=Mock())
            fast = ModuleType('kitty.fast_data_types')
            fast.add_timer = lambda *a: self.fail('plain close scheduled handoff')
            tabs = ModuleType('kitty.tabs'); tabs.SpecialWindow = object
            with patch.dict(sys.modules, {'kitty.fast_data_types': fast, 'kitty.tabs': tabs}), \
                    patch.object(ui.subprocess, 'run', side_effect=AssertionError('no helper')):
                self.assertTrue(ui.show(boss, window))
                self.assertIn('x:Close pane (exit)', calls[0])
                # The real ask kitten rejects shortcuts absent from their labels.
                for choice in calls[0][2:]:
                    letter, label = choice.split(':', 1)
                    self.assertIn(letter.lower(), label.lower())
                calls[0][1]('x')
            boss.close_window_explicitly_with_error.assert_called_once_with(window)

    def test_nonbroker_transfer_refuses_but_plain_close_remains_available(self):
        window = self.window(['codex']); window.child.is_pty_brokered = False
        calls = []; errors = []
        boss = SimpleNamespace(window_id_map={1: window},
            choose=lambda *a, **k: calls.append(a), show_error=lambda *a: errors.append(a),
            close_window_explicitly_with_error=Mock())
        fast = ModuleType('kitty.fast_data_types'); fast.add_timer = Mock()
        tabs = ModuleType('kitty.tabs'); tabs.SpecialWindow = object
        with patch.dict(sys.modules, {'kitty.fast_data_types': fast, 'kitty.tabs': tabs}):
            ui.show(boss, window)
            calls[0][1]('l')
            self.assertEqual(len(errors), 1)
            calls[0][1]('x')
        boss.close_window_explicitly_with_error.assert_called_once_with(window)
        fast.add_timer.assert_not_called()

    def test_cancel_and_stale_callback_do_not_prepare_or_close(self):
        window = self.window(['codex']); calls=[]
        boss = SimpleNamespace(window_id_map={1:window}, choose=lambda *a,**k:calls.append((a,k)))
        fast=ModuleType('kitty.fast_data_types');fast.add_timer=lambda *a:self.fail('timer on Cancel')
        tabs=ModuleType('kitty.tabs');tabs.SpecialWindow=object
        with patch.dict(sys.modules, {'kitty.fast_data_types':fast,'kitty.tabs':tabs}), \
                patch.object(ui.subprocess,'run',side_effect=AssertionError('no process should launch')):
            self.assertTrue(ui.show(boss,window))
            args,kwargs=calls[0]
            self.assertEqual(kwargs['default'],'c')
            self.assertIn('l:Close and give path to rollout log',args)
            self.assertIn('b:Background to tmux',args)
            args[1]('c')
            boss.window_id_map[1]=self.window(['codex'])
            args[1]('b')
            args[1]('x')
        self.assertFalse(ui._busy)

    def test_preparation_receipt_arm_close_commit_order_and_duplicate_click(self):
        for close_ok, lose_display in ((True, False), (False, False), (True, True)):
            with self.subTest(close_ok=close_ok, lose_display=lose_display), tempfile.TemporaryDirectory() as temp:
                root=Path(temp);(root/'config').mkdir();(root/'config/coding_handoff.py').write_text('fixture')
                (root/'config/coding_clients.json').write_bytes((SOURCE.parents[2]/'config/coding_clients.json').read_bytes())
                receipt=root/'receipt.json';events=[];timers=[];dialogs=[]
                window=self.window(['codex']);display=self.window(['bash']);display.id=2
                windows={1:window}
                def new_tab(special):
                    events.append('display');windows[2]=display
                    (root/'display-ready.json').write_text('{}')
                    return SimpleNamespace(active_window=display)
                def run(argv, **kwargs):
                    action=argv[2];events.append(action)
                    if action == 'commit' and not close_ok:
                        raise RuntimeError('DRAIN acknowledgment refused')
                    if action == 'release' and lose_display:
                        windows.pop(2)
                    return SimpleNamespace(stdout=json.dumps({'receipt':str(receipt)}))
                def close(w):
                    events.append('close')
                    self.assertIs(w,window)
                    return close_ok
                boss=SimpleNamespace(window_id_map=windows,choose=lambda *a,**k:dialogs.append(a),
                    _new_tab=new_tab,show_error=lambda *a:events.append('error'),mark_window_for_close=close,close_window_explicitly=lambda w:self.fail('legacy termination forbidden'))
                class Immediate:
                    def __init__(self,target,**kw):self.target=target
                    def start(self):self.target()
                fast=ModuleType('kitty.fast_data_types');fast.add_timer=lambda cb,*a:timers.append(cb)
                tabs=ModuleType('kitty.tabs');tabs.SpecialWindow=lambda *a,**k:None
                with patch.dict(sys.modules,{'kitty.fast_data_types':fast,'kitty.tabs':tabs}), \
                        patch.dict(os.environ,{'KILIX_HOME':temp}), \
                        patch.object(ui,'Thread',Immediate),patch.object(ui.shutil,'which',return_value='/bin/python3'), \
                        patch.object(ui.subprocess,'run',side_effect=run):
                    ui.show(boss,window);chosen=dialogs[0][1];chosen('b');chosen('b')
                    while timers:timers.pop(0)(0)
                expected=['prepare','display','release','commit','close'] if close_ok else ['prepare','display','release','commit','error']
                if lose_display:
                    expected=['prepare','display','release','cancel','error']
                self.assertEqual(events,expected)
                self.assertFalse(ui._busy)

    def test_pi_interpreter_path_is_recognised(self):
        for argv in (['pi'],
                     ['/home/pleb/.local/bin/pi'],
                     ['node', '/home/pleb/.local/share/kilix/pi/current/node_modules/'
                      '@earendil-works/pi-coding-agent/dist/bundle/cli.js']):
            self.assertTrue(ui.is_coding(self.window(argv)), argv)
        self.assertFalse(ui.is_coding(self.window(
            ['node', '/opt/node_modules/@earendil-works/pi-coding-agent/dist/cli.js'])))

if __name__ == '__main__':unittest.main()
