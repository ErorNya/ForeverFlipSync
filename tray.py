"""The notification-area (tray) icon of Forever Flip Sync: the window can close into it and the helper
keeps syncing and sharing scans in the background.

pystray runs the icon on a thread of its own. Its menu never touches Tk: each choice is handed to
`send` ("open", "sync", "discord" or "quit"), which the window reads from its event queue. Without pystray or
Pillow (a run from the sources without them) `available()` is False and the window closes as before.

On Linux the icon is a StatusNotifierItem (sni_tray), the tray of KDE Plasma and most other desktops:
pystray's Linux icons need PyGObject, and its X11 fallback has no menu to quit from.
"""

from __future__ import annotations

import pathlib
import sys
import threading

try:
    from PIL import Image
except ImportError:  # the packaged helper has it; a source run may not
    Image = None
try:
    import pystray
except ImportError:  # Windows only (requirements-helper.txt)
    pystray = None
import sni_tray

LINUX = sys.platform.startswith('linux')


def available() -> bool:
    if Image is None:
        return False
    if LINUX:
        return sni_tray.available()
    return pystray is not None


class Tray:
    def __init__(self, icon_path, send):
        """`icon_path`: one image file or several to try in turn (the first that opens is used)."""
        paths = [icon_path] if isinstance(icon_path, (str, pathlib.Path)) else list(icon_path)
        self.icon_paths, self.send = [pathlib.Path(p) for p in paths], send
        self.icon = None
        self.told = False  # the "still running" notice is shown once a session

    def image(self):
        for path in self.icon_paths:
            try:
                image = Image.open(path)
                image.load()
                return image
            except (OSError, ValueError):
                continue
        return Image.new('RGB', (64, 64), (119, 117, 255))

    def show(self, notice: str | None = None, always: bool = False) -> bool:
        """Puts the icon in the notification area (once); False when there is no icon to show, so the
        caller does not hide its window with nothing left to bring it back."""
        if not available():
            return False
        if self.icon is not None:
            return True
        try:
            return self._start(notice, always)
        except Exception:  # no notification area backend: the window must stay reachable
            self.icon = None
            return False

    def items(self):
        """The menu: (label, action, default) for each entry, None for the separator."""
        return [
            ('Open Forever Flip Sync', lambda: self.send('open'), True),
            ('Sync now', lambda: self.send('sync'), False),
            ('Community Discord', lambda: self.send('discord'), False),
            None,
            ('Quit', lambda: self.send('quit'), False),
        ]

    def _start(self, notice, always=False):
        if LINUX:
            icon = sni_tray.Icon('ForeverFlipSync', self.image(), 'Forever Flip Sync', self.items())
            if not icon.start():  # no tray on this desktop: the window stays
                return False
            self.icon = icon
        else:
            menu = pystray.Menu(*(pystray.Menu.SEPARATOR if item is None else
                                  pystray.MenuItem(item[0], item[1], default=item[2]) for item in self.items()))
            self.icon = pystray.Icon('ForeverFlipSync', self.image(), 'Forever Flip Sync', menu)

        def run():
            icon = self.icon

            def ready(_icon):
                icon.visible = True
                if notice and (always or not self.told):
                    self.told = self.told or not always
                    try:
                        icon.notify(notice, 'Forever Flip Sync')
                    except Exception:  # a notice is a courtesy; the icon works without it
                        pass
            try:
                icon.run(setup=ready)
            except Exception:
                if self.icon is icon:
                    self.icon = None
        threading.Thread(target=run, name='tray', daemon=True).start()
        return True

    def set_icon(self, icon_path):
        """Changes the picture (the status, or the taskbar's colours): at once when the icon is up, and
        for the next time it is shown."""
        paths = [icon_path] if isinstance(icon_path, (str, pathlib.Path)) else list(icon_path)
        self.icon_paths = [pathlib.Path(p) for p in paths]
        icon = self.icon
        if icon is not None:
            try:
                icon.icon = self.image()
            except Exception:  # the old picture stays
                pass

    def notify(self, message: str) -> bool:
        """A notice from the icon (a Windows toast). With the window open there is no icon, so one
        is put up for it; it stays until the window comes back from the tray or closes."""
        if self.icon is None:
            return self.show(message, always=True)
        try:
            self.icon.notify(message, 'Forever Flip Sync')
            return True
        except Exception:  # a notice is a courtesy; the icon works without it
            return False

    def title(self, text: str):
        """The tooltip of the icon: the current status."""
        if self.icon is not None:
            try:
                self.icon.title = f'Forever Flip Sync: {text}'[:127]
            except Exception:  # the icon keeps its last tooltip
                pass

    def hide(self):
        icon, self.icon = self.icon, None
        if icon is not None:
            try:
                icon.stop()
            except Exception:  # an icon whose loop already ended is gone anyway
                pass
