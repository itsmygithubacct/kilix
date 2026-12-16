"""Service installation preserves user configuration and never provisions models."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'config'))
from kilix_sdk import qwen_service as service


class QwenServiceTests(unittest.TestCase):
    def setUp(self):
        # systemctl is mocked in every test, so the unit logic runs on any
        # host; present a systemd host and test the refusal separately.
        patcher = patch.object(service, 'SYSTEMD_HOST', True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_host_without_systemd_is_refused_before_anything_is_written(self):
        with tempfile.TemporaryDirectory() as scratch:
            directory = Path(scratch)/'config/systemd/user'
            with patch.object(service, 'SYSTEMD_HOST', False), \
                 patch.object(service, 'unit_directory', return_value=directory), \
                 patch.object(service, 'control') as control:
                for call in (lambda: service.install(), lambda: service.main('install'),
                             lambda: service.main('status')):
                    with self.assertRaisesRegex(RuntimeError, 'no systemd; Qwen speech is Linux-only'):
                        call()
            control.assert_not_called()
            self.assertFalse((Path(scratch)/'config').exists())

    def fixture(self, root):
        managed = root/'provider'
        generation = managed/'generations'/('a'*40+'-'+'b'*32)
        generation.mkdir(parents=True,mode=0o700)
        managed.chmod(0o700)
        (managed/'generations').chmod(0o700)
        (managed/'current').symlink_to(generation)
        return managed,generation,root/'config/systemd/user'

    def existing_directory(self, directory):
        for path in (directory.parent.parent, directory.parent, directory):
            path.mkdir(mode=0o755)

    def existing_file(self, path, data):
        path.write_bytes(data)
        path.chmod(0o600)

    def install(self, root, action='install', failed_reload=False):
        managed,generation,directory = self.fixture(root)
        calls=[]
        def control(*args):
            calls.append(args)
            if failed_reload:
                raise subprocess.CalledProcessError(1,args)
        with patch.object(service.provider,'managed_root',return_value=managed), \
             patch.object(service.provider,'owned_run',return_value=b'{"provider_state":"ready"}'), \
             patch.object(service,'unit_directory',return_value=directory), \
             patch.object(service,'control',side_effect=control):
            service.main(action)
        return managed,generation,directory,calls

    def test_install_fixed_generation_without_enabling_or_starting(self):
        with tempfile.TemporaryDirectory() as scratch:
            managed,generation,directory,calls=self.install(Path(scratch))
            unit=(directory/service.UNIT).read_bytes()
            self.assertIn(str(generation/'bin/kilix-qwen-provider').encode(),unit)
            self.assertNotIn(b'/current/',unit)
            self.assertNotIn(b'prepare',unit)
            self.assertEqual(unit,(managed/'service-unit').read_bytes())
            self.assertEqual(calls,[('daemon-reload',)])
            self.assertEqual((directory/service.UNIT).stat().st_mode & 0o777,0o600)

    def test_enable_is_explicit_and_requests_login_startup(self):
        with tempfile.TemporaryDirectory() as scratch:
            *_,calls=self.install(Path(scratch),'enable')
            self.assertEqual(calls,[('daemon-reload',),('restart',service.UNIT),('enable',service.UNIT)])

    def test_failed_reload_removes_new_unit(self):
        with tempfile.TemporaryDirectory() as scratch:
            root=Path(scratch)
            with self.assertRaises(subprocess.CalledProcessError):
                self.install(root,failed_reload=True)
            self.assertFalse((root/'config/systemd/user'/service.UNIT).exists())
            self.assertFalse((root/'provider/service-unit').exists())

    def test_user_unit_changes_are_preserved(self):
        with tempfile.TemporaryDirectory() as scratch:
            root=Path(scratch);managed,generation,directory=self.fixture(root)
            self.existing_directory(directory)
            self.existing_file(directory/service.UNIT,b'user configuration')
            with patch.object(service.provider,'managed_root',return_value=managed), \
                 patch.object(service.provider,'owned_run',return_value=b'{}'), \
                 patch.object(service,'unit_directory',return_value=directory), \
                 patch.object(service,'control') as control:
                with self.assertRaisesRegex(ValueError,'user changes'):
                    service.install()
            self.assertEqual((directory/service.UNIT).read_bytes(),b'user configuration')
            control.assert_not_called()

    def test_normal_owned_readable_config_directory_is_supported(self):
        with tempfile.TemporaryDirectory() as scratch:
            directory=Path(scratch)/'config/systemd/user';self.existing_directory(directory)
            directory.chmod(0o755)
            service.ensure_unit_directory(directory)
            self.assertEqual(directory.stat().st_mode & 0o777,0o755)

    def test_systemd_argument_escaping(self):
        self.assertEqual(service.quoted('/tmp/with %n $HOME "quote"'),
                         '"/tmp/with %%n $$HOME \\"quote\\""')
        with self.assertRaises(ValueError):
            service.quoted('/tmp/new\nline')

    def test_marker_write_failure_restores_both_previous_files(self):
        with tempfile.TemporaryDirectory() as scratch:
            root=Path(scratch);managed,generation,directory=self.fixture(root)
            self.existing_directory(directory)
            previous=service.render(generation)
            unit=directory/service.UNIT;marker=managed/'service-unit'
            self.existing_file(unit,previous);self.existing_file(marker,previous)
            newer=managed/'generations'/('c'*40+'-'+'d'*32)
            newer.mkdir(mode=0o700)
            (managed/'current').unlink();(managed/'current').symlink_to(newer)
            real_write=service.write_atomic
            failed=False
            def write(fd,name,payload):
                nonlocal failed
                if name=='service-unit' and not failed:
                    failed=True
                    raise OSError('private simulated marker write failure')
                real_write(fd,name,payload)
            with patch.object(service.provider,'managed_root',return_value=managed), \
                 patch.object(service.provider,'owned_run',return_value=b'{}'), \
                 patch.object(service,'unit_directory',return_value=directory), \
                 patch.object(service,'active',return_value=False), \
                 patch.object(service,'write_atomic',side_effect=write), \
                 patch.object(service,'control') as control:
                with self.assertRaisesRegex(OSError,'marker write'):
                    service.install()
            self.assertEqual(unit.read_bytes(),previous)
            self.assertEqual(marker.read_bytes(),previous)
            control.assert_called_once_with('daemon-reload')

    def test_status_probes_installed_generation_after_new_preparation(self):
        with tempfile.TemporaryDirectory() as scratch:
            managed,generation,directory=self.fixture(Path(scratch))
            self.existing_directory(directory)
            previous=service.render(generation)
            self.existing_file(directory/service.UNIT,previous)
            self.existing_file(managed/'service-unit',previous)
            newer=managed/'generations'/('c'*40+'-'+'d'*32)
            newer.mkdir(mode=0o700)
            (managed/'current').unlink();(managed/'current').symlink_to(newer)
            with patch.object(service.provider,'managed_root',return_value=managed), \
                 patch.object(service.provider,'owned_run',return_value=b'{}') as run, \
                 patch.object(service,'unit_directory',return_value=directory), \
                 patch.object(service,'control'):
                service.main('status')
            self.assertIn(generation/'bin/kilix-qwen-provider',run.call_args.args[1])

    def test_active_upgrade_requires_stop_and_enable_restarts_new_generation(self):
        with tempfile.TemporaryDirectory() as scratch:
            managed,generation,directory=self.fixture(Path(scratch))
            self.existing_directory(directory)
            previous=service.render(generation)
            self.existing_file(directory/service.UNIT,previous)
            self.existing_file(managed/'service-unit',previous)
            newer=managed/'generations'/('c'*40+'-'+'d'*32)
            newer.mkdir(mode=0o700)
            (managed/'current').unlink();(managed/'current').symlink_to(newer)
            with patch.object(service.provider,'managed_root',return_value=managed), \
                 patch.object(service.provider,'owned_run',return_value=b'{}'), \
                 patch.object(service,'unit_directory',return_value=directory), \
                 patch.object(service,'active',return_value=True), \
                 patch.object(service,'control') as control:
                with self.assertRaisesRegex(ValueError,'stop the service'):
                    service.install()
                self.assertEqual((directory/service.UNIT).read_bytes(),previous)
                control.assert_not_called()
                service.main('enable')
            self.assertEqual(control.call_args_list,[
                unittest.mock.call('stop',service.UNIT),unittest.mock.call('daemon-reload'),
                unittest.mock.call('restart',service.UNIT),unittest.mock.call('enable',service.UNIT)])
            self.assertEqual((directory/service.UNIT).read_bytes(),service.render(newer))

    def test_start_and_restart_refuse_changed_unit_before_manager_call(self):
        for action in ('start','restart'):
            with self.subTest(action=action), patch.object(service,'installed_generation',
                    side_effect=ValueError('provider unit has user changes')), \
                    patch.object(service,'control') as control:
                with self.assertRaisesRegex(ValueError,'user changes'):
                    service.main(action)
                control.assert_not_called()


if __name__ == '__main__':
    unittest.main()
