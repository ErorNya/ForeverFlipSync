"""Collect notices from the same Python installation and wheels used by PyInstaller."""

from __future__ import annotations

from importlib import metadata
from pathlib import Path
import platform
import ssl
import sys


# Use the wheels' complete files. In particular, Pillow's license includes its
# bundled codec notices and PyInstaller's includes the bootloader exception.
WHEEL_NOTICES = {
    'Pillow': {'licenses/LICENSE': 'Pillow.txt'},
    'six': {'LICENSE': 'six.txt'},
    'pystray': {'COPYING': 'pystray-GPL.txt', 'COPYING.LGPL': 'pystray-LGPL.txt'},
    'PyInstaller': {'licenses/COPYING.txt': 'PyInstaller.txt'},
    'certifi': {'licenses/LICENSE': 'certifi.txt'},
    'truststore': {'licenses/LICENSE': 'truststore.txt'},
}

# Used where the Python installation has no license.terms of its own: the 3.12 one can omit Tcl's,
# the 3.14 one comes with Tcl 9. Each file holds the upstream terms of that version.
VENDORED_TERMS = {('Tcl', 8.6): 'Tcl.txt', ('Tcl', 9.0): 'Tcl9.txt', ('Tk', 9.0): 'Tk9.txt'}


def tcl_terms(root, python_home, name, version):
    installed = python_home / 'tcl' / f'{name.lower()}{version}' / 'license.terms'
    if installed.is_file():
        return installed
    if (name, version) not in VENDORED_TERMS:
        raise RuntimeError(f'Missing terms for the installed {name} version.')
    return root / 'LICENSES' / VENDORED_TERMS[name, version]


def wheel_notice(distribution, name):
    # Match the RECORD entry rather than searching a shared site-packages directory.
    matches = []
    for path in distribution.files or ():
        directory, _, relative = str(path).partition('/')
        if directory.endswith('.dist-info') and relative == name:
            matches.append(path)
    if len(matches) != 1:
        raise RuntimeError(f'Expected one {name} in the {distribution.name} wheel.')
    return distribution.locate_file(matches[0])


def collect_licenses(root, python_home):
    """Return filename -> exact bytes. Fail the build on a missing or empty notice."""
    import tkinter

    files = {
        'LICENSE': root / 'LICENSE',
        'THIRD_PARTY_NOTICES.md': root / 'THIRD_PARTY_NOTICES.md',
        'Python.txt': python_home / 'LICENSE.txt',
        'Python-Incorporated.txt': root / 'LICENSES' / 'Python-Incorporated.txt',
        'libffi.txt': root / 'LICENSES' / 'libffi.txt',
        'expat.txt': root / 'LICENSES' / 'expat.txt',
        'Tcl.txt': tcl_terms(root, python_home, 'Tcl', tkinter.TclVersion),
        'Tk.txt': tcl_terms(root, python_home, 'Tk', tkinter.TkVersion),
    }
    versions = [
        f'Python {platform.python_version()}',
        ssl.OPENSSL_VERSION + ' (see Python-Incorporated.txt)',
        f'Tcl {tkinter.TclVersion}',
        f'Tk {tkinter.TkVersion}',
    ]
    for package, notices in WHEEL_NOTICES.items():
        dist = metadata.distribution(package)
        versions.append(f'{package} {dist.version}')
        for source, filename in notices.items():
            files[filename] = wheel_notice(dist, source)
    result = {'RUNTIME.txt': ('\n'.join(versions) + '\n').encode('utf-8')}
    for filename, path in files.items():
        data = path.read_bytes()
        if not data.strip():
            raise RuntimeError(f'Empty license file: {path}')
        result[filename] = data
    return result


def stage_licenses(root, output):
    notices = collect_licenses(root, Path(sys.base_prefix))
    directory = output / 'LICENSES'
    directory.mkdir(exist_ok=True)
    for filename, data in notices.items():
        (directory / filename).write_bytes(data)
    return notices


def verify_licenses(executable, notices):
    """Read the actual one-file archive without running the executable."""
    from PyInstaller.archive.readers import CArchiveReader

    archive = CArchiveReader(str(executable))
    for filename, expected in notices.items():
        key = str(Path('LICENSES') / filename)
        if key not in archive.toc or archive.extract(key) != expected:
            raise RuntimeError(f'Missing or changed license in {executable.name}: {filename}')
