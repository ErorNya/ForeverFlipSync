"""The tray icon on Linux: a StatusNotifierItem over D-Bus, the tray of KDE Plasma, and of GNOME with
the AppIndicator extension, Xfce, Cinnamon and others. It is plain Python over jeepney: pystray's Linux
icons need PyGObject, which the Python Sync runs on does not have, and its X11 fallback has no menu,
so Quit could not be reached.

`Icon` acts as much of a pystray icon as tray.Tray uses: `run(setup)` on a thread of its own, `icon`
and `title` to change, `notify()` and `stop()`. Every D-Bus message is sent and read on that thread;
the other threads only queue what is to be sent. A menu choice calls its action on that thread too,
and tray.Tray's actions only hand a word to the window's queue."""

from __future__ import annotations

import itertools
import os
import pathlib
import queue
import sys
import threading

try:
    from jeepney import (DBusAddress, HeaderFields, MatchRule, MessageFlag, MessageType, new_error,
                         new_method_call, new_method_return, new_signal)
    from jeepney.bus_messages import message_bus
    from jeepney.io.blocking import open_dbus_connection
except ImportError:  # not Linux, or a Python without jeepney: no icon of this kind
    open_dbus_connection = None

WATCHER_NAME = 'org.kde.StatusNotifierWatcher'
ITEM_PATH, MENU_PATH = '/StatusNotifierItem', '/MenuBar'
ITEM_IFACE, MENU_IFACE = 'org.kde.StatusNotifierItem', 'com.canonical.dbusmenu'
PROPS_IFACE = 'org.freedesktop.DBus.Properties'
PIXMAP_SIZES = (22, 32, 48, 64)  # panels pick the nearest; Plasma's default panel draws 22 to 32
POLL = 0.2  # seconds the loop waits for a message before it sends what other threads queued
_names = itertools.count(1)


def available() -> bool:
    """A session bus with a tray on it (the watcher of StatusNotifierItems)."""
    if open_dbus_connection is None or not sys.platform.startswith('linux'):
        return False
    try:
        with open_dbus_connection(bus='SESSION', auth_timeout=1.0) as conn:
            reply = conn.send_and_get_reply(message_bus.NameHasOwner(WATCHER_NAME), timeout=1.0)
            return bool(reply.body and reply.body[0])
    except Exception:  # no session bus, or none that answers: the window closes as before
        return False


def pixmaps(image, sizes=PIXMAP_SIZES) -> list:
    """The icon as the protocol carries it: (width, height, ARGB32 bytes in network order) for each size."""
    from PIL import Image
    base = image.convert('RGBA')
    out = []
    for size in sizes:
        picture = base if base.size == (size, size) else base.resize((size, size), Image.Resampling.LANCZOS)
        rgba = picture.tobytes()
        argb = bytearray(len(rgba))
        argb[0::4], argb[1::4], argb[2::4], argb[3::4] = rgba[3::4], rgba[0::4], rgba[1::4], rgba[2::4]
        out.append((size, size, bytes(argb)))
    return out


def _label(text: str) -> str:
    return text.replace('_', '__')  # dbusmenu reads one underscore as an access key


class Unknown(Exception):
    """A call this icon does not answer."""


class Icon:
    """`items`: (label, action, default) for each menu entry, None for a separator. The default
    entry's action also runs on a left click of the icon."""

    def __init__(self, name: str, image, title: str, items):
        self.name, self.items = name, list(items)
        self._pixmaps, self._title = pixmaps(image), title
        self.visible = False
        self.conn = None
        self.bus_name = ''
        self._out: queue.SimpleQueue = queue.SimpleQueue()
        self._stopped = threading.Event()
        self.revision = 1

    # What tray.Tray changes from the window's thread

    @property
    def icon(self):
        return self._pixmaps

    @icon.setter
    def icon(self, image):
        self._pixmaps = pixmaps(image)
        self._signal('NewIcon')

    @property
    def title(self) -> str:
        return self._title

    @title.setter
    def title(self, text: str):
        self._title = text
        self._signal('NewTitle')
        self._signal('NewToolTip')

    def notify(self, message: str, title: str = '') -> None:
        if open_dbus_connection is None:
            return
        address = DBusAddress('/org/freedesktop/Notifications', 'org.freedesktop.Notifications',
                              'org.freedesktop.Notifications')
        self._out.put(new_method_call(address, 'Notify', 'susssasa{sv}i',
                                      (title or self._title, 0, '', title or self._title, message, [], {}, -1)))

    def stop(self) -> None:
        """The loop ends within POLL seconds and closes its connection, which takes the icon away."""
        self._stopped.set()

    def _signal(self, member: str) -> None:
        if self.conn is not None:
            self._out.put(new_signal(DBusAddress(ITEM_PATH, interface=ITEM_IFACE), member))

    # Running

    def start(self) -> bool:
        """Connects and registers the icon. False when there is no tray to show it in."""
        if open_dbus_connection is None:
            return False
        try:
            conn = open_dbus_connection(bus='SESSION', auth_timeout=1.0)
        except Exception:
            return False
        try:
            name = f'org.kde.StatusNotifierItem-{os.getpid()}-{next(_names)}'
            reply = conn.send_and_get_reply(message_bus.RequestName(name, 4), timeout=2.0)  # 4: do not queue
            owner = conn.send_and_get_reply(message_bus.NameHasOwner(WATCHER_NAME), timeout=2.0)
            if not (reply.body and reply.body[0] == 1 and owner.body and owner.body[0]):
                conn.close()
                return False
            # A tray that restarts (Plasma does after a crash) forgets its icons: register again then.
            rule = MatchRule(type='signal', sender='org.freedesktop.DBus', interface='org.freedesktop.DBus',
                             member='NameOwnerChanged', path='/org/freedesktop/DBus')
            rule.add_arg_condition(0, WATCHER_NAME)
            conn.send_and_get_reply(message_bus.AddMatch(rule), timeout=2.0)
        except Exception:
            conn.close()
            return False
        self.conn, self.bus_name = conn, name
        self._register()
        return True

    def _register(self) -> None:
        # Not waited for: the tray may ask for the icon's properties before it answers.
        watcher = DBusAddress('/StatusNotifierWatcher', WATCHER_NAME, WATCHER_NAME)
        self._out.put(new_method_call(watcher, 'RegisterStatusNotifierItem', 's', (self.bus_name,)))

    def run(self, setup=None) -> None:
        if self.conn is None and not self.start():
            raise RuntimeError('no tray on this desktop')
        if setup is not None:
            setup(self)
        conn = self.conn
        try:
            while not self._stopped.is_set():
                while True:
                    try:
                        conn.send(self._out.get_nowait())
                    except queue.Empty:
                        break
                try:
                    message = conn.receive(timeout=POLL)
                except TimeoutError:
                    continue
                self.handle(message)
        finally:
            self.conn = None
            conn.close()

    def handle(self, message) -> None:
        header = message.header
        fields = header.fields
        if header.message_type == MessageType.signal:
            body = message.body
            if fields.get(HeaderFields.member) == 'NameOwnerChanged' and body[0] == WATCHER_NAME and body[2]:
                self._register()
            return
        if header.message_type != MessageType.method_call:
            return  # the answers to what this icon sent: nothing waits for them
        wants_reply = not (header.flags & MessageFlag.no_reply_expected)
        try:
            answer = self.dispatch(fields.get(HeaderFields.path), fields.get(HeaderFields.interface),
                                   fields.get(HeaderFields.member), message.body)
        except Unknown as error:
            if wants_reply:
                self._out.put(new_error(message, 'org.freedesktop.DBus.Error.UnknownMethod', 's', (str(error),)))
            return
        if wants_reply:
            signature, body = answer if answer is not None else (None, ())
            self._out.put(new_method_return(message, signature, body))

    # Answers

    def dispatch(self, path, interface, member, args):
        """(signature, body) of the answer, None for an empty one; Unknown for a call this icon lacks."""
        if member == 'Ping':
            return None
        if member == 'GetMachineId':
            return 's', (_machine_id(),)
        if member == 'Introspect':
            return 's', (_introspection(path),)
        if interface == PROPS_IFACE or member in ('Get', 'GetAll', 'Set') and interface is None:
            props = self.item_properties() if path == ITEM_PATH else self.menu_properties() if path == MENU_PATH \
                else None
            if props is None:
                raise Unknown(f'no object at {path}')
            if member == 'GetAll':
                return 'a{sv}', (props,)
            if member == 'Get' and args[1] in props:
                return 'v', (props[args[1]],)
            raise Unknown(f'{member} {args[1] if len(args) > 1 else ""}')
        if path == ITEM_PATH:
            if member in ('Activate', 'SecondaryActivate'):
                self.activate(None)
                return None
            if member in ('ContextMenu', 'Scroll', 'ProvideXdgActivationToken'):
                return None  # the tray shows the menu at MENU_PATH itself
        if path == MENU_PATH:
            if member == 'GetLayout':
                return 'u(ia{sv}av)', (self.revision, self.layout(args[0]))
            if member == 'GetGroupProperties':
                return 'a(ia{sv})', ([(i, self.entry_properties(i)) for i in args[0] if self.known(i)],)
            if member == 'GetProperty':
                props = self.entry_properties(args[0])
                if args[1] in props:
                    return 'v', (props[args[1]],)
                raise Unknown(f'{args[1]} of entry {args[0]}')
            if member == 'Event':
                if args[1] == 'clicked':
                    self.activate(args[0])
                return None
            if member == 'EventGroup':
                for entry, event, _data, _time in args[0]:
                    if event == 'clicked':
                        self.activate(entry)
                return 'ai', ([],)
            if member == 'AboutToShow':
                return 'b', (False,)
            if member == 'AboutToShowGroup':
                return 'aiai', ([], [])
        raise Unknown(f'{interface}.{member} at {path}')

    def activate(self, entry) -> None:
        """Runs a menu entry's action (entries count from 1); None: the default entry's."""
        for i, item in enumerate(self.items, 1):
            if item is not None and (i == entry or entry is None and item[2]):
                item[1]()
                return

    def known(self, entry: int) -> bool:
        return entry == 0 or 1 <= entry <= len(self.items)

    def entry_properties(self, entry: int) -> dict:
        if entry == 0:
            return {'children-display': ('s', 'submenu')}
        if not self.known(entry):
            return {}
        item = self.items[entry - 1]
        if item is None:
            return {'type': ('s', 'separator')}
        return {'label': ('s', _label(item[0])), 'enabled': ('b', True), 'visible': ('b', True)}

    def layout(self, entry: int):
        if entry != 0:
            return entry, self.entry_properties(entry), []
        children = [('(ia{sv}av)', (i, self.entry_properties(i), [])) for i in range(1, len(self.items) + 1)]
        return 0, self.entry_properties(0), children

    def item_properties(self) -> dict:
        nothing = ('a(iiay)', [])
        return {
            'Category': ('s', 'ApplicationStatus'), 'Id': ('s', self.name), 'Title': ('s', self._title),
            'Status': ('s', 'Active'), 'WindowId': ('i', 0), 'IconName': ('s', ''), 'IconThemePath': ('s', ''),
            'IconPixmap': ('a(iiay)', self._pixmaps), 'OverlayIconName': ('s', ''), 'OverlayIconPixmap': nothing,
            'AttentionIconName': ('s', ''), 'AttentionIconPixmap': nothing, 'AttentionMovieName': ('s', ''),
            'ToolTip': ('(sa(iiay)ss)', ('', [], self._title, '')), 'ItemIsMenu': ('b', False),
            'Menu': ('o', MENU_PATH),
        }

    def menu_properties(self) -> dict:
        return {'Version': ('u', 3), 'TextDirection': ('s', 'ltr'), 'Status': ('s', 'normal'),
                'IconThemePath': ('as', [])}


def _machine_id() -> str:
    for path in ('/etc/machine-id', '/var/lib/dbus/machine-id'):
        try:
            return pathlib.Path(path).read_text(encoding='ascii').strip()
        except OSError:
            continue
    return ''


def _introspection(path) -> str:
    peer = ('<interface name="org.freedesktop.DBus.Peer"><method name="Ping"/><method name="GetMachineId">'
            '<arg type="s" direction="out"/></method></interface>')
    props = ('<interface name="org.freedesktop.DBus.Properties"><method name="Get"><arg type="s" direction="in"/>'
             '<arg type="s" direction="in"/><arg type="v" direction="out"/></method><method name="GetAll">'
             '<arg type="s" direction="in"/><arg type="a{sv}" direction="out"/></method></interface>')
    if path == ITEM_PATH:
        own = (f'<interface name="{ITEM_IFACE}"><method name="Activate"><arg type="i"/><arg type="i"/></method>'
               '<method name="SecondaryActivate"><arg type="i"/><arg type="i"/></method>'
               '<method name="ContextMenu"><arg type="i"/><arg type="i"/></method>'
               '<method name="Scroll"><arg type="i"/><arg type="s"/></method>'
               '<signal name="NewIcon"/><signal name="NewTitle"/><signal name="NewToolTip"/></interface>')
    elif path == MENU_PATH:
        own = (f'<interface name="{MENU_IFACE}"><method name="GetLayout"><arg type="i" direction="in"/>'
               '<arg type="i" direction="in"/><arg type="as" direction="in"/><arg type="u" direction="out"/>'
               '<arg type="(ia{sv}av)" direction="out"/></method><method name="Event"><arg type="i" direction="in"/>'
               '<arg type="s" direction="in"/><arg type="v" direction="in"/><arg type="u" direction="in"/></method>'
               '<method name="AboutToShow"><arg type="i" direction="in"/><arg type="b" direction="out"/></method>'
               '</interface>')
    else:
        children = '' if path not in ('/', None) else '<node name="StatusNotifierItem"/><node name="MenuBar"/>'
        return f'<node>{peer}{children}</node>'
    return f'<node>{peer}{props}{own}</node>'
