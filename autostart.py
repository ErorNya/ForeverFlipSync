"""Starting Forever Flip Sync at sign-in, hidden in the tray. On Windows: a value in the user's own Run
key (HKCU, no admin rights). On Linux: an XDG autostart entry, ~/.config/autostart/forever-flip-sync.desktop,
which KDE Plasma, GNOME, Xfce and the others read at login. The entry itself is the setting: what the
system will run is what the switch shows, also after the entry was turned off in Task Manager's Startup
tab or the desktop's Autostart settings."""

from __future__ import annotations

import os
import pathlib
import re
import subprocess
import sys

import edition
import linux_desktop

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
# Task Manager's Startup tab leaves the Run value alone and writes its on or off here, under the same name.
APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
NAME = "ForeverFlipSync"
DESKTOP_FILE = "forever-flip-sync.desktop"

try:
    import winreg
except ImportError:  # not Windows
    winreg = None

LINUX = sys.platform.startswith("linux")
# The switch and the log name the system's own moment.
WHEN = "with Windows" if not LINUX else "at login"
LABEL = f"Start in tray {WHEN}"


def available() -> bool:
    return (winreg is not None and os.name == "nt") or (winreg is None and LINUX)


def _desktop_entry(environ=os.environ) -> pathlib.Path:
    base = environ.get("XDG_CONFIG_HOME") or str(pathlib.Path.home() / ".config")
    return pathlib.Path(base) / "autostart" / DESKTOP_FILE


def linux_command(script=None) -> str:
    """What the desktop runs at login, the window hidden in the tray: the packaged file, or this Python with
    this script in the edition running now (a source run is the full build unless FF_SYNC_EDITION says
    otherwise)."""
    if script is None and getattr(sys, "frozen", False):
        return f"{linux_desktop.quote(str(pathlib.Path(sys.executable).resolve()))} --tray"
    script = script or pathlib.Path(__file__).resolve().with_name("foreverflip_sync.py")
    parts = ["env", f"FF_SYNC_EDITION={edition.name()}", str(pathlib.Path(sys.executable).absolute()),
             str(script), "--gui", "--tray"]
    return " ".join(linux_desktop.quote(part) for part in parts)


def _desktop_text(cmd: str) -> str:
    assets = pathlib.Path(__file__).resolve().with_name("assets")
    icon = assets / "app" / "dark-256.png"
    lines = ["[Desktop Entry]", "Type=Application", "Name=Forever Flip Sync",
             "Comment=Keeps Forever Flip's auction prices up to date", f"Exec={cmd}", "Terminal=false",
             "X-GNOME-Autostart-enabled=true"]
    if icon.is_file():
        # A packaged build's own picture lies in a folder that goes when it ends.
        named = linux_desktop.save_icon(assets) if getattr(sys, "frozen", False) else icon
        lines.insert(4, f"Icon={named}")
    return "\n".join(lines) + "\n"


def command(executable=None, script=None) -> str:
    """The command Windows runs at sign-in: the packaged helper, or pythonw with this script."""
    if executable is None and getattr(sys, "frozen", False):
        executable = sys.executable
    if executable is not None:
        parts = [str(pathlib.Path(executable).resolve())]
    else:
        python = pathlib.Path(sys.executable)
        windowless = python.with_name("pythonw.exe")  # no console window at sign-in
        script = script or pathlib.Path(__file__).resolve().with_name("foreverflip_sync.py")
        parts = [str(windowless if windowless.exists() else python), str(script)]
    return subprocess.list2cmdline(parts + ["--tray"])


def _value(key_name: str):
    """This helper's value under a key of the user's registry, None when there is none."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_name) as key:
            return winreg.QueryValueEx(key, NAME)[0]
    except OSError:
        return None


def _turned_off() -> bool:
    """Whether Task Manager keeps Windows from running the entry: an odd first byte (3 or 7) says off."""
    mark = _value(APPROVED_KEY)
    return isinstance(mark, bytes) and bool(mark) and mark[0] % 2 == 1


def _register(cmd: str) -> None:
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, cmd)


def current() -> str | None:
    """The command the system runs at sign-in, None when it runs none."""
    if not available():
        return None
    if winreg is None:
        try:
            text = _desktop_entry().read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None
        # A desktop turns an entry off by Hidden=true (or GNOME's own key) instead of removing it.
        if re.search(r"^(Hidden=true|X-GNOME-Autostart-enabled=false)\s*$", text, re.M):
            return None
        found = re.search(r"^Exec=(.*)$", text, re.M)
        return found.group(1).strip() if found else None
    value = _value(RUN_KEY)
    return None if value is None or _turned_off() else str(value)


def starts(executable: pathlib.Path) -> bool:
    """Whether the Linux entry, on or turned off, starts this program."""
    try:
        text = _desktop_entry().read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    return f"Exec={linux_desktop.quote(str(executable))} --tray" in text.splitlines()


def enabled() -> bool:
    return current() is not None


def enable(cmd: str | None = None) -> None:
    if winreg is None:
        linux_desktop.write(_desktop_entry(), _desktop_text(cmd or linux_command()).encode("utf-8"))
        return
    _register(cmd or command())
    if _turned_off():
        _delete(APPROVED_KEY)


def disable() -> None:
    if winreg is None:
        try:
            _desktop_entry().unlink()
        except FileNotFoundError:
            pass
        return
    _delete(RUN_KEY)


def _delete(key_name: str) -> None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_name, 0, winreg.KEY_SET_VALUE) as key:
            try:
                winreg.DeleteValue(key, NAME)
            except FileNotFoundError:
                pass
    except FileNotFoundError:
        pass


def refresh() -> bool:
    """When it is on, points the entry at this helper (it may have been moved or replaced by an
    update). True when the entry was changed. Only the packaged helper does it: a run from the
    sources (development, tests) never takes the entry over from the installed one."""
    if not getattr(sys, "frozen", False):
        return False
    # Only the command changes: an entry turned off in Task Manager stays off.
    linux = winreg is None
    old = current() if linux else _value(RUN_KEY)
    if old is None or old == (linux_command() if linux else command()):
        return False
    if linux:
        enable()
    else:
        _register(command())
    return True
