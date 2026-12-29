"""Forever Flip Sync updating itself: the running build is found by its SHA-256, only a newer build
of the chosen channel is offered, and a download is installed only when it matches the SHA-256
GitHub published. The network is faked."""

__import__('_setup')  # this repository and the addon's test helpers on the path
import hashlib
import io
import os
import pathlib
import subprocess
import tempfile
import types
import unittest
import urllib.error
from unittest.mock import patch

import addon_update
import foreverflip_sync as helper
import self_update

OLD, NEW, BETA = b'old build', b'new build' * 1000, b'beta build'


def sha(data):
    return hashlib.sha256(data).hexdigest()


def release(version, data, prerelease=False, digest=True, name=None):
    asset = {'name': name or self_update.ASSET, 'size': len(data),
             'browser_download_url': f'https://github.com/o/r/releases/download/v{version}/{name or self_update.ASSET}'}
    if digest:
        asset['digest'] = 'sha256:' + sha(data)
    return {'tag_name': f'v{version}', 'prerelease': prerelease, 'assets': [asset]}


RELEASES = [release('2.4.0-beta.1', BETA, prerelease=True), release('2.3.0', NEW), release('2.2.0', OLD)]


class Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.exe = pathlib.Path(self.tmp.name) / 'ForeverFlipSync.exe'
        self.exe.write_bytes(OLD)

    def test_the_running_build_is_known_by_its_sha256_not_by_the_constant(self):
        status = self_update.check(RELEASES, False, '9.9.9', self.exe)
        self.assertEqual(status['current'], '2.2.0')
        self.assertEqual(status['release']['version'], '2.3.0')
        self.assertTrue(status['frozen'])
        self.assertEqual(self_update.check(RELEASES, True, '9.9.9', self.exe)['release']['version'], '2.4.0-beta.1')

    def test_the_newest_build_is_not_offered_again(self):
        self.exe.write_bytes(NEW)
        self.assertIsNone(self_update.check(RELEASES, False, '1.0.0', self.exe)['release'])

    def test_a_source_run_uses_the_constant_and_is_not_replaced(self):
        status = self_update.check(RELEASES, False, '2.3.0', None)
        self.assertEqual(status, {'current': '2.3.0', 'release': None, 'frozen': False})

    def test_each_system_has_its_own_file_and_skips_a_release_without_it(self):
        self.assertEqual(self_update.asset_name('win32'), 'ForeverFlipSync.exe')
        self.assertEqual(self_update.asset_name('linux', 'x86_64'), 'ForeverFlipSync-linux-x86_64')
        other = 'ForeverFlipSync.exe' if self_update.ASSET != 'ForeverFlipSync.exe' else 'ForeverFlipSync-linux-x86_64'
        releases = [release('2.5.0', NEW, name=other), *RELEASES]
        self.assertEqual(self_update.check(releases, False, '1.0.0', self.exe)['release']['version'], '2.3.0')

    def test_check_helper_follows_the_beta_choice(self):
        fetch = lambda repo, agent: RELEASES  # noqa: E731
        self.assertEqual(helper.check_helper({}, fetch=fetch, exe=self.exe)['release']['version'], '2.3.0')
        self.assertEqual(helper.check_helper({'beta': True}, fetch=fetch, exe=self.exe)['release']['version'],
                         '2.4.0-beta.1')
        self.assertFalse(helper.check_helper({}, fetch=fetch, exe=False)['frozen'])


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = pathlib.Path(self.tmp.name)
        self.exe = self.folder / 'ForeverFlipSync.exe'
        self.exe.write_bytes(OLD)
        self.new = self_update.newer(RELEASES, False, '2.2.0')
        # The builds here are a few bytes, not programs: starting one is tested on its own below.
        starts = patch.object(self_update, 'check_starts')
        self.starts = starts.start()
        self.addCleanup(starts.stop)

    def opener(self, data):
        self.requests = []

        def open_(req, timeout=None):
            self.requests.append(req)
            return Answer(data)
        return open_

    def leftovers(self):
        return sorted(p.name for p in self.folder.iterdir())

    def test_a_matching_download_replaces_the_build_and_keeps_the_old_one_until_restart(self):
        seen = []
        result = self_update.update(self.new, self.exe, 'test', opener=self.opener(NEW),
                                    progress=lambda done, total: seen.append((done, total)))
        self.assertEqual(result, {'version': '2.3.0', 'restart': True})
        self.assertEqual(self.exe.read_bytes(), NEW)
        self.assertEqual(self.leftovers(), ['ForeverFlipSync.exe', 'ForeverFlipSync.exe.old'])
        self.assertEqual(seen[-1], (len(NEW), len(NEW)))
        self.assertEqual(self.requests[0].get_header('User-agent'), 'test')
        self_update.cleanup(self.exe)
        self.assertEqual(self.leftovers(), ['ForeverFlipSync.exe'])

    def test_the_old_build_stays_until_the_new_one_has_run_well(self):
        self_update.update(self.new, self.exe, 'test', opener=self.opener(NEW))
        self.assertFalse(self_update.starting(self.exe))
        self.assertIn('ForeverFlipSync.exe.old', self.leftovers())
        self_update.cleanup(self.exe)
        self.assertEqual(self.leftovers(), ['ForeverFlipSync.exe'])
        self.assertFalse(self_update.starting(self.exe), 'without an update there is nothing to count')
        self.assertEqual(self.leftovers(), ['ForeverFlipSync.exe'])

    def test_after_two_starts_that_broke_off_the_old_build_comes_back(self):
        self_update.update(self.new, self.exe, 'test', opener=self.opener(NEW))
        self.assertFalse(self_update.starting(self.exe))
        self.assertFalse(self_update.starting(self.exe))
        self.assertTrue(self_update.starting(self.exe))
        self.assertEqual(self.exe.read_bytes(), OLD)
        self.assertFalse(self_update.starting(self.exe), 'the old build is not counted')
        self_update.cleanup(self.exe)
        self.assertEqual(self.leftovers(), ['ForeverFlipSync.exe'])

    def test_a_download_that_does_not_match_is_refused_and_leaves_nothing(self):
        with self.assertRaisesRegex(addon_update.UpdateError, 'SHA-256'):
            self_update.update(self.new, self.exe, 'test', opener=self.opener(NEW[::-1]))
        self.assertEqual(self.exe.read_bytes(), OLD)
        self.assertEqual(self.leftovers(), ['ForeverFlipSync.exe'])

    def test_a_download_that_broke_off_is_a_lost_connection_and_not_a_refused_version(self):
        with self.assertRaisesRegex(ConnectionError, 'broke off'):
            self_update.update(self.new, self.exe, 'test', opener=self.opener(NEW[:-1]))
        self.assertEqual(self.exe.read_bytes(), OLD)
        self.assertEqual(self.leftovers(), ['ForeverFlipSync.exe'])

    def test_the_copy_that_updated_itself_keeps_what_the_new_build_can_go_back_to(self):
        self_update.update(self.new, self.exe, 'test', opener=self.opener(NEW))
        self_update.ran_well(self.exe)  # it closes, or its first minute ends
        self.assertEqual(self.exe.with_name(self.exe.name + '.old').read_bytes(), OLD)
        with self.assertRaisesRegex(OSError, 'restart first'):  # and it still runs from that file
            self_update.update(self.new, self.exe, 'test', opener=self.opener(NEW))
        self.assertEqual(self.exe.with_name(self.exe.name + '.old').read_bytes(), OLD)

    @unittest.skipIf(os.name == 'nt', 'Windows runs a file by its name')
    def test_the_new_build_can_be_run_before_it_is_tried(self):
        self.starts.side_effect = lambda new: self.assertTrue(os.access(new, os.X_OK))
        self_update.update(self.new, self.exe, 'test', opener=self.opener(NEW))
        self.assertTrue(os.access(self.exe, os.X_OK))

    def test_the_running_build_reads_its_modules_from_its_own_file_after_the_swap(self):
        archive = types.SimpleNamespace(_filename=str(self.exe))
        with patch.dict('sys.modules', {'pyimod02_importers': types.SimpleNamespace(pyz_archive=archive)}):
            self_update.update(self.new, self.exe, 'test', opener=self.opener(NEW))
        self.assertEqual(pathlib.Path(archive._filename).read_bytes(), OLD)

    def test_an_old_build_still_running_is_not_the_fault_of_the_new_one(self):
        with patch.object(pathlib.Path, 'unlink', side_effect=PermissionError(13, 'in use')), \
                self.assertRaisesRegex(OSError, 'still in use'):
            self_update.install(self.exe, self.folder / 'new')

    def test_without_a_published_sha256_nothing_is_downloaded(self):
        unsigned = addon_update.candidates([release('2.3.0', NEW, digest=False)], False,
                                           asset_name=lambda v: self_update.ASSET)[0]
        with self.assertRaisesRegex(addon_update.UpdateError, 'no SHA-256'):
            self_update.update(unsigned, self.exe, 'test', opener=self.opener(NEW))
        self.assertEqual(self.requests, [])

    def test_only_github_is_trusted(self):
        elsewhere = dict(self.new, url='https://example.com/ForeverFlipSync.exe')
        with self.assertRaises(addon_update.UpdateError):
            self_update.download(elsewhere, self.folder / 'x', 'test', opener=self.opener(NEW))

    def test_cancel_stops_the_download_and_keeps_the_build(self):
        with self.assertRaises(self_update.Cancelled):
            self_update.update(self.new, self.exe, 'test', opener=self.opener(NEW), cancelled=lambda: True)
        self.assertEqual(self.exe.read_bytes(), OLD)
        self.assertEqual(self.leftovers(), ['ForeverFlipSync.exe'])

    def test_a_network_error_keeps_the_build(self):
        def offline(req, timeout=None):
            raise urllib.error.URLError('no route')
        with self.assertRaises(urllib.error.URLError):
            self_update.update(self.new, self.exe, 'test', opener=offline)
        self.assertEqual(self.exe.read_bytes(), OLD)
        self.assertEqual(self.leftovers(), ['ForeverFlipSync.exe'])

    def test_a_build_that_does_not_start_never_replaces_the_running_one(self):
        self.starts.side_effect = addon_update.UpdateError('it did not start')
        with self.assertRaisesRegex(addon_update.UpdateError, 'did not start'):
            self_update.update(self.new, self.exe, 'test', opener=self.opener(NEW))
        self.assertEqual(self.exe.read_bytes(), OLD)
        self.assertEqual(self.leftovers(), ['ForeverFlipSync.exe'])

    def test_cancelling_during_the_start_check_keeps_the_build(self):
        stop = []
        self.starts.side_effect = lambda new: stop.append(True)
        with self.assertRaises(self_update.Cancelled):
            self_update.update(self.new, self.exe, 'test', opener=self.opener(NEW), cancelled=lambda: bool(stop))
        self.assertEqual(self.exe.read_bytes(), OLD)

    def test_a_failed_swap_puts_the_running_build_back(self):
        missing = self.folder / 'ForeverFlipSync.exe.new'  # never written: the second rename fails
        with self.assertRaises(OSError):
            self_update.install(self.exe, missing)
        self.assertEqual(self.exe.read_bytes(), OLD)
        self.assertEqual(self.leftovers(), ['ForeverFlipSync.exe'])


class StartCheckTests(unittest.TestCase):
    """check_starts runs the build with --self-test and reads its report."""

    def check(self, answer):
        with patch.object(self_update.subprocess, 'run', side_effect=answer) as run:
            self_update.check_starts(pathlib.Path('ForeverFlipSync.exe.new'))
        return run

    @staticmethod
    def report(text, code=0):
        def run(command, **options):
            if text is not None:
                pathlib.Path(command[command.index('--self-test-report') + 1]).write_text(text, encoding='utf-8')
            return subprocess.CompletedProcess(command, code)
        return run

    def test_a_good_build_passes_as_a_program_of_its_own(self):
        run = self.check(self.report('{"ok": true}'))
        self.assertIn('--self-test', run.call_args.args[0])
        # Without it PyInstaller takes the new build for a part of the running one.
        self.assertEqual(run.call_args.kwargs['env']['PYINSTALLER_RESET_ENVIRONMENT'], '1')

    def test_a_bad_answer_refuses_the_build(self):
        for answer in (self.report('{"ok": false, "error": "no TLS"}', 1), self.report(None, 1), self.report('{', 0),
                       self.report('{"ok": true}', 1), OSError('not a program'),
                       subprocess.TimeoutExpired('x', 1)):
            with self.subTest(answer=answer), self.assertRaisesRegex(addon_update.UpdateError, 'keeps running'):
                self.check(answer)


if __name__ == '__main__':
    unittest.main()
