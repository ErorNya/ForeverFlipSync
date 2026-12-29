"""Forever Flip Sync on Linux: the StatusNotifierItem tray icon, starting at login through an XDG autostart
entry, and one copy at a time. Nothing here needs a desktop: the icon's answers are read from the
messages it queues, and the autostart entry goes to a temporary folder."""

__import__('_setup')  # this repository and the addon's test helpers on the path
import os
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

import autostart
import linux_desktop
import single_instance
import sni_tray

try:
    from PIL import Image
except ImportError:
    Image = None

needs_dbus = unittest.skipIf(sni_tray.open_dbus_connection is None or Image is None, 'jeepney and Pillow')


@needs_dbus
class TrayIconTests(unittest.TestCase):
    def setUp(self):
        from jeepney import DBusAddress, new_method_call
        self.DBusAddress, self.new_method_call = DBusAddress, new_method_call
        self.chosen = []
        items = [('Open Forever Flip Sync', lambda: self.chosen.append('open'), True),
                 ('Sync now', lambda: self.chosen.append('sync'), False),
                 None,
                 ('Quit', lambda: self.chosen.append('quit'), False)]
        self.icon = sni_tray.Icon('ForeverFlipSync', Image.new('RGBA', (64, 64), (10, 20, 30, 40)), 'Forever Flip Sync',
                                  items)

    def call(self, path, interface, member, signature=None, body=()):
        """The answer the icon queues for one call: (signature, body)."""
        message = self.new_method_call(self.DBusAddress(path, 'org.example.Tray', interface), member, signature, body)
        message.header.serial = 7
        self.icon.handle(message)
        reply = self.icon._out.get_nowait()
        return reply.header.fields.get(sni_tray.HeaderFields.signature), reply.body

    def test_pixmaps_are_argb_in_network_order_at_tray_sizes(self):
        sizes = [(w, h) for w, h, _ in self.icon.icon]
        self.assertEqual(sizes, [(s, s) for s in sni_tray.PIXMAP_SIZES])
        width, _, data = self.icon.icon[-1]  # the 64-pixel picture as drawn, not resampled
        self.assertEqual(len(data), width * width * 4)
        self.assertEqual(data[:4], bytes((40, 10, 20, 30)), 'alpha first, then red, green, blue')

    def test_the_tray_reads_the_item_and_its_menu(self):
        signature, (props,) = self.call(sni_tray.ITEM_PATH, sni_tray.PROPS_IFACE, 'GetAll', 's', (sni_tray.ITEM_IFACE,))
        self.assertEqual(signature, 'a{sv}')
        self.assertEqual(props['Menu'], ('o', sni_tray.MENU_PATH))
        self.assertEqual(props['Status'], ('s', 'Active'))
        self.assertEqual(props['ToolTip'][1][2], 'Forever Flip Sync')
        _, (_revision, (root, root_props, children)) = self.call(sni_tray.MENU_PATH, sni_tray.MENU_IFACE, 'GetLayout',
                                                                'iias', (0, -1, []))
        self.assertEqual((root, root_props['children-display'][1]), (0, 'submenu'))
        entries = [child[1] for child in children]
        self.assertEqual(entries[0][1]['label'], ('s', 'Open Forever Flip Sync'))
        self.assertEqual(entries[2][1], {'type': ('s', 'separator')})
        self.assertEqual(entries[3][1]['label'], ('s', 'Quit'))

    def test_a_left_click_opens_and_menu_entries_do_what_they_say(self):
        self.call(sni_tray.ITEM_PATH, sni_tray.ITEM_IFACE, 'Activate', 'ii', (0, 0))
        self.call(sni_tray.MENU_PATH, sni_tray.MENU_IFACE, 'Event', 'isvu', (4, 'clicked', ('i', 0), 0))
        self.call(sni_tray.MENU_PATH, sni_tray.MENU_IFACE, 'Event', 'isvu', (2, 'hovered', ('i', 0), 0))
        self.call(sni_tray.MENU_PATH, sni_tray.MENU_IFACE, 'EventGroup', 'a(isvu)', ([(2, 'clicked', ('i', 0), 0)],))
        self.assertEqual(self.chosen, ['open', 'quit', 'sync'])

    def test_an_unknown_call_gets_an_error_not_silence(self):
        self.call(sni_tray.ITEM_PATH, sni_tray.ITEM_IFACE, 'NoSuchMethod')
        message = self.new_method_call(self.DBusAddress('/elsewhere', 'org.example.Tray', 'org.example.X'), 'Do')
        message.header.serial = 8
        self.icon.handle(message)
        error = self.icon._out.get_nowait()
        self.assertEqual(error.header.fields.get(sni_tray.HeaderFields.error_name),
                         'org.freedesktop.DBus.Error.UnknownMethod')

    def test_a_new_picture_or_title_tells_the_tray(self):
        self.icon.conn = object()  # connected: changes are announced
        self.icon.title = 'Forever Flip Sync: synced'
        self.icon.icon = Image.new('RGBA', (48, 48))
        sent = [self.icon._out.get_nowait().header.fields.get(sni_tray.HeaderFields.member) for _ in range(3)]
        self.assertEqual(sent, ['NewTitle', 'NewToolTip', 'NewIcon'])

    def test_a_restarted_tray_gets_the_icon_again(self):
        from jeepney import DBusAddress, new_signal
        self.icon.bus_name = 'org.kde.StatusNotifierItem-1-1'
        signal = new_signal(DBusAddress('/org/freedesktop/DBus', interface='org.freedesktop.DBus'),
                            'NameOwnerChanged', 'sss', (sni_tray.WATCHER_NAME, '', ':1.42'))
        self.icon.handle(signal)
        register = self.icon._out.get_nowait()
        self.assertEqual(register.header.fields.get(sni_tray.HeaderFields.member), 'RegisterStatusNotifierItem')
        self.assertEqual(register.body, ('org.kde.StatusNotifierItem-1-1',))


class AutostartEntryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for p in (patch.object(autostart, 'winreg', None), patch.object(autostart, 'LINUX', True),
                  patch.dict(os.environ, {'XDG_CONFIG_HOME': self.tmp.name})):
            p.start()
            self.addCleanup(p.stop)
        self.entry = pathlib.Path(self.tmp.name) / 'autostart' / autostart.DESKTOP_FILE

    def test_the_entry_is_the_setting(self):
        self.assertTrue(autostart.available())
        self.assertFalse(autostart.enabled())
        autostart.enable()
        self.assertTrue(self.entry.is_file())
        command = autostart.current()
        self.assertTrue(command.endswith('--gui --tray'), command)
        self.assertIn('FF_SYNC_EDITION=', command)
        self.assertIn('foreverflip_sync.py', command)
        autostart.disable()
        autostart.disable()  # already off: nothing to do
        self.assertFalse(self.entry.exists())
        self.assertFalse(autostart.enabled())

    def test_an_entry_the_desktop_turned_off_is_off(self):
        autostart.enable()
        self.entry.write_text(self.entry.read_text(encoding='utf-8') + 'Hidden=true\n', encoding='utf-8')
        self.assertFalse(autostart.enabled())

    def test_the_command_keeps_this_edition(self):
        with patch.object(autostart.edition, 'name', return_value='public'):
            self.assertIn('FF_SYNC_EDITION=public', autostart.linux_command())

    def test_arguments_are_quoted_as_desktop_entries_read_them(self):
        self.assertEqual(linux_desktop.quote('/usr/bin/python3'), '/usr/bin/python3')
        self.assertEqual(linux_desktop.quote('/home/me/World of Warcraft/x.py'), '"/home/me/World of Warcraft/x.py"')
        self.assertEqual(linux_desktop.quote('a"b'), '"a\\\\"b"')
        self.assertEqual(linux_desktop.quote('50%'), '50%%')


@unittest.skipUnless(sys.platform.startswith('linux'), 'Linux only')
class OneCopyOnLinuxTests(unittest.TestCase):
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
        again = single_instance.Instance(name)
        try:
            self.assertTrue(again.first, 'the name is free once the first copy closes')
        finally:
            again.close()


if __name__ == '__main__':
    unittest.main()
