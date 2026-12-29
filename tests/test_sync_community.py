"""Forever Flip Sync: the community exchange as the player sees it (T22). The last successful
exchange, the last error, "no community price yet" for a realm without prices, and a sharing pass
that one unreadable issue no longer stops."""

__import__('_setup')  # this repository and the addon's test helpers on the path
import copy
import io
import contextlib
import pathlib
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

import aggregate
import ffscan
import foreverflip_sync as helper


class Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def http_error(code):
    return urllib.error.HTTPError('https://api.github.com/x', code, 'Not Found', {}, None)


class FakeHub:
    def __init__(self, issues, comments=None, gist_error=None):
        self.issues, self.comments, self.gist_error = issues, comments or {}, gist_error
        self.deleted = []

    def issue(self, number):
        value = self.issues[number]
        if isinstance(value, Exception):
            raise value
        return value

    def last_comment(self, number):
        return self.comments.get(number, '')

    def delete_gist(self, gist):
        if self.gist_error:
            raise self.gist_error
        self.deleted.append(gist)


class FollowTests(unittest.TestCase):
    def test_one_unreadable_issue_does_not_stop_the_others(self):
        state = {'pending': [{'issue': 1, 'gist': 'g1', 'scan': 'A-Horde@1'},
                             {'issue': 2, 'gist': 'g2', 'scan': 'A-Horde@2'},
                             {'issue': 3, 'gist': 'g3', 'scan': 'A-Horde@3'},
                             {'issue': 4, 'gist': 'g4', 'scan': 'A-Horde@4'}]}
        hub = FakeHub({1: http_error(404), 2: urllib.error.URLError('offline'),
                       3: {'state': 'closed'}, 4: {'state': 'open'}},
                      {3: 'Checked and archived. It is waiting for a scan of another player to confirm it.'})
        with patch.object(helper, 'log'):
            helper.follow_uploads(hub, state)
        self.assertEqual([i['issue'] for i in state['pending']], [2, 4], 'a gone issue is dropped, others wait')
        self.assertEqual(hub.deleted, ['g3'])
        self.assertEqual(state['results']['A-Horde@3']['outcome'], 'waiting')
        self.assertEqual(state['results']['A-Horde@1']['outcome'], 'closed')

    def test_gone_issue_is_closed_but_server_error_is_retried(self):
        state = {'pending': [{'issue': 1, 'gist': 'g1', 'scan': 'A-Horde@1'},
                             {'issue': 2, 'gist': 'g2', 'scan': 'A-Horde@2'}]}
        hub = FakeHub({1: http_error(410), 2: http_error(503)})
        with patch.object(helper, 'log'):
            helper.follow_uploads(hub, state)
        self.assertEqual([item['issue'] for item in state['pending']], [2])
        self.assertEqual(state['results']['A-Horde@1']['outcome'], 'closed')
        self.assertNotIn('A-Horde@2', state['results'])
        self.assertEqual(hub.deleted, [])

    def test_a_gist_that_cannot_be_deleted_is_logged_not_raised(self):
        state = {'pending': [{'issue': 1, 'gist': 'g1', 'scan': 'A-Horde@1'}]}
        hub = FakeHub({1: {'state': 'closed'}}, {1: 'Refused: the seal does not match.'},
                      gist_error=urllib.error.URLError('offline'))
        with patch.object(helper, 'log') as log:
            helper.follow_uploads(hub, state)
        self.assertEqual(state['pending'], [])
        self.assertEqual(state['results']['A-Horde@1']['outcome'], 'refused')
        self.assertTrue(any('gist' in str(c) for c in log.call_args_list))

    def test_the_answers_are_sorted_into_outcomes(self):
        self.assertEqual(helper.upload_outcome('Checked and published in the community prices now.'), 'published')
        self.assertEqual(helper.upload_outcome('Refused: too old.'), 'refused')
        self.assertEqual(helper.upload_outcome('❌ The scan was refused: this scan was uploaded already.'),
                         'published')
        self.assertEqual(helper.upload_outcome('completed'), 'closed')


class UploadedTests(unittest.TestCase):
    def test_the_newest_scans_are_kept_whatever_their_realm(self):
        state = {'uploaded': [f'Zz-Horde@{100 + i}' for i in range(500)]}
        helper.mark_uploaded(state, 'Aa-Alliance@100000')
        self.assertIn('Aa-Alliance@100000', state['uploaded'], 'sorted as text, this one was cut at once')
        self.assertNotIn('Zz-Horde@100', state['uploaded'])
        self.assertEqual(len(state['uploaded']), 500)
        self.assertIn('shared_at', state['exchange'])


class DownloadReportTests(unittest.TestCase):
    def test_each_auction_house_reports_its_community_scans(self):
        mine, other = 1_700_000_000, 1_700_003_600
        body = '\n'.join([ffscan.encode_summary('Realm-Horde', mine, {'1': (10, 9, 2)}),
                          ffscan.encode_summary('Realm-Horde', other, {'1': (12, 9, 2)})])

        def urlopen(req, timeout=None):
            if 'Empty' in req.full_url:
                raise http_error(404)
            return Answer(body.encode())
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(helper, 'my_scopes', return_value={'Realm-Horde', 'Empty-Alliance'}), \
                patch.object(helper.urllib.request, 'urlopen', urlopen):
            report = {}
            count = helper.download_shared(pathlib.Path(tmp), 'o/r', [f'Realm-Horde@{mine}'], report=report)
        self.assertEqual(count, 2)
        self.assertEqual(report['Empty-Alliance'], {'scans': 0, 'own': 0, 'latest': None})
        self.assertEqual(report['Realm-Horde'], {'scans': 2, 'own': 1, 'latest': other})

    def shared_after(self, official_at, disabled=False):
        old, new = 1_700_000_000, 1_700_010_000
        body = '\n'.join([ffscan.encode_summary('Realm-Horde', old, {'1': (10, 9, 2)}),
                          ffscan.encode_summary('Realm-Horde', new, {'1': (12, 9, 2)})])
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(helper, 'my_scopes', return_value={'Realm-Horde'}), \
                patch.object(helper.urllib.request, 'urlopen', lambda req, timeout=None: Answer(body.encode())):
            game = pathlib.Path(tmp)
            if official_at:
                pack = game / ffscan.OFFICIAL_DATA
                pack.parent.mkdir(parents=True)
                pack.write_text(ffscan.price_file([], {'Realm-Horde': official_at}, {}), encoding='utf-8')
            if disabled:
                listing = game / 'WTF/Account/A/Realm/Char/AddOns.txt'
                listing.parent.mkdir(parents=True)
                listing.write_text('ForeverFlip_Shared: enabled\nForeverFlip_Official: disabled\n', encoding='utf-8')
            count = helper.download_shared(game, 'o/r', [])
            data = (game / 'Interface/AddOns/ForeverFlip_Shared/Data.lua').read_text(encoding='utf-8')
        return count, [at for at in (old, new) if f'|{ffscan.enc36(at)}|' in data]

    def test_scans_the_site_pack_already_covers_are_not_written(self):
        # The pack's loader drops them before the addon reads them (ffscan.PRICE_REPLACE).
        self.assertEqual(self.shared_after(1_700_000_000), (2, [1_700_010_000]))
        self.assertEqual(self.shared_after(1_700_010_000 - 3600), (2, []))

    def test_without_a_working_site_pack_every_scan_is_written(self):
        self.assertEqual(self.shared_after(None), (2, [1_700_000_000, 1_700_010_000]))
        self.assertEqual(self.shared_after(1_700_010_000, disabled=True), (2, [1_700_000_000, 1_700_010_000]))


class RenamedRepositoryTests(unittest.TestCase):
    def redirected(self, location):
        calls = []

        def urlopen(req, timeout=None):
            calls.append((req.get_method(), req.full_url, req.get_header('Authorization')))
            if len(calls) == 1:
                raise urllib.error.HTTPError(req.full_url, 307, 'Temporary Redirect', {'Location': location}, None)
            return contextlib.closing(io.BytesIO(b'{"number": 7}'))
        with patch.object(helper.urllib.request, 'urlopen', urlopen):
            return calls, helper.GitHub('old/repo', 'tok').create_issue('t', 'b')

    def test_an_upload_follows_the_rename(self):
        calls, issue = self.redirected(helper.API + '/repositories/1/issues')
        self.assertEqual(issue['number'], 7)
        self.assertEqual(calls[1], ('POST', helper.API + '/repositories/1/issues', 'Bearer tok'))

    def test_the_token_never_leaves_github(self):
        with self.assertRaises(urllib.error.HTTPError):
            self.redirected('https://example.com/issues')

    def test_a_redirect_does_not_take_the_token_along(self):
        # GitHub answers a release file with a redirect to its storage host.
        def urlopen(req, timeout=None):
            follow = urllib.request.HTTPRedirectHandler().redirect_request(
                req, None, 302, 'Found', {}, 'https://release-assets.example/x')
            sent.append((req.get_header('Authorization'), follow.get_header('Authorization')))
            return contextlib.closing(io.BytesIO(b'{}'))
        sent = []
        with patch.object(urllib.request, 'urlopen', urlopen):
            aggregate.Hub('o/r', 'tok').asset_bytes({'url': 'https://api.github.com/a'})
            helper.GitHub('o/r', 'tok').request('GET', '/user')
            helper.addon_update._request_releases('o/r', 'agent', 'tok')
            helper.github_login.whoami('tok')
        self.assertEqual(sent, [('Bearer tok', None)] * 4)


class StatusTests(unittest.TestCase):
    def test_report_pairs_sources_by_house_without_inventing_missing_data(self):
        home, neutral, other = 'EU Normal-Alliance', 'EU Normal-Neutral', 'US PvP-Horde'
        at = 1_700_000_000
        stamp = helper._when(at)
        state = {'exchange': {'scopes': {home: {'scans': 2, 'own': 2}, other: {'scans': 0}},
                              'shared_at': at},
                 'results': {'a': {'outcome': 'refused', 'at': int(time.time())},
                             'b': {'outcome': 'refused', 'at': int(time.time()) - 8 * 86400},
                             'c': {'outcome': 'refused', 'at': int(time.time()),
                                   'answer': 'Refused: this scan was uploaded already.'}},
                 'site': {'ok_at': at, 'read_only': True, 'price_times': {neutral: at, home: at},
                          'price_counts': {home: 29057, neutral: 1, other: 42}}}
        before = copy.deepcopy(state)
        report = helper.community_report(state)
        self.assertEqual(list(report['markets']), [home, neutral, other])
        self.assertEqual(report['markets'][home], {'name': 'EU Normal (Alliance)', 'prices': 29057,
                                                   'price_time': stamp, 'scans': 'only your own scans so far'})
        self.assertEqual(report['markets'][neutral], {'name': 'EU Normal (Neutral)', 'prices': 1,
                                                      'price_time': stamp, 'scans': ''})
        self.assertEqual(report['markets'][other], {'name': 'US PvP (Horde)', 'prices': None,
                                                    'price_time': '', 'scans': 'nothing published yet'})
        self.assertEqual(report['uploads'], [f'sent {stamp}', '1 refused'])
        self.assertEqual(report['website'], f'prices and plans downloaded {stamp}')
        self.assertEqual(helper.community_status(state), [
            'EU Normal (Alliance): only your own scans so far', 'US PvP (Horde): nothing published yet',
            f'Your scans: sent {stamp}, 1 refused', f'Site: prices and plans downloaded {stamp}',
            f'Site · {home}: {stamp} · 29,057 prices', f'Site · {neutral}: {stamp} · 1 price'])
        self.assertEqual(state, before)

    def test_source_errors_and_access_notices_stay_with_their_own_source(self):
        at, scope = 1_700_000_000, 'EU PvP-Neutral'
        stamp = helper._when(at)
        state = {'exchange': {'error': 'GitHub offline', 'error_at': at, 'scopes': {scope: {'scans': 3}}},
                 'site': {'error': 'Site offline', 'error_at': at, 'price_times': {scope: at},
                          'price_counts': {scope: 1200}, 'pack_locked': True}}
        report = helper.community_report(state)
        self.assertEqual(report['github_error'], f'Error {stamp} · GitHub offline')
        self.assertEqual(report['website'], f'error {stamp} · Site offline')
        self.assertEqual(report['website_notice'], 'unavailable on this account')
        self.assertEqual(report['markets'][scope], {'name': 'EU PvP (Neutral)', 'prices': None,
                                                    'price_time': '', 'scans': '3 scans'})
        state['exchange']['ok_at'] = at + 1
        state['site'].update(ok_at=at + 1, price_check=at, pack_locked=False, price_times={})
        report = helper.community_report(state)
        self.assertNotIn('github_error', report)
        self.assertIn('journal exchanged', report['website'])
        self.assertEqual(report['website_notice'], 'no detected character market or published snapshot')

    def test_zero_download_keeps_a_reason_for_sync_diagnostics(self):
        state = {'exchange': {'download_notice': '0 scans ready — prices older than 7 days'}}
        report = helper.community_report(state)
        self.assertEqual(report['github_notice'], '0 scans ready — prices older than 7 days')
        self.assertNotIn('github_error', report)
        self.assertIn('0 scans ready', helper.community_status(state)[0])

    def test_zero_download_says_when_the_players_upload_was_refused(self):
        state = {'results': {
            'EU PvP-Horde@1': {'outcome': 'published', 'at': 10, 'answer': 'Published in the community prices now.'},
            'EU PvP-Horde@2': {'outcome': 'refused', 'at': 20,
                               'answer': '❌ The scan was refused: GitHub accounts younger than 7 days cannot upload yet.'},
        }}
        report = {'EU PvP-Horde': {'scans': 0, 'reason': 'no scan of it is published yet'}}
        reasons = helper.zero_reasons(report, state)
        self.assertEqual(reasons[-1], 'your last upload was refused '
                                      '(GitHub accounts younger than 7 days cannot upload yet)')
        self.assertEqual(len(reasons), 2)
        state['results']['EU PvP-Horde@3'] = {'outcome': 'published', 'at': 30, 'answer': 'ok'}
        self.assertEqual(helper.zero_reasons({}, state), [])

    def test_price_snapshot_without_a_valid_count_still_shows_its_time(self):
        scope, at = 'US Hardcore-Horde', 1_700_000_000
        for count in (None, 0, -1, True, 1.5, '20'):
            with self.subTest(count=count):
                site = {'price_times': {scope: at}, 'price_counts': {scope: count}}
                row = helper.community_report({'site': site})['markets'][scope]
                self.assertIsNone(row['prices'])
                self.assertEqual(row['price_time'], helper._when(at))
                self.assertEqual(row['scans'], '')

    def test_run_once_records_the_exchange_and_its_error(self):
        state = {}
        with patch.object(helper, 'download_shared', side_effect=urllib.error.URLError('offline')), \
                patch.object(helper, 'log'):
            with self.assertRaises(helper.SyncError):
                helper.run_once(pathlib.Path('game'), 'o/r', state, None, False)
        self.assertIn('Community download', state['exchange']['error'])
        self.assertNotIn('ok_at', state['exchange'])
        lines = helper.community_status(state)
        self.assertTrue(lines[0].startswith('Error '))
        self.assertIn('Community download', lines[0])

        def fill(game, repo, uploaded, report):
            report['Realm-Horde'] = {'scans': 0, 'own': 0, 'latest': None}
            return 0
        with patch.object(helper, 'download_shared', side_effect=fill), patch.object(helper, 'log'):
            helper.run_once(pathlib.Path('game'), 'o/r', state, None, False)
        self.assertNotIn('error', state['exchange'])
        lines = helper.community_status(state)
        self.assertEqual(lines, ['Realm (Horde): nothing published yet'], 'an older error is not shown')

    def test_own_scans_and_waiting_shares_are_told_apart(self):
        now = int(time.time())
        state = {'exchange': {'ok_at': now, 'scopes': {
                    'A-Horde': {'scans': 2, 'own': 2, 'latest': now},
                    'B-Alliance': {'scans': 5, 'own': 1, 'latest': now}}},
                 'results': {'A-Horde@1': {'outcome': 'waiting', 'at': now - 3600},
                             'A-Horde@0': {'outcome': 'waiting', 'at': now - 3 * 86400},  # settled since
                             'A-Horde@2': {'outcome': 'refused', 'at': now}},
                 'pending': [{'issue': 9}]}
        text = '\n'.join(helper.community_status(state))
        self.assertIn('A (Horde): only your own scans so far', text)
        self.assertIn('B (Alliance): 5 scans, newest', text)
        self.assertIn('Your scans: 1 being checked, 1 awaiting a second player, 1 refused', text)

    def test_an_empty_state_says_so(self):
        self.assertEqual(helper.community_status({}), [])

    def test_a_house_without_a_realm_name_is_not_listed(self):
        state = {'exchange': {'scopes': {'?-Alliance': {'scans': 0}, 'R-Alliance': {
            'scans': 0, 'reason': 'the newest published scan is more than 7 days old'}}}}
        self.assertEqual(helper.community_status(state), ['R (Alliance): prices older than 7 days'])


if __name__ == '__main__':
    unittest.main()
