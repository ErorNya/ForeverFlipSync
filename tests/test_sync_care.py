"""What Sync keeps for the player: numbered settings, copies of the saved game data, a file for a report."""

__import__('_setup')  # this repository and the addon's test helpers on the path
import json
import os
import pathlib
import tempfile
import time
import unittest
import zipfile
from types import SimpleNamespace
from unittest.mock import patch

import diagnostics
import foreverflip_sync as helper
import saves_backup
import schema


class Folder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = pathlib.Path(tmp.name)


class SchemaTests(Folder):
    def test_old_settings_are_upgraded_in_order_and_the_old_file_is_kept(self):
        path = self.folder / 'config.json'
        path.write_text('{"game": "C:/WoW/_forever_"}', encoding='utf-8')
        value = json.loads(path.read_text(encoding='utf-8'))
        steps = [lambda v: v.update(a=1), lambda v: v.update(b=v['a'] + 1)]
        with patch.dict(schema.UPGRADES, {'config': steps}):
            self.assertTrue(schema.upgrade('config', value, path))
        self.assertEqual((value['a'], value['b'], value['schema']), (1, 2, 2))
        kept = json.loads((self.folder / 'config.v0.json').read_text(encoding='utf-8'))
        self.assertEqual(kept, {'game': 'C:/WoW/_forever_'})
        with patch.dict(schema.UPGRADES, {'config': steps}):
            self.assertFalse(schema.upgrade('config', value, path))

    def test_settings_of_a_newer_sync_are_left_alone(self):
        value = {'schema': 99, 'x': 1}
        self.assertFalse(schema.upgrade('config', value, self.folder / 'config.json'))
        self.assertEqual(value, {'schema': 99, 'x': 1})

    def test_a_new_player_gets_no_copy_of_nothing(self):
        value = {}
        schema.upgrade('state', value, self.folder / 'state.json')
        self.assertEqual(list(self.folder.iterdir()), [])
        self.assertEqual(value['schema'], len(schema.UPGRADES['state']))


class SavesBackupTests(Folder):
    def setUp(self):
        super().setUp()
        self.saved = self.folder / 'WTF' / 'Account' / 'A#1' / 'SavedVariables' / 'ForeverFlip.lua'
        self.saved.parent.mkdir(parents=True)
        self.out = self.folder / 'out'

    def save(self, size, at):
        self.saved.write_bytes(b'x' * size)
        os.utime(self.saved, (at, at))

    def back(self, now):
        return saves_backup.keep([self.saved], self.out, now)

    def test_a_changed_save_is_zipped_once_a_day(self):
        now = 1_800_000_000
        self.save(1000, now - 100)
        first = self.back(now)
        with zipfile.ZipFile(first) as archive:
            self.assertEqual(archive.namelist(), ['A#1/ForeverFlip.lua'])
        self.assertIsNone(self.back(now + 5))
        self.save(1001, now + 3600)
        self.assertIsNone(self.back(now + 4000))
        self.assertIsNotNone(self.back(now + 21 * 3600))
        self.assertIsNone(self.back(now + 60 * 3600), 'nothing changed since')

    def test_a_file_the_game_may_still_be_writing_waits(self):
        now = 1_800_000_000
        self.save(1000, now - 2)
        self.assertIsNone(self.back(now))

    def test_the_last_copy_before_a_sudden_loss_is_not_pruned(self):
        now, day = 1_800_000_000, 86400
        for n in range(3):
            self.save(100_000 + n, now + n * day - 60)
            self.back(now + n * day)
        for n in range(3, 12):
            self.save(100 + n, now + n * day - 60)
            self.back(now + n * day)
        sizes = []
        for path in sorted(self.out.glob('*.zip')):
            with zipfile.ZipFile(path) as archive:
                sizes.append(sum(i.file_size for i in archive.infolist()))
        self.assertIn(100_002, sizes)
        self.assertLessEqual(len(sizes), saves_backup.KEEP + 2)

    def test_a_save_that_grows_again_does_not_hide_the_loss(self):
        now, day = 1_800_000_000, 86400
        for n, size in enumerate([1000, 1000, 50, *range(600, 1000, 10)]):
            self.save(size, now + n * day - 60)
            self.back(now + n * day)
        sizes = [size for _, _, size in saves_backup._copies(self.out)]
        self.assertEqual(sizes, [1000, 50, 950, 960, 970, 980, 990])

    def test_the_session_makes_copies_only_when_the_player_asked(self):
        for wanted in (False, True):
            session = helper.SyncSession(self.folder, 'o/r', {}, self.folder / 'state.json', None, False,
                                         {'backup_saves': wanted})
            with patch.object(helper, 'saved_variable_files', return_value=[self.saved]), \
                    patch.object(helper, 'run_once'), patch.object(session, 'site_pass'), \
                    patch.object(helper, 'log'), patch.object(helper.saves_backup, 'keep', return_value=None) as keep:
                self.save(10, time.time() - 100)
                session.sync()
            self.assertEqual(keep.called, wanted)


class DiagnosticsTests(Folder):
    def test_the_file_holds_what_helps_and_nothing_that_names_the_player(self):
        logs = self.folder / 'logs'
        logs.mkdir()
        (logs / 'sync.log').write_text('Community data: 3 scans ready.', encoding='utf-8')
        home = str(pathlib.Path.home())
        config = {'token': 'ghp_' + 'a' * 36, 'github_login': 'SomePlayer', 'game': home + '/WoW/_forever_',
                  'installs': [{'id': 'state', 'game': home + '/WoW/_forever_'}], 'beta': True, 'schema': 1}
        state = {'uploaded': ['Firemaw-Horde@1', 'Firemaw-Horde@2'], 'exchange': {'error': 'GitHub answered 502'},
                 'pending': [], 'site': {'login': 'SomePlayer', 'error': 'x'}}
        (self.folder / 'site-token.bin').write_bytes(b'secret')
        target = self.folder / 'report.zip'
        with patch.object(helper, 'runtime_check', return_value={'ok': True}):
            diagnostics.write(target, self.folder, config, state, helper)
        with zipfile.ZipFile(target) as archive:
            names = archive.namelist()
            everything = ''.join(archive.read(n).decode('utf-8') for n in names)
        self.assertIn('logs/sync.log', names)
        for private in ('ghp_', 'SomePlayer', home, 'Firemaw', 'secret'):
            self.assertNotIn(private, everything)
        about = json.loads(zipfile.ZipFile(target).read('about.json'))
        self.assertEqual(about['state']['uploaded'], 2)
        self.assertEqual(about['settings']['beta'], True)
        self.assertEqual(about['state']['exchange']['error'], 'GitHub answered 502')
        self.assertEqual(about['self_test'], {'ok': True})
        self.assertEqual(about['version'], helper.VERSION)

    def test_a_failing_self_test_still_leaves_a_file(self):
        target = self.folder / 'report.zip'
        with patch.object(helper, 'runtime_check', side_effect=RuntimeError('no certificates')):
            diagnostics.write(target, self.folder, {}, {}, helper)
        self.assertIn('no certificates', zipfile.ZipFile(target).read('about.json').decode())

    def test_the_problem_form_is_filled_in(self):
        self.assertEqual(diagnostics.problem_url('3.7.0', 'Sync 0xAE'),
                         'https://github.com/ErorNya/ForeverFlip/issues/new?template=bug_report.yml'
                         '&version=Sync+0xAE+%283.7.0%29&area=Sharing+scans+%28in+game+or+Sync+helper%29')
        form = (__import__('_setup').ADDON / '.github/ISSUE_TEMPLATE/bug_report.yml').read_text(encoding='utf-8')
        self.assertIn('- ' + diagnostics.AREA + '\n', form)
        self.assertIn('id: version', form)
        self.assertIn('id: area', form)


class WindowTests(Folder):
    def setUp(self):
        super().setUp()
        import tkinter
        from _setup import make_test_window
        try:
            self.root = tkinter.Tk()
        except tkinter.TclError as error:
            self.skipTest(str(error))
        self.window = make_test_window(self.root, self.folder, helper)
        self.addCleanup(self.window.destroy)

    def test_after_sleep_a_failed_sync_is_tried_at_once(self):
        window = self.window
        window.set_busy(False)
        window.auto.set(False)
        window.session = helper.SyncSession(self.folder, 'o/r', {}, self.folder / 's.json', None, False)
        window.session.retry_at, window.session.failures = time.monotonic() + 900, 6
        window.poll()
        self.assertEqual(window.session.failures, 6)
        window.last_poll -= 3600
        window.poll()
        self.assertEqual((window.session.failures, window.session.retry_at), (0, 0))

    def test_the_activity_view_offers_a_report_and_a_file_for_it(self):
        import sync_gui
        target = self.folder / 'out.zip'
        with patch.object(sync_gui.webbrowser, 'open') as opened:
            self.window.report_problem()
        self.assertIn('version=Sync+', opened.call_args.args[0])
        with patch.object(sync_gui.filedialog, 'asksaveasfilename', return_value=str(target)), \
                patch.object(helper, 'runtime_check', return_value={'ok': True}):
            self.window.save_diagnostics()
            for thread in __import__('threading').enumerate():
                if thread.name == 'diagnostics':
                    thread.join(20)
        self.assertTrue(zipfile.is_zipfile(target))

    def test_the_copies_are_made_while_automatic_sync_is_paused(self):
        import sync_gui
        w = self.window
        w.set_busy(False)
        w.game, w.next_update, w.next_helper = self.folder, float('inf'), float('inf')
        with patch.object(sync_gui.threading, 'Thread') as thread, patch.object(helper, 'copy_saves') as made, \
                patch.object(self.root, 'after'):
            thread.side_effect = lambda target, **kw: SimpleNamespace(start=target)
            w.poll()
            made.assert_not_called()
            w.backup_on.set(True)
            w.backup_changed()
            w.poll()
            w.poll()
            made.assert_called_once_with(self.folder, w.state_file())
            w.auto.set(True)
            w.next_backup, w.next_check = 0, float('inf')
            w.poll()
            made.assert_called_once()  # every sync looks for it then
            self.assertEqual(w.writing, 0)

    def test_the_copies_of_game_data_are_off_until_switched_on(self):
        self.assertFalse(self.window.backup_on.get())
        self.window.backup_on.set(True)
        self.window.backup_changed()
        self.assertTrue(helper.load_json(self.folder / 'config.json', {})['backup_saves'])


if __name__ == '__main__':
    unittest.main()
