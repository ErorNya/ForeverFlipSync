"""What Forever Flip Sync needs from a Linux desktop: its entry and icon in the application menu, the light
or dark mode, the scale of the screen, opening a folder, and the three things a packaged one-file build has
to settle when it starts (see settle)."""

from __future__ import annotations

import ctypes
import os
import pathlib
import re
import subprocess
import sys
import threading

LINUX = sys.platform.startswith("linux")
APP = "forever-flip-sync"  # the menu entry, the icon and the window's class
MENU_FILE = APP + ".desktop"
ICON_SIZES = (48, 128, 256)


def quote(arg: str) -> str:
    """One argument of a desktop entry's Exec line (the Desktop Entry Specification's quoting)."""
    arg = arg.replace("%", "%%")
    if re.fullmatch(r"[A-Za-z0-9_@%+=:,./-]+", arg):
        return arg
    quoted = re.sub(r'(["`$\\])', r"\\\1", arg)
    return '"' + quoted.replace("\\", "\\\\") + '"'


def data_home() -> pathlib.Path:
    """The specification ignores a relative XDG_DATA_HOME, and so does this."""
    given = pathlib.Path(os.environ.get("XDG_DATA_HOME") or "")
    return given if given.is_absolute() else pathlib.Path.home() / ".local" / "share"


def write(path: pathlib.Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def menu_path() -> pathlib.Path:
    return data_home() / "applications" / MENU_FILE


def icon_paths() -> dict[int, pathlib.Path]:
    return {size: data_home() / "icons" / "hicolor" / f"{size}x{size}" / "apps" / f"{APP}.png" for size in ICON_SIZES}


def save_icon(assets: pathlib.Path) -> str:
    """Copies the icon into the user's icon theme and returns its name for a desktop entry. A packaged build
    unpacks its own pictures into a temporary folder, so an entry cannot point at them."""
    for size, path in icon_paths().items():
        write(path, (assets / "app" / f"dark-{size}.png").read_bytes())
    return APP


def menu_text(executable: pathlib.Path) -> str:
    run = quote(str(executable))
    return "\n".join((
        "[Desktop Entry]", "Type=Application", "Name=Forever Flip Sync",
        "Comment=Auction prices and updates for the WoW addon Forever Flip",
        f"Exec={run}", f"Icon={APP}", "Terminal=false", "Categories=Utility;",
        f"StartupWMClass={APP.capitalize()}", "Actions=uninstall;", "",
        "[Desktop Action uninstall]", "Name=Uninstall", f"Exec={run} --uninstall", ""))


def menu_target() -> pathlib.Path | None:
    """The program the menu entry starts, None without an entry this module wrote."""
    try:
        text = menu_path().read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    found = re.search(r"^Exec=(.*)$", text, re.M)
    if not found or "Name=Forever Flip Sync\n" not in text:
        return None
    raw = found.group(1).strip()
    if raw.startswith('"') and raw.endswith('"'):
        raw = re.sub(r"\\(.)", r"\1", raw[1:-1].replace("\\\\", "\\"))
    return pathlib.Path(raw.replace("%%", "%"))


def add_menu(executable: pathlib.Path, assets: pathlib.Path) -> pathlib.Path | None:
    """The menu entry for `executable`; None when the menu already starts another copy that is still there."""
    path = menu_path()
    other = menu_target()
    if path.is_symlink() or path.exists() and other is None:
        return None
    if other is not None and other != executable and other.is_file():
        return None
    save_icon(assets)
    write(path, menu_text(executable).encode("utf-8"))
    return path


def remove_menu(executable: pathlib.Path) -> None:
    """Takes away the entry and the icon, when they belong to `executable`."""
    if menu_target() != executable:
        return
    for path in (menu_path(), *icon_paths().values()):
        path.unlink(missing_ok=True)


def open_folder(path: str) -> None:
    """In the file manager. The webbrowser module would show a folder in the browser."""
    subprocess.Popen(["xdg-open", path], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def dpi(resources: str | None = None) -> float | None:
    """Xft.dpi, where desktops write the scale of the screen for X11 programs: Tk 8.6 reads the size the
    monitor reports instead, which XWayland makes up, and the window came out tiny on a scaled screen."""
    text = _x_resources() if resources is None else resources
    found = re.search(r"^Xft\.dpi:\s*([0-9]+(?:\.[0-9]+)?)\s*$", text, re.M)
    value = float(found.group(1)) if found else 0
    return value if 48 <= value <= 768 else None


def _x_resources() -> str:
    if not LINUX:
        return ""
    try:
        x11 = ctypes.CDLL("libX11.so.6")
    except OSError:
        return ""
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x11.XResourceManagerString.restype = ctypes.c_char_p
    x11.XResourceManagerString.argtypes = x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
    display = x11.XOpenDisplay(None)
    if not display:
        return ""
    try:
        return (x11.XResourceManagerString(display) or b"").decode("utf-8", "replace")
    finally:
        x11.XCloseDisplay(display)


class ColorScheme:
    """The desktop's light or dark mode from its settings portal (org.freedesktop.appearance), kept current by
    the portal's own signal. A thread asks, because at login the portal can take seconds to answer; until it
    has, and on a desktop without a preference, `mode` is None."""

    PORTAL = ("/org/freedesktop/portal/desktop", "org.freedesktop.portal.Desktop", "org.freedesktop.portal.Settings")
    KEY = ("org.freedesktop.appearance", "color-scheme")
    MODES = {1: "dark", 2: "light"}

    def __init__(self):
        self.mode, self._thread, self._answered = None, None, threading.Event()

    def read(self) -> str | None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="color-scheme", daemon=True)
            self._thread.start()
            self._answered.wait(0.3)  # the usual answer comes in milliseconds: no flash of the other theme
        return self.mode

    def take(self, value) -> None:
        while isinstance(value, tuple) and len(value) == 2 and isinstance(value[0], str):
            value = value[1]  # a D-Bus variant, which older portals wrap twice
        self.mode = self.MODES.get(value)

    def _run(self) -> None:
        try:
            from jeepney import DBusAddress, HeaderFields, MatchRule, MessageType, new_method_call
            from jeepney.bus_messages import message_bus
            from jeepney.io.blocking import open_dbus_connection
            path, name, interface = self.PORTAL
            with open_dbus_connection(bus="SESSION", auth_timeout=5.0) as conn:
                conn.send_and_get_reply(message_bus.AddMatch(MatchRule(
                    type="signal", interface=interface, member="SettingChanged", path=path)), timeout=5.0)
                reply = conn.send_and_get_reply(new_method_call(
                    DBusAddress(path, name, interface), "Read", "ss", self.KEY), timeout=60.0)
                if reply.header.message_type == MessageType.method_return:
                    self.take(reply.body[0])
                self._answered.set()
                while True:
                    message = conn.receive()
                    if (message.header.message_type == MessageType.signal
                            and message.header.fields.get(HeaderFields.member) == "SettingChanged"
                            and tuple(message.body[:2]) == self.KEY):
                        self.take(message.body[2])
        except Exception:  # no portal, no bus, or the session ends: the last known mode stays
            pass
        finally:
            self._answered.set()


color_scheme = ColorScheme()


_held = None


def settle() -> None:
    """Once at the start of a packaged build. Programs it starts (the browser, gh, its own next version) get
    the library path the user has, not the one of this build's bundled libraries. The folder it unpacked
    into stays locked, because systemd clears files older than ten days out of /tmp and Sync can stay in the
    tray for longer: it leaves out what is locked."""
    global _held
    if not LINUX or not hasattr(sys, "_MEIPASS"):
        return
    before = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
    if before:
        os.environ["LD_LIBRARY_PATH"] = before
    else:
        os.environ.pop("LD_LIBRARY_PATH", None)
    try:
        import fcntl
        _held = os.open(sys._MEIPASS, os.O_RDONLY)
        fcntl.flock(_held, fcntl.LOCK_SH)
    except OSError:
        pass
