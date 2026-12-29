r"""Puts the Sync code and the addon's test helpers on the import path.

Several Sync tests run the addon's real Lua through the addon checkout's tests/test_addon.py.
The addon is looked for in FF_ADDON, beside this repository (..\addon) and inside it
(addon\, where CI checks it out). Its tests folder goes last on the path, so a module name
both repositories use resolves to this one."""

import os
import pathlib
import sys
from pathlib import Path

ROOT = pathlib.Path(__file__).resolve().parent.parent


def find_addon():
    for place in (os.environ.get('FF_ADDON'), ROOT.parent / 'addon', ROOT / 'addon'):
        if place and (pathlib.Path(place) / 'ForeverFlip' / 'ForeverFlip.toc').is_file():
            return pathlib.Path(place).resolve()
    raise ImportError(r'These tests need the Forever Flip addon checkout: clone it beside this '
                      r'repository as ..\addon, or set FF_ADDON to its folder.')


ADDON = find_addon()
# The addon's release tools read the version names from Sync (its tools/version_names.py): they read
# them from this checkout, wherever the addon sits.
os.environ['FF_SYNC'] = str(ROOT)
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ADDON / 'tests') not in sys.path:
    sys.path.append(str(ADDON / 'tests'))

# Sync keeps files under %APPDATA%\ForeverFlipSync (config.json, houses.json): the tests get a
# folder of their own, so a run never writes into the player's real settings.
import atexit
import shutil
import tempfile

_APPDATA = tempfile.mkdtemp(prefix='ffsync-tests-')
os.environ['APPDATA'] = _APPDATA
# The same for the application menu and the start at login on Linux.
os.environ['XDG_DATA_HOME'] = os.path.join(_APPDATA, 'share')
os.environ['XDG_CONFIG_HOME'] = os.path.join(_APPDATA, 'config')
atexit.register(shutil.rmtree, _APPDATA, True)

# Keep the default website controls deterministic when a developer has opted out in their shell.
os.environ.pop('FF_WEBSITE_CONTROLS', None)

# A Sync the player has running holds the single-instance lock: the tests take a lock of their own
# name, so the console passes they run are never refused as a second copy. The process is in the name
# because tools/check.py runs several test files at once.
import single_instance  # noqa: E402

_Instance = single_instance.Instance


class _TestInstance(_Instance):
    def __init__(self, name=f'{single_instance.NAME}Tests{os.getpid()}'):
        super().__init__(name)


single_instance.Instance = _TestInstance


def temporary_data_folder():
    """Return an isolated aggregator data tree and its current timestamp."""
    import tempfile
    import time

    tmp = tempfile.TemporaryDirectory()
    data = Path(tmp.name)
    (data / 'registry').mkdir()
    (data / 'registry' / 'uploaders.json').write_text('{"trusted": ["Owner"], "banned": []}')
    return tmp, data, int(time.time())


def known_uploader(data, name, now, days=4, status='unconfirmed'):
    """Registers an old scan of `name`, so the aggregator counts them as known: two newcomers confirm nothing."""
    import json
    at = int(now) - days * 86400
    entry = {'name': f'old-{name}', 'archive': 'scans-old', 'scope': 'Realm-Alliance', 'at': at, 'uploader': name,
             'auctions': 1, 'seal': f'old-{name}', 'sha256': f'old-{name}', 'addon': '', 'issue': None, 'received': at,
             'status': status, 'peers': [], 'compared': [], 'items': 0}
    with open(Path(data) / 'registry' / 'scans.jsonl', 'a', encoding='utf-8') as out:
        out.write(json.dumps(entry) + '\n')


def make_test_window(root, folder, helper, config=None):
    """Construct the GUI without discovery, account or real player configuration."""
    import argparse
    from unittest.mock import patch
    import sync_gui

    args = argparse.Namespace(paused=True, download_only=False, upload=False, game=None, repo=None)
    with patch.object(sync_gui.SyncWindow, 'discover'), patch.object(sync_gui.SyncWindow, 'check_account'):
        return sync_gui.SyncWindow(root, args, config or {}, Path(folder), helper)
