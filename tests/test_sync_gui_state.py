"""Headless regressions for sharing transitions and the native window icon."""
__import__('_setup')  # this repository and the addon's test helpers on the path
import pathlib
import queue
import tempfile
import unittest
import urllib.error
from types import SimpleNamespace
from unittest.mock import Mock, patch

import foreverflip_sync as sync
import sync_gui


class GuiStateTests(unittest.TestCase):
    def test_summary_handles_existing_snapshots_errors_and_empty_downloads(self):
        report = {'markets': {'home': {'price_time': '19.12 11:02', 'prices': 27651},
                              'neutral': {'price_time': '19.12 11:02', 'prices': 6075}}}
        self.assertEqual(sync_gui.website_summary(report), 'Saved · 33,726 prices · 2 auction houses')
        report.update(website='error · offline', website_notice='unavailable on this account')
        self.assertEqual(sync_gui.website_summary(report), 'error · offline')
        self.assertEqual(sync_gui.website_summary(report, 'Up to date'), 'Up to date')
        self.assertEqual(sync_gui.status_tone(sync_gui.website_summary({})), 'muted')
        self.assertEqual(sync_gui.status_tone('Prices not downloaded'), 'danger')

    def test_moved_install_requires_selection_and_explicit_paths_are_never_replaced(self):
        old = 'Old/_forever_'
        new = pathlib.Path('New/_forever_')
        window = SimpleNamespace(args=SimpleNamespace(game=None), config={'game': old}, events=queue.Queue(),
                                 core=SimpleNamespace(find_game=Mock(side_effect=sync_gui.GameNotFound('Missing'))))
        with patch.object(sync_gui.threading, 'Thread') as thread, \
                patch.dict(sync_gui.os.environ, {'FF_GAME': ''}), \
                patch.object(sync_gui, 'moved_candidates', return_value=[new]) as candidates:
            thread.side_effect = lambda target, **kw: SimpleNamespace(start=target)
            sync_gui.SyncWindow.discover(window)
            kind, error = window.events.get_nowait()
            self.assertEqual(kind, 'setup')
            self.assertEqual(error.candidates, [new])
            self.assertEqual(window.config['game'], old)
            window.args.game = old
            sync_gui.SyncWindow.discover(window)
            self.assertEqual(window.events.get_nowait()[0], 'setup')
            candidates.assert_called_once_with(old)

    def test_existing_download_session_starts_uploading_after_account_arrives(self):
        session = SimpleNamespace(upload=False, last_seen={'save': (1, 1)}, retry_at=100,
                                  refresh_credentials=Mock(), sync=Mock(return_value=0))
        core = SimpleNamespace(saved_variable_files=Mock(return_value=['save']))
        window = SimpleNamespace(busy=False, game=pathlib.Path('game'), closing=False,
                                 share=Mock(get=Mock(return_value=True)), account=('user', 'helper'),
                                 status=Mock(), set_busy=Mock(), session=session, core=core,
                                 config={}, events=queue.Queue())
        with patch.object(sync_gui.threading, 'Thread') as thread:
            thread.side_effect = lambda target, **kw: SimpleNamespace(start=target)
            sync_gui.SyncWindow.start_sync(window)
        self.assertTrue(session.upload)
        self.assertEqual(session.last_seen, {}, 'unchanged saved scans must be reconsidered')
        self.assertEqual(session.retry_at, 0)
        session.refresh_credentials.assert_called_once()
        session.sync.assert_called_once()

    def test_the_missing_scan_names_what_the_installed_addon_has(self):
        for version, name in (('3.7.0', 'Keep scans for Forever Flip Sync'), ('3.8.0', 'Keep scans for Forever Flip Sync'),
                              ('3.9.0-beta.4', 'Send my scan to the community'), (None, 'Send my scan to the community')):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as folder:
                game = pathlib.Path(folder)
                if version:
                    toc = game / 'Interface' / 'AddOns' / 'ForeverFlip' / 'ForeverFlip.toc'
                    toc.parent.mkdir(parents=True)
                    toc.write_text(f'## Interface: 16001\n## Version: {version}\n', encoding='utf-8')
                log = Mock()
                window = SimpleNamespace(busy=False, game=game, closing=False, status=Mock(), set_busy=Mock(),
                                         share=Mock(get=Mock(return_value=False)), account=None, config={},
                                         events=queue.Queue(),
                                         session=SimpleNamespace(upload=False, state={}, sync=Mock(return_value=0),
                                                                 refresh_credentials=Mock()),
                                         core=SimpleNamespace(saved_variable_files=Mock(return_value=[]), log=log,
                                                              community_report=Mock(return_value={})))
                with patch.object(sync_gui.threading, 'Thread') as thread:
                    thread.side_effect = lambda target, **kw: SimpleNamespace(start=target)
                    sync_gui.SyncWindow.start_sync(window)
                log.assert_called_once()
                self.assertIn(name, log.call_args.args[0])

    def test_signing_out_during_a_sync_does_not_break_it(self):
        window = SimpleNamespace(busy=False, game=pathlib.Path('game'), closing=False,
                                 share=Mock(get=Mock(return_value=False)), account=None,
                                 status=Mock(), set_busy=Mock(), config={}, events=queue.Queue(),
                                 core=SimpleNamespace(saved_variable_files=Mock(return_value=['save']),
                                                      community_report=Mock(return_value={})))
        window.session = SimpleNamespace(
            upload=False, state={}, sync=Mock(return_value=2),
            refresh_credentials=Mock(side_effect=lambda *a, **kw: setattr(window, 'session', None)))
        with patch.object(sync_gui.threading, 'Thread') as thread:
            thread.side_effect = lambda target, **kw: SimpleNamespace(start=target)
            sync_gui.SyncWindow.start_sync(window)
        self.assertEqual([window.events.get_nowait()[0] for _ in range(2)], ['community', 'synced'])

    def test_a_sign_in_github_ended_is_shown_as_ended_and_being_offline_is_not(self):
        window = SimpleNamespace(events=queue.Queue(), config={}, account=('user', 'helper'), login_running=False,
                                 refresh_share_state=Mock(), core=Mock(VERSION='1', signed_out=sync.signed_out))
        window.core.token_source.return_value = ('token', 'helper')
        ended = urllib.error.HTTPError('u', 401, 'Unauthorized', {}, None)
        for failure, event in ((ended, ('account_ended', 'helper')),
                               (urllib.error.URLError('offline'), ('account', ('GitHub', 'helper')))):
            with patch.object(sync_gui.threading, 'Thread') as thread, \
                    patch.object(sync_gui.github_login, 'whoami', side_effect=failure):
                thread.side_effect = lambda target, **kw: SimpleNamespace(start=target)
                sync_gui.SyncWindow.check_account(window)
            self.assertEqual(window.events.get_nowait(), event)
        sync_gui.SyncWindow._handle_poll_event(window, 'account_ended', 'helper')
        self.assertIsNone(window.account)
        self.assertIn('Sign in again', window.login_failure)
        window.refresh_share_state.assert_called_once()

    def test_a_sync_that_meets_an_ended_sign_in_tells_the_window(self):
        failure = sync.SyncError('Sharing: GitHub no longer accepts the sign-in')
        failure.signed_out = True
        session = SimpleNamespace(upload=True, state={}, refresh_credentials=Mock(), sync=Mock(side_effect=failure))
        window = SimpleNamespace(busy=False, game=pathlib.Path('game'), closing=False, session=session,
                                 share=Mock(get=Mock(return_value=True)), account=('user', 'helper'),
                                 status=Mock(), set_busy=Mock(), config={}, events=queue.Queue(),
                                 core=SimpleNamespace(saved_variable_files=Mock(return_value=['save']),
                                                      community_report=Mock(return_value={})))
        with patch.object(sync_gui.threading, 'Thread') as thread, patch.object(sync_gui.sync_log, 'caught'):
            thread.side_effect = lambda target, **kw: SimpleNamespace(start=target)
            sync_gui.SyncWindow.start_sync(window)
        self.assertEqual([window.events.get_nowait()[0] for _ in range(3)], ['community', 'error', 'account_ended'])

    def test_delayed_account_wakes_automatic_sync_even_with_unchanged_save(self):
        events = queue.Queue()
        events.put(('account', ('user', 'helper')))
        session = SimpleNamespace(upload=False, due=lambda: False)
        window = SimpleNamespace(events=events, account=None, refresh_share_state=Mock(),
                                 updating=False, closing=False, game=pathlib.Path('game'),
                                 next_update=float('inf'), next_helper=float('inf'), next_backup=float('inf'), next_check=0, busy=False,
                                 auto=Mock(get=Mock(return_value=True)),
                                 share=Mock(get=Mock(return_value=True)), session=session,
                                 start_sync=Mock(), root=Mock(), poll=Mock(),
                                 next_prices=float('inf'))
        sync_gui.SyncWindow.poll(window)
        window.start_sync.assert_called_once()

    def test_due_site_prices_download_on_their_own_and_wait_after_a_try(self):
        window = SimpleNamespace(events=queue.Queue(), updating=False, closing=False, game=pathlib.Path('game'),
                                 next_update=float('inf'), next_helper=float('inf'), next_backup=float('inf'), next_check=0, busy=False,
                                 auto=Mock(get=Mock(return_value=False)), next_prices=0.0,
                                 site_prices_due=Mock(return_value=True), download_site_prices=Mock(),
                                 root=Mock(), poll=Mock())
        with patch.object(sync_gui, 'WEBSITE_CONTROLS_ENABLED', True), \
                patch.object(sync_gui.time, 'monotonic', return_value=1000):
            sync_gui.SyncWindow.poll(window)
            sync_gui.SyncWindow.poll(window)
        window.download_site_prices.assert_called_once_with()
        self.assertEqual(window.next_prices, 1600)

    def test_automatic_site_prices_wait_while_automatic_sync_brings_them(self):
        self.enterContext(patch.object(sync_gui, 'WEBSITE_CONTROLS_ENABLED', True))
        core = SimpleNamespace(site_prices_due=Mock(return_value=True))
        window = SimpleNamespace(site_auto=Mock(get=Mock(return_value=True)), site_linked=True,
                                 game=pathlib.Path('game'), auto=Mock(get=Mock(return_value=True)),
                                 busy=False, site_running=False, session=SimpleNamespace(state={}), core=core)
        self.assertFalse(sync_gui.SyncWindow.site_prices_due(window))
        window.auto.get.return_value = False
        self.assertTrue(sync_gui.SyncWindow.site_prices_due(window))
        window.site_auto.get.return_value = False
        self.assertFalse(sync_gui.SyncWindow.site_prices_due(window))

    def test_public_build_can_download_seven_day_prices_automatically(self):
        core = SimpleNamespace(site_prices_due=Mock(return_value=True))
        window = SimpleNamespace(site_auto=Mock(get=Mock(return_value=True)), site_linked=False,
                                 game=pathlib.Path('game'), auto=Mock(get=Mock(return_value=True)),
                                 busy=False, site_running=False, session=SimpleNamespace(state={}), core=core)
        with patch.object(sync_gui, 'WEBSITE_CONTROLS_ENABLED', False):
            self.assertTrue(sync_gui.SyncWindow.site_prices_due(window))

    def test_public_poll_starts_the_free_price_download(self):
        window = SimpleNamespace(events=queue.Queue(), updating=False, closing=False, game=pathlib.Path('game'),
                                 next_update=float('inf'), next_helper=float('inf'), next_backup=float('inf'), next_check=float('inf'), busy=False,
                                 auto=Mock(get=Mock(return_value=True)), next_prices=0.0,
                                 site_prices_due=Mock(return_value=True), download_free_prices=Mock(),
                                 download_site_prices=Mock(), root=Mock(), poll=Mock())
        with patch.object(sync_gui, 'WEBSITE_CONTROLS_ENABLED', False), \
                patch.object(sync_gui.time, 'monotonic', return_value=1000):
            sync_gui.SyncWindow.poll(window)
        window.download_free_prices.assert_called_once_with()
        window.download_site_prices.assert_not_called()
        self.assertEqual(window.next_prices, 1600)

    def test_the_next_price_download_waits_as_long_as_the_site_asked(self):
        window = SimpleNamespace(next_prices=1600)
        with patch.object(sync_gui.time, 'monotonic', return_value=1000):
            for asked, expected in ((0, 1600), (3000, 4000)):
                sync_gui.SyncWindow._handle_poll_event(window, 'prices_wait', asked)
                self.assertEqual(window.next_prices, expected)

    def test_title_icon_uses_photos_without_ico_overriding_them(self):
        root, images = Mock(), Mock()
        photos = sync_gui.window_icons(root, images)
        self.assertTrue(photos)
        root.iconphoto.assert_called_once_with(True, *photos)
        root.iconbitmap.assert_not_called()


if __name__ == '__main__':
    unittest.main()
