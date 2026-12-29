"""Updates Forever Flip Sync itself from the GitHub releases (ForeverFlipSync.exe beside the addon zip, and
ForeverFlipSync-linux-x86_64 for Linux). Each system looks only at the releases that carry its own file.

Every release carries the helper built from the same tag, and GitHub publishes the SHA-256 of each
file. The running build's own version is found by its SHA-256 among the releases: the version
constant in the sources is not raised with every release, so comparing with it alone would offer
the same build again and again. A source run (not frozen) is never replaced.

The new build is downloaded next to the running one (ForeverFlipSync.exe.new), refused unless its
SHA-256 is the one GitHub published, and can be cancelled while it downloads. It is then started once with
--self-test: a build that cannot run on this PC never replaces the one that does. Windows does not let a
running program be overwritten, but it can be renamed: install() renames the running file to
ForeverFlipSync.exe.old and moves the new one in its place, putting the old one back when that
fails. The new build runs from the next start; the .old file is removed then. The settings live in
the helper's config folder (%APPDATA%, ~/.config on Linux) and are not touched.
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import platform
import subprocess
import sys
import tempfile
import urllib.request

import addon_update

WINDOWS_ASSET = "ForeverFlipSync.exe"


def asset_name(system: str = sys.platform, machine: str | None = None) -> str:
    """The release file for this system. The names stay: every installed Sync looks for its own."""
    if system.startswith("linux"):
        return f"ForeverFlipSync-linux-{machine or platform.machine() or 'x86_64'}"
    return WINDOWS_ASSET


ASSET = asset_name()
MAX_EXE = 200 * 1024 * 1024
CHUNK = 256 * 1024
START_LIMIT = 120  # seconds; an antivirus may read the whole new file first
HOSTS = ("https://github.com/", "https://objects.githubusercontent.com/")


class Cancelled(Exception):
    pass


def running_executable() -> pathlib.Path | None:
    """The packaged helper's own file; None for a run from the sources."""
    if getattr(sys, "frozen", False):
        return pathlib.Path(sys.executable).resolve()
    return None


def file_sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()


def releases_of_helper(releases: list[dict]) -> list[dict]:
    """All releases with the helper, beta or not, newest first."""
    return addon_update.candidates(releases, True, asset_name=lambda version: ASSET)


def current_version(releases: list[dict], own_sha256: str | None, fallback: str) -> str:
    """The running build's version: the release whose helper has this SHA-256, else `fallback`."""
    if own_sha256:
        for release in releases_of_helper(releases):
            if release["sha256"] == own_sha256:
                return release["version"]
    return fallback


def newer(releases: list[dict], beta: bool, current: str) -> dict | None:
    """The helper release to offer, or None (never a downgrade)."""
    found = addon_update.candidates(releases, beta, asset_name=lambda version: ASSET)
    if not found:
        return None
    have = addon_update.parse_version(current)
    best = found[0]
    if have is not None and addon_update.parse_version(best["version"]) <= have:
        return None
    return best


def check(releases: list[dict], beta: bool, fallback: str, exe: pathlib.Path | None = None) -> dict:
    """{current, release (newer or None), frozen}."""
    own = None
    if exe is not None:
        try:
            own = file_sha256(exe)
        except OSError:
            own = None
    current = current_version(releases, own, fallback)
    return {"current": current, "release": newer(releases, beta, current), "frozen": exe is not None}


def download(release: dict, target: pathlib.Path, agent: str, opener=urllib.request.urlopen,
             cancelled=lambda: False, progress=None) -> pathlib.Path:
    """Downloads `release` to `target`, checked against the SHA-256 GitHub published. Nothing is
    left at `target` unless the check passed. Raises Cancelled when `cancelled()` turns true."""
    url = release.get("url") or ""
    if not url.startswith(HOSTS):
        raise addon_update.UpdateError("the helper file is not on GitHub")
    want = release.get("sha256")
    if not want:
        raise addon_update.UpdateError("GitHub published no SHA-256 for the helper file; it is not installed")
    if release.get("size", 0) > MAX_EXE:
        raise addon_update.UpdateError("the helper file is too large")
    target = pathlib.Path(target)
    part = target.with_name(target.name + ".part")
    h, size = hashlib.sha256(), 0
    try:
        req = urllib.request.Request(url, headers={"User-Agent": agent})
        with opener(req, timeout=300) as resp, open(part, "wb") as out:
            while True:
                if cancelled():
                    raise Cancelled()
                block = resp.read(CHUNK)
                if not block:
                    break
                size += len(block)
                if size > MAX_EXE:
                    raise addon_update.UpdateError("the helper file is too large")
                h.update(block)
                out.write(block)
                if progress:
                    progress(size, release.get("size") or 0)
        if size < release.get("size", 0):  # the server closed early, and urllib says nothing: worth another try
            raise ConnectionError("the download broke off")
        if h.hexdigest() != want:
            raise addon_update.UpdateError("the download does not match the SHA-256 GitHub published for it")
        os.replace(part, target)
    finally:
        try:
            part.unlink()
        except OSError:
            pass
    return target


def check_starts(new: pathlib.Path) -> None:
    """Runs the new build's own --self-test (its window, TLS and files); UpdateError unless it passes."""
    with tempfile.TemporaryDirectory(prefix="ffsync-check-", ignore_cleanup_errors=True) as folder:
        report = pathlib.Path(folder) / "report.json"
        try:
            # A onefile build started by another one must unpack its own files.
            done = subprocess.run([str(new), "--self-test", "--self-test-report", str(report)],
                                  env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"},
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  timeout=START_LIMIT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            result = json.loads(report.read_text(encoding="utf-8"))
            if done.returncode == 0 and result.get("ok") is True:
                return
            reason = result.get("error") or f"it ended with code {done.returncode}"
        except (OSError, ValueError, AttributeError, subprocess.SubprocessError) as exc:
            reason = "it took too long" if isinstance(exc, subprocess.TimeoutExpired) else str(exc)
    raise addon_update.UpdateError(f"the new Sync did not pass its start check on this PC, so this one keeps running ({reason})")


def _read_modules_from(program: pathlib.Path) -> None:
    """A packaged build opens its own file by name for each module it has not loaded yet. After the swap that
    name is the new build, whose modules lie elsewhere in the file, so the running one goes on in `program`."""
    try:
        from pyimod02_importers import pyz_archive
        pyz_archive._filename = str(program)
    except (ImportError, AttributeError):  # a run from the sources
        pass


_replaced: set[pathlib.Path] = set()  # the files this process put a new build in place of


def install(exe: pathlib.Path, new: pathlib.Path) -> pathlib.Path:
    """Puts the checked `new` file in place of the running `exe`; returns the kept .old file."""
    exe, new = pathlib.Path(exe), pathlib.Path(new)
    old = exe.with_name(exe.name + ".old")
    try:
        if exe in _replaced:  # this process runs from the .old file, which only Windows keeps from deletion
            raise PermissionError(f"{old} is running")
        old.unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:  # a previous build still running from it; the new file itself is fine
        raise OSError(f"the previous update is still in use ({old.name}); restart first") from exc
    exe.rename(old)
    try:
        new.rename(exe)
    except OSError:
        old.rename(exe)  # put the running build back
        raise
    _replaced.add(exe)
    _read_modules_from(old)
    return old


RUNS_WELL = 60  # seconds with its window open, after which a new build has proved itself


def starting(exe: pathlib.Path | None) -> bool:
    """Counts the starts of a new build until ran_well() is called. At the third one both before it
    broke off, so the previous build is put back; True then: start `exe` again and end this one."""
    if exe is None:
        return False
    old, starts, bad = (exe.with_name(exe.name + end) for end in (".old", ".starts", ".bad"))
    if not old.is_file():
        return False
    try:
        before = len(starts.read_bytes()) if starts.is_file() else 0
        if before < 2:
            starts.write_bytes(b"." * (before + 1))
            return False
        bad.unlink(missing_ok=True)
        exe.rename(bad)
        try:
            old.rename(exe)
        except OSError:
            bad.rename(exe)
            return False
        starts.unlink(missing_ok=True)
        return True
    except OSError:
        return False  # a folder that cannot be written: the new build simply goes on


def ran_well(exe: pathlib.Path | None) -> None:
    """The running build works. One that has just put a newer build in its place says nothing about that one,
    which still needs the .old file to go back to."""
    if exe not in _replaced:
        cleanup(exe)


def cleanup(exe: pathlib.Path | None) -> None:
    """Removes what an update left behind; called once the running build has shown it works."""
    if exe is None:
        return
    for leftover in (exe.with_name(exe.name + end) for end in (".old", ".new.part", ".starts", ".bad")):
        try:
            leftover.unlink()
        except OSError:
            pass


def update(release: dict, exe: pathlib.Path, agent: str, opener=urllib.request.urlopen,
           cancelled=lambda: False, progress=None) -> dict:
    """Download, check, try and install; {version, restart: True}. The running build goes on until restart."""
    new = exe.with_name(exe.name + ".new")
    download(release, new, agent, opener=opener, cancelled=cancelled, progress=progress)
    try:
        if os.name != "nt":
            try:
                new.chmod(0o755)  # a downloaded file is not a program on Linux until it is marked as one
            except OSError:  # a disk without these marks; the start check has the last word
                pass
        check_starts(new)
        if cancelled():
            raise Cancelled()
        install(exe, new)
    finally:
        try:
            new.unlink()
        except OSError:
            pass
    return {"version": release["version"], "restart": True}
