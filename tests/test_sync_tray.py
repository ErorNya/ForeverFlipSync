"""Forever Flip Sync window: the turning status ring, closing into the tray, the tray's menu and
layouts that are not repeated for nothing."""

__import__('_setup')  # this repository and the addon's test helpers on the path
import argparse
import ctypes
import itertools
import os
import pathlib
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import foreverflip_sync as helper
import profiles
import sync_gui


def alive(root):
    try:
        return bool(root.winfo_exists())
    except Exception:  # the application has been destroyed
        return False


class WindowCase(unittest.TestCase):
    def setUp(self):
        try:
            import tkinter
            self.root = tkinter.Tk()
        except Exception as error:  # no display
            self.skipTest(f'Tk is not available: {error}')
        self.root.withdraw()
        self.addCleanup(lambda: alive(self.root) and self.root.destroy())
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.enterContext(patch.object(helper, 'LOG_SINK', None))
        self.enterContext(patch.object(sync_gui.autostart, 'enabled', return_value=False))

    def make_window(self, config):
        args = argparse.Namespace(paused=True, download_only=False, upload=False, game=None, repo=None)
        with patch.object(sync_gui.SyncWindow, 'discover'), patch.object(sync_gui.SyncWindow, 'check_account'):
            w = sync_gui.SyncWindow(self.root, args, config, pathlib.Path(self.tmp.name), helper)
        w.next_update = w.next_helper = float('inf')
        return w


class ReadyWindow(WindowCase):
    def setUp(self):
        super().setUp()
        self.window = self.make_window({'tray': True})
        self.window.set_busy(False)
        # No real notification-area icon in tests.
        self.enterContext(patch.object(sync_gui.tray, 'available', return_value=True))
        self.shown = []
        self.window.tray.show = lambda notice=None: self.shown.append(notice) or True
        self.window.tray.hide = lambda: self.shown.append('hidden')

    def pump(self):
        with patch.object(self.root, 'after'):
            self.window.poll()



class ReleaseNoticeTests(ReadyWindow):
    def setUp(self):
        super().setUp()
        self.window.beta.set(True)
        self.notices = []
        self.window.tray.notify = lambda message: self.notices.append(message) or True
        self.enterContext(patch.object(helper, 'save_json', lambda path, data: None))

    def test_a_new_sync_is_announced_once_and_offers_restart_when_downloaded(self):
        w = self.window
        release = {'version': '3.7.0-beta.2', 'beta': True, 'sha256': 'x'}
        w.show_helper({'release': release, 'current': '3.7.0-beta.1', 'frozen': True})
        w.show_helper({'release': release, 'current': '3.7.0-beta.1', 'frozen': True})
        self.assertEqual(len(self.notices), 1)
        self.assertIn('0xAEb2', self.notices[0])
        w.events.put(('helper_done', {'version': '3.7.0-beta.2', 'restart': True}))
        self.pump()
        self.assertEqual(w.helper_link.text, 'Restart')
        self.assertIn('Restart Sync', self.notices[-1])
        started = []
        with patch.object(sync_gui.self_update, 'running_executable', return_value=pathlib.Path('C:/FF/ForeverFlipSync.exe')),                 patch.object(sync_gui.subprocess, 'Popen', lambda cmd, **kw: started.append((cmd, kw))),                 patch.object(sync_gui.sys, 'argv', ['ForeverFlipSync.exe', '--tray']),                 patch.object(w, 'destroy') as destroy:
            w.helper_action()
        self.assertEqual(started[0][0], [str(pathlib.Path('C:/FF/ForeverFlipSync.exe'))])
        self.assertEqual(started[0][1]['env']['PYINSTALLER_RESET_ENVIRONMENT'], '1')
        destroy.assert_called_once()

    def test_a_run_from_the_sources_links_to_the_release_with_the_packaged_file(self):
        w = self.window
        release = {'version': '3.7.0-beta.2', 'beta': True, 'page': 'https://github.com/o/r/releases/tag/v3.7.0-beta.2'}
        w.show_helper({'release': release, 'current': '3.7.0-beta.1', 'frozen': False})
        self.assertEqual(w.helper_link.text, 'Open release')
        self.assertIn('click Open release', self.notices[0])
        with patch.object(sync_gui.webbrowser, 'open') as browser:
            w.helper_action()
        browser.assert_called_once_with(release['page'])
        w.show_helper({'release': {**release, 'page': 'file:///etc/passwd'}, 'current': '3.7.0-beta.1', 'frozen': False})
        with patch.object(sync_gui.webbrowser, 'open') as browser:
            w.helper_action()
        browser.assert_not_called()

    def test_restart_waits_while_sync_works(self):
        w = self.window
        w.helper_restart = True
        w.set_busy(True)
        with patch.object(sync_gui.self_update, 'running_executable', return_value=pathlib.Path('C:/FF/a.exe')),                 patch.object(sync_gui.subprocess, 'Popen') as popen:
            w.helper_action()
        popen.assert_not_called()
        self.assertIn('Restart when it is done', w.status.get())

    def test_an_addon_release_and_its_install_are_each_announced_once(self):
        w = self.window
        self.enterContext(patch.object(helper, 'apply_beta_choice', lambda config, status: False))
        out = {'installed': '3.7.0-beta.1', 'release': {'version': '3.7.0-beta.2', 'beta': True}}
        w.show_addon(out)
        w.show_addon(out)
        w.show_addon({'installed': '3.7.0-beta.2', 'result': {'restart': False}})
        self.assertEqual(len(self.notices), 2)
        self.assertIn('0x37b2', self.notices[0])
        self.assertIn('/reload', self.notices[1])

    def test_a_new_sync_is_looked_for_every_six_hours_and_soon_after_a_failure(self):
        w, now = self.window, [1000.0]
        with patch.object(sync_gui.time, 'monotonic', lambda: now[0]), patch.object(sync_gui.threading, 'Thread') as thread:
            w.next_helper = 1000.0
            self.pump()
            self.pump()
            self.assertEqual(thread.call_count, 1)
            w.events.put(('helper_check_error', 'offline'))
            self.pump()
            self.assertEqual((w.next_helper, w.helper_text.get()), (1300.0, 'Could not check for updates'))
            now[0] = 1300.0
            self.pump()
            self.assertEqual(thread.call_count, 2)
            release = {'version': '3.7.0-beta.2', 'beta': True, 'sha256': 'x'}
            w.events.put(('helper', {'release': release, 'current': '3.7.0-beta.1', 'frozen': True}))
            self.pump()
            self.assertEqual(len(self.notices), 1)
            self.assertEqual(w.next_helper, 1300.0 + helper.UPDATE_EVERY)
            now[0] = w.next_helper
            self.pump()
            w.events.put(('helper_check_error', 'offline'))
            self.pump()
            self.assertIn('available', w.helper_text.get())  # the release found before stays on offer

    def test_a_downloaded_sync_keeps_its_restart_button(self):
        w = self.window
        w.events.put(('helper_done', {'version': '3.7.0-beta.2'}))
        w.next_helper = 0.0
        with patch.object(sync_gui.threading, 'Thread') as thread:
            self.pump()
            w.update_pressed()
        thread.assert_not_called()
        self.assertEqual(w.helper_link.text if hasattr(w.helper_link, 'text') else w.helper_link.cget('text'), 'Restart')

    def test_a_failed_addon_check_is_repeated_soon(self):
        w, now = self.window, [1000.0]
        w.game = w.folder / '_forever_'
        with patch.object(sync_gui.time, 'monotonic', lambda: now[0]), patch.object(sync_gui.threading, 'Thread') as thread:
            for failed, wait in ((1, 300), (2, 600)):
                w.next_update = now[0]
                self.pump()
                self.assertEqual(thread.call_count, failed)
                self.assertEqual(w.next_update, now[0] + helper.UPDATE_EVERY)
                w.events.put(('addon_error', 'offline'))
                self.pump()
                self.assertEqual(w.next_update, now[0] + wait)
                now[0] += wait
            self.pump()
            w.next_update = 0.0  # the beta switch, while the check runs
            w.events.put(('addon', {'installed': '3.6.0-beta.1', 'release': None}))
            with patch.object(w, 'start_update'):
                self.pump()
        self.assertEqual((w.next_update, w.update_failures), (0.0, 0))

    def test_the_wheel_scrolls_on_windows_and_with_the_two_buttons_of_x11(self):
        w = self.window
        event = argparse.Namespace(widget=self.root, delta=0, num='??')
        with patch.object(w, 'bg') as page:
            page.cget.return_value = '0 0 100 900'
            page.winfo_height.return_value = 300
            for given in ({'delta': 120}, {'delta': -240}, {'num': 4}, {'num': 5}):
                w.wheel(argparse.Namespace(**{**vars(event), **given}))
        self.assertEqual([call.args[0] for call in page.yview_scroll.call_args_list], [-3, 6, -3, 3])

class AutoUpdateTests(ReadyWindow):
    """Auto-update Sync: a new Sync is downloaded and started without a click."""
    EXE = pathlib.Path('C:/FF/ForeverFlipSync.exe')
    RELEASE = {'version': '3.8.1', 'beta': False, 'sha256': 'x', 'size': 1}

    def setUp(self):
        super().setUp()
        w = self.window
        self.notices, self.saved, self.started = [], [], []
        w.tray.notify = lambda message: self.notices.append(message) or True
        self.enterContext(patch.object(helper, 'save_json', lambda path, data: self.saved.append(dict(data))))
        self.enterContext(patch.object(sync_gui.edition, 'FULL', False))
        self.enterContext(patch.object(sync_gui.self_update, 'running_executable', return_value=self.EXE))
        # The saved report names the system. Python asks for that once in a process, and through Popen.
        sync_gui.diagnostics.platform.platform()
        self.enterContext(patch.object(sync_gui.subprocess, 'Popen', lambda cmd, **kw: self.started.append(cmd)))
        self.enterContext(patch.object(sync_gui.sys, 'argv', ['ForeverFlipSync.exe', '--tray', '--paused']))
        self.destroy = self.enterContext(patch.object(w, 'destroy'))
        self.update = self.enterContext(patch.object(sync_gui.self_update, 'update',
                                                     return_value={'version': '3.8.1', 'restart': True}))
        thread = self.enterContext(patch.object(sync_gui.threading, 'Thread'))
        thread.side_effect = lambda target, **kw: SimpleNamespace(start=target)  # at once, not beside the window
        w.sync_auto.set(True)

    def found(self, release=RELEASE, current='3.8.0'):
        self.window.events.put(('helper', {'release': release, 'current': current, 'frozen': True}))
        self.pump()

    def test_off_until_the_player_switches_it_on_and_then_kept(self):
        self.assertFalse(self.make_window({}).sync_auto.get())
        self.assertTrue(self.make_window({'update_sync': True}).sync_auto.get())
        self.window.sync_auto_changed()
        self.assertTrue(self.saved[-1]['update_sync'])

    def test_a_new_sync_is_downloaded_and_started_in_the_tray_without_a_click(self):
        self.found()
        self.update.assert_called_once()
        self.pump()
        self.assertEqual(self.started, [[str(self.EXE), '--paused', '--tray']])
        self.destroy.assert_called_once()
        self.assertEqual(self.notices, [], 'nothing is asked of the player')

    def test_an_open_window_opens_again_and_a_minimised_one_stays_in_the_taskbar(self):
        for state, options in (('normal', []), ('iconic', ['--minimized'])):
            with self.subTest(state=state), patch.object(self.root, 'state', return_value=state):
                self.window.config.pop('sync_tried', None)
                self.window.helper_restart = self.window.restart_due = False
                self.found()
                self.pump()
                self.assertEqual(self.started[-1], [str(self.EXE), '--paused', *options])

    def test_a_minimised_sync_starts_minimised(self):
        args = helper.arguments(['--gui', '--paused', '--minimized'])
        with patch.object(self.root, 'iconify') as iconify, patch.object(sync_gui.SyncWindow, 'discover'), \
                patch.object(sync_gui.SyncWindow, 'check_account'):
            sync_gui.SyncWindow(self.root, args, {}, pathlib.Path(self.tmp.name), helper)
        iconify.assert_called_once()

    def test_switched_off_it_only_offers_the_download(self):
        self.window.sync_auto.set(False)
        self.found()
        self.pump()
        self.update.assert_not_called()
        self.assertEqual(self.window.helper_link.text, 'Download')
        self.assertIn('click Download', self.notices[0])

    def test_switching_it_on_takes_the_release_already_on_offer(self):
        self.window.sync_auto.set(False)
        self.found()
        self.window.sync_auto.set(True)
        self.window.sync_auto_changed()
        self.update.assert_called_once()

    def test_the_restart_waits_for_the_sync_a_sign_in_and_an_open_dialog(self):
        w = self.window
        w.set_busy(True)
        self.found()
        self.pump()
        self.assertEqual(self.started, [])
        w.set_busy(False)
        for name in ('login_running', 'site_running', 'updating'):
            setattr(w, name, True)
            self.pump()
            self.assertEqual(self.started, [], name)
            setattr(w, name, False)
        with patch.object(sync_gui, 'dialog_open', return_value=True):
            self.pump()
        self.assertEqual(self.started, [])
        self.pump()
        self.assertEqual(len(self.started), 1)

    def test_a_report_being_saved_is_finished_before_the_restart(self):
        w, waiting = self.window, []
        sync_gui.threading.Thread.side_effect = lambda target, name='', **kw: SimpleNamespace(
            start=(lambda: waiting.append(target)) if name == 'diagnostics' else target)
        with patch.object(sync_gui.filedialog, 'asksaveasfilename', return_value=str(w.folder / 'report.zip')), \
                patch.object(helper, 'runtime_check', return_value={}):
            w.save_diagnostics()
            self.found()
            self.pump()
            self.assertEqual(self.started, [])
            waiting.pop()()
        self.pump()
        self.assertTrue((w.folder / 'report.zip').is_file())
        self.assertEqual(len(self.started), 1)

    def test_betas_switched_off_during_a_check_are_not_installed(self):
        w = self.window
        w.beta.set(True)
        w.helper_running = True  # the check asked for betas
        w.beta.set(False)
        w.beta_changed()
        self.assertEqual(w.next_helper, 0, 'it looks again once this check ends')
        with patch.object(w, 'check_helper') as check:
            self.found({**self.RELEASE, 'version': '3.9.0-beta.1', 'beta': True})
        check.assert_called_once()
        self.update.assert_not_called()
        self.assertIsNone(w.helper_release)
        self.assertEqual(self.notices, [])

    def test_betas_switched_off_during_a_download_stop_it(self):
        w = self.window
        w.beta.set(True)

        def download(*_args, cancelled, **_kw):
            self.assertFalse(cancelled())
            w.beta.set(False)
            w.beta_changed()
            self.assertTrue(cancelled())
            raise sync_gui.self_update.Cancelled()
        self.update.side_effect = download
        with patch.object(helper, 'check_helper', return_value={'release': None, 'current': '3.8.0', 'frozen': True}):
            self.found({**self.RELEASE, 'version': '3.9.0-beta.1', 'beta': True})
            self.pump()
            self.pump()
        self.update.assert_called_once()
        self.assertNotIn('sync_tried', w.config, 'the player may come back to the betas')
        self.assertIn('up to date', w.helper_text.get())
        self.assertEqual(self.started, [])

    def test_a_check_that_ends_while_sync_closes_downloads_nothing(self):
        self.window.closing = True
        self.found()
        self.update.assert_not_called()
        self.destroy.assert_called()

    def test_a_failed_automatic_download_tells_once_that_a_new_sync_is_out(self):
        self.update.side_effect = PermissionError(13, 'Permission denied')
        for _ in range(3):
            self.found()
            self.pump()
        self.assertEqual(self.update.call_count, 3)
        self.assertEqual(len(self.notices), 1)
        self.assertIn('click Download', self.notices[0])

    def test_a_restart_that_fails_keeps_sync_the_only_copy(self):
        first = Mock()
        self.window.instance = first
        with patch.object(sync_gui.subprocess, 'Popen', side_effect=OSError('denied')), \
                patch.object(sync_gui.single_instance, 'Instance') as again:
            self.window.restart_app()
        first.close.assert_called_once()
        self.assertIs(self.window.instance, again.return_value)

    def test_a_restart_that_fails_is_not_repeated(self):
        with patch.object(sync_gui.subprocess, 'Popen', side_effect=OSError('denied')) as popen:
            self.found()
            for _ in range(3):
                self.pump()
        popen.assert_called_once()
        self.destroy.assert_not_called()
        self.assertEqual(self.window.helper_link.text, 'Restart')

    def test_a_version_that_was_taken_back_waits_for_a_click(self):
        self.found()
        self.assertEqual(self.saved[-1]['sync_tried'], '3.8.1')
        self.window.helper_restart = self.window.restart_due = False  # the previous build again, after two bad starts
        self.found()
        self.update.assert_called_once()
        self.assertIn('click Download', self.notices[-1])
        self.found({**self.RELEASE, 'version': '3.8.2'})
        self.assertEqual(self.update.call_count, 2)

    def test_a_refused_or_cancelled_version_waits_for_a_click_and_a_lost_connection_does_not(self):
        for error, calls in ((sync_gui.addon_update.UpdateError('did not pass its start check'), 1),
                             (sync_gui.self_update.Cancelled(), 1), (OSError('offline'), 2)):
            with self.subTest(error=error):
                self.window.config.pop('sync_tried', None)
                self.update.reset_mock()
                self.update.side_effect = error
                self.found()
                self.pump()
                self.found()
                self.pump()
                self.assertEqual(self.update.call_count, calls)
                self.assertEqual(self.started, [])

    def test_the_new_sync_says_once_that_it_was_installed(self):
        self.window.config['sync_tried'] = '3.8.1'
        self.found(None, current='3.8.1')
        self.found(None, current='3.8.1')
        self.assertEqual(len(self.notices), 1)
        self.assertIn('0xAF.1 is installed', self.notices[0])

    def test_the_maintainers_build_and_a_source_run_are_left_alone(self):
        for full, exe in ((True, self.EXE), (False, None)):
            with patch.object(sync_gui.edition, 'FULL', full), \
                    patch.object(sync_gui.self_update, 'running_executable', return_value=exe):
                self.found()
                self.pump()
        self.update.assert_not_called()
        self.assertEqual(self.started, [])

    @unittest.skipUnless(os.name == 'nt', 'Windows disables the window under its own dialogs')
    def test_a_windows_dialog_counts_as_open(self):
        self.assertFalse(sync_gui.dialog_open(self.root))
        handle = int(self.root.frame(), 16)
        user32 = ctypes.windll.user32
        user32.EnableWindow(handle, False)
        self.addCleanup(user32.EnableWindow, handle, True)
        self.assertTrue(sync_gui.dialog_open(self.root))


class GitHubSignInTests(ReadyWindow):
    def test_a_failed_sign_in_says_why_and_a_cancelled_one_does_not(self):
        w = self.window
        w.account = None
        w.login_running = True
        w.events.put(('login_error', 'no connection to GitHub (timed out)'))
        self.pump()
        self.assertEqual(w.account_text.get(), 'Not signed in: no connection to GitHub (timed out)')
        w.login_running, w.login_cancel = True, True
        w.events.put(('login_error', 'signing in was cancelled'))
        self.pump()
        self.assertEqual(w.account_text.get(), 'Not signed in')


class TrayWindowTests(ReadyWindow):
    def setUp(self):
        # Exercise the emergency opt-out while the normal window keeps website controls enabled.
        self.enterContext(patch.object(sync_gui, 'WEBSITE_CONTROLS_ENABLED', False))
        super().setUp()

    def test_without_website_controls_only_the_free_seven_days_can_be_fetched(self):
        w = self.window
        w.game = w.folder / '_forever_'
        with patch.object(sync_gui.site_link, 'load_token', return_value='token'), \
                patch.object(sync_gui.threading, 'Thread') as thread:
            for busy in (True, False):
                w.set_busy(busy)
                w.refresh_site_state()
                self.assertTrue(w.site_button.disabled)
                self.assertEqual(w.site_button.text, 'Unavailable')
                self.assertIn('Get 7 day prices', w.site_text.get())
                self.assertEqual(w.prices_button.text, 'Get 7 day prices [Beta]')
                self.assertEqual(w.prices_button.disabled, busy)
            w.site_in_or_out()
            w.download_site_prices()
            thread.assert_not_called()
            w.prices_button.click()
            thread.assert_called_once()

    def test_public_price_download_is_visible_in_the_table_and_summary(self):
        w = self.window
        home, neutral = 'EU Normal-Alliance', 'EU Normal-Neutral'
        scopes = {home: 120, neutral: 100}
        body = helper.ffscan.price_file([f'FF3|{key}|{helper.ffscan.enc36(at)}|c:1,a,9,1,'
                                         for key, at in scopes.items()], scopes, {})
        w.game = w.folder / '_forever_'
        w.refresh_site_state()

        def labels(widget):
            for child in widget.winfo_children():
                if child.winfo_class() == 'Label':
                    yield child.cget('text')
                yield from labels(child)

        w.exchange.fit(w.s(710))
        self.assertIn('No prices downloaded yet', list(labels(w.exchange)))
        with patch.object(sync_gui.threading, 'Thread') as thread, \
                patch.object(helper, 'my_scopes', return_value=set(scopes)), \
                patch.object(sync_gui.site_link, '_call', return_value={'official': body, 'at': 120}):
            w.prices_button.click()
            thread.call_args.kwargs['target']()
            self.pump()
        for width in (710, 320):
            w.exchange.fit(w.s(width))
            visible = list(labels(w.exchange))
            self.assertIn('Price download', visible)
            self.assertIn('7-day prices', visible)
            self.assertNotIn('Coming Soon', visible)
            self.assertNotIn('Website', visible)
            self.assertTrue(any('Installed · 2 prices · 2 auction houses' in line for line in visible))
        w.price_result.set('')
        w.show_community()
        w.exchange.fit(w.s(710))
        self.assertTrue(any('Installed · 2 prices' in line for line in labels(w.exchange)))

    def test_the_status_ring_turns_while_busy(self):
        w = self.window
        # The ring turns by the clock: frames drawn within one 6-degree step would look unmoved.
        clock = itertools.count(0, 0.1)
        with patch.object(self.root, 'winfo_viewable', return_value=True), patch.object(self.root, 'after'), \
                patch('time.perf_counter', lambda: next(clock)):
            w.set_busy(True)
            # A picture with Pillow, a plain arc without it (as on CI).
            moves = 'image' if w.bg.type('spinner') == 'image' else 'start'
            first = w.bg.itemcget('spinner', moves)
            w.spin()
            w.spin()
            self.assertNotEqual(w.bg.itemcget('spinner', moves), first, 'the arc moved')
            w.set_busy(False)
            w.tone('ok')
            w.spin()
            self.assertFalse(w.spinning, 'it stops once the work is done')
            self.assertEqual(w.bg.find_withtag('spinner'), ())

    def test_closing_hides_into_the_tray_and_its_menu_opens_or_quits(self):
        w = self.window
        w.close()
        self.assertTrue(alive(self.root), 'the helper keeps running')
        self.assertEqual(self.root.state(), 'withdrawn')
        self.assertTrue(self.shown and 'keeps syncing' in self.shown[0])
        w.events.put(('tray', 'open'))
        self.pump()
        self.assertEqual(self.root.state(), 'normal')
        self.assertIn('hidden', self.shown)
        w.events.put(('tray', 'quit'))
        self.pump()
        self.assertFalse(alive(self.root), 'Quit from the tray closes for good')

    def test_download_only_is_temporary_and_disables_private_uploads_in_the_window(self):
        w = self.window
        w.args.download_only = True
        w.config['upload'] = True
        w.share.set(False)
        w.options_changed()
        self.assertTrue(helper.load_json(w.folder / 'config.json', {})['upload'])
        w.game = w.folder / '_forever_'
        with patch.object(sync_gui.threading, 'Thread') as thread, \
                patch.object(helper, 'run_once', return_value=0), \
                patch.object(helper, 'config_dir', return_value=w.folder), \
                patch.object(helper, 'saved_variable_files', return_value=[w.folder / 'test.lua']), \
                patch.object(helper, 'my_scopes', return_value={'EU Normal-Alliance'}), \
                patch.object(sync_gui.site_link, 'load_token', return_value='token'), \
                patch.object(sync_gui.site_link, 'exchange', return_value={'sent': 0, 'official': False}) as exchange:
            w.start_sync(force=True)
            thread.call_args.kwargs['target']()
        self.assertEqual(exchange.call_args.args[6], [])

    def test_quit_waits_for_both_a_sync_and_an_update(self):
        w = self.window
        w.tray_on.set(False)
        w.updating = True
        w.set_busy(True)
        w.close()
        w.events.put(('synced', 0))
        self.pump()
        self.assertTrue(alive(self.root), 'the addon update is still writing files')
        self.assertTrue(w.picker.disabled)
        w.events.put(('addon', {'installed': '3.6.0-beta.1', 'release': None}))
        self.pump()
        self.assertFalse(alive(self.root))

    def test_installation_stays_selected_until_its_addon_update_finishes(self):
        w = self.window
        w.game = pathlib.Path(self.tmp.name)
        with patch.object(sync_gui.threading, 'Thread'):
            w.start_update()
            self.assertTrue(w.picker.disabled)
            w.close()  # tray is on by default
            self.assertTrue(alive(self.root))
        w.events.put(('addon_error', 'offline'))
        self.pump()
        self.assertFalse(w.picker.disabled)

    def test_failed_install_switch_or_removal_preserves_active_profile(self):
        w = self.window
        games = [pathlib.Path(self.tmp.name) / n / '_forever_' for n in ('one', 'two')]
        for game in games:
            (game / 'Interface/AddOns').mkdir(parents=True)
            (game / 'Wow.exe').touch()
            w.select_game(game)
        previous = helper.load_json(w.folder / 'config.json', {})
        state = w.state_file()
        with patch.object(helper, 'save_json', side_effect=OSError('read only')):
            w.select_game(games[0])
            self.assertEqual(w.config, previous)
            w.remove_install(ask=False)
            self.assertEqual(w.config, previous)
            self.assertEqual(w.game, games[1].resolve())
            self.assertEqual(w.state_file(), state)
        w.remove_install(ask=False)
        self.assertEqual(w.game, games[0].resolve())
        self.assertEqual(len(w.config['installs']), 1)

    def test_a_game_that_was_moved_away_can_be_taken_off_the_list(self):
        w = self.window
        games = [pathlib.Path(self.tmp.name) / n / '_forever_' for n in ('old', 'new')]
        for game in games:
            (game / 'Interface/AddOns').mkdir(parents=True)
            (game / 'Wow.exe').touch()
            w.select_game(game)
        old, new = (game.resolve() for game in games)
        (old / 'Wow.exe').unlink()
        (old / 'Interface/AddOns').rmdir()
        (old / 'Interface').rmdir()
        old.rmdir()
        with patch.object(sync_gui.messagebox, 'showerror') as error, \
                patch.object(sync_gui.messagebox, 'askyesno', return_value=False) as ask:
            w.remove_install(ask=False)  # nothing else in the list is there to go on with
            self.assertIn('No other game', error.call_args.args[1])
            w.select_game(old)
            self.assertIn('was not found', ask.call_args.args[1])
            self.assertEqual(len(w.config['installs']), 2, 'kept on No')
            ask.return_value = True
            w.select_game(old)
        self.assertEqual([i['game'] for i in w.config['installs']], [str(new)])
        self.assertEqual((w.game, error.call_count), (new, 1))
        self.assertEqual(profiles.active_install(w.config)['game'], str(new))

    def test_without_the_option_closing_ends_the_helper(self):
        w = self.window
        w.tray_on.set(False)
        w.close()
        self.assertFalse(alive(self.root))

    def test_the_tray_option_is_saved(self):
        w = self.window
        w.tray_on.set(False)
        w.tray_changed()
        self.assertFalse(helper.load_json(pathlib.Path(self.tmp.name) / 'config.json', {})['tray'])

    def test_a_burst_of_resizes_lays_the_window_out_once(self):
        w = self.window
        self.root.update_idletasks()  # the layouts opening the window asked for
        with patch.object(self.root, 'after_idle') as idle:
            w.request_layout()
            w.request_layout()
            w.request_layout()
        self.assertEqual(idle.call_count, 1)
        w.layout_now()
        drawn = []
        with patch.object(w, 'draw_background', side_effect=lambda *a: drawn.append(a)):
            w.layout()
        self.assertEqual(drawn, [], 'the same size draws no backdrop again')

    def test_a_layout_asked_for_while_one_runs_waits_for_it(self):
        # Measuring a plate handles Tk's waiting jobs, the layout its new size asks for too. They ran
        # inside one another, up to eight deep when the window opened.
        w = self.window
        deep, runs, fit = [0], [], w.panels[0].fit

        def fits(width):
            deep[0] += 1
            runs.append(deep[0])
            if len(runs) == 1:
                w.request_layout()
                self.root.update_idletasks()
            deep[0] -= 1
            return fit(width)
        self.root.update_idletasks()
        with patch.object(w.panels[0], 'fit', side_effect=fits):
            w.layout()
            self.assertEqual(runs, [1], 'the second waits')
            self.root.update_idletasks()
        self.assertGreaterEqual(len(runs), 2, 'and then runs')
        self.assertEqual(set(runs), {1})

    def test_without_an_icon_the_window_is_not_hidden(self):
        w = self.window
        w.tray.show = lambda notice=None: False
        w.close()
        self.assertFalse(alive(self.root), 'it closes instead of hiding with nothing to bring it back')


class WebsiteSwitchTests(unittest.TestCase):
    def test_website_controls_are_enabled_by_default_with_an_explicit_opt_out(self):
        self.assertTrue(sync_gui.website_controls({}))
        self.assertTrue(sync_gui.website_controls({'FF_WEBSITE_CONTROLS': '1'}))
        for environ in ({'FF_WEBSITE_CONTROLS': '0'}, {'FF_WEBSITE_CONTROLS': 'yes'}):
            self.assertFalse(sync_gui.website_controls(environ), environ)


class WebsiteWindowTests(ReadyWindow):
    def setUp(self):
        self.enterContext(patch.object(sync_gui, 'WEBSITE_CONTROLS_ENABLED', True))
        super().setUp()

    def test_site_price_auto_download_defaults_to_on(self):
        self.assertTrue(self.window.site_auto.get())
        self.window.site_auto.set(False)
        self.window.site_auto_changed()
        self.assertFalse(helper.load_json(self.window.folder / 'config.json', {})['site_prices_auto'])

    def test_site_code_can_be_recopied_until_approval_and_survives_a_theme_change(self):
        w, site = self.window, sync_gui.site_link
        code = 'BCDF-GHJK'
        original_theme = sync_gui.C.name
        self.addCleanup(sync_gui.C.use, original_theme)
        device = {'user_code': code, 'device_code': 'private-device', 'verification_uri': 'https://s/#/link'}

        def approve(*args, **kwargs):
            self.pump()
            browser.assert_called_once_with(device['verification_uri'])
            self.assertTrue(w.site_code_box.winfo_manager())
            copied.assert_called_once_with(code)
            self.assertEqual(w.site_code.get(), code)
            self.assertIn('Copied', w.site_code_box.hint.cget('text'))
            self.assertTrue(w.prices_button.disabled)
            w.apply_theme('light' if original_theme == 'dark' else 'dark')
            self.assertTrue(w.site_code_box.winfo_manager())
            self.assertEqual(w.site_code_box.button.text, 'Copy code')
            w.site_code_box.button.click()
            self.assertEqual(w.site_code_box.button.text, 'Copied')
            self.assertEqual([item.args for item in copied.call_args_list], [(code,), (code,)])
            self.assertEqual(cleared.call_count, 2)
            return 'private-token'

        with patch.object(site, 'start', return_value=device), patch.object(site, 'wait_for_token', approve), \
                patch.object(site, 'save_token') as save, patch.object(w, 'start_sync') as sync, \
                patch.object(sync_gui.threading, 'Thread') as thread, patch.object(helper, 'log') as log, \
                patch.object(sync_gui.webbrowser, 'open') as browser, patch.object(self.root, 'clipboard_clear') as cleared, \
                patch.object(self.root, 'clipboard_append') as copied:
            self.assertFalse(w.site_code_box.winfo_manager())
            w.site_button.click()
            self.assertFalse(w.site_code_box.winfo_manager())
            thread.call_args.kwargs['target']()
            self.pump()
            save.assert_called_once_with(w.folder, 'private-token')
            sync.assert_called_once_with(force=True)
            self.assertFalse(w.site_code_box.winfo_manager())
            self.assertEqual(w.site_code.get(), '')
            w.site_code_box.button.click()
            self.assertEqual(copied.call_count, 2)
            self.assertIn('Forever Flip site', str(log.call_args_list))
            for value in (code, 'private-device', 'private-token', device['verification_uri']):
                self.assertNotIn(value, str(log.call_args_list))

    def test_site_clipboard_error_is_retryable_and_cancel_ignores_late_codes(self):
        w = self.window
        w.site_running = True
        event = ('site_code', {'user_code': 'BCDF-GHJK', 'verification_uri': 'https://s/#/link'})
        with patch.object(sync_gui.webbrowser, 'open') as browser, patch.object(helper, 'log'), \
                patch.object(self.root, 'clipboard_clear') as clear, patch.object(self.root, 'clipboard_append') as copy:
            clear.side_effect = [sync_gui.tk.TclError('busy'), None]
            w.events.put(event)
            self.pump()
            copy.assert_not_called()
            self.assertIn('Clipboard unavailable', w.site_code_box.hint.cget('text'))
            self.assertEqual(w.site_code.get(), 'BCDF-GHJK')
            w.site_code_box.button.click()
            self.assertEqual(w.site_code_box.button.text, 'Copied')
            w.site_button.click()
            self.assertFalse(w.site_code_box.winfo_manager())
            w.events.put(event)
            self.pump()
            self.assertEqual(w.site_code.get(), '')
            copy.assert_called_once_with('BCDF-GHJK')
            browser.assert_called_once()

    def test_expired_site_code_is_removed_and_cannot_be_copied(self):
        w = self.window
        w.site_running = True
        with patch.object(sync_gui.webbrowser, 'open'), patch.object(helper, 'log'), \
                patch.object(self.root, 'clipboard_clear'), patch.object(self.root, 'clipboard_append') as copy:
            w.events.put(('site_code', {'user_code': 'BCDF-GHJK', 'verification_uri': 'https://s/#/link'}))
            self.pump()
            w.events.put(('site_done', 'Not linked to the site: the code expired.'))
            self.pump()
            self.assertFalse(w.site_code_box.winfo_manager())
            self.assertEqual(w.site_code.get(), '')
            w.site_code_box.button.click()
            copy.assert_called_once_with('BCDF-GHJK')

    def test_price_button_needs_a_game_and_site_link_and_runs_without_uploads(self):
        w = self.window
        self.assertTrue(w.prices_button.disabled)
        w.game = w.folder / '_forever_'
        w.refresh_site_state()
        self.assertTrue(w.prices_button.disabled)
        with patch.object(sync_gui.threading, 'Thread') as thread, \
                patch.object(helper, 'config_dir', return_value=w.folder), \
                patch.object(helper, 'my_scopes', return_value={'EU Normal-Alliance'}), \
                patch.object(sync_gui.site_link, 'load_token', return_value='token'), \
                patch.object(sync_gui.site_link, 'exchange', return_value={'installed': True, 'houses': 2, 'at': 100}) as exchange:
            w.refresh_site_state()
            self.assertFalse(w.prices_button.disabled)
            w.prices_button.click()
            self.assertTrue(w.prices_button.disabled and w.busy)
            w.prices_button.click()
            thread.assert_called_once()
            thread.call_args.kwargs['target']()
            self.pump()
            self.assertEqual(exchange.call_args.args[6], [])
            self.assertTrue(exchange.call_args.kwargs['prices_only'])
            self.assertFalse(w.busy or w.prices_button.disabled)
            self.assertIn('2 auction houses', w.price_result.get())
            self.assertIn('Restart WoW', w.price_result.get())
            exchange.side_effect = sync_gui.site_link.LinkError('No recent snapshot is available for this house')
            w.prices_button.click()
            thread.call_args.kwargs['target']()
            self.pump()
            self.assertIn('No recent snapshot', w.price_result.get())
            self.assertIn('No recent snapshot', w.report['website'])
            w.events.put(('community', {'website': 'error · site offline'}))
            w.events.put(('error', 'Site sync failed'))
            self.pump()
            self.assertEqual(w.price_result.get(), '')
            w.events.put(('community', {'website_notice': 'unavailable on this account'}))
            w.events.put(('synced', 2))
            self.pump()
            self.assertIn('Website prices unavailable', w.status.get())
        w.refresh_site_state()
        self.assertTrue(w.prices_button.disabled)

    def test_signing_out_waits_for_sync_and_clears_plans_even_when_offline(self):
        w = self.window
        site = sync_gui.site_link
        other = w.folder / 'two'
        w.game = w.folder / 'one'
        for game in (w.game, other):
            sync_gui.profiles.add_install(w.config, game)
            site.write_plans(game, [{'title': 'Private plans'}], 123)
        with patch.object(site, 'load_token', return_value='token'), \
                patch.object(site, '_call', side_effect=OSError('offline')), \
                patch.object(sync_gui.threading, 'Thread') as thread:
            w.set_busy(True)
            self.assertTrue(w.site_button.disabled)
            w.set_busy(False)
            w.site_in_or_out()
            self.assertTrue(w.busy)
            thread.call_args.kwargs['target']()
        self.pump()
        self.assertFalse(w.busy)
        self.assertFalse(w.site_button.disabled)
        self.assertIn('Not linked', w.site_text.get())
        for game in (w.game, other):
            plans = game / 'Interface/AddOns/ForeverFlip_Shared/Plans.lua'
            self.assertNotIn('Private plans', plans.read_text())


class TrayOptionTests(WindowCase):
    def test_the_tray_is_on_for_a_new_config_and_a_saved_off_is_kept(self):
        self.assertTrue(self.make_window({}).tray_on.get())
        self.assertFalse(self.make_window({'tray': False}).tray_on.get())

    def test_every_status_has_a_tray_image_for_both_taskbars(self):
        for state in sync_gui.TRAY_STATES.values():
            for mode in ('dark', 'light'):
                files = sync_gui.tray_icons(state, mode)
                self.assertTrue(all(path.is_file() for path in files), f'{mode} {state}')
        self.assertTrue((sync_gui.ASSETS/'app-icon.ico').is_file(), 'app-icon.ico is shipped with the helper')
        self.assertEqual((sync_gui.ASSETS/'app-icon.ico').read_bytes()[:4], b'\x00\x00\x01\x00', 'an ICO file')


class FakePystray:
    """Enough of pystray to see the icon made and run; nothing reaches the notification area."""

    def __init__(self):
        self.icons = []
        fake = self

        class Menu:
            SEPARATOR = object()

            def __init__(self, *items):
                self.items = items

        class Icon:
            def __init__(self, name, image, title, menu):
                self.name, self.image, self.title, self.menu = name, image, title, menu
                self.visible, self.notices, self.stopped = False, [], False
                fake.icons.append(self)

            def run(self, setup=None):
                setup(self)

            def notify(self, text, title):
                self.notices.append(text)

            def stop(self):
                self.stopped = True

        self.Menu, self.Icon = Menu, Icon
        self.MenuItem = lambda text, action, default=False: (text, action)


class FakeImage:
    opened = []

    @classmethod
    def open(cls, path):
        if not pathlib.Path(path).is_file():
            raise OSError(path)
        cls.opened.append(pathlib.Path(path))
        return type('Picture', (), {'load': lambda self: None})()

    @staticmethod
    def new(mode, size, color):
        return ('square', color)


class TrayIconTests(unittest.TestCase):
    def setUp(self):
        import tray
        self.tray = tray
        self.fake = FakePystray()
        FakeImage.opened = []
        # The pystray icon of Windows; Linux has its own (test_sync_linux.py).
        patcher = patch.multiple(tray, pystray=self.fake, Image=FakeImage, LINUX=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sent = []

    def wait(self, icon):
        import threading
        for thread in threading.enumerate():
            if thread.name == 'tray':
                thread.join(2)

    def test_the_icon_is_created_with_the_kit_image_and_its_menu_reaches_the_window(self):
        t = self.tray.Tray([pathlib.Path('missing.png'), *sync_gui.tray_icons()], self.sent.append)
        self.assertTrue(t.show('still running'))
        self.wait(t)
        self.assertEqual(len(self.fake.icons), 1)
        icon = self.fake.icons[0]
        self.assertTrue(icon.visible)
        self.assertEqual(icon.notices, ['still running'])
        self.assertEqual(FakeImage.opened, [sync_gui.tray_icons()[0]], 'the first file that opens')
        self.assertTrue(t.show('again'), 'shown once')
        self.assertEqual(len(self.fake.icons), 1)
        for text, action in icon.menu.items[:2]:
            action()
        self.assertEqual(self.sent, ['open', 'sync'])
        t.hide()
        self.assertTrue(icon.stopped)

    def test_a_backend_failure_reports_no_icon(self):
        def broken(*args, **kwargs):
            raise RuntimeError('no notification area')
        self.fake.Icon = broken
        t = self.tray.Tray(pathlib.Path('missing.png'), self.sent.append)
        self.assertFalse(t.show())
        self.assertIsNone(t.icon)


if __name__ == '__main__':
    unittest.main()
