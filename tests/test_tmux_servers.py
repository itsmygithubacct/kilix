"""Registry writer for Kilix and handoff tmux servers. Never the default server."""
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'config'))
import tmux_servers as registry


class RegistryTests(unittest.TestCase):
    def test_register_and_unregister_use_a_private_file(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {'XDG_RUNTIME_DIR': temp}):
            socket = str(Path(temp) / 'tmux.sock')
            path = registry.register('Kilix sessions', socket, attach='')
            self.assertEqual(path.parent, Path(temp) / 'tmux-servers.d')
            self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            payload = json.loads(path.read_text())
            self.assertEqual(payload['label'], 'Kilix sessions')
            self.assertEqual(payload['socket'], socket)
            self.assertFalse(payload['read_only'])
            self.assertEqual(payload['attach'], '')
            again = registry.register('Kilix sessions', socket, read_only=True, attach='kilix attach work')
            self.assertEqual(again, path)
            self.assertTrue(json.loads(path.read_text())['read_only'])
            registry.unregister(socket)
            self.assertFalse(path.exists())
            registry.unregister(socket)

    def test_relative_socket_is_refused(self):
        with self.assertRaises(ValueError):
            registry.register('Kilix sessions', 'tmux.sock')


if __name__ == '__main__':
    unittest.main()
