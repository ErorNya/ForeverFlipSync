"""Sync's settings and state survive a cut of power or a damaged file: they are flushed to disk, and the
last good copy is read when the file itself cannot be."""

__import__('_setup')  # this repository and the addon's test helpers on the path
import os
import pathlib
import tempfile
import unittest
from unittest.mock import patch

import foreverflip_sync as helper


class SafeFilesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = pathlib.Path(self.tmp.name) / 'config.json'
        lines = []
        old, helper.LOG_SINK = helper.LOG_SINK, lines.append
        self.addCleanup(setattr, helper, 'LOG_SINK', old)
        self.lines = lines

    def test_a_damaged_file_is_read_from_its_last_good_copy(self):
        helper.save_json(self.path, {'game': 'one'})
        helper.save_json(self.path, {'game': 'two'})
        for damage in (b'', b'\x00' * 40, b'{"game": "tw', b'\xff\xfe'):
            self.path.write_bytes(damage)
            self.assertEqual(helper.load_json(self.path, {}), {'game': 'two'})
        self.assertIn('config.json', self.lines[0])

    def test_a_deleted_file_starts_over(self):
        helper.save_json(self.path, {'game': 'one'})
        self.path.unlink()
        self.assertEqual(helper.load_json(self.path, {'fresh': True}), {'fresh': True})

    def test_without_a_good_copy_the_default_is_used(self):
        self.path.write_text('{"game"', encoding='utf-8')
        self.assertEqual(helper.load_json(self.path, {}), {})

    def test_a_removed_setting_is_gone_from_the_copy_too(self):
        helper.save_json(self.path, {'token': 'secret'})
        helper.save_json(self.path, {})
        left = b''.join(p.read_bytes() for p in self.path.parent.iterdir())
        self.assertNotIn(b'secret', left)

    def test_the_new_text_is_on_disk_before_it_replaces_the_old_one(self):
        order = []
        sync, replace = os.fsync, pathlib.Path.replace

        def flushed(fd):
            order.append('flush')
            sync(fd)

        def replaced(path, target):
            order.append(pathlib.Path(target).name)
            return replace(path, target)
        with patch.object(os, 'fsync', flushed), patch.object(pathlib.Path, 'replace', replaced):
            helper.save_json(self.path, {'game': 'one'})
        self.assertEqual(order[:2], ['flush', 'config.json'])


if __name__ == '__main__':
    unittest.main()
