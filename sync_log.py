"""Sync's log file: logs/sync.log in its settings folder, read after the window is closed or after a crash.

The window shows its last lines and forgets them when it closes, so a problem that came at night left
nothing to read. The file is kept small (three files of LIMIT bytes) and never leaves the PC. A player may
still attach it to a bug report, so clean() takes out what names them: the Windows user, the game account
with its realms and characters, the GitHub login, sign-in codes and tokens.

An error nobody caught leaves its stack here too (start sets the hooks), and a crash below Python leaves
its own in logs/crash.log."""

from __future__ import annotations

import faulthandler
import logging
import logging.handlers
import pathlib
import platform
import re
import sys
import threading
import traceback

LIMIT = 256 * 1024
FOLDER = "logs"

_CLEAN = (
    (re.compile(r"\b(?:gh[a-z]_|github_pat_)\w+"), "<token>"),
    (re.compile(r"(?i)\b(bearer|token)(\s+|=)[\w.~+/=-]{6,}"), r"\1\2<token>"),
    (re.compile(r"(?i)(WTF[\\/]+Account[\\/]+).*?(?=[\\/]+SavedVariables|['\"\n]|$)"), r"\1<account>"),
    (re.compile(r"(?i)([A-Z]:[\\/]+Users[\\/]+|/home/)[^\\/\n'\"]+"), r"\1<user>"),
    (re.compile(r"(Signed in to GitHub as )[\w-]+"), r"\1<login>"),
    (re.compile(r"(enter the code )[\w-]+"), r"\1<code>"),
    # A scan by its auction house, and by its name in the archive: <realm>_<faction>_<time>_<GitHub login>.
    (re.compile(r"\b([Ss]can (?:of )?|collides with |still preparing |The latest )[^\n:;,|]*?-(Alliance|Horde|Neutral|Server)\b"), r"\1<realm>-\2"),
    (re.compile(r"[\w-]+_\d+_[\w-]+(?=\.ffr\.gz)"), "<scan>"),
    (re.compile(r"(?:(?<= now for )|(?<=\), ))[^,()\n]+(?= \((?:Alliance|Horde|Neutral|Server)\))"), "<realm>"),
)

_lock = threading.Lock()
_handler: logging.handlers.RotatingFileHandler | None = None
_crash = None


def clean(text: str) -> str:
    home = str(pathlib.Path.home())
    if len(home) > 3:  # not a bare drive
        text = text.replace(home, "~")
    for pattern, instead in _CLEAN:
        text = pattern.sub(instead, text)
    return text


def write(text: str) -> None:
    """One entry, or nothing when no log is open. Never raises: Sync goes on without its log."""
    handler = _handler
    if handler is None:
        return
    try:
        handler.handle(logging.LogRecord("sync", logging.INFO, "", 0, clean(str(text)), None, None))
    except (OSError, ValueError):
        pass


def _stack(kind, error, trace) -> str:
    return "".join(traceback.format_exception(kind, error, trace)).rstrip()


def caught(error: BaseException) -> None:
    """An error a worker shows as one line. A dropped connection or a refusal of our own says enough in
    that line; Python's own errors are faults in Sync and need the stack."""
    if type(error).__module__ == "builtins" and not isinstance(error, OSError):
        write(_stack(type(error), error, error.__traceback__))
    else:
        write(f"{type(error).__name__}: {error}")


def window_error(kind, error, trace) -> None:
    """tkinter's report_callback_exception: the window goes on after a click that failed."""
    write("In the window: " + _stack(kind, error, trace))
    if sys.stderr is not None:
        traceback.print_exception(kind, error, trace)


def _uncaught(kind, error, trace) -> None:
    write("Sync stopped: " + _stack(kind, error, trace))
    if sys.stderr is not None:
        sys.__excepthook__(kind, error, trace)


def _thread(args) -> None:
    if args.exc_type is SystemExit:
        return
    write(f"In {args.thread.name if args.thread else 'a thread'}: "
          + _stack(args.exc_type, args.exc_value, args.exc_traceback))
    if sys.stderr is not None:
        threading.__excepthook__(args)


def start(folder: pathlib.Path, version: str) -> None:
    """Opens the log in `folder` and sets the hooks. A folder that cannot be written leaves Sync without a log."""
    global _handler, _crash
    stop()
    with _lock:
        logs = pathlib.Path(folder) / FOLDER
        try:
            logs.mkdir(parents=True, exist_ok=True)
            handler = logging.handlers.RotatingFileHandler(logs / "sync.log", maxBytes=LIMIT, backupCount=2,
                                                           encoding="utf-8", errors="replace")
        except OSError:
            return
        handler.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%d %H:%M:%S"))
        _handler = handler
        try:
            crash = logs / "crash.log"
            large = crash.is_file() and crash.stat().st_size > LIMIT
            _crash = open(crash, "wb" if large else "ab")
            faulthandler.enable(_crash)
        except (OSError, RuntimeError, ValueError):
            pass
        sys.excepthook, threading.excepthook = _uncaught, _thread
    write(f"Forever Flip Sync {version} started: {platform.platform()}, Python {platform.python_version()}")


def stop() -> None:
    """Closes the files and puts Python's own hooks back."""
    global _handler, _crash
    with _lock:
        if _handler is not None:
            handler, _handler = _handler, None
            handler.close()
            sys.excepthook, threading.excepthook = sys.__excepthook__, threading.__excepthook__
        if _crash is not None:
            faulthandler.disable()
            _crash.close()
            _crash = None
