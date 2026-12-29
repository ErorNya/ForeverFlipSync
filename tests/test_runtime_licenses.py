"""Verify license selection, including real installed Windows runtime notices."""

__import__('_setup')
from importlib.metadata import PackagePath
import importlib.util
import os
from pathlib import Path, PurePosixPath
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from tools import runtime_licenses as licenses

ROOT = Path(__file__).resolve().parents[1]


class RuntimeNotices(unittest.TestCase):
    def test_selects_only_the_named_license_from_the_distribution_record(self):
        dist = Mock(files=[PackagePath('module/LICENSE'), PackagePath('demo.dist-info/LICENSE'),
                           PackagePath('demo.dist-info/licenses/LICENSE')])
        dist.locate_file.side_effect = str
        self.assertEqual(licenses.wheel_notice(dist, 'LICENSE'), 'demo.dist-info/LICENSE')
        self.assertEqual(licenses.wheel_notice(dist, 'licenses/LICENSE'), 'demo.dist-info/licenses/LICENSE')
        with self.assertRaises(RuntimeError):
            licenses.wheel_notice(dist, 'COPYING')
        dist.files.append(PackagePath('other.dist-info/LICENSE'))
        with self.assertRaises(RuntimeError):
            licenses.wheel_notice(dist, 'LICENSE')

    def test_vendored_terms_cover_windows_python_dependencies(self):
        expected = {'Tcl.txt': 'Scriptics Corporation', 'Tcl9.txt': 'Scriptics Corporation',
                    'Tk9.txt': 'Scriptics Corporation', 'libffi.txt': 'Anthony Green',
                    'expat.txt': 'Expat maintainers', 'Python-Incorporated.txt': 'Apache License'}
        for name, attribution in expected.items():
            contents = (ROOT / 'LICENSES' / name).read_text(encoding='utf-8')
            self.assertIn('Source: https://github.com/', contents)
            self.assertIn(attribution, contents)
            if name == 'Python-Incorporated.txt':
                self.assertIn('END OF TERMS AND CONDITIONS', contents)

    def test_installed_terms_come_first_then_the_copy_for_that_version(self):
        with tempfile.TemporaryDirectory() as home:
            home = Path(home)
            self.assertEqual(licenses.tcl_terms(ROOT, home, 'Tk', 9.0), ROOT / 'LICENSES' / 'Tk9.txt')
            with self.assertRaises(RuntimeError):
                licenses.tcl_terms(ROOT, home, 'Tk', 8.6)
            installed = home / 'tcl' / 'tcl9.0' / 'license.terms'
            installed.parent.mkdir(parents=True)
            installed.write_bytes(b'terms')
            self.assertEqual(licenses.tcl_terms(ROOT, home, 'Tcl', 9.0), installed)

    def test_stages_only_files_for_this_build(self):
        with tempfile.TemporaryDirectory() as output:
            directory = Path(output) / 'LICENSES'
            directory.mkdir()
            (directory / 'old.txt').write_bytes(b'stale')
            with patch.object(licenses, 'collect_licenses', return_value={'LICENSE': b'a\r\nb\n'}):
                result = licenses.stage_licenses(ROOT, Path(output))
            self.assertEqual(set(result), {'LICENSE'})
            self.assertEqual((directory / 'LICENSE').read_bytes(), b'a\r\nb\n')

    @unittest.skipUnless(os.name == 'nt', 'Windows helper build dependencies')
    def test_real_windows_runtime_includes_notices_and_codec_licenses(self):
        notices = licenses.collect_licenses(ROOT, Path(sys.base_prefix))
        for name in ('LICENSE', 'THIRD_PARTY_NOTICES.md'):
            self.assertEqual(notices[name], (ROOT / name).read_bytes())
        self.assertEqual(notices['Python.txt'], (Path(sys.base_prefix) / 'LICENSE.txt').read_bytes())
        for name, phrase in {'Pillow.txt': b'libavif', 'six.txt': b'Benjamin Peterson',
                             'pystray-GPL.txt': b'GNU GENERAL PUBLIC LICENSE',
                             'pystray-LGPL.txt': b'GNU LESSER GENERAL PUBLIC LICENSE',
                             'PyInstaller.txt': b'Bootloader Exception',
                             'Tcl.txt': b'Scriptics', 'Tk.txt': b'Scriptics',
                             'certifi.txt': b'Mozilla Public License', 'truststore.txt': b'Seth Michael Larson',
                             'RUNTIME.txt': b'OpenSSL'}.items():
            self.assertIn(phrase, notices[name])
        self.assertIn(b'webp', notices['Pillow.txt'])

    @unittest.skipUnless(sys.platform.startswith('linux') and importlib.util.find_spec('PyInstaller'),
                         'Linux build dependencies')
    def test_real_linux_runtime_includes_the_system_libraries(self):
        notices = licenses.collect_licenses(ROOT, Path(sys.base_prefix))
        for name, phrase in {'Python.txt': b'PYTHON SOFTWARE FOUNDATION', 'Pillow.txt': b'LIBWEBP',
                             'jeepney.txt': b'Thomas Kluyver', 'PyInstaller.txt': b'Bootloader Exception',
                             'RUNTIME.txt': b'jeepney'}.items():
            self.assertIn(phrase, notices[name])
        self.assertNotIn('six.txt', notices)
        # Tk's text goes through X11 wherever it comes from, except in a Python that brings its own copy.
        listed = notices['RUNTIME.txt'].decode().casefold()
        for library in licenses.system_libraries():
            if library.name.startswith('libX11.so'):
                self.assertIn('libx11', listed)

    def test_a_system_library_without_an_owner_or_terms_stops_the_build(self):
        with patch.object(licenses, '_output', return_value=''):
            for find in (licenses._debian_package, licenses._rpm_package):
                with self.assertRaisesRegex(RuntimeError, 'No package owns'):
                    find(Path('/usr/lib/libnothing.so'))

    def test_a_debian_library_is_found_under_the_folder_it_was_packed_for(self):
        def output(*command):
            if command[:2] == ('dpkg-query', '-S'):
                return 'libc6:amd64: /lib/x86_64-linux-gnu/libc.so.6\n' if command[2].startswith('/lib/') else ''
            return '2.35-0ubuntu3'
        with patch.object(licenses, '_output', side_effect=output):
            self.assertEqual(licenses._debian_package(PurePosixPath('/usr/lib/x86_64-linux-gnu/libc.so.6')),
                             ('libc6', '2.35-0ubuntu3', (Path('/usr/share/doc/libc6/copyright'),)))

    @unittest.skipUnless(importlib.util.find_spec('PyInstaller'), 'PyInstaller is a build dependency')
    def test_archive_check_rejects_missing_or_changed_license(self):
        with patch('PyInstaller.archive.readers.CArchiveReader') as reader:
            archive = reader.return_value
            executable = Path('Sync.exe')
            expected = {'LICENSE': b'terms'}
            archive.toc = {}
            with self.assertRaisesRegex(RuntimeError, 'LICENSE'):
                licenses.verify_licenses(executable, expected)
            archive.toc[str(Path('LICENSES') / 'LICENSE')] = True
            archive.extract.return_value = b'truncated'
            with self.assertRaisesRegex(RuntimeError, 'LICENSE'):
                licenses.verify_licenses(executable, expected)
            archive.extract.return_value = b'terms'
            licenses.verify_licenses(executable, expected)


if __name__ == '__main__':
    unittest.main()
