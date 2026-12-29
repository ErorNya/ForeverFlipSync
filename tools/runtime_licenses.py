"""Collect notices from the same Python installation and wheels used by PyInstaller."""

from __future__ import annotations

from importlib import metadata
import os
from pathlib import Path
import platform
import re
import ssl
import subprocess
import sys
import sysconfig


# Use the wheels' complete files. In particular, Pillow's license includes its
# bundled codec notices and PyInstaller's includes the bootloader exception.
WHEEL_NOTICES = {
    'Pillow': {'licenses/LICENSE': 'Pillow.txt'},
    'PyInstaller': {'licenses/COPYING.txt': 'PyInstaller.txt'},
    'certifi': {'licenses/LICENSE': 'certifi.txt'},
    'truststore': {'licenses/LICENSE': 'truststore.txt'},
}
# The tray icon's library is another one on each system.
WINDOWS_WHEELS = {
    'six': {'LICENSE': 'six.txt'},
    'pystray': {'COPYING': 'pystray-GPL.txt', 'COPYING.LGPL': 'pystray-LGPL.txt'},
}
LINUX_WHEELS = {'jeepney': {'licenses/LICENSE': 'jeepney.txt'}}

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


def _output(*command):
    done = subprocess.run(command, capture_output=True, text=True, timeout=30)
    return done.stdout if done.returncode == 0 else ''


def system_libraries():
    """The distribution's own libraries a Linux package can carry: all that Python and its extension modules
    load. PyInstaller leaves a few of them out (glibc, libxcb); their notices do no harm."""
    own = Path(sys.base_prefix).resolve()
    modules = sorted((Path(sysconfig.get_path('stdlib')) / 'lib-dynload').glob('*.so'))
    # One module that ldd cannot read must not lose the others.
    listed = subprocess.run(['ldd', sys.executable, *map(str, modules)], capture_output=True, text=True,
                            timeout=60).stdout
    paths = {Path(path).resolve() for path in re.findall(r'=> (/\S+)', listed)}
    return sorted(path for path in paths if own == Path('/usr') or not path.is_relative_to(own))


def _debian_package(library):
    # A library is listed under the folder it was packed for: /lib and /usr/lib are one folder now.
    for name in (str(library), str(library).removeprefix('/usr')):
        package = _output('dpkg-query', '-S', name).split(': ', 1)[0].split(',')[0]
        if package:
            break
    else:
        raise RuntimeError(f'No package owns {library}.')
    name = package.split(':')[0]
    return name, _output('dpkg-query', '-W', '-f', '${Version}', package), (Path('/usr/share/doc') / name / 'copyright',)


def _rpm_package(library):
    owner = _output('rpm', '-qf', '--qf', '%{NAME} %{VERSION}\n', str(library)).split()
    if len(owner) < 2:
        raise RuntimeError(f'No package owns {library}.')
    files = _output('rpm', '-qf', '--licensefiles', str(library)).splitlines()
    return owner[0], owner[1], tuple(Path(line) for line in files if line.startswith('/'))


def system_notices():
    """({filename: bytes}, [package version]) of the distribution's libraries. Debian has a copyright file for
    each package; a Fedora package can leave its terms to another one built with it, and is only listed."""
    debian = Path('/etc/debian_version').is_file()  # rpm and dpkg can both be there as programs
    notices, versions = {}, []
    for name, version, files in sorted(set(map(_debian_package if debian else _rpm_package, system_libraries()))):
        versions.append(f'{name} {version}')
        texts = [file.read_bytes() for file in files if file.is_file()]
        if texts:
            notices[f'system-{name}.txt'] = b'\n'.join(texts)
        elif debian:
            raise RuntimeError(f'Missing copyright file of {name}.')
    return notices, versions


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

    windows = os.name == 'nt'
    system, system_versions = ({}, []) if windows else system_notices()
    files = {
        'LICENSE': root / 'LICENSE',
        'THIRD_PARTY_NOTICES.md': root / 'THIRD_PARTY_NOTICES.md',
        'Python.txt': (python_home if windows else Path(sysconfig.get_path('stdlib'))) / 'LICENSE.txt',
        'Python-Incorporated.txt': root / 'LICENSES' / 'Python-Incorporated.txt',
        'libffi.txt': root / 'LICENSES' / 'libffi.txt',
        'expat.txt': root / 'LICENSES' / 'expat.txt',
        'Tcl.txt': tcl_terms(root, python_home, 'Tcl', tkinter.TclVersion),
    }
    # Ubuntu's Tk 8.6 brings its terms in its own package.
    if not any(re.match(r'system-(lib)?tk[0-9]', name) for name in system):
        files['Tk.txt'] = tcl_terms(root, python_home, 'Tk', tkinter.TkVersion)
    versions = [
        f'Python {platform.python_version()}',
        ssl.OPENSSL_VERSION + ' (see Python-Incorporated.txt)',
        f'Tcl {tkinter.TclVersion}',
        f'Tk {tkinter.TkVersion}',
    ]
    for package, notices in {**WHEEL_NOTICES, **(WINDOWS_WHEELS if windows else LINUX_WHEELS)}.items():
        dist = metadata.distribution(package)
        versions.append(f'{package} {dist.version}')
        for source, filename in notices.items():
            files[filename] = wheel_notice(dist, source)
    versions += system_versions
    result = {**system, 'RUNTIME.txt': ('\n'.join(versions) + '\n').encode('utf-8')}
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
