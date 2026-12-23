"""The aggregator keeps going without an archive file, the upload replies say what happened,
gists are deleted in the end, and one copy of Sync runs at a time."""

__import__('_setup')  # this repository and the addon's test helpers on the path
import argparse
import http.client
import json
import pathlib
import time
import unittest
import urllib.error
from unittest.mock import patch

import aggregate
import foreverflip_sync as helper
from test_sync import FakeHub, make_scan, market


class ConsoleUpdateTests(unittest.TestCase):
    def test_a_failed_addon_check_is_repeated_after_five_minutes(self):
        now, checks = [0.0], []

        class Stop(Exception):
            pass

        def check(game, config):
            checks.append(now[0])
            if len(checks) == 1:
                raise urllib.error.URLError('offline')
            if len(checks) == 3:
                raise Stop

        def sleep(_seconds):
            now[0] += 60
        args = helper.arguments(['--console', '--download-only'])
        with patch.object(helper, 'addon_pass', check), patch.object(helper, 'find_game', return_value=pathlib.Path('g')), \
                patch.object(helper, 'load_json', return_value={}), patch.object(helper, 'save_json'), \
                patch.object(helper.profiles, 'state_path', return_value=pathlib.Path('state.json')), \
                patch.object(helper.SyncSession, 'due', return_value=False), \
                patch.object(helper.time, 'monotonic', lambda: now[0]), patch.object(helper.time, 'sleep', sleep), \
                self.assertRaises(Stop):
            helper._main(args)
        self.assertEqual(checks, [0, 300, 300 + helper.UPDATE_EVERY])


class AggregatorTests(unittest.TestCase):
    def setUp(self):
        from _setup import temporary_data_folder
        self.tmp, self.data, self.now = temporary_data_folder()

    def tearDown(self):
        self.tmp.cleanup()

    def registry(self):
        return {e['issue']: e for e in aggregate.load_registry(self.data)}

    def test_a_missing_archive_file_does_not_stop_the_run(self):
        hub = FakeHub()
        hub.add_upload(make_scan(self.now - 3000, market()), 'Alice', 1)
        aggregate.process(hub, self.data, self.now)
        hub.archive.clear()  # Alice's file is gone from the archive
        hub.add_upload(make_scan(self.now - 60, market([(3, 5, 333)])[1:]), 'Bob', 2)
        report = aggregate.process(hub, self.data, self.now)
        result = self.registry()
        self.assertIn(2, result, 'the new upload is registered')
        self.assertTrue(hub.closed[2])
        self.assertTrue(any('cannot read' in line for line in report), report)
        self.assertEqual(result[1]['status'], 'pending', 'left for a later run, not refused')

    def test_a_refused_upload_is_not_taken_for_an_archived_one(self):
        hub = aggregate.Hub('Owner/Data', 'token')
        refused = urllib.error.HTTPError('u', 422, 'Validation Failed', {}, None)
        release = {'id': 1, 'upload_url': 'https://uploads/x{?name}'}
        with patch.object(hub, 'call', side_effect=refused), patch.object(hub, 'assets', return_value=[]):
            with self.assertRaises(urllib.error.HTTPError):
                hub.upload(release, 'scan.ffr.gz', b'data')
        with patch.object(hub, 'call', side_effect=refused), \
                patch.object(hub, 'assets', return_value=[{'name': 'scan.ffr.gz'}]):
            hub.upload(release, 'scan.ffr.gz', b'data')  # archived already

    def test_an_upload_that_broke_off_is_deleted_and_sent_again(self):
        hub = aggregate.Hub('Owner/Data', 'token')
        release, sent = {'id': 1, 'upload_url': 'https://uploads/x{?name}'}, []

        def call(method, path, *_):
            sent.append((method, path))
            if len(sent) == 1:
                raise urllib.error.HTTPError('u', 422, 'Validation Failed', {}, None)
            return b''
        with patch.object(hub, 'call', side_effect=call), \
                patch.object(hub, 'assets', return_value=[{'id': 9, 'name': 'scan.ffr.gz', 'state': 'starter'}]):
            hub.upload(release, 'scan.ffr.gz', b'data')
        self.assertEqual([method for method, _ in sent], ['POST', 'DELETE', 'POST'])
        self.assertTrue(sent[1][1].endswith('/releases/assets/9'), sent)

    def test_uploads_are_found_behind_a_hundred_other_issues(self):
        hub = aggregate.Hub('Owner/Data', 'token')
        issues = [{'number': n, 'title': 'A question'} for n in range(100)] + [{'number': 100, 'title': 'Scan upload: x'}]

        def page(_method, path):
            number = int(path.rsplit('&page=', 1)[1])
            return issues[100 * (number - 1):100 * number]
        with patch.object(hub, 'json', side_effect=page):
            self.assertEqual([i['number'] for i in hub.scan_issues()], [100])

    def test_a_failure_of_github_never_ends_the_run_or_refuses_the_scan(self):
        failures = {'timeout': TimeoutError('timed out'), 'cut off': http.client.IncompleteRead(b'{'),
                    'not JSON': json.JSONDecodeError('Expecting value', '', 0)}
        for name, failure in failures.items():
            with self.subTest(name):
                self.tmp.cleanup()
                self.setUp()
                hub = FakeHub()
                hub.add_upload(make_scan(self.now - 3000, market()), 'Alice', 1)
                hub.add_upload(make_scan(self.now - 60, market([(3, 5, 333)])[1:]), 'Bob', 2)
                good, broken = hub.gist, hub.issues[1]['body'].rsplit('gist: ', 1)[1].strip()

                def gist(ident):
                    if ident == broken:
                        raise failure
                    return good(ident)
                hub.gist = gist
                report = aggregate.process(hub, self.data, self.now)
                self.assertEqual(list(self.registry()), [1], 'the scan before it is saved')
                self.assertNotIn(2, hub.closed)
                self.assertTrue(any('#2 postponed' in line for line in report), report)

    def test_a_refusal_github_does_not_take_waits_for_the_next_run(self):
        hub = FakeHub()
        hub.add_upload(make_scan(self.now - 9 * 86400, market()), 'Bob', 1)  # too old
        hub.add_upload(make_scan(self.now - 60, market()), 'Alice', 2)
        limit = urllib.error.HTTPError('u', 403, 'secondary rate limit', {}, None)
        real = hub.comment

        def comment(number, text):
            if number == 1:
                raise limit
            real(number, text)
        hub.comment = comment
        report = aggregate.process(hub, self.data, self.now)
        self.assertEqual(list(self.registry()), [2])
        self.assertNotIn(1, hub.closed)
        self.assertTrue(any('#1 refusal pending' in line for line in report), report)

    def test_a_scan_confirmed_at_once_is_said_to_be_published(self):
        from _setup import known_uploader
        known_uploader(self.data, 'Alice', self.now)
        hub = FakeHub()
        hub.add_upload(make_scan(self.now - 3000, market()), 'Alice', 1)
        hub.add_upload(make_scan(self.now - 60, market([(3, 5, 333)])[1:]), 'Bob', 2)
        aggregate.process(hub, self.data, self.now)
        self.assertEqual(self.registry()[2]['status'], 'confirmed')
        self.assertEqual(helper.upload_outcome(hub.comments[2]), 'published', hub.comments[2])
        self.assertEqual(helper.upload_outcome('Archived. Current status: confirmed.'), 'published')
        self.assertEqual(helper.upload_outcome(aggregate.STATUS_TEXT['pending']), 'waiting')
        self.assertEqual(helper.upload_outcome(aggregate.STATUS_TEXT['disputed']), 'refused')
        self.assertEqual(helper.upload_outcome(aggregate.STATUS_TEXT['unconfirmed']), 'refused')

    def test_a_trusted_copy_of_a_published_scan_is_not_said_to_be_published(self):
        hub = FakeHub()
        hub.add_upload(make_scan(self.now - 60, market()), 'Owner', 1)
        aggregate.process(hub, self.data, self.now)
        (self.data / 'registry' / 'uploaders.json').write_text('{"trusted": ["Owner", "Other"], "banned": []}')
        hub.add_upload(make_scan(self.now - 30, market([(9, 5, 999)])), 'Other', 2)
        aggregate.process(hub, self.data, self.now)
        self.assertEqual(hub.comments[2].split('auctions. ')[1], aggregate.NOT_ADDED)
        self.assertEqual(helper.upload_outcome(hub.comments[2]), 'published')

    def test_junk_issues_of_one_account_are_refused_without_requests(self):
        hub = FakeHub()
        for number in range(1, aggregate.MAX_PER_DAY + 3):
            hub.add_upload(make_scan(self.now - 60, market()), 'Spammy', number)
        asked = []
        gist = hub.gist
        hub.gist = lambda gist_id: asked.append(gist_id) or gist(gist_id)
        aggregate.process(hub, self.data, self.now)
        self.assertEqual(len(asked), aggregate.MAX_PER_DAY)
        self.assertIn('upload issues at once', hub.comments[aggregate.MAX_PER_DAY + 1])

    def test_gist_token_is_used_when_given(self):
        hub = aggregate.Hub('Owner/Data', 'workflow')
        seen = []

        def call(self, method, url, data=None, content_type=None, accept=None, auth=True):
            seen.append((self.token, auth))
            return {}
        with patch.object(aggregate.Hub, 'call', call):
            with patch.dict(aggregate.os.environ, {'GIST_TOKEN': 'reader'}):
                hub.gist('abc')
            with patch.dict(aggregate.os.environ, {}, clear=True):
                hub.gist('abc')
        self.assertEqual(seen, [('reader', True), ('workflow', False)])

    def test_checked_at_is_renewed_on_quiet_runs(self):
        shared = self.data / 'shared'
        shared.mkdir()
        first = aggregate.write_status(shared, [], self.now, {})
        self.assertEqual(aggregate.write_status(shared, [], self.now + 1800, {})['checked_at'], first['checked_at'])
        later = self.now + aggregate.CHECKED_EVERY + 1
        self.assertEqual(aggregate.write_status(shared, [], later, {})['checked_at'], later)


class GistTests(unittest.TestCase):
    class Hub:
        def __init__(self, fail=0):
            self.fail, self.deleted = fail, []

        def issue(self, number):
            return {'state': 'closed'}

        def last_comment(self, number):
            return aggregate.STATUS_TEXT['trusted']

        def delete_gist(self, gist_id):
            if self.fail:
                self.fail -= 1
                raise urllib.error.URLError('offline')
            self.deleted.append(gist_id)

    def test_a_failed_gist_deletion_is_tried_again(self):
        state = {'pending': [{'issue': 1, 'gist': 'g1', 'scan': 'A-Horde@1'}]}
        with patch.object(helper, 'log'):
            helper.follow_uploads(self.Hub(fail=1), state)
            self.assertEqual(state['gists_to_delete'], ['g1'])
            hub = self.Hub()
            helper.follow_uploads(hub, state)
        self.assertEqual(hub.deleted, ['g1'])
        self.assertNotIn('gists_to_delete', state)

    def test_the_gist_goes_when_the_issue_answer_is_unusable(self):
        class Hub(self.Hub):
            def create_gist(self, description, files):
                return {'id': 'g2'}

            def create_issue(self, title, body):
                return {}  # no issue number

        scan = make_scan(int(time.time()) - 60, market())
        hub = Hub()
        with patch.object(helper, 'shareable_scans', return_value=[(scan, 'Realm-Alliance@1', 'now')]), \
                patch.object(helper, 'client_line', return_value=''):
            with self.assertRaises(KeyError):
                helper.upload_new_scans(pathlib.Path('game'), hub, {})
        self.assertEqual(hub.deleted, ['g2'])


class ConsoleTests(unittest.TestCase):
    def test_the_interval_is_at_least_five_seconds(self):
        self.assertEqual(helper.interval('60'), 60)
        for bad in ('0', '-1', 'soon'):
            with self.assertRaises(argparse.ArgumentTypeError):
                helper.interval(bad)

    def test_a_console_run_waits_for_no_second_copy(self):
        class Held:
            first = False

            def close(self):
                pass
        with patch.object(helper.single_instance, 'Instance', return_value=Held()), \
                patch.object(helper, '_main', side_effect=AssertionError('must not sync')), \
                patch.object(helper, 'log') as log:
            self.assertEqual(helper.main(['--once']), 1)
        self.assertIn('running already', log.call_args[0][0])

    def test_signing_in_needs_no_lock(self):
        with patch.object(helper.single_instance, 'Instance', side_effect=AssertionError('no lock')), \
                patch.object(helper, '_main', return_value=0):
            self.assertEqual(helper.main(['--login']), 0)


if __name__ == '__main__':
    unittest.main()
