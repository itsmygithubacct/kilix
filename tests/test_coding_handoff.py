"""Synthetic conversation transfer; never drives an owner coding session."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'config'))
import coding_handoff as h
from coding_launch import capture, identity
from coding_resume import clean_environment, log_identity, resume_argv
from tmux_servers import registry_path

class ResumeTests(unittest.TestCase):
    def setUp(self):
        # Synthetic helper controls only; real broker DRAIN controls are separate.
        drain = patch.object(h, 'drain_broker', side_effect=lambda record: h.cessation_key(record))
        drain.start(); self.addCleanup(drain.stop)

    def test_four_clients(self):
        flags = {'codex': ['--no-daemon', '--yolo', '-c', 'model_reasoning_effort="medium"'],
                 'claude': ['--dangerously-skip-permissions', '--effort', 'high'],
                 'grok': ['--always-approve', '--effort=high'],
                 'omp': ['--auto-approve', '--thinking=high']}
        for provider, options in flags.items():
            with self.subTest(provider=provider):
                argv = [provider, '--model', 'fixture', *options, '--resume', 'old-id']
                result = resume_argv(provider, argv, 'new-id')
                self.assertNotIn('old-id', ' '.join(result))
                self.assertIn('new-id', ' '.join(result))
                for item in options: self.assertIn(item, result)
                self.assertEqual(result.count('--model'), 1)
        self.assertIn('--approval-mode=always-ask', resume_argv('omp',
            ['omp', '--approval-mode=always-ask', '--tools=read,bash'], 'new-id'))
        self.assertEqual(resume_argv('codex', ['codex', 'resume', '--yolo', 'old-id'], 'new-id'),
                         ['codex', '--yolo', '--no-daemon', 'resume', 'new-id'])

    def test_ambiguous_refuses(self):
        for argv in (['codex', '--mystery', 'value'], ['codex', 'initial task'], ['codex', '--model']):
            with self.assertRaises(ValueError): resume_argv('codex', argv, 'new-id')

    def test_environment(self):
        env = {'HOME': '/fixture', 'CODEX_HOME': '/fixture/codex', 'GPU_TERMINAL_HOME': '/fixture/runtime',
               'KITTY_WINDOW_ID': '1', 'CODEX_THREAD_ID': 'old', 'TMUX': 'old',
               'KILIX_AGENT_RUN_DIR': '/old/run', 'TMPDIR': '/old/run/tmp'}
        self.assertEqual(clean_environment(env), {k: env[k] for k in ('HOME', 'CODEX_HOME', 'GPU_TERMINAL_HOME')})

    @unittest.skipUnless(sys.platform.startswith("linux"),
                         'coding-pane handoff is Linux-only (coding_launch.wrapper, coding_close.client_registry)')
    def test_capture_and_logs(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {'HOME': temp}):
            name = capture('codex', ['codex', '--yolo', '--', 'secret initial task'], 1)
            row = h.read_private(name)
            self.assertEqual(row['argv_without_prompt'], ['codex', '--yolo'])
            self.assertEqual(row['process'], identity(os.getpid()))
            self.assertNotIn('secret initial task', Path(name).read_text())
            self.assertEqual(Path(name).stat().st_mode & 0o777, 0o600)
            for provider, row in [('codex', {'type':'session_meta','payload':{'id':'exact'}}),
                                  ('claude', {'sessionId':'exact'}), ('omp', {'type':'session','id':'exact'})]:
                log = Path(temp)/provider; log.write_text(json.dumps(row)+'\n')
                self.assertEqual(log_identity(provider, log), 'exact')
            self.assertEqual(log_identity('grok', Path(temp)/'exact/events.jsonl'), 'exact')

    @unittest.skipUnless(sys.platform.startswith("linux"),
                         'coding launch evidence (coding_launch.identity) reads /proc and the wrapper is Linux-only')
    @unittest.skipUnless(shutil.which('tmux'), 'isolated tmux fixture requires tmux')
    def test_replacement_waits_for_original_exit(self):
        with tempfile.TemporaryDirectory() as temp, \
                patch.dict(os.environ, {'HOME': temp, 'XDG_RUNTIME_DIR': temp}):
            root=Path(temp); canary=root/'started'; program=root/'client'
            long_home = root / ('ü' * 55)
            long_home.mkdir(mode=0o700)
            os.environ['HOME'] = str(long_home)
            program.write_text('#!'+sys.executable+'\nimport os,pathlib\npathlib.Path(os.environ["CANARY"]).write_text("started")\n')
            program.chmod(0o700)
            old=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'])
            record={'provider':'codex','session_id':'fixture','rollout_path':str(root/'log'),
                    'pane':1,'broker':'fixture','broker_binding':{'session':'fixture','started_millis':123},'processes':[identity(old.pid)],'cwd':temp,
                    'mode':'background','argv':[str(program)],
                    'environment':{'HOME':temp,'PATH':os.environ['PATH'],'CANARY':str(canary)}}
            receipt=None
            try:
                with patch.object(h,'inspect_window',return_value=record): receipt=h.prepare({},True)['receipt']
                self.assertEqual(h.read_private(receipt)['state'],'waiting')
                self.assertTrue(Path(receipt).is_relative_to(long_home))
                saved = h.read_private(receipt)
                self.assertLessEqual(len(os.fsencode(saved['socket'])),107)
                entry = json.loads(registry_path(saved['socket']).read_text())
                self.assertEqual(entry['label'], 'codex fixture')
                self.assertEqual(entry['socket'], saved['socket'])
                self.assertEqual(entry['attach'], saved['attach'])
                h.release(receipt); h.commit(receipt); time.sleep(.2); self.assertFalse(canary.exists())
                old.terminate(); old.wait(timeout=5)
                deadline=time.monotonic()+5
                while time.monotonic()<deadline and not canary.exists(): time.sleep(.05)
                self.assertTrue(canary.exists())
                with patch.object(h,'inspect_window',return_value=record), self.assertRaises(ValueError): h.prepare({},True)
            finally:
                if old.poll() is None: old.terminate(); old.wait(timeout=5)
                if receipt: h.tmux_call(h.read_private(receipt),'kill-server')

    @unittest.skipUnless(sys.platform.startswith("linux"),
                         'coding launch evidence (coding_launch.identity) reads /proc and the wrapper is Linux-only')
    @unittest.skipUnless(shutil.which('tmux'), 'isolated tmux fixture requires tmux')
    def test_server_loss_and_failed_exec_preserve_recovery(self):
        for lose_server in (True, False):
            with self.subTest(lose_server=lose_server), tempfile.TemporaryDirectory() as temp, \
                    patch.dict(os.environ, {'HOME':temp, 'XDG_RUNTIME_DIR':temp}):
                old=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'])
                record={'provider':'codex','session_id':'failure-fixture','rollout_path':temp+'/log',
                        'pane':1,'broker':'fixture','broker_binding':{'session':'fixture','started_millis':123},'processes':[identity(old.pid)],'cwd':temp,
                        'mode':'background','argv':[temp+'/missing-client'],
                        'environment':{'HOME':temp,'PATH':os.environ['PATH']}}
                receipt=None
                try:
                    with patch.object(h,'inspect_window',return_value=record): receipt=h.prepare({},True)['receipt']
                    if lose_server:
                        h.tmux_call(h.read_private(receipt),'kill-server')
                        with self.assertRaises(subprocess.CalledProcessError):h.release(receipt)
                        self.assertIsNone(old.poll())
                        self.assertFalse((Path(receipt).parent/'release.json').exists())
                    else:
                        h.release(receipt);old.terminate();old.wait(timeout=5);h.commit(receipt)
                        deadline=time.monotonic()+5
                        while time.monotonic()<deadline and h.read_private(receipt)['state']!='failed':time.sleep(.05)
                        row=h.read_private(receipt)
                        self.assertEqual(row['state'],'failed')
                        self.assertIn('missing-client',row['error'])
                        self.assertEqual(row['session_id'],'failure-fixture')
                finally:
                    if old.poll() is None:old.terminate();old.wait(timeout=5)
                    if receipt and not lose_server:h.tmux_call(h.read_private(receipt),'kill-server')

class FailureTests(unittest.TestCase):
    def close_record(self, temp):
        return {'provider':'codex','session_id':'fixture-close','rollout_path':str(Path(temp)/'log'),
                'pane':1,'broker':'fixture','broker_binding':{'session':'fixture','started_millis':123},'processes':[identity(os.getpid())],
                'cwd':temp,'mode':'close'}

    @unittest.skipUnless(sys.platform.startswith("linux"),
                         'coding-pane handoff is Linux-only (coding_launch.wrapper, coding_close.client_registry)')
    def test_cancel_does_not_release_or_resume(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {'HOME':temp}):
            record=self.close_record(temp)
            with patch.object(h,'inspect_window',return_value=record):
                receipt=h.prepare({},False)['receipt']
            h.release(receipt)
            self.assertTrue((Path(receipt).parent/'armed.json').is_file())
            self.assertFalse((Path(receipt).parent/'release.json').exists())
            h.cancel(receipt)
            self.assertEqual(h.read_private(receipt)['state'],'cancelled')
            with self.assertRaises(ValueError): h.commit(receipt)
            self.assertTrue(h.live(identity(os.getpid())))

    @unittest.skipUnless(sys.platform.startswith("linux"),
                         'coding-pane handoff is Linux-only (coding_launch.wrapper, coding_close.client_registry)')
    def test_replaced_pid_refuses_arm(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {'HOME':temp}):
            record=self.close_record(temp)
            with patch.object(h,'inspect_window',return_value=record): receipt=h.prepare({},False)['receipt']
            row=h.read_private(receipt);row['processes'][0]['start']+=1;h.write(Path(receipt),row)
            with self.assertRaisesRegex(ValueError,'changed'):h.release(receipt)
            self.assertFalse((Path(receipt).parent/'release.json').exists())

    @unittest.skipUnless(sys.platform.startswith("linux"),
                         'coding-pane handoff is Linux-only (coding_launch.wrapper, coding_close.client_registry)')
    def test_missing_tmux_preserves_original(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {'HOME':temp}), \
                patch.object(h.shutil,'which',return_value=None):
            with patch.object(h,'inspect_window',return_value=self.close_record(temp)), \
                    self.assertRaisesRegex(ValueError,'tmux is not installed'):
                h.prepare({},True)
            self.assertTrue(h.live(identity(os.getpid())))

    def test_private_metadata_reopens_an_atomically_replaced_receipt(self):
        with tempfile.TemporaryDirectory() as temp:
            receipt = Path(temp) / 'record'
            fresh = receipt.with_name('fresh')
            real_open = os.open

            def open_then_replace(path, flags):
                fd = real_open(path, flags)
                if fresh.exists():
                    os.replace(fresh, receipt)
                return fd

            for mode in (0o600, 0o644):
                with self.subTest(mode=mode):
                    h.write(receipt, {'state': 'waiting'})
                    h.write(fresh, {'state': 'failed'})
                    fresh.chmod(mode)
                    with patch.object(h.os, 'open', side_effect=open_then_replace) as opened:
                        if mode == 0o600:
                            self.assertEqual(h.read_private(receipt), {'state': 'failed'})
                        else:
                            with self.assertRaises(ValueError):
                                h.read_private(receipt)
                        self.assertEqual(opened.call_count, 2)

    def test_private_metadata_bounds_retries_and_refuses_hard_links(self):
        with tempfile.TemporaryDirectory() as temp:
            receipt = Path(temp) / 'record'
            h.write(receipt, {'state': 'waiting'})
            link = receipt.with_name('link')
            os.link(receipt, link)
            with self.assertRaises(ValueError):
                h.read_private(receipt)
            link.unlink()
            real_open = os.open
            replacements = [receipt.with_name(str(i)) for i in range(3)]
            for path in replacements:
                h.write(path, {'state': 'waiting'})

            def replace_each_time(path, flags):
                fd = real_open(path, flags)
                os.replace(replacements.pop(), receipt)
                return fd

            with patch.object(h.os, 'open', side_effect=replace_each_time):
                with self.assertRaisesRegex(ValueError, 'changed repeatedly'):
                    h.read_private(receipt)
                self.assertFalse(replacements)

    def test_private_metadata_rejects_symlink_and_public_mode(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);target=root/'record';target.write_text('{}');target.chmod(0o644)
            with self.assertRaises(ValueError): h.read_private(target)
            target.chmod(0o600);link=root/'link';link.symlink_to(target)
            with self.assertRaises(OSError):h.read_private(link)

if __name__ == '__main__': unittest.main()
