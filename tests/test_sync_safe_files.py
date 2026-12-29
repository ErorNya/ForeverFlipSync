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

    def locked(self, *names, tries=99):
        """path.read_text raises as Windows does while another program holds the file, `tries` times a file."""
        real, left = pathlib.Path.read_text, dict.fromkeys(names, tries)

        def read(path, *args, **kw):
            if left.get(path.name):
                left[path.name] -= 1
                raise PermissionError(13, 'The process cannot access the file', str(path))
            return real(path, *args, **kw)
        return patch.object(pathlib.Path, 'read_text', read)

    def test_a_file_locked_for_a_moment_is_read_after_it(self):
        helper.save_json(self.path, {'game': 'one'})
        with self.locked('config.json', tries=2), patch.object(helper.time, 'sleep') as pause:
            self.assertEqual(helper.load_json(self.path, {}), {'game': 'one'})
        self.assertEqual((pause.call_count, self.lines), (2, []))

    def test_a_file_that_stays_locked_is_never_taken_for_an_empty_one(self):
        helper.save_json(self.path, {'game': 'one'})
        with patch.object(helper.time, 'sleep'):
            with self.locked('config.json'):
                self.assertEqual(helper.load_json(self.path, {}), {'game': 'one'}, 'its copy holds the same')
            self.assertIn('in use by another program', self.lines[0])
            with self.locked('config.json', 'config.bak'), self.assertRaises(PermissionError):
                helper.load_json(self.path, {})

    def test_sync_does_not_start_over_locked_settings(self):
        helper.save_json(self.path, {'game': 'one', 'upload': True})
        with patch.object(helper, 'config_dir', return_value=self.path.parent), patch.object(helper.time, 'sleep'), \
                self.locked('config.json', 'config.bak'):
            self.assertEqual(helper.main(['--once']), 1)
        self.assertEqual(helper.load_json(self.path, {}), {'game': 'one', 'upload': True})
        self.assertIn('Nothing was changed', ' '.join(self.lines))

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
