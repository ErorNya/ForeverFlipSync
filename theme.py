"""The colours of Forever Flip Sync and the Windows theme they follow.

The values come from assets/theme/tokens.json (the design system's "Quiet Terminal 2.0": Dark Graphite
and Light Silver). `Palette` holds the current set; the window reads `palette.panel`, `palette.text` and so
on when it draws, so a change of theme is one call to `palette.use(name)` and a redraw.

Windows has two modes, one for apps and one for the taskbar. The window follows the apps mode, the tray
icon the taskbar mode. A Linux desktop has one, and both follow it. Nothing is changed here, only read.
"""

from __future__ import annotations

import json
import os
import pathlib
import sys

import linux_desktop

ASSETS = pathlib.Path(getattr(sys, '_MEIPASS', pathlib.Path(__file__).resolve().parent))/'assets'
NAMES = ('dark', 'light')
PERSONALIZE = r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize'


def load_tokens(folder: pathlib.Path = ASSETS) -> dict:
    with open(folder/'theme'/'tokens.json', encoding='utf-8') as handle:
        data = json.load(handle)
    return {name: data[name] for name in NAMES}


def _read_mode(value: str, default: str = 'dark') -> str:
    """'light' or 'dark' from one of the Personalize values (1 = light), or from the Linux desktop's
    settings; `default` when unreadable."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, PERSONALIZE) as key:
            return 'light' if winreg.QueryValueEx(key, value)[0] else 'dark'
    except (ImportError, OSError):
        return linux_desktop.LINUX and linux_desktop.color_scheme.read() or default


def system_theme() -> str:
    """The theme of the app: FF_SYNC_THEME ("dark" or "light") wins, else the system's mode for apps."""
    choice = (os.environ.get('FF_SYNC_THEME') or '').lower()
    return choice if choice in NAMES else _read_mode('AppsUseLightTheme')


def taskbar_theme() -> str:
    """The theme of the taskbar, which can differ from the apps': it decides the tray icon's colours."""
    choice = (os.environ.get('FF_SYNC_THEME') or '').lower()
    return choice if choice in NAMES else _read_mode('SystemUsesLightTheme')


class Palette:
    """The current theme's tokens as attributes: `edge` for "panel-edge", `cut` as a number of DIPs."""

    def __init__(self, tokens: dict | None = None):
        self.tokens = dict(tokens or load_tokens())
        self.name = ''
        self.use(system_theme())

    def use(self, name: str) -> bool:
        """Switches to `name`; False when it already was the theme."""
        if name not in self.tokens or name == self.name:
            return False
        self.name = name
        for key, value in self.tokens[name].items():
            key = key.replace('-', '_')
            if isinstance(value, str) and value.endswith('px'):
                value = float(value[:-2])
            elif isinstance(value, str) and value.startswith('.'):
                value = float(value)
            setattr(self, key, value)
        return True

    @property
    def dark(self) -> bool:
        return self.name == 'dark'


def set_title_bar(window, dark: bool) -> bool:
    """Asks Windows to draw the title bar of `window` (a Tk toplevel) in the dark or light style.

    DwmSetWindowAttribute is the documented call: attribute 20 on Windows 10 2004 and later (19 before
    it). The caption colour (35) is Windows 11 only and is left to the system there. Returns False
    where this is not Windows or the call fails; the window is then simply drawn as Windows likes.
    """
    if os.name != 'nt':
        return False
    try:
        import ctypes
        from ctypes import wintypes
        window.update_idletasks()
        user32, dwm = ctypes.windll.user32, ctypes.windll.dwmapi
        user32.GetParent.restype = wintypes.HWND
        hwnd = user32.GetParent(window.winfo_id()) or window.winfo_id()
        value = ctypes.c_int(1 if dark else 0)
        done = False
        for attribute in (20, 19):
            if dwm.DwmSetWindowAttribute(wintypes.HWND(hwnd), attribute, ctypes.byref(value), 4) == 0:
                done = True
                break
        if done:  # repaint the frame now rather than at the next focus change
            flags = 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020  # NOSIZE NOMOVE NOZORDER NOACTIVATE FRAMECHANGED
            user32.SetWindowPos(wintypes.HWND(hwnd), None, 0, 0, 0, 0, flags)
        return done
    except (AttributeError, OSError, ValueError):
        return False
