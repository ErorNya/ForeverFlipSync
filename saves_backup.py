"""Dated copies of ForeverFlip.lua, the file that holds the player's price history and journal.

Off until the player switches it on. The game rewrites the file at /reload and logout, so a copy waits until it
has been still for a while; the game may be running."""

from __future__ import annotations

import pathlib
import time
import zipfile

KEEP = 5
EVERY = 20 * 3600  # once a day, also for someone who plays a little earlier than yesterday
STILL = 30
LOSS = .5  # a save under half of the one before it lost data: the copies around the loss stay


def _copies(folder: pathlib.Path) -> list[tuple[pathlib.Path, int, int]]:
    """(path, when, bytes of the saves in it), oldest first."""
    out = []
    for path in folder.glob("saves-*.zip"):
        try:
            with zipfile.ZipFile(path) as archive:
                out.append((path, int(archive.comment or b"0"), sum(i.file_size for i in archive.infolist())))
        except (OSError, ValueError, zipfile.BadZipFile):
            continue
    return sorted(out, key=lambda c: c[1])


def keep(files: list[pathlib.Path], folder: pathlib.Path, now: float | None = None) -> pathlib.Path | None:
    """Zips the saved files into `folder` when a day has passed and one of them changed since the last copy."""
    now = time.time() if now is None else now
    stats = [(path, path.stat()) for path in files]
    newest = max((s.st_mtime for _, s in stats), default=0)
    if not stats or now - newest < STILL:
        return None
    copies = _copies(folder)
    if copies and (now - copies[-1][1] < EVERY or newest <= copies[-1][1]):
        return None
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"saves-{time.strftime('%Y%m%d-%H%M%S', time.localtime(now))}.zip"
    part = target.with_suffix(".part")
    try:
        with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as archive:
            for path, _ in stats:
                archive.write(path, f"{path.parent.parent.name}/{path.name}")
            archive.comment = str(int(now)).encode()
        part.replace(target)
    finally:
        part.unlink(missing_ok=True)
    copies = _copies(folder)
    # The small copy after the loss stays too. Beside a later one the old copy did not look like a loss any
    # more once the save had grown past half its size again, and it was deleted.
    losses = [pair for pair in zip(copies, copies[1:]) if pair[1][2] < pair[0][2] * LOSS]
    kept = [*copies[-KEEP:], *(losses[-1] if losses else ())]
    for copy in copies:
        if copy not in kept:
            copy[0].unlink(missing_ok=True)
    return target
