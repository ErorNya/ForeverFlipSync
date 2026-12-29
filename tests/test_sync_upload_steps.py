"""An upload that breaks off goes on where it stopped, and one bad scan or a limit never blocks or floods GitHub."""

__import__('_setup')  # this repository and the addon's test helpers on the path
import email.message
import io
import pathlib
import time
import unittest
import urllib.error
from unittest.mock import Mock, patch

import foreverflip_sync as helper
import site_link
from test_sync import make_scan, market


def http_error(code, **headers):
    message = email.message.Message()
    for name, value in headers.items():
        message[name.replace('_', '-')] = str(value)
    return urllib.error.HTTPError('https://api.github.com/x', code, 'no', message, io.BytesIO(b''))


class UploadStepTests(unittest.TestCase):
    def setUp(self):
        now = int(time.time())
        self.scans = [make_scan(now - 60 * n, market()) for n in (3, 2, 1)]
        self.hub, self.state = Mock(), {}
        self.hub.create_gist.side_effect = [{'id': f'g{n}'} for n in range(1, 9)]
        self.hub.create_issue.side_effect = [{'number': n} for n in range(1, 9)]
        self.hub.find_issue.return_value = None

    def ident(self, n):
        return f'{self.scans[n].scope}@{self.scans[n].at}'

    def upload(self):
        def left(*_args, **_kw):
            done = set(self.state.get('uploaded', [])) | set(self.state.get('parked', {}))
            return iter([(s, f'{s.scope}@{s.at}', f'{s.scope}@{s.at}') for s in self.scans if f'{s.scope}@{s.at}' not in done])
        saved = []
        with patch.object(helper, 'shareable_scans', left), patch.object(helper, 'client_line', return_value=''), \
                patch.object(helper, 'log'):
            helper.upload_new_scans(pathlib.Path('game'), self.hub, self.state,
                                    checkpoint=lambda: saved.append(dict(self.state.get('sending', {}))))
        return saved

    def test_an_issue_made_before_the_answer_was_lost_is_found_and_not_made_twice(self):
        self.scans = self.scans[:1]
        self.hub.create_issue.side_effect = urllib.error.URLError('timed out')
        with self.assertRaises(urllib.error.URLError):
            self.upload()
        self.assertEqual(self.state['sending'][self.ident(0)]['gist'], 'g1')
        self.hub.delete_gist.assert_not_called()
        self.hub.find_issue.return_value = {'number': 77}
        self.upload()
        self.assertEqual(self.hub.create_gist.call_count, 1)
        self.assertEqual(self.hub.create_issue.call_count, 1)
        self.assertEqual(self.state['pending'], [{'issue': 77, 'gist': 'g1', 'scan': self.ident(0)}])
        self.assertNotIn('sending', self.state)

    def test_another_account_uploads_the_scan_itself(self):
        self.scans = self.scans[:1]
        self.hub.create_gist.side_effect = [{'id': 'of-A', 'owner': {'login': 'A'}}, {'id': 'of-B', 'owner': {'login': 'B'}}]
        self.hub.create_issue.side_effect = [http_error(502), http_error(502), {'number': 7}]
        self.hub.login.return_value = 'A'
        for _ in range(2):
            with self.assertRaises(urllib.error.HTTPError):
                self.upload()
        self.assertEqual(self.hub.create_gist.call_count, 1, 'the same account goes on with its gist')
        self.hub.login.return_value = 'B'
        self.upload()
        self.assertEqual(self.state['pending'], [{'issue': 7, 'gist': 'of-B', 'scan': self.ident(0)}])
        self.assertEqual(self.state['gists_to_delete'], ['of-A'])

    def test_the_gist_is_written_down_before_the_issue_is_asked_for(self):
        self.scans = self.scans[:1]
        saved = self.upload()
        self.assertEqual(saved[0][self.ident(0)]['gist'], 'g1')
        self.assertEqual(saved[-1], {})

    def test_a_kept_gist_whose_scan_left_the_saved_file_is_deleted(self):
        self.scans = []
        self.state = {'sending': {'Realm-Horde@1': {'gist': 'old', 'sha256': 'x', 'at': 1}}}
        self.upload()
        self.assertEqual(self.state['gists_to_delete'], ['old'])
        self.assertNotIn('sending', self.state)

    def test_a_scan_github_refuses_is_parked_and_the_rest_is_shared(self):
        self.hub.create_gist.side_effect = [http_error(422), {'id': 'g2'}, {'id': 'g3'}]
        self.upload()
        self.assertEqual(len(self.state['pending']), 2)
        self.assertIn(self.ident(0), self.state['parked'])

    def test_a_scan_too_large_to_share_is_parked_and_the_rest_is_shared(self):
        real = helper.package
        with patch.object(helper, 'package', side_effect=lambda s: (_ for _ in ()).throw(ValueError('too large'))
                          if s is self.scans[0] else real(s)):
            self.upload()
        self.assertEqual(self.state['parked'][self.ident(0)]['why'], 'too large')
        self.assertEqual(len(self.state['pending']), 2)

    def test_a_scan_that_keeps_failing_lets_the_others_go_first(self):
        def gist(description, _parts):
            if self.ident(0) in description:
                raise http_error(502)
            return {'id': 'g'}
        self.hub.create_gist.side_effect = gist
        for _ in range(3):
            with self.assertRaises(urllib.error.HTTPError):
                self.upload()
        self.assertEqual(len(self.state['pending']), 2)
        self.assertEqual(self.state['failed'][self.ident(0)], 3)

    def test_a_sign_in_github_ended_says_nothing_about_the_scans(self):
        self.hub.create_gist.side_effect = http_error(401)
        for _ in range(3):
            with self.assertRaises(urllib.error.HTTPError):
                self.upload()
        self.assertNotIn('failed', self.state)
        self.hub.issue.side_effect = http_error(401)
        self.state['pending'] = [{'issue': n, 'gist': f'g{n}', 'scan': f'R@{n}'} for n in (1, 2)]
        with self.assertRaises(urllib.error.HTTPError), patch.object(helper, 'log'):
            helper.follow_uploads(self.hub, self.state)
        self.assertEqual((self.hub.issue.call_count, len(self.state['pending'])), (1, 2))

    def test_sync_now_tries_parked_scans_again(self):
        self.state = {'parked': {self.ident(0): {'at': 1, 'why': 'x'}}}
        with patch.object(helper, 'saved_variable_files', return_value=[]):
            session = helper.SyncSession(pathlib.Path('g'), 'o/r', self.state, pathlib.Path('s'), None, True)
            with patch.object(helper, 'run_once'), patch.object(helper, 'save_json'), \
                    patch.object(session, 'site_pass'):
                session.sync()
                self.assertIn('parked', self.state)
                session.sync(force=True)
        self.assertNotIn('parked', self.state)


class LimitTests(unittest.TestCase):
    def wait(self, error):
        with patch('urllib.request.urlopen', side_effect=error), patch.object(helper.time, 'sleep'):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                helper.GitHub('o/r', 't').request('GET', '/x')
        return helper.wait_of(caught.exception)

    def test_the_wait_github_asks_for_is_read_from_its_headers(self):
        self.assertEqual(self.wait(http_error(429, Retry_After=120)), 120)
        self.assertEqual(self.wait(http_error(403, Retry_After=90)), 90)
        reset = self.wait(http_error(403, X_RateLimit_Remaining=0, X_RateLimit_Reset=int(time.time()) + 600))
        self.assertAlmostEqual(reset, 601, delta=3)
        self.assertEqual(self.wait(http_error(429)), 60)
        self.assertEqual(self.wait(http_error(403)), 0)
        self.assertEqual(self.wait(http_error(429, Retry_After=10 ** 9)), 3600)

    def test_a_pass_that_met_a_limit_waits_that_long(self):
        with patch.object(helper, 'saved_variable_files', return_value=[]):
            session = helper.SyncSession(pathlib.Path('g'), 'o/r', {}, pathlib.Path('s'), 't', True)
            hub_error = http_error(403, Retry_After=1800)
            with patch.object(helper, 'community_market', return_value=True), patch.object(helper, 'save_json'), \
                    patch.object(helper, 'follow_uploads', side_effect=hub_error), \
                    patch.object(helper, 'download_shared', return_value=1), patch.object(helper, 'log'), \
                    patch.object(session, 'site_pass'):
                with self.assertRaises(helper.SyncError):
                    session.sync()
        self.assertGreater(session.retry_at, time.monotonic() + 1700)

    def test_a_limited_follow_up_stops_asking_and_keeps_every_upload(self):
        hub = Mock()
        hub.issue.side_effect = http_error(429, Retry_After=60)
        state = {'pending': [{'issue': n, 'gist': 'g', 'scan': f'R-Horde@{n}'} for n in (1, 2, 3)]}
        with patch.object(helper, 'log'), self.assertRaises(urllib.error.HTTPError):
            helper.follow_uploads(hub, state)
        self.assertEqual(hub.issue.call_count, 1)
        self.assertEqual([i['issue'] for i in state['pending']], [1, 2, 3])

    def test_writes_are_a_second_apart_and_reads_are_not(self):
        answer = Mock()
        answer.__enter__ = lambda s: s
        answer.__exit__ = lambda *_: None
        answer.read.return_value = b'{}'
        with patch('urllib.request.urlopen', return_value=answer), patch.object(helper.time, 'sleep') as sleep:
            hub = helper.GitHub('o/r', 't')
            hub.request('GET', '/x')
            hub.request('GET', '/x')
            hub.request('POST', '/x', {})
            sleep.assert_not_called()
            hub.request('POST', '/x', {})
        self.assertGreater(sleep.call_args.args[0], .8)

    def test_the_site_can_say_how_long_to_wait(self):
        with patch('urllib.request.urlopen', side_effect=http_error(429, Retry_After=300)):
            with self.assertRaises(site_link.Busy) as caught:
                site_link._call('https://forflip.example', '/api/sync/start', {})
        self.assertEqual(caught.exception.retry_after, 300)
        self.assertIn('5 minutes', str(caught.exception))

    def test_an_unchanged_community_file_is_not_downloaded_again(self):
        asked = []

        def opened(request, timeout=None):
            asked.append(request.get_header('If-none-match'))
            if asked[-1] == '"v1"':
                raise http_error(304)
            answer = Mock()
            answer.__enter__ = lambda s: s
            answer.__exit__ = lambda *_: None
            answer.read.return_value = b'text'
            answer.headers = {'ETag': '"v1"'}
            return answer
        with patch('urllib.request.urlopen', side_effect=opened), patch.object(helper, '_SHARED', {}):
            self.assertEqual(helper.fetch_shared('o/r', 'status.json'), 'text')
            self.assertEqual(helper.fetch_shared('o/r', 'status.json'), 'text')
        self.assertEqual(asked, [None, '"v1"'])


if __name__ == '__main__':
    unittest.main()
