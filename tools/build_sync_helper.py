"""Build the packaged Sync helper for the system this runs on, Windows or Linux, and verify its actual
frozen TLS/Tk runtime. PyInstaller builds only for its own system. A Linux build runs on distributions whose
glibc is as new as this one's or newer, so the release is built on an old one (.github/workflows/release.yml
in the addon repository)."""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import ssl
import subprocess
import sys
import tempfile

if __package__:
    from .runtime_licenses import stage_licenses, verify_licenses
else:
    from runtime_licenses import stage_licenses, verify_licenses

WINDOWS = os.name == 'nt'
ROOT = pathlib.Path(__file__).resolve().parent.parent
PUBLIC_OUTPUT = ROOT / 'dist'
FULL_OUTPUT = PUBLIC_OUTPUT / 'full'


def build_output(edition: str, requested: pathlib.Path | None = None) -> pathlib.Path:
    """Return the output folder, keeping the maintainer build beside the release build."""
    output = (requested if requested is not None else
              (FULL_OUTPUT if edition == 'full' else PUBLIC_OUTPUT)).resolve()
    public = PUBLIC_OUTPUT.resolve()
    private = FULL_OUTPUT.resolve()
    if (edition == 'full' and output == public) or (edition == 'public' and output == private):
        raise ValueError(f'{edition} build cannot use the other edition output folder: {output}')
    return output


def version_resource(version):
    """Use the same version and short name that the updater displays."""
    from PyInstaller.utils.win32 import versioninfo as vi
    import addon_update

    parsed = addon_update.parse_version(version)
    if not parsed or max(parsed) > 65535:
        raise ValueError(f'Invalid Windows version: {version}')
    major, minor, patch, stage, revision = parsed
    numbers = (major, minor, patch, revision)
    label = addon_update.sync_brand(version)
    fields = {
        'CompanyName': 'Forever Flip contributors',
        'FileDescription': 'Forever Flip Sync',
        'FileVersion': '.'.join(map(str, numbers)),
        'InternalName': 'ForeverFlipSync',
        'OriginalFilename': 'ForeverFlipSync.exe',
        'ProductName': 'Forever Flip Sync',
        'ProductVersion': f'{version} ({label})' if label != version else version,
    }
    # US English, Unicode. VS_FF_PRERELEASE marks alpha, beta and RC builds.
    table = vi.StringTable('040904b0', [vi.StringStruct(k, v) for k, v in fields.items()])
    fixed = vi.FixedFileInfo(filevers=numbers, prodvers=numbers, flags=2 if stage < 3 else 0)
    return vi.VSVersionInfo(ffi=fixed, kids=[
        vi.StringFileInfo([table]), vi.VarFileInfo([vi.VarStruct('Translation', [1033, 1200])])])


def check_runtime(executable, expected_edition='public'):
    with tempfile.TemporaryDirectory(prefix='ff-helper-check-') as folder:
        report = pathlib.Path(folder)/'runtime.json'
        done = subprocess.run([str(executable), '--self-test', '--self-test-report', str(report)],
                              timeout=45, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if not report.is_file():
            raise RuntimeError(f'Packaged helper did not start (code {done.returncode})')
        result = json.loads(report.read_text(encoding='utf-8'))
        # A Linux tray is the desktop's, which a build server has not: the self-test checks what Sync brings.
        fields = ('ok', 'tls_verified', 'gui_checked', *(('tray',) if WINDOWS else ()))
        if not all(result.get(field) is True for field in fields):
            raise RuntimeError(f'Packaged helper runtime failed: {result}')
        if result.get('edition') != expected_edition or (expected_edition == 'public' and
                (result.get('site_history_days') != 7 or result.get('site_account') is not False)):
            raise RuntimeError(f'Unexpected Sync edition or site access for {expected_edition}: {result}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=pathlib.Path,
                        help='output folder (defaults to dist for public, dist/full for full)')
    # public: the release, Get 7 day prices and no site account; full: the maintainer's build (edition.py)
    parser.add_argument('--edition', choices=('public', 'full'), default='public')
    args = parser.parse_args()
    if not WINDOWS and not sys.platform.startswith('linux'):
        parser.error('Build the helper on Windows or Linux')
    output = build_output(args.edition, args.output)
    work = output/'helper-build'
    work.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(ROOT))
    import self_update
    if WINDOWS:
        from PyInstaller.utils.win32 import versioninfo
        from foreverflip_sync import VERSION

        version = version_resource(VERSION)
        version_file = work/'version.txt'
        version_file.write_text(str(version), encoding='utf-8')
        # the tray icon (sync/tray.py): pystray picks its Windows backend at run time
        options = ['--windowed', '--version-file', str(version_file), '--icon', str(ROOT/'assets/app-icon.ico'),
                   '--hidden-import', 'pystray._win32']
    else:
        # Pillow finds Tk through a module that nothing imports by name. Python's line editor would bring
        # the libraries of a terminal along.
        options = ['--hidden-import', 'PIL._tkinter_finder', '--exclude-module', 'readline', '--noupx']
    # Every installed Sync looks for its own system's file by this name.
    name = self_update.ASSET.removesuffix('.exe')
    notices = stage_licenses(ROOT, output)
    edition_file = work/'edition.txt'
    edition_file.write_text(args.edition, encoding='ascii')
    command = [sys.executable, '-m', 'PyInstaller', '--noconfirm', '--onefile', *options,
               '--name', name, '--paths', str(ROOT), '--distpath', str(output),
               '--workpath', str(work), '--specpath', str(work),
               # the window's images (the Forever Flip Sync asset kit)
               '--add-data', f'{ROOT/"assets"}{os.pathsep}assets',
               '--add-data', f'{edition_file}{os.pathsep}.',
               # Sync shows no AVIF pictures, and Pillow's decoder for them is 4 MB.
               '--exclude-module', 'PIL._avif']
    # Include only this build's notices, even when reusing an output directory.
    for filename in notices:
        command += ['--add-data', f'{output/"LICENSES"/filename}{os.pathsep}LICENSES']
    # Some Python distributions load this public rejection policy in SSLContext.__new__.
    # Bundle it unchanged next to frozen ssl.py; omitting it breaks even context creation.
    # Standard Python distributions do not require this additional resource.
    policy = pathlib.Path(ssl.__file__).with_name('codex-rejected-cas.pem')
    if policy.is_file():
        command += ['--add-data', f'{policy}{os.pathsep}.']
    command.append(str(ROOT/'foreverflip_sync.py'))
    subprocess.run(command, cwd=ROOT, check=True)
    executable = output/self_update.ASSET
    if WINDOWS:
        embedded = versioninfo.read_version_info_from_executable(str(executable))
        if embedded is None or embedded.toRaw() != version.toRaw():
            raise RuntimeError(f'Missing or changed Windows version resource in {executable.name}')
    verify_licenses(executable, notices)
    check_runtime(executable, args.edition)
    print(f'Built {executable} ({args.edition}, {executable.stat().st_size / 1e6:.1f} MB). '
          f'Verified {len(notices)} notices, frozen TLS, Tk and tray support.')


if __name__ == '__main__':
    main()
