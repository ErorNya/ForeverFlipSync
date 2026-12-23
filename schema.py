"""Numbers the settings and state files, so a later Sync can change their shape step by step.

Each file holds "schema": how many of its UPGRADES it has had. A step is never edited after a release; a new
shape is a new step at the end. The file as it was before the first step is kept beside it (config.v0.json)."""

from __future__ import annotations

import pathlib

import profiles

UPGRADES = {
    "config": [profiles.migrate],  # 1: one "game" became the list of installations
    "state": [lambda _state: None],  # 1: numbered, nothing else changed
}


def upgrade(kind: str, value: dict, path: pathlib.Path) -> bool:
    """Runs the steps `value`, read from `path`, has not had. True when it changed (save it). A file of a
    newer Sync, left after going back to this one, stays as it is."""
    steps = UPGRADES[kind]
    have = value.get("schema", 0)
    if not isinstance(have, int) or have < 0:
        have = 0
    if have >= len(steps):
        return False
    if value:
        path = pathlib.Path(path)
        try:
            path.with_suffix(f".v{have}.json").write_bytes(path.read_bytes())
        except OSError:
            pass  # not written yet, or no room: the steps themselves lose nothing
    for step in steps[have:]:
        step(value)
    value["schema"] = len(steps)
    return True
