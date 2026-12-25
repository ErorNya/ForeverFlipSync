"""Sync's own log file: small, without anything that names the player, and with the stack of a crash."""

__import__('_setup')  # this repository and the addon's test helpers on the path
import pathlib
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import aggregate
import foreverflip_sync as helper
import sync_log


class SyncLogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = pathlib.Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(sync_log.stop)
        sync_log.start(self.folder, '9.8.7')

    def text(self):
        return (self.folder / 'logs' / 'sync.log').read_text(encoding='utf-8')

    def test_the_log_lines_and_a_header_are_kept(self):
        with patch.object(helper, 'LOG_SINK', lambda line: None):
            helper.log('Community data: 3 scans ready.')
        self.assertIn('9.8.7', self.text())
        self.assertIn('Community data: 3 scans ready.', self.text())

    def test_nothing_that_names_the_player_is_written(self):
        home = str(pathlib.Path.home())
        sync_log.write(f'Cannot read {home}\\x\\WTF\\Account\\ACCOUNT1#2\\Realm\\Hero\\SavedVariables\\ForeverFlip.lua')
        sync_log.write('Cannot read D:/WoW/WTF/Account/ACCOUNT1#2/SavedVariables/ForeverFlip.lua: denied')
        sync_log.write('ghp_' + 'a' * 36 + ' github_pat_' + 'B1_' * 12 + ' Authorization: Bearer abc.def-ghi')
        sync_log.write('Signed in to GitHub as SomePlayer. Scans can be shared now.')
        sync_log.write('Open https://github.com/login/device and enter the code ABCD-1234.')
        text = self.text()
        for private in (home, 'ACCOUNT1', 'Realm', 'Hero', 'aaaa', 'B1_B1', 'abc.def', 'SomePlayer', 'ABCD-1234'):
            self.assertNotIn(private, text)
        self.assertIn('SavedVariables', text)
        self.assertIn('denied', text)

    def test_realms_and_the_login_stay_out_of_what_sync_says_about_scans(self):
        name = aggregate.archive_name(SimpleNamespace(realm="Kel'Thuzad", faction='Horde', at=1766600000), 'Some-Login')
        ident = "Kel'Thuzad-Horde@1766600000"
        hub = Mock()
        hub.issue.return_value = {'state': 'closed'}
        hub.last_comment.side_effect = [
            f'Archived unchanged as `{name}` in [raw-2026-12-25](https://github.com/o/r/releases/tag/raw-2026-12-25): 5 auctions.',
            'The scan was refused: the auction house name collides with ' + repr("Kel'Thuzad-Alliance") + '.']
        with patch.object(helper, 'LOG_SINK', lambda line: None):
            helper.follow_uploads(hub, {'pending': [{'issue': n, 'scan': ident} for n in (1, 2)]})
            helper.park({}, ident, '25.12 12:00', 'too large')
            for line in ("Shared the scan of Kel'Thuzad-Horde from 25.12 12:00: 5 auctions, 1 KB (issue #1).",
                         "Not sharing the scan of Kel'Thuzad-Horde from 25.12 12:00: the scan is too old.",
                         "Site: no prices are published now for Kel'Thuzad (Horde), Defias Pillager (Alliance).",
                         "Site prices: The latest Kel'Thuzad-Horde prices are over seven days old."):
                helper.log(line)
        text = self.text()
        for private in ('Kel', 'Thuzad', 'Defias', 'Pillager', 'Some-Login'):
            self.assertNotIn(private, text)
        for kept in ('Archived unchanged', 'raw-2026-12-25', 'The scan was refused: the auction house name collides',
                     'too large', '5 auctions, 1 KB', 'too old', '<realm> (Horde), <realm> (Alliance)', 'seven days old'):
            self.assertIn(kept, text)

    def test_the_file_stays_small(self):
        for _ in range(3000):
            sync_log.write('x' * 1000)
        files = list((self.folder / 'logs').glob('sync.log*'))
        self.assertLessEqual(sum(f.stat().st_size for f in files), 3 * sync_log.LIMIT + 4096)

    def test_a_crash_in_a_thread_and_in_the_window_leaves_its_stack(self):
        def broken_worker():
            raise RuntimeError('worker broke')
        with patch.object(sys, 'stderr', None):
            thread = threading.Thread(target=broken_worker)
            thread.start()
            thread.join()
            try:
                raise KeyError('window broke')
            except KeyError:
                sync_log.window_error(*sys.exc_info())
            try:
                raise ValueError('main broke')
            except ValueError:
                sys.excepthook(*sys.exc_info())
        text = self.text()
        for words in ('broken_worker', 'worker broke', 'window broke', 'main broke', 'Traceback'):
            self.assertIn(words, text)

    def test_stopping_puts_the_hooks_back(self):
        sync_log.stop()
        self.assertIs(sys.excepthook, sys.__excepthook__)
        self.assertIs(threading.excepthook, threading.__excepthook__)
        sync_log.write('after')
        self.assertNotIn('after', self.text())

    def test_a_folder_that_cannot_be_written_does_not_stop_sync(self):
        sync_log.stop()
        blocked = self.folder / 'file'
        blocked.write_text('')
        sync_log.start(blocked, '1')
        sync_log.write('still running')


class CaughtErrorTests(unittest.TestCase):
    def test_a_fault_leaves_a_stack_and_a_dropped_connection_does_not(self):
        import urllib.error
        with tempfile.TemporaryDirectory() as tmp:
            sync_log.start(pathlib.Path(tmp), '1')
            try:
                for error in (urllib.error.URLError('offline'), TypeError('a fault')):
                    try:
                        raise error
                    except Exception as caught:
                        sync_log.caught(caught)
            finally:
                sync_log.stop()
            text = (pathlib.Path(tmp) / 'logs' / 'sync.log').read_text(encoding='utf-8')
        self.assertIn('a fault', text)
        self.assertIn('offline', text)
        self.assertEqual(text.count('Traceback'), 1)


if __name__ == '__main__':
    unittest.main()
