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

    tcl_directory = python_home / 'tcl'
    tcl_terms = tcl_directory / f'tcl{tkinter.TclVersion}' / 'license.terms'
    # The Windows 3.12 distribution includes Tk's terms but can omit Tcl's.
    # LICENSES/Tcl.txt contains the upstream Tcl 8.6 terms, distinct from Tk's.
    if not tcl_terms.is_file():
        if tkinter.TclVersion != 8.6:
            raise RuntimeError('Missing terms for the installed Tcl version.')
        tcl_terms = root / 'LICENSES' / 'Tcl.txt'
    files = {
        'LICENSE': root / 'LICENSE',
        'THIRD_PARTY_NOTICES.md': root / 'THIRD_PARTY_NOTICES.md',
        'Python.txt': python_home / 'LICENSE.txt',
        'Python-Incorporated.txt': root / 'LICENSES' / 'Python-Incorporated.txt',
        'libffi.txt': root / 'LICENSES' / 'libffi.txt',
        'expat.txt': root / 'LICENSES' / 'expat.txt',
        'Tcl.txt': tcl_terms,
        'Tk.txt': tcl_directory / f'tk{tkinter.TkVersion}' / 'license.terms',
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
