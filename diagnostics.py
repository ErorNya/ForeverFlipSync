"""One zip for a bug report: the log, the settings, what the last passes did, and Sync's own check.

It is written where the player chooses and never sent anywhere. Settings and state are picked by name, so a new
one that could name the player or a realm stays out until somebody adds it here."""

from __future__ import annotations

import json
import pathlib
import platform
import sys
import urllib.parse
import zipfile

import sync_log

FORM = "https://github.com/ErorNya/ForeverFlip/issues/new"
AREA = "Sharing scans (in game or Sync helper)"  # an option of the form's "Where"
SETTINGS = ("schema", "beta", "beta_by_user", "update_addon", "update_sync", "sync_tried", "automatic", "upload",
            "site_prices_auto", "tray", "backup_saves", "repo")
EXCHANGE = ("shared_at", "downloaded_at", "ok_at", "error", "error_at")
COUNTED = ("uploaded", "pending", "sending", "parked", "failed", "rejected", "receipts", "gists_to_delete")


def problem_url(version: str, name: str) -> str:
    """The addon's bug form with the version and the place filled in."""
    return FORM + "?" + urllib.parse.urlencode(
        {"template": "bug_report.yml", "version": f"{name} ({version})", "area": AREA})


def about(config: dict, state: dict, core) -> dict:
    try:
        check = core.runtime_check(check_gui=False)
    except Exception as error:  # what is wrong with this PC is what the file is for
        check = {"ok": False, "error": f"{type(error).__name__}: {error}"}
    exchange = state.get("exchange") if isinstance(state.get("exchange"), dict) else {}
    site = state.get("site") if isinstance(state.get("site"), dict) else {}
    return {
        "version": core.VERSION, "packaged": bool(getattr(sys, "frozen", False)),
        "system": platform.platform(), "python": platform.python_version(),
        "settings": {name: config[name] for name in SETTINGS if name in config},
        "installations": len(config.get("installs") or []),
        "state": {"schema": state.get("schema"),
                  "exchange": {name: exchange[name] for name in EXCHANGE if name in exchange},
                  "site": {name: site[name] for name in ("error", "error_at", "price_check") if name in site},
                  **{name: len(state.get(name) or ()) for name in COUNTED}},
        "self_test": check,
    }


def write(target: pathlib.Path, folder: pathlib.Path, config: dict, state: dict, core) -> None:
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("about.json", sync_log.clean(json.dumps(about(config, state, core), indent=2)))
        for path in sorted((pathlib.Path(folder) / sync_log.FOLDER).glob("*.log*")):
            try:
                archive.writestr(f"logs/{path.name}", sync_log.clean(path.read_text(encoding="utf-8", errors="replace")))
            except OSError as error:
                archive.writestr(f"logs/{path.name}.txt", f"cannot be read: {error.strerror}")
