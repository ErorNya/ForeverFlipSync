"""The window from 25 December to 4 January: the coin, the caption and the background."""
__import__('_setup')  # this repository and the addon's test helpers on the path
import argparse
import datetime
import pathlib
import tempfile
import unittest
from unittest.mock import patch

import foreverflip_sync as helper
import season
import sync_gui
import theme


class SeasonDates(unittest.TestCase):
    def test_the_greeting_follows_the_local_date(self):
        for day, text in (((2026, 12, 24), None), ((2026, 12, 25), 'Happy Winter Veil'),
                          ((2026, 12, 31), 'Happy Winter Veil'), ((2027, 1, 1), 'Happy New Year'),
                          ((2027, 1, 4), 'Happy New Year'), ((2027, 1, 5), None), ((2026, 7, 25), None)):
            self.assertEqual(season.greeting(datetime.date(*day)), text, day)

    def test_every_winter_picture_is_there(self):
        for name in ('coin-40', 'coin-48', 'coin-64', 'coin-96', 'coin-128', 'background-dark', 'background-light'):
            self.assertTrue((sync_gui.ASSETS/'winter'/f'{name}.png').is_file(), name)


class SeasonWindow(unittest.TestCase):
    def setUp(self):
        try:
            self.root = sync_gui.tk.Tk()
        except sync_gui.tk.TclError as error:
            self.skipTest(f'no display: {error}')
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.images = sync_gui.Images(self.root, sync_gui.Scale(self.root))

    def window(self):
        args = argparse.Namespace(paused=True, download_only=False, upload=False, game=None, repo=None)
        with patch.object(sync_gui.autostart, 'enabled', return_value=False), \
                patch.object(sync_gui.SyncWindow, 'discover'), patch.object(sync_gui.SyncWindow, 'check_account'):
            return sync_gui.SyncWindow(self.root, args, {}, pathlib.Path(self.tmp.name), helper)

    def test_the_header_greets_only_in_the_season(self):
        w = self.window()

        def letters():
            w.draw_header(w.s(1000))
            return ''.join(w.bg.itemcget(i, 'text') for i in w.bg.find_withtag('header') if w.bg.type(i) == 'text')
        with patch.object(season, 'greeting', return_value=None):
            self.assertIn('PRICES', letters())
        with patch.object(season, 'greeting', return_value='Happy New Year'):
            text = letters()
        self.assertIn('HAPPY', text)
        self.assertNotIn('PRICES', text)

    def test_an_open_window_follows_the_season(self):
        w = self.window()
        with patch.object(w, 'draw_background') as background, patch.object(w, 'draw_header') as header, \
                patch.object(self.root, 'after'), patch.object(w, 'request_layout') as asked:
            for words in ('Happy New Year', None):
                with self.subTest(words=words), patch.object(season, 'greeting', return_value=words):
                    w.layout()
                    background.reset_mock()
                    header.reset_mock()
                    asked.reset_mock()  # on Linux a size event asks for a layout while this one is drawn
                    w.watch_theme()
                    asked.assert_not_called()
                with patch.object(season, 'greeting', return_value='Happy Winter Veil'):
                    w.watch_theme()
                    asked.assert_called_once()
                    w.layout_now()
                background.assert_called_once()
                header.assert_called_once()

    def test_only_the_coin_and_the_background_change(self):
        for name in theme.NAMES:
            sync_gui.C.use(name)
            with patch.object(season, 'greeting', return_value=None):
                coin, icon, tile = self.images.coin(48), self.images.app_icon(48), self.images.texture()
            with patch.object(season, 'greeting', return_value='Happy Winter Veil'):
                self.assertIsNot(self.images.coin(48), coin)
                self.assertIsNot(self.images.texture(), tile)
                self.assertIs(self.images.app_icon(48), icon, 'the window icon stays')
                self.assertEqual(self.images.coin(48).width(), 48)
            self.assertIs(coin, icon)

    @unittest.skipUnless(sync_gui.smooth.available(), 'Pillow draws the snowflake')
    def test_a_snowflake_turns_while_sync_works(self):
        w = self.window()
        for words, arms in (('Happy New Year', 18), (None, 0)):
            lines, real = [], sync_gui.smooth.Surface.create_line
            with patch.object(season, 'greeting', return_value=words), \
                    patch.object(sync_gui.smooth.Surface, 'create_line',
                                 lambda p, *a, **k: (lines.append(a), real(p, *a, **k))):
                w.tone('busy')
                w.spin_angle = 180
                lines.clear()
                w.show_spinner()
                w.spin_angle = 183  # half a degree of the snowflake: the same picture
                shown = w.spin_image
                w.show_spinner()
            self.assertEqual(len(lines), arms)
            self.assertIs(w.spin_image, shown)

    def test_a_missing_winter_picture_leaves_the_usual_coin(self):
        self.images.folder = pathlib.Path(self.tmp.name)
        with patch.object(season, 'greeting', return_value='Happy Winter Veil'):
            self.assertIsNone(self.images.coin(48))
            self.assertIsNone(self.images.texture())


if __name__ == '__main__':
    unittest.main()
