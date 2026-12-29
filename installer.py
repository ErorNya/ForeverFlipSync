"""Install the packaged Forever Flip Sync helper in portable or full mode.

Portable mode keeps the executable and its configuration data together in the selected
folder. Full mode installs the executable in the selected folder, keeps settings in the
normal per-user location, and adds a Start Menu shortcut plus an uninstaller. On Linux that is an
entry in the application menu, whose Uninstall action runs the program with --uninstall.
The installer is deliberately stdlib-only so it can be bundled into the frozen helper.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

import linux_desktop

APP_NAME = "Forever Flip Sync"
EXE_NAME = "ForeverFlipSync.exe"
LINUX_NAME = "ForeverFlipSync"
PORTABLE_MARKER = "ForeverFlipSync.portable.json"
INSTALL_MANIFEST = "ForeverFlipSync.install.json"
UNINSTALL_SCRIPT = "Uninstall-ForeverFlipSync.ps1"
ASSETS = Path(__file__).resolve().parent / "assets"


class InstallError(RuntimeError):
    """The selected installation cannot be created safely."""


@dataclass(frozen=True)
class InstallResult:
    mode: str
    destination: Path
    executable: Path
    shortcut: Path | None
    uninstaller: Path | None


def _mode(mode: str) -> str:
    value = str(mode or "").strip().lower()
    if value not in {"portable", "full"}:
        raise InstallError("installation mode must be portable or full")
    return value


def _source(source: Path | str | None) -> Path:
    if source is None and not getattr(sys, "frozen", False):
        raise InstallError("installation requires a packaged Forever Flip Sync")
    path = Path(source or sys.executable).expanduser().resolve()
    if not path.is_file() or path.is_symlink() or not (path.suffix.lower() == ".exe" or _linux_program(path)):
        raise InstallError("installation requires a packaged Forever Flip Sync")
    return path


def _linux_program(path: Path) -> bool:
    with path.open("rb") as handle:
        return linux_desktop.LINUX and handle.read(4) == b"\x7fELF"


def default_folder() -> Path:
    if linux_desktop.LINUX:
        return linux_desktop.data_home() / "ForeverFlipSync"
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Programs" / "ForeverFlipSync"


def _linked(path: Path) -> bool:
    return path.is_symlink() or getattr(os.path, "isjunction", lambda _: False)(path)


def _owned_manifest(path: Path, expected_mode: str | None = None) -> dict | None:
    """Read an installer marker only when it identifies this application."""
    if not path.is_file() or path.is_symlink():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(value, dict) or value.get("application") != APP_NAME:
        return None
    if expected_mode is not None and value.get("mode") != expected_mode:
        return None
    if value.get("mode") not in ("portable", "full") or value.get("executable") not in (EXE_NAME, LINUX_NAME):
        return None
    return value


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(256 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _shortcut_path() -> Path:
    return (Path(os.environ.get("APPDATA", Path.home())) / "Microsoft" / "Windows" /
            "Start Menu" / "Programs" / f"{APP_NAME}.lnk")


def _owned_shortcut(manifest: dict | None) -> Path | None:
    shortcut = _shortcut_path()
    if not manifest or manifest.get("shortcut") != str(shortcut) or _linked(shortcut):
        return None
    if shortcut.is_file() and manifest.get("shortcut_sha256") == _sha256(shortcut):
        return shortcut
    return None


def _reject_unowned_controls(destination: Path) -> None:
    """Do not overwrite marker files that do not belong to this installer."""
    for name, mode in ((PORTABLE_MARKER, "portable"), (INSTALL_MANIFEST, "full")):
        path = destination / name
        if _linked(path):
            raise InstallError(f"refusing to use a marker symlink: {path.name}")
        temporary = path.with_suffix(path.suffix + ".tmp")
        if temporary.exists() or temporary.is_symlink():
            raise InstallError(f"temporary metadata file already exists: {temporary.name}")
        if path.exists() and _owned_manifest(path, mode) is None:
            raise InstallError(f"refusing to replace an unowned marker: {path.name}")
    uninstaller = destination / UNINSTALL_SCRIPT
    if _linked(uninstaller) or uninstaller.is_dir():
        raise InstallError(f"refusing to use an uninstaller symlink: {uninstaller.name}")
    if uninstaller.exists() and _owned_manifest(destination / INSTALL_MANIFEST, "full") is None:
        raise InstallError(f"refusing to replace an unowned file: {uninstaller.name}")


def _uninstaller(destination: Path) -> str:
    # Keep settings and any unrelated files in the chosen directory.
    # PowerShell ends a quoted string at the typographic apostrophes too, not only at the straight one.
    escaped = re.sub("(['\u2018-\u201b])", r"\1\1", str(destination))
    return r"""$ErrorActionPreference = 'Stop'
$root = '{root}'
if (-not (Test-Path -LiteralPath $root -PathType Container)) {{ throw 'Installation path changed.' }}
if ((Resolve-Path -LiteralPath $root).Path -ne (Resolve-Path -LiteralPath $PSScriptRoot).Path) {{ throw 'Installation path changed.' }}
$manifestPath = Join-Path $PSScriptRoot 'ForeverFlipSync.install.json'
if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) {{ throw 'Installation manifest is missing.' }}
$manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
if ($manifest.application -ne 'Forever Flip Sync' -or $manifest.mode -ne 'full') {{ throw 'This is not a Forever Flip Sync installation.' }}
$answer = Read-Host 'Remove Forever Flip Sync from this folder? Type YES to continue'
if ($answer -ne 'YES') {{ exit 0 }}
$shortcut = [string]$manifest.shortcut
$expectedShortcut = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Forever Flip Sync.lnk'
if ($shortcut -and $manifest.shortcut_sha256 -and ([IO.Path]::GetFullPath($shortcut) -eq [IO.Path]::GetFullPath($expectedShortcut)) -and
    (Test-Path -LiteralPath $shortcut -PathType Leaf) -and
    ((Get-FileHash -LiteralPath $shortcut -Algorithm SHA256).Hash.ToLowerInvariant() -eq ([string]$manifest.shortcut_sha256).ToLowerInvariant())) {{ Remove-Item -LiteralPath $shortcut -Force }}
foreach ($name in @('ForeverFlipSync.exe', 'ForeverFlipSync.install.json', 'Uninstall-ForeverFlipSync.ps1')) {{
    if ($name -and $name -notmatch '[\\/]') {{
        $file = Join-Path $PSScriptRoot $name
        $item = Get-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue
        if ($item -and $item.LinkType) {{ throw "Refusing to remove a link: $name" }}
        if ($item -and $item.PSIsContainer) {{ throw "Refusing to remove a folder: $name" }}
        if ($item) {{ Remove-Item -LiteralPath $file -Force }}
    }}
}}
""".format(root=escaped)


def _start_menu_shortcut(executable: Path) -> Path | None:
    if os.name != "nt":
        return None
    shortcut = _shortcut_path()
    shortcut.parent.mkdir(parents=True, exist_ok=True)
    # Never overwrite a shortcut that may belong to another installation. A shortcut
    # created for this same destination remains valid after an executable update.
    if shortcut.exists() or shortcut.is_symlink():
        return None
    # Shell.Application keeps Unicode paths intact even when the Windows
    # system code page cannot represent them. Paths never become script text.
    script = """
$ErrorActionPreference = 'Stop'
$shell = New-Object -ComObject Shell.Application
$folder = $shell.NameSpace($env:FF_LINK_FOLDER)
$link = $folder.ParseName('Sync.lnk').GetLink
$link.Path = $env:FF_LINK_TARGET
$link.WorkingDirectory = [IO.Path]::GetDirectoryName($env:FF_LINK_TARGET)
$link.Description = 'Forever Flip Sync'
$link.Save()
if ($folder.ParseName('Sync.lnk').GetLink.Path -ne $env:FF_LINK_TARGET) { throw 'Incorrect shortcut target' }
"""
    try:
        with tempfile.TemporaryDirectory(dir=shortcut.parent, prefix=".ff-link-") as work:
            staged = Path(work) / "Sync.lnk"
            staged.touch()
            subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                           check=True, capture_output=True, timeout=30,
                           env=dict(os.environ, FF_LINK_FOLDER=work, FF_LINK_TARGET=str(executable)),
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            staged.rename(shortcut)
    except (OSError, subprocess.SubprocessError) as exc:
        raise InstallError("could not create the Start Menu shortcut") from exc
    return shortcut if shortcut.is_file() else None


def install(mode: str, destination: Path | str, source: Path | str | None = None,
            make_shortcut: bool = True) -> InstallResult:
    """Install the running packaged helper and return the created paths.

    The source is copied atomically through a temporary file. Existing executable
    files are replaced only after the new copy is complete. A destination cannot be
    the source executable's parent because that would make a self-overwrite unsafe.
    """
    mode = _mode(mode)
    source_path = _source(source)
    selected = Path(destination).expanduser()
    if _linked(selected):
        raise InstallError("refusing to install through a destination symlink")
    destination = selected.resolve()
    if destination == source_path.parent:
        raise InstallError("choose a different destination from the running executable folder")
    if destination == destination.parent:
        raise InstallError("choose an installation folder inside the drive")
    destination.mkdir(parents=True, exist_ok=True)
    _reject_unowned_controls(destination)
    full = _owned_manifest(destination / INSTALL_MANIFEST, "full")
    portable = _owned_manifest(destination / PORTABLE_MARKER, "portable")
    previous = _owned_shortcut(full)
    linux = source_path.suffix.lower() != ".exe"
    program = LINUX_NAME if linux else EXE_NAME
    executable = destination / program
    if _linked(executable) or (executable.exists() and not (full or portable)):
        raise InstallError(f"refusing to replace an unowned file: {program}")
    pending = destination / (program + ".new")
    if pending.exists() or _linked(pending):
        raise InstallError(f"temporary executable already exists: {pending.name}")
    if mode == "portable":
        data = destination / "data"
        if _linked(data):
            raise InstallError("refusing to use a portable data symlink")
        data.mkdir(exist_ok=True)

    manifest = {"application": APP_NAME, "mode": mode, "executable": program}
    shortcut = uninstaller = None
    # Stage beside the destination so all renames stay on one volume. Replace
    # the executable last. A failed upgrade restores the previous mode as well.
    with tempfile.TemporaryDirectory(dir=destination, prefix=".ff-setup-") as work:
        stage = Path(work)
        saved, added = {}, []
        try:
            shutil.copy2(source_path, stage / program)
            if linux:
                (stage / program).chmod(0o755)
            name = PORTABLE_MARKER if mode == "portable" else INSTALL_MANIFEST
            if mode == "portable":
                manifest["data"] = "data"
            elif not linux:
                uninstaller = destination / UNINSTALL_SCRIPT
                (stage / UNINSTALL_SCRIPT).write_text(_uninstaller(destination), encoding="utf-8-sig")
                shortcut = previous
                if make_shortcut and shortcut is None:
                    try:
                        shortcut = _start_menu_shortcut(executable)
                    except (InstallError, OSError):
                        pass  # The GUI warns when the optional shortcut could not be created.
                manifest["shortcut"] = str(shortcut) if shortcut else None
                manifest["shortcut_sha256"] = _sha256(shortcut) if shortcut else None
            (stage / name).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
            for filename in (PORTABLE_MARKER, INSTALL_MANIFEST, UNINSTALL_SCRIPT):
                target = destination / filename
                if target.is_file():
                    backup = stage / ("old-" + filename)
                    target.replace(backup)
                    saved[target] = backup
                if (stage / filename).exists():
                    (stage / filename).replace(target)
                    added.append(target)
            os.replace(stage / program, executable)
        except (OSError, InstallError) as error:
            for target in added:
                target.unlink(missing_ok=True)
            for target, backup in saved.items():
                backup.replace(target)
            if shortcut and shortcut != previous:
                shortcut.unlink(missing_ok=True)
            raise InstallError(f"could not install Sync in {destination}. {error}") from error
    if mode == "portable" and previous:
        previous.unlink(missing_ok=True)
    if linux:
        if mode == "portable":
            linux_desktop.remove_menu(executable)
        elif make_shortcut:
            try:
                shortcut = linux_desktop.add_menu(executable, ASSETS)
            except OSError:
                pass  # The GUI warns when the menu entry could not be created.
    return InstallResult(mode, destination, executable, shortcut, uninstaller)


def uninstall(executable: Path | str | None = None) -> list[Path]:
    """Removes an installed Linux copy: the program, its manifest, its menu entry and icon, and its start at
    login. The settings stay, and so does anything else in the folder. Returns what was removed."""
    import autostart

    if executable is None and not getattr(sys, "frozen", False):
        raise InstallError("this is a run from the sources, which was not installed")
    executable = Path(executable or sys.executable).resolve()
    manifest = executable.with_name(INSTALL_MANIFEST)
    if executable.name != LINUX_NAME or _owned_manifest(manifest, "full") is None:
        raise InstallError("this copy was not installed; delete its file to remove it")
    if autostart.starts(executable):
        autostart.disable()
    linux_desktop.remove_menu(executable)
    removed = []
    for path in (executable, *(executable.with_name(LINUX_NAME + end) for end in (".old", ".starts", ".bad")), manifest):
        if path.is_file() and not _linked(path):
            path.unlink()
            removed.append(path)
    try:
        executable.parent.rmdir()
    except OSError:  # other files are kept in it
        pass
    return removed


def portable_data_dir(executable: Path | str | None = None) -> Path | None:
    """Return the side-by-side data directory for a portable installation."""
    explicit = os.environ.get("FF_SYNC_PORTABLE_DATA")
    if explicit:
        path = Path(explicit).expanduser()
        return None if path.is_symlink() else path.resolve()
    executable = Path(executable or sys.executable).resolve()
    marker = _owned_manifest(executable.with_name(PORTABLE_MARKER), "portable")
    if marker and marker.get("data") == "data":
        candidate = executable.parent / "data"
        if not _linked(candidate) and candidate.resolve().parent == executable.parent:
            return candidate
    return None
