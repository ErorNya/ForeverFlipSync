"""The helper must be usable from a frozen build without disabling HTTPS verification."""

__import__('_setup')  # this repository and the addon's test helpers on the path
import json
import pathlib
import re
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

import foreverflip_sync as helper
import ffscan
import site_link
from tools import build_sync_helper as build


class BuildOutputTests(unittest.TestCase):
    def test_release_check_requires_public_seven_day_build_without_site_account(self):
        def simulate(args, **kwargs):
            pathlib.Path(args[-1]).write_text(json.dumps(report), encoding="utf-8")
            return types.SimpleNamespace(returncode=0)
        report = dict(ok=True, tls_verified=True, gui_checked=True, tray=True)
        with patch.object(build.subprocess, "CREATE_NO_WINDOW", 0, create=True), \
                patch.object(build.subprocess, "run", side_effect=simulate):
            with self.assertRaisesRegex(RuntimeError, "edition"):
                build.check_runtime("helper")
            report.update(edition="public", site_history_days=7, site_account=False)
            build.check_runtime("helper")
            for field, value in (("edition", "full"), ("site_history_days", 30), ("site_account", True)):
                with patch.dict(report, {field: value}), self.assertRaisesRegex(RuntimeError, "edition"):
                    build.check_runtime("helper")
            report.update(edition="full", site_history_days=30, site_account=True)
            build.check_runtime("helper", "full")

    def test_release_check_needs_the_tray_on_windows_and_a_program_that_starts(self):
        report = dict(ok=True, tls_verified=True, gui_checked=True, tray=False, edition="public",
                      site_history_days=7, site_account=False)

        def simulate(args, **kwargs):
            if report:
                pathlib.Path(args[-1]).write_text(json.dumps(report), encoding="utf-8")
            return types.SimpleNamespace(returncode=127)
        with patch.object(build.subprocess, "CREATE_NO_WINDOW", 0, create=True), \
                patch.object(build.subprocess, "run", side_effect=simulate):
            with patch.object(build, "WINDOWS", False):  # a build server has no desktop with a tray
                build.check_runtime("helper")
            with patch.object(build, "WINDOWS", True), self.assertRaises(RuntimeError):
                build.check_runtime("helper")
            report.clear()
            with self.assertRaisesRegex(RuntimeError, "did not start.*127"):
                build.check_runtime("helper")

    def test_default_output_keeps_private_and_public_builds_separate(self):
        self.assertEqual(build.build_output('public'), build.ROOT / 'dist')
        self.assertEqual(build.build_output('full'), build.ROOT / 'dist' / 'full')

    def test_explicit_output_is_respected(self):
        with tempfile.TemporaryDirectory() as folder:
            requested = pathlib.Path(folder) / 'custom'
            self.assertEqual(build.build_output('full', requested), requested.resolve())

    def test_editions_cannot_write_each_other_s_output_folder(self):
        with self.assertRaises(ValueError):
            build.build_output('full', build.PUBLIC_OUTPUT)
        with self.assertRaises(ValueError):
            build.build_output('public', build.FULL_OUTPUT)


@unittest.skipUnless(sys.platform == "win32", "Windows executable resources")
class VersionResourceTests(unittest.TestCase):
    def test_beta_resource_matches_sync_and_round_trips_through_pyinstaller(self):
        from PyInstaller.utils.win32 import versioninfo

        info = build.version_resource("3.6.0-beta.1")
        self.assertEqual(info.ffi.fileVersionMS, (3 << 16) | 6)
        self.assertEqual(info.ffi.fileVersionLS, 1)
        self.assertEqual(info.ffi.fileFlags, 2)
        with tempfile.TemporaryDirectory() as folder:
            filename = pathlib.Path(folder) / "version.txt"
            filename.write_text(str(info), encoding="utf-8")
            restored = versioninfo.load_version_info_from_text_file(filename)
            self.assertEqual(restored.toRaw(), info.toRaw())
        for text in ("3.6.0-beta.1 (0xADb)", "ForeverFlipSync.exe", "Forever Flip Sync"):
            self.assertIn(text.encode("utf-16le"), info.toRaw())

    def test_stable_and_invalid_versions(self):
        info = build.version_resource("3.6.1")
        self.assertEqual(info.ffi.fileFlags, 0)
        self.assertEqual(info.ffi.fileVersionLS, 1 << 16)
        for version in ("", "beta", "3.6.0-beta.65536", "3.6.65536"):
            with self.subTest(version=version), self.assertRaises(ValueError):
                build.version_resource(version)


class SharedTocTests(unittest.TestCase):
    def test_the_shared_data_addon_is_listed_with_forever_flip(self):
        self.assertIn('## Category-enUS: Auctions', ffscan.SHARED_TOC)
        self.assertIn('## Group: ForeverFlip', ffscan.SHARED_TOC)

    def test_the_data_addons_need_forever_flip_so_they_stay_off_with_it(self):
        for toc in (ffscan.SHARED_TOC, site_link.OFFICIAL_TOC):
            self.assertIn('## Dependencies: ForeverFlip\n', toc)

    def test_a_pack_does_not_need_a_forever_flip_that_lists_it(self):
        # Every release up to 3.7.0-beta.3 names the packs as its optional dependencies. A player who
        # updates Sync first would have two addons waiting for each other.
        need = '## Dependencies: ForeverFlip\n'
        older = '## Title: Forever Flip\n## OptionalDeps: auxForever, ForeverFlip_Shared, ForeverFlip_Official, ElvUI\n'
        current = '## Title: Forever Flip\n## OptionalDeps: auxForever, ElvUI, EllesmereUI\n'
        with tempfile.TemporaryDirectory() as folder:
            game = pathlib.Path(folder)
            addons = game / 'Interface' / 'AddOns'

            def written():
                site_link.write_plans(game, [], 1)
                site_link.write_official(game, [{'EU Normal-Alliance': (1000, 'FF1|EU Normal-Alliance|rs|c:5,2s,2s,5', None)}])
                return [(addons / name / f'{name}.toc').read_text(encoding='utf-8')
                        for name in ('ForeverFlip_Shared', 'ForeverFlip_Official')]

            self.assertTrue(all(need in toc for toc in written()), 'no Forever Flip installed yet')
            own = addons / 'ForeverFlip' / 'ForeverFlip.toc'
            own.parent.mkdir()
            for text, needs in ((older, False), (current, True), (older.replace('\n', '\r\n'), False)):
                own.write_bytes(text.encode())
                tocs = written()
                self.assertEqual([need in toc for toc in tocs], [needs, needs])
                self.assertIn('## Title: Forever Flip Shared Data\n', tocs[0])
                self.assertIn('## OptionalDeps: ForeverFlip_Shared\n', tocs[1])
                with patch.object(helper, 'my_scopes', return_value=set()), \
                        patch.object(helper, 'fetch_status', return_value=None):
                    helper.download_shared(game, 'o/r')
                shared = addons / 'ForeverFlip_Shared' / 'ForeverFlip_Shared.toc'
                self.assertEqual(need in shared.read_text(encoding='utf-8'), needs)

    def test_player_docs_and_generated_data_use_the_current_brand(self):
        root = pathlib.Path(helper.__file__).parent
        texts = [ffscan.SHARED_TOC, site_link.OFFICIAL_TOC, ffscan.PRICE_HEADER, site_link.plans_file([], 1)]
        for path in (root / 'README.md', root / 'assets/LICENSE-NOTES.md', root / 'THIRD_PARTY_NOTICES.md'):
            lines = [line for line in path.read_text(encoding='utf-8').splitlines()
                     if not line.lstrip().startswith('Copyright (c)')]
            texts.append(re.sub(r'\]\(https://[^)]+\)', ']', '\n'.join(lines)))
        for text in texts:
            self.assertIn('Forever Flip', text)
            self.assertNotRegex(text, r'(?i)Auction[ _-]*Codex|\bACX\b|\bACX_|AuCodex')


class LicenseTests(unittest.TestCase):
    def test_export_is_offline_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(helper, "config_dir") as cfg, patch.object(
                helper, "find_token") as token, patch.object(helper.sys, "stderr", None):
            dest = pathlib.Path(temp) / "notices"
            command = ["--export-licenses", str(dest)]
            self.assertEqual(helper.main(command), 0)
            for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
                self.assertEqual((dest / name).read_bytes(), (pathlib.Path(helper.__file__).parent / name).read_bytes())
            (dest / "LICENSE").write_text("keep this", encoding="utf-8")
            self.assertEqual(helper.main(command), 1)
            self.assertEqual((dest / "LICENSE").read_text(encoding="utf-8"), "keep this")
            cfg.assert_not_called()
            token.assert_not_called()

    def test_frozen_export_requires_a_complete_bundle(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(helper.sys, "frozen", True, create=True):
            root = pathlib.Path(temp)
            with patch.object(helper, "__file__", str(root / "foreverflip_sync.py")):
                with self.assertRaises(FileNotFoundError):
                    helper.export_licenses(root / "out")
                self.assertFalse((root / "out").exists())


class RuntimeCheckTests(unittest.TestCase):
    def test_tls_runtime_check_requires_verified_certificates_and_hostnames(self):
        result = helper.runtime_check(check_gui=False)
        self.assertTrue(result['tls_verified'])
        self.assertFalse(result['network_checked'])

    def test_self_test_writes_report_without_opening_config_or_reading_credentials(self):
        with tempfile.TemporaryDirectory() as folder:
            report = pathlib.Path(folder)/'report.json'
            with patch.object(helper, 'runtime_check', return_value={'ok':True,'tls_verified':True}), \
                 patch.object(helper, 'config_dir') as config, patch.object(helper, 'find_token') as credentials:
                self.assertEqual(helper.main(['--self-test','--self-test-report',str(report)]),0)
            self.assertTrue(json.loads(report.read_text())['tls_verified'])
            config.assert_not_called()
            credentials.assert_not_called()

    def test_self_test_failure_returns_error_and_preserves_failure_detail(self):
        with tempfile.TemporaryDirectory() as folder:
            report = pathlib.Path(folder)/'report.json'
            with patch.object(helper, 'runtime_check', side_effect=FileNotFoundError('TLS resource missing')):
                self.assertEqual(helper.main(['--self-test','--self-test-report',str(report)]),1)
            self.assertIn('TLS resource missing',json.loads(report.read_text())['error'])


if __name__ == '__main__':
    unittest.main()
