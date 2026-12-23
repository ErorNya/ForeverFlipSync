"""The Sync helper: one copy at a time, retries that back off, fast reading, the Discord link."""
__import__('_setup')  # this repository and the addon's test helpers on the path
import os
import pathlib
import unittest
from unittest.mock import patch

import ffscan
import foreverflip_sync as helper
import single_instance
import sync_gui


class OneCopyTests(unittest.TestCase):
    @unittest.skipUnless(os.name == 'nt', 'Windows only')
    def test_a_second_start_asks_the_first_to_show(self):
        name = f'ForeverFlipSync-test-{os.getpid()}'
        first = single_instance.Instance(name)
        second = single_instance.Instance(name)
        try:
            self.assertTrue(first.first)
            self.assertFalse(second.first)
            self.assertFalse(first.asked())
            second.ask_to_show()
            self.assertTrue(first.asked())
            self.assertFalse(first.asked(), 'once')
        finally:
            second.close()
            first.close()


    @unittest.skipUnless(os.name == 'nt', 'Windows only')
    def test_a_copy_run_as_administrator_is_seen_though_it_cannot_be_asked(self):
        import ctypes
        from ctypes import wintypes

        class Attributes(ctypes.Structure):
            _fields_ = [('length', wintypes.DWORD), ('descriptor', wintypes.LPVOID), ('inherit', wintypes.BOOL)]
        # Open to the system account only, as an elevated copy's objects are closed to a normal one.
        descriptor = wintypes.LPVOID()
        self.assertTrue(ctypes.windll.advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            ctypes.c_wchar_p('D:(A;;GA;;;SY)'), 1, ctypes.byref(descriptor), None))
        attributes = Attributes(ctypes.sizeof(Attributes), descriptor, False)
        name = f'ForeverFlipSync-test-admin-{os.getpid()}'
        kernel = ctypes.WinDLL('kernel32')
        kernel.CreateMutexW.restype = kernel.CreateEventW.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        held = [kernel.CreateMutexW(ctypes.byref(attributes), False, f'Local\\{name}.mutex'),
                kernel.CreateEventW(ctypes.byref(attributes), False, False, f'Local\\{name}.show')]
        second = single_instance.Instance(name)
        try:
            self.assertTrue(all(held))
            self.assertFalse(second.first)
            self.assertFalse(second.ask_to_show())
        finally:
            second.close()
            for handle in held:
                kernel.CloseHandle(handle)

    def test_a_start_that_cannot_open_the_window_says_where_it_is(self):
        class Held:
            first = False

            def ask_to_show(self):
                return False

            def close(self):
                pass
        for hidden, told in ((False, 1), (True, 0)):
            args = helper.arguments(['--tray'] if hidden else ['--gui'])
            with self.subTest(hidden=hidden), patch.object(single_instance, 'Instance', Held), \
                    patch.object(sync_gui.tk, 'Tk'), patch.object(sync_gui.messagebox, 'showinfo') as said:
                self.assertEqual(sync_gui.launch(args, {}, pathlib.Path('.'), helper), 0)
                self.assertEqual(said.call_count, told)


class RetryTests(unittest.TestCase):
    def test_a_failed_update_check_is_repeated_soon_then_less_often(self):
        waits = [helper.update_retry(n) for n in (1, 2, 3, 8, 500)]
        self.assertEqual(waits, [300, 600, 1200, helper.UPDATE_EVERY, helper.UPDATE_EVERY])

    def test_each_failure_waits_longer_and_success_starts_over(self):
        session = helper.SyncSession(pathlib.Path('game'), 'o/r', {}, pathlib.Path('state'), None, False)
        waits = []
        offline = patch.object(session, 'site_pass')
        offline.start()
        self.addCleanup(offline.stop)
        with patch.object(helper, 'run_once', side_effect=helper.SyncError('x')), \
                patch.object(helper, 'save_json'), patch.object(helper.time, 'monotonic', return_value=0.0):
            for _ in range(7):
                with self.assertRaises(helper.SyncError):
                    session.sync(force=True)
                waits.append(session.retry_at)
        self.assertEqual(waits, [30, 60, 120, 240, 480, 900, 900])
        with patch.object(helper, 'run_once', return_value=0), patch.object(helper, 'save_json'):
            session.sync(force=True)
        self.assertEqual((session.failures, session.retry_at), (0, 0))


class ReadingTests(unittest.TestCase):
    def test_strings_keep_every_escape(self):
        for lua, text in ((r'"a\nb"', 'a\nb'), (r'"a\\n"', 'a\\n'), (r'"say \"hi\""', 'say "hi"'),
                          (r'"end\\"', 'end\\'), (r"'it\'s\t'", "it's\t"), (r'"\65\n"', 'A\n')):
            self.assertEqual(ffscan.lua_assignment('X = ' + lua, 'X'), text, lua)

    def test_houses_are_found_across_pieces(self):
        data = b''.join(b'["R%d-Alliance"] = {\n},\n' % i for i in range(50))
        self.assertEqual(len(helper.scope_keys(data, piece=40)), 50)


class DiscordTests(unittest.TestCase):
    def test_the_link_opens_the_community(self):
        with patch.object(sync_gui.webbrowser, 'open') as opened:
            sync_gui.SyncWindow.open_discord(None)
        opened.assert_called_once_with('https://discord.gg/6MqMFwWHwx')


if __name__ == '__main__':
    unittest.main()
