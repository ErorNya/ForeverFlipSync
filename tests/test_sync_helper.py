"""Helper setup, game discovery and transfer retry behavior; no real network requests."""

__import__('_setup')  # this repository and the addon's test helpers on the path
from http.client import IncompleteRead
import importlib
import pathlib
import tempfile
import unittest
import urllib.error
import json
import os
from unittest.mock import Mock, patch

import foreverflip_sync as helper
from test_sync import make_scan, market, lua_literal


class GameLocationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.location = importlib.import_module('game_location')

    def game(self, parent='Games/World of Warcraft'):
        game = self.root / parent / '_forever_'
        (game / 'Interface/AddOns/ForeverFlip').mkdir(parents=True)
        (game / 'Wow.exe').write_bytes(b'client fixture')
        return game.resolve()

    def test_parent_executable_and_addon_folder_resolve_to_same_client(self):
        game = self.game()
        for value in (game, game.parent, game / 'Wow.exe', game / 'Interface/AddOns/ForeverFlip'):
            with self.subTest(value=value):
                self.assertEqual(self.location.normalize_game(value), game)

    def client(self, game, name):
        other = game.parent / name
        (other / 'Interface/AddOns').mkdir(parents=True)
        (other / 'Wow.exe').write_bytes(b'other client fixture')
        return other.resolve()

    def test_retail_is_accepted_beside_forever(self):
        game = self.game()
        retail = self.client(game, '_retail_')
        self.assertEqual(self.location.normalize_game(retail), retail)
        self.assertEqual(self.location.normalize_game(retail / 'Wow.exe'), retail)
        # the installation folder still means Forever, and discovery lists both clients in it
        self.assertEqual(self.location.normalize_game(game.parent), game)
        self.assertEqual(self.location.discover_games([game.parent]), sorted([game, retail], key=lambda p: str(p).casefold()))

    def test_classic_and_test_clients_are_not_accepted_just_because_they_have_addons(self):
        game = self.game()
        for name in ('_classic_', '_classic_era_', '_ptr_', '_beta_'):
            with self.subTest(name=name):
                self.assertIsNone(self.location.normalize_game(self.client(game, name)))

    def test_shared_build_info_names_the_retail_client_by_its_own_row(self):
        game = self.game()
        retail = self.client(game, '_retail_')
        (game.parent / '.build.info').write_text(
            'Branch!STRING:0|Active!DEC:1|Version!STRING:0|Product!STRING:0\n'
            'eu|1|1.60.1.70938|wowf\neu|1|12.0.5.64000|wow\n', encoding='utf-8')
        info = helper.profiles.client_info(retail)
        self.assertEqual((info['product'], info['version'], info['region']), ('wow', '12.0.5.64000', 'eu'))
        self.assertEqual(helper.profiles.client_info(game)['product'], 'wowf')
        self.assertEqual(helper.client_line(retail), 'wow 12.0.5.64000 eu')
        self.assertEqual(helper.client_line(game), 'wowf 1.60.1.70938')
        self.assertEqual(helper.ffscan.market_of(helper.client_line(retail)), 'retail-eu')
        self.assertTrue(helper.community_market(game))
        self.assertTrue(helper.community_market(retail))

    def test_retail_takes_part_in_the_exchange_only_when_its_region_is_known(self):
        game = self.game()
        retail = self.client(game, '_retail_')
        build = retail / '.build.info'
        build.write_text('Active!DEC:1|Version!STRING:0|Product!STRING:0\n1|12.0.5|wow\n', encoding='utf-8')
        state = {}
        with patch.object(helper, 'upload_new_scans') as upload, patch.object(helper, 'download_shared') as download:
            self.assertIsNone(helper.run_once(retail, 'owner/repo', state, 'token', True))
        upload.assert_not_called()
        download.assert_not_called()
        self.assertTrue(state['other_game'])
        build.write_text('Branch!STRING:0|Active!DEC:1|Version!STRING:0|Product!STRING:0\n'
                         'us|1|12.0.5|wow\n', encoding='utf-8')
        with patch.object(helper, 'upload_new_scans', return_value=[]) as upload, \
                patch.object(helper, 'download_shared', return_value=True) as download:
            helper.run_once(retail, 'owner/repo', {}, 'token', True)
        upload.assert_called()
        download.assert_called()

    def test_nonstandard_client_name_requires_forever_product_metadata(self):
        game = self.root / 'My client'
        (game / 'Interface/AddOns').mkdir(parents=True)
        (game / 'Wow.exe').touch()
        self.assertIsNone(self.location.normalize_game(game))
        (game / '.build.info').write_text('Active!DEC:1|Product!STRING:0\n1|wowf\n', encoding='utf-8')
        self.assertEqual(self.location.normalize_game(game), game.resolve())

    def test_renamed_client_can_use_its_parent_installation_metadata(self):
        game = self.root/'Installation'/'Custom client'
        (game/'Interface/AddOns').mkdir(parents=True)
        (game/'Wow.exe').touch()
        (game.parent/'.build.info').write_text('Active!DEC:1|Product!STRING:0\n1|wowf\n', encoding='utf-8')
        self.assertEqual(self.location.normalize_game(game), game.resolve())

    def test_discovery_deduplicates_parent_and_client_paths(self):
        game = self.game()
        self.assertEqual(self.location.discover_games([game.parent, game, game/'Wow.exe']), [game])

    def test_invalid_explicit_path_never_falls_back_to_another_game(self):
        game = self.game()
        with patch.object(self.location, 'discover_games', return_value=[game]):
            with self.assertRaises(self.location.GameNotFound):
                self.location.locate_game(str(self.root/'Missing'))

    def test_nested_installs_are_found_without_offering_a_different_flavor(self):
        forever = self.game('Games/World of Warcraft - Forever/World of Warcraft')
        retail = self.client(forever, '_retail_')
        other = self.game('Games/WoW Forever/World of Warcraft')
        self.game('Games/World of Warcraft - Backup/World of Warcraft')
        games = self.location.discover_games(self.location.nested_locations(self.root / 'Games'))
        self.assertCountEqual(games, (forever, retail, other))
        with patch.object(self.location, 'discover_games', return_value=games):
            moved = self.location.moved_candidates(self.root / 'Old' / '_forever_')
            self.assertCountEqual(moved, (forever, other))
            self.assertFalse(self.location.moved_candidates(self.root / '_classic_'))
            self.assertFalse(self.location.moved_candidates(self.root / 'Custom'))

    def test_multiple_games_require_a_choice(self):
        games = [self.game('One'), self.game('Two')]
        with patch.object(self.location, 'discover_games', return_value=games):
            with self.assertRaises(self.location.AmbiguousGame) as error:
                self.location.locate_game()
        self.assertEqual(error.exception.candidates, games)


class UploadRetryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.game = pathlib.Path(self.tmp.name)
        self.saved = self.game/'ForeverFlip.lua'
        self.saved.write_text('SavedVariables fixture', encoding='utf-8')
        self.scan = make_scan(int(helper.time.time()), market())
        self.hub = Mock()
        self.hub.create_gist.return_value = {'id': 'gist-id'}
        self.hub.create_issue.return_value = {'number': 42}
        self.hub.find_issue.return_value = None
        self.state = {}

    def upload(self):
        with patch.object(helper, 'saved_variable_files', return_value=[self.saved]), \
             patch.object(helper.ffscan, 'scans_from_saved_variables', return_value=[self.scan]), \
             patch.object(helper, 'log'):
            helper.upload_new_scans(self.game, self.hub, self.state)

    def test_failed_issue_does_not_acknowledge_scan_and_can_retry(self):
        self.hub.create_issue.side_effect = urllib.error.HTTPError('url', 503, 'unavailable', {}, None)
        with self.assertRaises(urllib.error.HTTPError):
            self.upload()
        self.assertEqual(self.state.get('uploaded', []), [])
        self.hub.create_issue.side_effect = None
        self.upload()
        self.assertEqual(self.state['uploaded'], [f'{self.scan.scope}@{self.scan.at}'])
        self.assertEqual(len(self.state['pending']), 1)

    def test_invalid_scan_is_rejected_without_uploaded_acknowledgement(self):
        with patch.object(helper.ffscan, 'check', return_value='bad seal'):
            self.upload()
        self.assertEqual(self.state.get('uploaded', []), [])
        self.hub.create_gist.assert_not_called()

    def test_successful_upload_is_not_sent_again(self):
        self.upload(); self.upload()
        self.assertEqual(self.hub.create_issue.call_count, 1)

    def test_duplicate_saved_scans_are_uploaded_only_once_in_one_pass(self):
        scan = {'scope': self.scan.scope, 'at': self.scan.at, 'realm': self.scan.realm,
                'faction': self.scan.faction, 'addon': self.scan.addon, 'count': len(self.scan.rows),
                'seal': self.scan.seal, 'rows': helper.ffscan.rows_text(self.scan)}
        text = 'ForeverFlipRaw = ' + lua_literal({'scans': [scan]})
        second = self.game/'SecondAccount.lua'
        for path in (self.saved, second):
            path.write_text(text, encoding='utf-8')
        with patch.object(helper, 'log'):
            helper.upload_new_scans(self.game, self.hub, self.state, paths=[self.saved, second])
        self.assertEqual(len(self.state['pending']), 1)

    def test_truncated_saved_file_is_skipped(self):
        self.saved.write_text('ForeverFlipRaw = {', encoding='utf-8')
        with patch.object(helper, 'log'):
            scans = list(helper.shareable_scans(self.game, self.state, paths=[self.saved]))
        self.assertEqual(scans, [])


class ParserWorkTests(unittest.TestCase):
    def test_truncated_tables_and_strings_raise_lua_error(self):
        for text in ('A = {', 'A = { x=1,', 'A = {[1', 'A = {[1]', 'A = "abc' + chr(92)):
            with self.subTest(text=text), self.assertRaises(helper.ffscan.LuaError):
                helper.ffscan.lua_assignments(text)

    def test_invalid_table_keys_raise_lua_error(self):
        for text in ('A = {[{}] = 1}', 'A = {[nil] = 1}'):
            with self.subTest(text=text), self.assertRaises(helper.ffscan.LuaError):
                helper.ffscan.lua_assignments(text)

    def test_reader_does_not_copy_the_remaining_file_for_every_table_key(self):
        class Text(str):
            copied = 0

            def __getitem__(self, key):
                value = super().__getitem__(key)
                if isinstance(key, slice) and key.stop is None:
                    self.copied += len(value)
                return value

        text = Text('Data = {' + ','.join(f'["item{i}"] = {i}' for i in range(1000)) + '}')
        data = helper.ffscan.lua_assignments(text)
        self.assertEqual(data['Data']['item999'], 999)
        self.assertLess(text.copied, len(text)*3, 'parsing keys made quadratic suffix copies')


class SyncSessionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.game = pathlib.Path(self.tmp.name)
        self.saved = self.game/'WTF/Account/test/SavedVariables/ForeverFlip.lua'
        self.saved.parent.mkdir(parents=True)
        self.saved.write_text('first save', encoding='utf-8')
        self.state_path = self.game/'state.json'
        local = patch.object(helper, 'config_dir', return_value=self.game)
        local.start()
        self.addCleanup(local.stop)

    def session(self):
        return helper.SyncSession(self.game, 'owner/repo', {}, self.state_path, None, False)

    def test_failed_sync_is_retried_and_persists_successful_partial_progress(self):
        session = self.session()

        def partial(*args, **kwargs):
            session.state['uploaded'] = ['scope@42']
            raise urllib.error.URLError('offline')

        with patch.object(helper, 'run_once', side_effect=partial):
            with self.assertRaises(urllib.error.URLError):
                session.sync()
        self.assertEqual(json.loads(self.state_path.read_text())['uploaded'], ['scope@42'])
        self.assertTrue(session.due(now=session.retry_at+1), 'failed file changes are not acknowledged')

    def test_github_failure_does_not_block_the_linked_site_or_acknowledge_unsent_scans(self):
        session = self.session()
        with patch.object(helper, 'run_once', side_effect=helper.SyncError('offline')), \
                patch.object(session, 'site_pass') as site:
            with self.assertRaises(helper.SyncError):
                session.sync()
            site.assert_called_once_with()
        self.assertTrue(session.due(now=session.retry_at + 1))

    def test_download_only_overrides_a_stale_community_upload_preference(self):
        session = helper.SyncSession(self.game, 'owner/repo', {}, self.state_path, 'token', True, download_only=True)
        with patch.object(helper, 'find_token') as token, patch.object(session, 'site_pass'), \
                patch.object(helper, 'run_once', return_value=0) as community:
            session.refresh_credentials({}, force=True)
            session.sync(force=True)
        token.assert_not_called()
        self.assertEqual(community.call_args.args[3:5], (None, False))

    def test_download_only_reads_site_prices_without_forwarding_saved_files(self):
        with patch.object(helper, 'config_dir', return_value=self.game), \
                patch.object(helper, 'find_game', return_value=self.game), \
                patch.object(helper, 'my_scopes', return_value={'EU Normal-Alliance'}), \
                patch.object(helper.site_link, 'load_token', return_value='test-token'), \
                patch.object(helper.site_link, 'exchange', return_value={'sent': 0, 'official': False}) as exchange, \
                patch.object(helper, 'run_once', return_value=0):
            self.assertEqual(helper.main(['--once', '--download-only']), 0)
            self.assertEqual(exchange.call_args.args[5], {'EU Normal-Alliance'})
            self.assertEqual(exchange.call_args.args[6], [])

    def test_once_fails_for_a_linked_site_outage_but_not_for_an_empty_or_unlinked_install(self):
        args = ['--once', '--download-only']
        with patch.object(helper, 'find_game', return_value=self.game), \
                patch.object(helper, 'log'), patch.object(helper, 'run_once', return_value=0), \
                patch.object(helper, 'my_scopes', return_value={'EU Normal-Alliance'}) as scopes, \
                patch.object(helper.site_link, 'load_token', return_value='test-token') as token, \
                patch.object(helper.site_link, '_call', side_effect=helper.site_link.LinkError('offline')) as call:
            self.assertEqual(helper.main(args), 1)
            self.assertIn('offline', json.loads(self.state_path.read_text())['site']['error'])
            token.return_value = None
            self.assertEqual(helper.main(args), 0, 'a previous error cannot fail an unlinked pass')
            token.return_value = 'test-token'
            scopes.return_value = set()
            self.assertEqual(helper.main(args), 0, 'an empty market list needs no site request')
            call.assert_called_once()

    def test_truncated_site_response_retries_without_reuploading_community_scans(self):
        session = self.session()
        with patch.object(helper, 'run_once', return_value=3) as community, patch.object(helper, 'log'), \
                patch.object(helper.site_link, 'load_token', return_value='test-token'), \
                patch.object(helper, 'my_scopes', return_value={'EU Normal-Alliance'}), \
                patch.object(helper.site_link, '_call', side_effect=[IncompleteRead(b'', 42), {'account':'abc'}]), \
                patch.object(helper.time, 'monotonic', return_value=100) as clock:
            with self.assertRaises(helper.SyncError):
                session.sync()
            self.assertTrue(session.state['site']['error'])
            self.assertFalse(session.due())
            clock.return_value += 60
            self.assertTrue(session.due())
            self.assertEqual(session.sync(), 3)
            self.assertEqual(community.call_args.kwargs['paths'], [])
            self.assertNotIn('error', session.state['site'])
            self.assertFalse(session.due())

    def test_truncated_community_download_keeps_the_site_available_and_retries(self):
        session = self.session()
        with patch.object(helper, 'community_market', return_value=True), patch.object(helper, 'check_addon'), \
                patch.object(helper, 'download_shared', side_effect=IncompleteRead(b'', 42)), \
                patch.object(session, 'site_pass') as site:
            with self.assertRaisesRegex(helper.SyncError, 'Community download'):
                session.sync()
        site.assert_called_once_with()
        self.assertTrue(session.due(now=session.retry_at + 1))

    def test_save_during_transfer_is_detected_on_the_next_pass(self):
        session = self.session()

        def changed(*args, **kwargs):
            self.saved.write_text('a newer save during transfer', encoding='utf-8')
            return 0

        with patch.object(helper, 'run_once', side_effect=changed):
            session.sync()
        self.assertTrue(session.due(), 'the new save has not been processed yet')

    def test_unchanged_successful_save_does_not_trigger_another_sync(self):
        session = self.session()
        with patch.object(helper, 'run_once', return_value=0) as sync:
            session.sync()
        self.assertFalse(session.due())
        self.assertEqual(sync.call_count, 1)

    def test_forever_roster_changes_refresh_prices_without_reuploading_unchanged_saves(self):
        game = self.game / '_forever_'
        account = game / 'WTF/Account/PrivateAccount'
        saved = account / 'SavedVariables/ForeverFlip.lua'
        saved.parent.mkdir(parents=True)
        saved.write_text('ForeverFlipData={chars={["EU Normal-First"]={homeScope="EU Normal-Alliance"},'
                         '["US PvP-Second"]={homeScope="US PvP-Horde"}}}')
        first, second = account / '93/First-Surname', account / '93/Second-Surname'
        first.mkdir(parents=True)
        session = helper.SyncSession(game, 'owner/repo', {}, self.state_path, 'token', True)
        eu = {'EU Normal-Alliance', 'EU Normal-Neutral'}
        us = {'US PvP-Horde', 'US PvP-Neutral'}
        markets = []
        with patch.object(helper, 'run_once', return_value=0) as community, \
                patch.object(session, 'site_pass', side_effect=lambda: markets.append(helper.my_scopes(game))):
            session.sync()
            self.assertEqual(community.call_args.kwargs['paths'], [saved])
            self.assertEqual(markets[-1], eu)
            (first / 'config-cache.wtf').touch()
            with patch.object(pathlib.Path, 'open', side_effect=AssertionError('idle poll read a save')):
                self.assertFalse(session.due())
                second.mkdir()
                self.assertTrue(session.due())
            session.sync()
            self.assertEqual(community.call_args.kwargs['paths'], [])
            self.assertTrue(community.call_args.kwargs['download'])
            self.assertEqual(markets[-1], eu | us)
            second.rmdir()
            self.assertTrue(session.due())
            session.sync()
            self.assertEqual(markets[-1], eu)
            self.assertEqual(community.call_args.kwargs['paths'], [])
            self.assertFalse(session.due())
            saved.unlink()
            self.assertTrue(session.due())
            session.sync()
            # No save left, but character folders: the houses found before still get prices.
            self.assertEqual(markets, [eu, eu | us, eu, eu])
            self.assertTrue(community.call_args.kwargs['download'])
            self.assertFalse(session.due())
        self.assertEqual(json.loads(self.state_path.read_text()), {})

    def test_upload_failure_still_allows_community_prices_to_download(self):
        with patch.object(helper, 'follow_uploads'), \
             patch.object(helper, 'upload_new_scans', side_effect=urllib.error.URLError('offline')), \
             patch.object(helper, 'download_shared', return_value=3) as download, \
             patch.object(helper, 'log'):
            with self.assertRaises(helper.SyncError):
                helper.run_once(self.game, 'owner/repo', {}, 'fake-token', True)
        download.assert_called_once()

    def test_signing_in_refreshes_credentials_and_makes_existing_files_eligible(self):
        session = self.session()
        session.upload = True
        session.last_seen = session.fingerprint()
        session.state['warned'] = True
        with patch.object(helper, 'find_token', return_value='new-test-credential'):
            session.refresh_credentials({}, force=True)
        self.assertEqual(session.token, 'new-test-credential')
        self.assertEqual(session.last_seen, {})
        self.assertNotIn('warned', session.state)

    def test_a_refused_sign_in_is_not_used_again_until_the_player_signs_in(self):
        session = self.session()
        session.upload, session.token = True, 'revoked'
        ended = urllib.error.HTTPError('u', 401, 'Unauthorized', {}, None)
        with patch.object(helper, 'follow_uploads', side_effect=ended) as uploads, patch.object(helper, 'log'), \
                patch.object(helper, 'download_shared', return_value=3) as download, \
                patch.object(helper, 'find_token', return_value='revoked') as token:
            with self.assertRaises(helper.SyncError) as caught:
                session.sync()
            self.assertTrue(caught.exception.signed_out)
            self.assertIn('Sign in to GitHub again', str(caught.exception))
            session.refresh_credentials({})
            session.sync(force=True)
            self.assertEqual((uploads.call_count, download.call_count), (1, 2), 'downloads go on without it')
            token.return_value = 'new'
            session.refresh_credentials({})
        self.assertEqual(session.token, 'new')

    def test_the_site_is_left_alone_for_as_long_as_it_asked(self):
        session, clock = self.session(), [1000.0]
        busy = helper.site_link.Busy('busy')
        busy.retry_after = 1800
        with patch.object(helper.time, 'monotonic', side_effect=lambda: clock[0]), patch.object(helper, 'log'), \
                patch.object(helper.edition, 'FULL', True), patch.object(helper, 'my_scopes', return_value=set()), \
                patch.object(helper.site_link, 'load_token', return_value='t'), \
                patch.object(helper.site_link, 'exchange', side_effect=busy) as site, \
                patch.object(helper, 'run_once', side_effect=helper.SyncError('offline')) as community:
            for _ in range(5):
                with self.assertRaises(helper.SyncError):
                    session.sync()
                clock[0] = session.retry_at
            self.assertEqual(site.call_count, 1, 'GitHub is asked again, the site is not')
            community.side_effect = None
            session.sync()
            self.assertEqual((site.call_count, session.next_download), (1, 2800))
            clock[0] = 2801
            with self.assertRaises(helper.SyncError):
                session.sync()
            self.assertEqual(site.call_count, 2)
            with self.assertRaises(helper.SyncError):
                session.sync(force=True)
            self.assertEqual(site.call_count, 3, 'Sync now asks at once')

    def test_console_once_respects_saved_sharing_off(self):
        (self.game/'config.json').write_text('{"upload":false}', encoding='utf-8')
        with patch.object(helper, 'config_dir', return_value=self.game), \
             patch.object(helper, 'find_game', return_value=self.game), \
             patch.object(helper, 'find_token') as token, \
             patch.object(helper, 'SyncSession') as session, patch.object(helper, 'log'):
            self.assertEqual(helper.main(['--once']), 0)
        self.assertFalse(session.call_args.args[5], "upload stays off")
        token.assert_not_called()



class DescribeFailureTests(unittest.TestCase):
    def test_missing_file_is_named(self):
        import errno
        error = FileNotFoundError(errno.ENOENT, 'No such file or directory', r'C:\x\policy.pem')
        self.assertEqual(helper.describe(error), r'No such file or directory: C:\x\policy.pem')

    def test_network_and_http_failures_read_plainly(self):
        self.assertIn('no connection to GitHub', helper.describe(urllib.error.URLError('timed out')))
        http = urllib.error.HTTPError('u', 404, 'Not Found', {}, None)
        self.assertEqual(helper.describe(http), 'GitHub answered 404 Not Found')
        self.assertEqual(helper.describe(ValueError()), 'ValueError')

    def test_download_failure_names_the_missing_file(self):
        import errno
        missing = FileNotFoundError(errno.ENOENT, 'No such file or directory', 'policy.pem')
        with patch.object(helper, 'download_shared', side_effect=missing):
            with self.assertRaises(helper.SyncError) as caught:
                helper.run_once(pathlib.Path('.'), 'o/r', {}, None, False)
        self.assertIn('policy.pem', str(caught.exception))



if __name__ == '__main__':
    unittest.main()


class SavedFileReadingTests(unittest.TestCase):
    def saved(self, tmp, text):
        path = pathlib.Path(tmp) / 'WTF' / 'Account' / 'A' / 'SavedVariables' / 'ForeverFlip.lua'
        path.parent.mkdir(parents=True)
        path.write_text(text, encoding='utf-8')
        return path

    def test_retail_houses_are_among_the_players_houses(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.saved(tmp, 'ForeverFlipData = {\n["markets"] = {\n["Silvermoon-Server"] = {\n},\n'
                                   '["Realm-Horde"] = {\n},\n["Not-A-House"] = {\n},\n},\n}\n')
            self.assertEqual(helper.my_scopes(pathlib.Path(tmp)), {'Silvermoon-Server', 'Realm-Horde'})
            # read again when the file changes
            path.write_text('ForeverFlipData = {["Мураш-Alliance"] = {}}\n', encoding='utf-8')
            os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 10 ** 9))
            self.assertEqual(helper.my_scopes(pathlib.Path(tmp)), {'Мураш-Alliance'})

    def test_only_the_raw_scans_part_of_the_file_is_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.saved(tmp, 'ForeverFlipData = {"ForeverFlipRaw = 1"}\nForeverFlipRaw = {\n}\n')
            self.assertEqual(helper.raw_section(path), 'ForeverFlipRaw = {\n}\n')
            path.write_text('ForeverFlipRaw = {}\n', encoding='utf-8')
            self.assertEqual(helper.raw_section(path), 'ForeverFlipRaw = {}\n')
            path.write_text('ForeverFlipData = {}\n', encoding='utf-8')
            self.assertEqual(helper.raw_section(path), '')
