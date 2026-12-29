"""Forever Flip Sync as a Linux program: its place in the application menu, installing and removing it, the
start at login of the packaged file, finding the game in Wine prefixes, and following the desktop's theme.
Everything is written to a temporary home."""

__import__('_setup')  # this repository and the addon's test helpers on the path
import os
import pathlib
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

import autostart
import foreverflip_sync as helper
import game_location
import installer
import linux_desktop
import theme

ELF = b'\x7fELF program'


class Home(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = pathlib.Path(tmp.name).resolve()
        for p in (patch.object(linux_desktop, 'LINUX', True), patch.object(autostart, 'winreg', None),
                  patch.object(autostart, 'LINUX', True),
                  patch.dict(os.environ, {'XDG_DATA_HOME': str(self.home / 'share'),
                                          'XDG_CONFIG_HOME': str(self.home / 'config')})):
            p.start()
            self.addCleanup(p.stop)

    def program(self, name):
        path = self.home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(ELF)
        return path


class MenuTests(Home):
    @unittest.skipIf(os.name == 'nt', 'Windows has no such folder names')
    def test_the_entry_starts_the_program_whatever_its_folder_is_called(self):
        for name in ('ForeverFlipSync', 'My Games/50% "off"/$x`y\\z/Sync', 'ігри/Sync'):
            program = self.program(name)
            path = linux_desktop.add_menu(program, installer.ASSETS)
            self.assertEqual(linux_desktop.menu_target(), program)
            text = path.read_text(encoding='utf-8')
            self.assertIn('Icon=forever-flip-sync\n', text)
            self.assertIn(' --uninstall\n', text)
            linux_desktop.remove_menu(program)
            self.assertFalse(path.exists())

    def test_the_icon_is_in_the_theme_at_its_own_sizes(self):
        from PIL import Image
        linux_desktop.save_icon(installer.ASSETS)
        for size, path in linux_desktop.icon_paths().items():
            with Image.open(path) as image:
                self.assertEqual(image.size, (size, size))

    def test_an_entry_of_another_copy_or_another_program_is_left_alone(self):
        first, second = self.program('one/Sync'), self.program('two/Sync')
        path = linux_desktop.add_menu(first, installer.ASSETS)
        self.assertIsNone(linux_desktop.add_menu(second, installer.ASSETS))
        linux_desktop.remove_menu(second)
        self.assertEqual(linux_desktop.menu_target(), first)
        first.unlink()  # that copy is gone: the entry led nowhere
        self.assertEqual(linux_desktop.add_menu(second, installer.ASSETS), path)
        path.write_text('[Desktop Entry]\nName=Other\nExec=/bin/true\n', encoding='utf-8')
        self.assertIsNone(linux_desktop.add_menu(second, installer.ASSETS))
        self.assertIn('Name=Other', path.read_text(encoding='utf-8'))


@unittest.skipIf(os.name == 'nt', 'Linux programs')
class InstallTests(Home):
    def install(self, mode='full'):
        return installer.install(mode, installer.default_folder(), self.program('Downloads/ForeverFlipSync-linux-x86_64'))

    def test_a_full_install_is_a_program_with_a_menu_entry(self):
        result = self.install()
        self.assertEqual(result.executable, self.home / 'share/ForeverFlipSync/ForeverFlipSync')
        self.assertTrue(os.access(result.executable, os.X_OK))
        self.assertEqual(result.shortcut, linux_desktop.menu_path())
        self.assertEqual(linux_desktop.menu_target(), result.executable)
        self.assertEqual(sorted(p.name for p in result.destination.iterdir()),
                         ['ForeverFlipSync', 'ForeverFlipSync.install.json'])
        self.assertEqual(self.install().shortcut, result.shortcut, 'a second install over the first keeps it')

    def test_uninstall_takes_only_what_was_installed(self):
        result = self.install()
        with patch.object(autostart, 'linux_command', return_value=f'{result.executable} --tray'):
            autostart.enable()
        (result.destination / 'notes.txt').write_text('mine', encoding='utf-8')
        installer.uninstall(result.executable)
        self.assertEqual([p.name for p in result.destination.iterdir()], ['notes.txt'])
        self.assertFalse(linux_desktop.menu_path().exists())
        self.assertFalse(any(p.exists() for p in linux_desktop.icon_paths().values()))
        self.assertFalse(autostart.enabled())

    def test_uninstall_leaves_the_start_at_login_of_another_copy(self):
        autostart.enable('/elsewhere/ForeverFlipSync --tray')
        result = self.install()
        installer.uninstall(result.executable)
        self.assertFalse(result.destination.exists())
        self.assertEqual(autostart.current(), '/elsewhere/ForeverFlipSync --tray')

    def test_a_copy_that_was_not_installed_is_not_uninstalled(self):
        loose = self.program('Downloads/ForeverFlipSync')
        with self.assertRaisesRegex(installer.InstallError, 'not installed'):
            installer.uninstall(loose)
        self.assertTrue(loose.exists())
        with self.assertRaisesRegex(installer.InstallError, 'sources'):
            installer.uninstall()

    def test_a_portable_copy_keeps_its_data_beside_it_and_out_of_the_menu(self):
        self.install()
        result = self.install('portable')
        self.assertEqual(installer.portable_data_dir(result.executable), result.destination / 'data')
        self.assertFalse(linux_desktop.menu_path().exists())

    def test_only_a_program_is_installed(self):
        script = self.home / 'ForeverFlipSync'
        script.write_text('#!/bin/sh\n', encoding='utf-8')
        with self.assertRaisesRegex(installer.InstallError, 'packaged'):
            installer.install('full', self.home / 'out', script)


class LoginTests(Home):
    @unittest.skipIf(os.name == 'nt', 'Windows paths need other quoting')
    def test_the_packaged_file_starts_itself_and_moves_the_entry_once(self):
        autostart.enable()  # from the sources, as a developer had it
        program = self.program('apps/ForeverFlipSync')
        with patch.object(autostart.sys, 'frozen', True, create=True), \
                patch.object(autostart.sys, 'executable', str(program)):
            self.assertTrue(autostart.refresh())
            self.assertEqual(autostart.current(), f'{program} --tray')
            self.assertFalse(autostart.refresh(), 'already this copy')
        text = (self.home / 'config/autostart' / autostart.DESKTOP_FILE).read_text(encoding='utf-8')
        self.assertIn('Icon=forever-flip-sync\n', text)
        self.assertTrue(autostart.starts(program))


class StartTests(unittest.TestCase):
    def test_the_packaged_file_opens_its_window_without_being_asked(self):
        with patch.object(helper.os, 'name', 'posix'):
            self.assertFalse(helper.opens_window(helper.arguments([])))
            with patch.object(helper.sys, 'frozen', True, create=True):
                self.assertTrue(helper.opens_window(helper.arguments([])))
                for option in ('--once', '--console', '--site-prices', '--login'):
                    self.assertFalse(helper.opens_window(helper.arguments([option])), option)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux only')
    def test_programs_it_starts_get_the_library_path_of_the_user(self):
        with tempfile.TemporaryDirectory() as unpacked, \
                patch.object(linux_desktop.sys, '_MEIPASS', unpacked, create=True):
            for before, after in (('/opt/lib', '/opt/lib'), (None, None)):
                given = {'LD_LIBRARY_PATH': unpacked, **({'LD_LIBRARY_PATH_ORIG': before} if before else {})}
                with patch.dict(os.environ, given):
                    linux_desktop.settle()
                    self.addCleanup(os.close, linux_desktop._held)
                    self.assertEqual(os.environ.get('LD_LIBRARY_PATH'), after)
                    self.assertNotIn('LD_LIBRARY_PATH_ORIG', os.environ)
            # systemd asks for this lock before it clears a folder out of /tmp.
            code = ('import fcntl, os, sys\ntry: fcntl.flock(os.open(sys.argv[1], os.O_RDONLY), '
                    'fcntl.LOCK_EX | fcntl.LOCK_NB)\nexcept BlockingIOError: print("held")')
            done = subprocess.run([sys.executable, '-c', code, unpacked], capture_output=True, text=True, timeout=30)
            self.assertEqual(done.stdout.strip(), 'held', done.stderr)


class DesktopTests(unittest.TestCase):
    def test_the_scale_comes_from_the_x_resources(self):
        self.assertEqual(linux_desktop.dpi('Xcursor.size:\t24\nXft.dpi:\t192\n'), 192)
        for text in ('', 'Xft.dpi: 0\n', 'Xft.dpi: 1.2.3\n', 'Xft.dpi: 9999\n'):
            self.assertIsNone(linux_desktop.dpi(text), text)

    def test_the_portal_s_answer_is_read_from_both_of_its_forms(self):
        scheme = linux_desktop.ColorScheme()
        for value, mode in ((('u', 2), 'light'), (('v', ('u', 1)), 'dark'), (('u', 0), None), (('s', 'x'), None)):
            scheme.take(value)
            self.assertEqual(scheme.mode, mode)

    def test_the_window_follows_the_desktop_and_is_dark_without_an_answer(self):
        for mode, expected in (('light', 'light'), ('dark', 'dark'), (None, 'dark')):
            with patch.object(linux_desktop, 'LINUX', True), patch.dict('sys.modules', {'winreg': None}), \
                    patch.object(linux_desktop, 'color_scheme', types.SimpleNamespace(read=lambda: mode)), \
                    patch.dict(os.environ, {'FF_SYNC_THEME': ''}):
                self.assertEqual((theme.system_theme(), theme.taskbar_theme()), (expected, expected))

    def test_a_folder_goes_to_the_file_manager(self):
        with patch.object(linux_desktop.subprocess, 'Popen') as start:
            linux_desktop.open_folder('/games/World of Warcraft')
        self.assertEqual(start.call_args.args[0], ['xdg-open', '/games/World of Warcraft'])


@unittest.skipIf(os.name == 'nt', 'Linux paths')
class GameTests(unittest.TestCase):
    def test_the_game_is_found_in_wine_prefixes_and_on_local_disks(self):
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp).resolve()
            disk = root / 'my disk'
            games = [root / 'home/Games/battlenet/drive_c/Program Files (x86)/World of Warcraft/_retail_',
                     root / 'home/.local/share/Steam/steamapps/compatdata/123/pfx/drive_c/World of Warcraft/_forever_',
                     disk / 'Games/World of Warcraft/_forever_']
            away = root / 'nas/World of Warcraft/_forever_'
            for game in (*games, away):
                (game / 'Interface/AddOns').mkdir(parents=True)
                (game / 'Wow.exe').write_bytes(b'')
            mounts = root / 'mounts'
            mounts.write_text(f'/dev/sda1 {str(disk).replace(" ", chr(92) + "040")} ext4 rw 0 0\n'
                              f'nas:/x {root}/nas nfs4 rw 0 0\nbroken\n', encoding='utf-8')
            places = game_location.linux_locations(root / 'home', mounts)
            self.assertEqual(game_location.discover_games(places), sorted(games, key=lambda p: str(p).casefold()))


if __name__ == '__main__':
    unittest.main()
