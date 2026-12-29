"""Portable and full installation plans remain deterministic and safe."""

__import__('_setup')
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import installer
import foreverflip_sync as helper


class InstallerTests(unittest.TestCase):
    def test_portable_install_copies_helper_and_marks_side_by_side_data(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / 'source.exe'
            source.write_bytes(b'helper')
            destination = root / 'portable'
            result = installer.install('portable', destination, source)
            self.assertEqual(result.mode, 'portable')
            self.assertEqual(result.executable.read_bytes(), b'helper')
            marker = json.loads((destination / installer.PORTABLE_MARKER).read_text())
            self.assertEqual(marker['mode'], 'portable')
            # Windows runners can spell the same TEMP directory as RUNNER~1 or runneradmin.
            self.assertEqual(installer.portable_data_dir(result.executable), destination.resolve() / 'data')
            self.assertTrue((destination / 'data').is_dir())
            self.assertIsNone(result.uninstaller)

    def test_full_install_writes_manifest_and_uninstaller_but_keeps_user_data_mode(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / 'source.exe'
            source.write_bytes(b'helper')
            destination = root / 'full'
            result = installer.install('full', destination, source, make_shortcut=False)
            self.assertEqual(result.executable.read_bytes(), b'helper')
            manifest = json.loads((destination / installer.INSTALL_MANIFEST).read_text())
            self.assertEqual(manifest['mode'], 'full')
            self.assertTrue(result.uninstaller.is_file())
            self.assertIn('Remove-Item -LiteralPath $file', result.uninstaller.read_text(encoding='utf-8-sig'))
            self.assertIsNone(result.shortcut)
            self.assertIsNone(installer.portable_data_dir(result.executable))

    def test_full_install_preserves_its_owned_start_menu_shortcut_on_upgrade(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(installer.os.environ, {'APPDATA': temp}, clear=False):
            root = Path(temp)
            source = root / 'source.exe'
            source.write_bytes(b'helper')
            destination = root / 'full'
            destination.mkdir()
            target = destination / installer.EXE_NAME
            target.write_bytes(b'old')
            shortcut = root / 'Microsoft' / 'Windows' / 'Start Menu' / 'Programs' / 'Forever Flip Sync.lnk'
            shortcut.parent.mkdir(parents=True)
            shortcut.write_bytes('путь'.encode('utf-8'))
            manifest = {'application': installer.APP_NAME, 'mode': 'full', 'executable': installer.EXE_NAME,
                        'shortcut': str(shortcut), 'shortcut_sha256': installer._sha256(shortcut)}
            (destination / installer.INSTALL_MANIFEST).write_text(json.dumps(manifest), encoding='utf-8')
            result = installer.install('full', destination, source, make_shortcut=False)
            self.assertEqual(result.shortcut, shortcut)
            saved = json.loads((destination / installer.INSTALL_MANIFEST).read_text())
            self.assertEqual(saved['shortcut'], str(shortcut))
            self.assertEqual(shortcut.read_bytes(), 'путь'.encode('utf-8'))

    def test_unicode_destination_is_supported(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / 'source.exe'
            source.write_bytes(b'helper')
            destination = root / 'полная 安装'
            result = installer.install('full', destination, source, make_shortcut=False)
            self.assertTrue(result.executable.is_file())
            self.assertIn('полная', result.uninstaller.read_text(encoding='utf-8-sig'))

    def test_running_folder_is_rejected_to_prevent_self_overwrite(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / installer.EXE_NAME
            source.write_bytes(b'helper')
            with self.assertRaises(installer.InstallError):
                installer.install('portable', source.parent, source)

    def test_existing_unowned_executable_is_never_replaced(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / 'source.exe'
            source.write_bytes(b'new')
            destination = root / 'install'
            destination.mkdir()
            target = destination / installer.EXE_NAME
            target.write_bytes(b'keep')
            with self.assertRaisesRegex(installer.InstallError, 'unowned'):
                installer.install('portable', destination, source)
            self.assertEqual(target.read_bytes(), b'keep')

    def test_fixed_temporary_file_and_symlinks_are_not_clobbered(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / 'source.exe'
            source.write_bytes(b'new')
            destination = root / 'install'
            destination.mkdir()
            (destination / f'{installer.EXE_NAME}.new').write_bytes(b'keep')
            with self.assertRaisesRegex(installer.InstallError, 'temporary executable'):
                installer.install('portable', destination, source)
            self.assertEqual((destination / f'{installer.EXE_NAME}.new').read_bytes(), b'keep')
            if hasattr(Path, 'symlink_to'):
                link = root / 'link'
                try:
                    link.symlink_to(destination, target_is_directory=True)
                except OSError:
                    pass
                else:
                    with self.assertRaises(installer.InstallError):
                        installer.install('portable', link, source)

    def test_unfrozen_source_run_must_name_an_explicit_executable(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(installer.sys, 'frozen', False, create=True):
            with self.assertRaisesRegex(installer.InstallError, 'packaged'):
                installer.install('portable', Path(temp) / 'out')

    def test_uninstaller_is_non_recursive_and_preserves_unrelated_files(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / 'source.exe'
            source.write_bytes(b'helper')
            destination = root / 'full'
            result = installer.install('full', destination, source, make_shortcut=False)
            script = result.uninstaller.read_text(encoding='utf-8-sig')
            self.assertNotIn('-Recurse', script)
            self.assertIn('ForeverFlipSync.install.json', script)
            unrelated = destination / 'keep.txt'
            unrelated.write_text('keep', encoding='utf-8')
            self.assertTrue(unrelated.is_file())

    @unittest.skipUnless(os.name == 'nt', 'Windows PowerShell')
    def test_uninstaller_parses_with_any_apostrophe_in_the_folder(self):
        with tempfile.TemporaryDirectory() as temp:
            # The full path, as install() takes it: GitHub's Windows gives its temporary folder as
            # RUNNER~1, and the script refuses to run from a folder it does not know by that name.
            folder = Path(temp).resolve() / "It's Asuka\u2019s \u2018old\u201b Games"
            folder.mkdir()
            script = folder / installer.UNINSTALL_SCRIPT
            script.write_text(installer._uninstaller(folder), encoding='utf-8-sig')
            result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                                     '-File', str(script)], capture_output=True, text=True, errors='replace', timeout=60)
            # It got past its first lines and found no installation there: the folder was read right.
            self.assertIn('Installation manifest is missing', ' '.join(result.stderr.split()))

    def test_unowned_marker_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / 'source.exe'
            source.write_bytes(b'new')
            destination = root / 'install'
            destination.mkdir()
            marker = destination / installer.PORTABLE_MARKER
            marker.write_text('{"application":"Other"}', encoding='utf-8')
            with self.assertRaisesRegex(installer.InstallError, 'unowned marker'):
                installer.install('portable', destination, source)
            self.assertIn('Other', marker.read_text(encoding='utf-8'))

    def test_metadata_temporary_file_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / 'source.exe'
            source.write_bytes(b'new')
            destination = root / 'install'
            destination.mkdir()
            temp_file = destination / f'{installer.PORTABLE_MARKER}.tmp'
            temp_file.write_text('keep', encoding='utf-8')
            with self.assertRaisesRegex(installer.InstallError, 'temporary metadata'):
                installer.install('portable', destination, source)
            self.assertEqual(temp_file.read_text(encoding='utf-8'), 'keep')
            self.assertFalse((destination / installer.EXE_NAME).exists())

    def test_portable_data_symlink_is_rejected_before_copy(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / 'source.exe'
            source.write_bytes(b'new')
            destination = root / 'install'
            destination.mkdir()
            target = root / 'outside'
            target.mkdir()
            data = destination / 'data'
            try:
                data.symlink_to(target, target_is_directory=True)
            except OSError:
                self.skipTest('symbolic links are unavailable on this Windows account')
            with self.assertRaisesRegex(installer.InstallError, 'data symlink'):
                installer.install('portable', destination, source)
            self.assertFalse((destination / installer.EXE_NAME).exists())

    def test_existing_full_install_can_be_switched_to_portable(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / 'source.exe'
            source.write_bytes(b'helper')
            destination = root / 'install'
            installer.install('full', destination, source, make_shortcut=False)
            installer.install('portable', destination, source)
            self.assertTrue((destination / installer.PORTABLE_MARKER).is_file())
            self.assertFalse((destination / installer.INSTALL_MANIFEST).exists())
            self.assertFalse((destination / installer.UNINSTALL_SCRIPT).exists())

    def test_existing_portable_install_can_be_switched_to_full(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / 'source.exe'
            source.write_bytes(b'helper')
            destination = root / 'install'
            installer.install('portable', destination, source)
            installer.install('full', destination, source, make_shortcut=False)
            self.assertFalse((destination / installer.PORTABLE_MARKER).exists())
            self.assertTrue((destination / installer.INSTALL_MANIFEST).is_file())
            self.assertTrue((destination / installer.UNINSTALL_SCRIPT).is_file())

    def test_invalid_mode_and_missing_source_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(installer.InstallError, 'portable or full'):
                installer.install('system', Path(temp) / 'out', Path(temp) / 'x.exe')
            with self.assertRaisesRegex(installer.InstallError, 'packaged'):
                installer.install('full', Path(temp) / 'out', Path(temp) / 'x.txt')

    def test_portable_marker_cannot_escape_install_folder(self):
        with tempfile.TemporaryDirectory() as temp:
            executable = Path(temp) / installer.EXE_NAME
            executable.write_bytes(b'helper')
            marker = Path(temp) / installer.PORTABLE_MARKER
            for value in ('..', '../data', str(Path(temp).parent), 'C:outside', 'data/../../another'):
                marker.write_text(json.dumps({'application': installer.APP_NAME, 'executable': installer.EXE_NAME,
                                              'mode': 'portable', 'data': value}), encoding='utf-8')
                self.assertIsNone(installer.portable_data_dir(executable))
            for value in ([], 1, None, {'mode': ['portable']}):
                marker.write_text(json.dumps(value), encoding='utf-8')
                self.assertIsNone(installer.portable_data_dir(executable))

    def test_failed_upgrade_restores_previous_mode_and_keeps_settings(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / 'source.exe'
            source.write_bytes(b'old')
            prior = installer.install('portable', root / 'app', source)
            settings = prior.destination / 'data/config.json'
            settings.write_text('{"automatic":false}')
            source.write_bytes(b'new')
            replace = installer.os.replace

            def locked(src, dst):
                if dst == prior.executable:
                    raise PermissionError('still running')
                return replace(src, dst)

            with patch.object(installer.os, 'replace', side_effect=locked), self.assertRaises(installer.InstallError):
                installer.install('full', prior.destination, source, make_shortcut=False)
            self.assertEqual(installer.portable_data_dir(prior.executable), settings.parent)
            self.assertEqual(prior.executable.read_bytes(), b'old')
            self.assertFalse((prior.destination / installer.INSTALL_MANIFEST).exists())
            self.assertFalse((prior.destination / installer.UNINSTALL_SCRIPT).exists())
            self.assertEqual(settings.read_text(), '{"automatic":false}')

    def test_helper_uses_portable_data_directory_when_marker_is_present(self):
        with tempfile.TemporaryDirectory() as temp:
            data = Path(temp) / 'data'
            with patch.object(helper.installer, 'portable_data_dir', return_value=data):
                self.assertEqual(helper.config_dir(), data)
            self.assertTrue(data.is_dir())

    def test_windows_shortcut_is_optional_and_reports_power_shell_failure(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(installer, 'os') as operating:
            operating.name = 'nt'
            operating.environ = {'APPDATA': temp}
            with patch.object(installer.subprocess, 'run', side_effect=OSError('missing')):
                with self.assertRaises(installer.InstallError):
                    installer._start_menu_shortcut(Path(temp) / installer.EXE_NAME)

    def test_helper_cli_routes_install_mode_and_asks_where_a_portable_copy_goes(self):
        result = installer.InstallResult('portable', Path('out'), Path('out') / installer.EXE_NAME, None, None)
        with patch.object(helper.installer, 'install', return_value=result) as install, \
                patch.object(helper, 'log'):
            self.assertEqual(helper.main(['--install', 'portable', '--destination', 'out']), 0)
            self.assertEqual(helper.main(['--install', 'full']), 0)
            self.assertEqual(helper.main(['--install', 'portable']), 2)
        self.assertEqual([call.args for call in install.call_args_list],
                         [('portable', Path('out')), ('full', installer.default_folder())])


if __name__ == '__main__':
    unittest.main()
