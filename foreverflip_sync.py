"""Forever Flip Sync: shares full auction house scans through GitHub.

The game gives addons no network access, so this small program runs next to the game:

1. Upload. When Forever Flip's SavedVariables file changes (after /reload or logout), the full scans the
   player sent with "Send my scan to the community" in the addon's settings are checked and shared.
   A scan is refused before sending when it is incomplete, older than 7 days or its seal (the
   checksum the addon computed while reading it) does not match because it was changed. A good scan
   goes, unchanged, into a secret gist of your GitHub account, and an issue in the community data
   repository points to it; the repository checks it again, archives it and closes the issue. The
   gist is deleted afterwards. Any GitHub account can upload, signed in through the Forever Flip
   Sync GitHub App (permissions: the player's gists, issues of the data repository).
   To share, choose Data sources → GitHub → Sign in or run with --login.
2. Download. The community summaries of your realms are downloaded and written into the
   ForeverFlip_Shared addon, which Forever Flip reads at the next /reload or login. No account needed.
3. Addon updates. New Forever Flip releases are installed (or only announced) from GitHub; beta
   testers also get the pre-releases. See addon_update.py.

Usage:
    python foreverflip_sync.py                 # desktop window on Windows (add --gui on Linux)
    python foreverflip_sync.py --once          # one sync, then exit
    python foreverflip_sync.py --download-only # never upload
    python foreverflip_sync.py --console --upload # share scans from the command line
    ForeverFlipSync.exe --setup               # choose a mode and folder offline
    ForeverFlipSync.exe --install portable --destination FOLDER # install beside its data
    ForeverFlipSync.exe --install full --destination FOLDER # install with AppData settings
    ForeverFlipSync --uninstall               # Linux: remove the installed copy, keep the settings

Choose Data sources → GitHub → Sign in or run --login in a console (GitHub's device flow:
enter the code shown at github.com/login/device). The token is kept encrypted for this Windows user.
It is also read from FF_GITHUB_TOKEN, the config file, or
the GitHub CLI (gh auth token).
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import gzip
import hashlib
import io
from http.client import HTTPException
import json
import os
import pathlib
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import farm_data  # noqa: E402
import ffscan  # noqa: E402
from ffscan import scope_file  # noqa: E402
from game_location import locate_game, GameNotFound, AmbiguousGame  # noqa: E402
import github_login  # noqa: E402
import site_link  # noqa: E402
import addon_update  # noqa: E402
import profiles  # noqa: E402
import retail_prices  # noqa: E402
import saves_backup  # noqa: E402
import schema  # noqa: E402
import self_update  # noqa: E402
import single_instance  # noqa: E402
import sync_log  # noqa: E402
import tls  # noqa: E402
import installer  # noqa: E402
import linux_desktop  # noqa: E402
import edition  # noqa: E402

# The release this helper ships with; `devflow.py release` writes it with the addon's version.
VERSION = "4.0.0-beta.2"
DEFAULT_REPO = "ErorNya/ForeverFlip-Data"
ADDON_REPO = "ErorNya/ForeverFlip"
UPDATE_EVERY = 6 * 3600  # how often new releases of the addon and of Sync are looked for
API = "https://api.github.com"
RAW_URL = "https://raw.githubusercontent.com/{repo}/main/shared/{file}"
LOG_SINK = None


def log(message: str) -> None:
    line = f"{time.strftime('%H:%M:%S')} {message}"
    sync_log.write(message)
    if LOG_SINK:
        LOG_SINK(line)
    if sys.stdout is not None:
        encoding = sys.stdout.encoding or "utf-8"
        print(line.encode(encoding, "replace").decode(encoding), flush=True)


# Configuration

def config_dir() -> pathlib.Path:
    portable = installer.portable_data_dir()
    if portable is not None:
        portable.mkdir(parents=True, exist_ok=True)
        return portable
    base = pathlib.Path(os.environ.get("APPDATA") or str(pathlib.Path.home() / ".config"))
    path = base / "ForeverFlipSync"
    path.mkdir(parents=True, exist_ok=True)
    return path


LOCKED_TRIES, LOCKED_PAUSE = 5, 0.2  # an antivirus or a backup program holds a file for a moment


def _read_json(path: pathlib.Path):
    """The file's value. A file held by another program is tried again before its OSError is raised."""
    for left in range(LOCKED_TRIES - 1, -1, -1):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise
        except OSError:
            if not left:
                raise
            time.sleep(LOCKED_PAUSE)


def load_json(path: pathlib.Path, default):
    """The file's value; its last good copy when the file is damaged or locked; `default` without either. A
    file that is not there was deleted (or never written), so its copy is not brought back. A locked file
    without a readable copy raises its OSError: the default would be saved over the player's settings."""
    locked = None
    try:
        return _read_json(path)
    except FileNotFoundError:
        return default
    except OSError as exc:
        locked = exc
    except ValueError:
        pass
    try:
        value = _read_json(path.with_suffix(".bak"))
    except (OSError, ValueError):
        if locked is not None:
            raise locked from None
        log(f"{path.name} is damaged and has no good copy. Sync starts with new settings for it.")
        return default
    log(f"{path.name} is {'in use by another program' if locked else 'damaged'}. Its last good copy is used.")
    return value


def load_state(path: pathlib.Path) -> dict:
    """An installation's state in its current shape."""
    state = load_json(path, {})
    if not isinstance(state, dict):
        state = {}
    schema.upgrade("state", state, path)
    return state


def save_json(path: pathlib.Path, value) -> None:
    """Writes the file and then its copy, each flushed to disk before it takes the old one's place: a power
    cut could otherwise leave a renamed but empty file. The copy holds the same text, so a token the
    player removed does not stay behind in it."""
    data = json.dumps(value, indent=2).encode("utf-8")
    tmp = path.with_suffix(".tmp")
    for target in (path, path.with_suffix(".bak")):
        with open(tmp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        tmp.replace(target)


def find_game(given: str | None) -> pathlib.Path:
    return locate_game(given)


def saved_variable_files(game: pathlib.Path) -> list[pathlib.Path]:
    """Forever Flip's saved file of every account."""
    return ffscan.saved_files(game)


def find_token(config: dict) -> str | None:
    return token_source(config)[0]


def token_source(config: dict) -> tuple[str | None, str | None]:
    """The GitHub token for uploads and where it came from: "environment", "helper" (signed in from
    the helper), "config" or "gh" (the GitHub CLI)."""
    given = os.environ.get("FF_GITHUB_TOKEN")
    if given:
        return given, "environment"
    token = github_login.load_token(config_dir())
    if token:
        return token, "helper"
    if config.get("token"):
        return config["token"], "config"
    for gh in ("gh", r"C:\Program Files\GitHub CLI\gh.exe"):
        try:
            out = subprocess.run([gh, "auth", "token"], capture_output=True, text=True,
                                 encoding="utf-8", errors="replace", timeout=20,
                                 creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except (OSError, subprocess.SubprocessError):
            continue
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip(), "gh"
    return None, None


def console_login(config: dict) -> int:
    """Signs in from a console: shows the code, waits for the approval, keeps the token."""
    try:
        device = github_login.start(github_login.client_id(config), f"ForeverFlipSync/{VERSION}")
        log(f"Open {device['verification_uri']} and enter the code {device['user_code']}.")
        token = github_login.wait_for_token(github_login.client_id(config), device,
                                            agent=f"ForeverFlipSync/{VERSION}")
        github_login.save_token(config_dir(), token)
        log(f"Signed in to GitHub as {github_login.whoami(token)}. Scans can be shared now.")
        return 0
    except (github_login.LoginError, HTTPException, OSError, ValueError) as exc:
        log(f"Not signed in: {describe(exc)}.")
        return 1


# GitHub

MAX_WAIT = 3600


def wait_of(exc: BaseException) -> float:
    """Seconds the server asked to be left alone for with this error, 0 when it did not."""
    asked = getattr(exc, "retry_after", None)
    if asked is not None:
        return asked
    if not isinstance(exc, urllib.error.HTTPError) or exc.code not in (403, 429, 503):
        return 0
    headers = exc.headers or {}
    try:
        if headers.get("Retry-After"):
            return min(max(int(headers["Retry-After"]), 1), MAX_WAIT)
        if headers.get("X-RateLimit-Remaining") == "0":
            return min(max(int(headers["X-RateLimit-Reset"]) - time.time() + 1, 1), MAX_WAIT)
    except (KeyError, TypeError, ValueError):
        pass
    return 60 if exc.code == 429 else 0  # GitHub: wait at least a minute when it names no time


def signed_out(exc: BaseException) -> bool:
    """GitHub no longer accepts the token: the player revoked the app, or it expired."""
    return isinstance(exc, urllib.error.HTTPError) and exc.code == 401


class GitHub:
    PAUSE = 1  # seconds between two writes, as GitHub asks of its clients

    def __init__(self, repo: str, token: str | None):
        self.repo, self.token = repo, token
        self.wrote = None

    def request(self, method: str, path: str, value=None, hops: int = 2):
        if method != "GET":
            early = self.PAUSE - (time.monotonic() - self.wrote) if self.wrote is not None else 0
            if early > 0:
                time.sleep(early)
            self.wrote = time.monotonic()
        data = json.dumps(value).encode() if value is not None else None
        req = urllib.request.Request(API + path, data=data, method=method)
        req.add_header("Accept", "application/vnd.github+json")
        req.add_header("User-Agent", f"ForeverFlipSync/{VERSION}")
        req.add_header("X-GitHub-Api-Version", "2022-11-28")
        if self.token:
            req.add_unredirected_header("Authorization", f"Bearer {self.token}")
        if data:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=300) as resp:
                body = resp.read()
        except urllib.error.HTTPError as exc:
            # A renamed account or repository answers a POST with 307, which urllib does not follow:
            # every upload failed. Only GitHub's own API is followed, as the token goes with it.
            target = exc.headers.get("Location") if exc.headers else None
            if hops and exc.code in (301, 307, 308) and target and target.startswith(API + "/"):
                return self.request(method, target[len(API):], value, hops - 1)
            raise
        return json.loads(body) if body else None

    def login(self) -> str:
        return self.request("GET", "/user")["login"]

    def create_gist(self, description: str, files: dict[str, str]) -> dict:
        return self.request("POST", "/gists", {"description": description, "public": False,
                                               "files": {n: {"content": c} for n, c in files.items()}})

    def delete_gist(self, gist_id: str) -> None:
        self.request("DELETE", f"/gists/{gist_id}")

    def create_issue(self, title: str, body: str) -> dict:
        return self.request("POST", f"/repos/{self.repo}/issues", {"title": title, "body": body})

    def find_issue(self, title: str, gist_id: str) -> dict | None:
        """The issue already made for this gist, when the answer to create_issue was lost."""
        recent = self.request("GET", f"/repos/{self.repo}/issues?state=all&sort=created&direction=desc&per_page=100")
        return next((i for i in recent or [] if i.get("title") == title and gist_id in (i.get("body") or "")), None)

    def issue(self, number: int) -> dict:
        return self.request("GET", f"/repos/{self.repo}/issues/{number}")

    def last_comment(self, number: int) -> str:
        """The data repository's own answer: its workflow's or its owner's. Anybody on GitHub can comment on the
        issue, and the window shows this text to the player."""
        comments = self.request("GET", f"/repos/{self.repo}/issues/{number}/comments?per_page=100") or []
        own = [c["body"] for c in comments if (c.get("user") or {}).get("login") == "github-actions[bot]"
               or c.get("author_association") in ("OWNER", "MEMBER", "COLLABORATOR")]
        return own[-1] if own else ""


# Upload

PART = 900_000  # characters per gist file, so that every part is returned whole
MAX_UPLOAD = 40 * 1024 * 1024  # aggregate.MAX_BYTES, after base64
MAX_RAW = 200 * 1024 * 1024  # aggregate.MAX_UNPACKED
RECEIPT_TTL = ffscan.MAX_AGE + 86400
SCAN_BATCH = 4
ROW_BATCH = 750_000
BYTE_BATCH = 24 * 1024 * 1024


def package(scan: ffscan.RawScan) -> tuple[bytes, dict[str, str]]:
    """The file to share (the scan, gzip-compressed, unchanged) and its gist parts (base64)."""
    # Level 6, not 9: five times faster (0.3 s against 1.6 s for a full scan) for 4% more bytes.
    out = io.BytesIO()
    with gzip.GzipFile(fileobj=out, mode="wb", compresslevel=6, mtime=0) as writer:
        writer.write(ffscan.raw_header(scan).encode())
        text = ffscan.rows_text(scan) if scan.rows else ""
        for k in range(0, len(text), 256 * 1024):
            writer.write(text[k:k + 256 * 1024].encode())
            if writer.tell() > MAX_RAW:
                raise ValueError("The scan exceeds the community archive size limit.")
    packed = out.getvalue()
    if 4 * ((len(packed) + 2) // 3) > MAX_UPLOAD:
        raise ValueError("The compressed scan exceeds the community upload limit.")
    # Split on triples so only the last part can have base64 padding.
    step = (PART // 4) * 3
    parts = {f"scan.{k // step + 1:03d}.b64": base64.b64encode(packed[k:k + step]).decode("ascii")
             for k in range(0, len(packed), step)}
    return packed, parts


def client_line(game: pathlib.Path | None) -> str:
    """"wowf 1.60.1.70938" / "wow 12.1.5.70961 eu": the game the scan comes from (and for Retail its
    region), so the data repository keeps markets of other clients apart. Empty when the client
    cannot be read."""
    if game is None:
        return ""
    try:
        info = profiles.client_info(game) or {}
    except (OSError, ValueError):
        return ""
    product = re.sub(r"[^A-Za-z0-9_.-]", "", str(info.get("product") or ""))
    version = re.sub(r"[^0-9.]", "", str(info.get("version") or ""))
    region = re.sub(r"[^a-z]", "", str(info.get("region") or "").lower())
    if not product:
        return ""
    return f"{product} {version or '0'} {region}".strip() if product == "wow" and region \
        else f"{product} {version}".strip()


def community_market(game: pathlib.Path | None) -> bool:
    """Whether the client takes part in the community exchange: WoW Forever, and Retail when its
    region is known (each region is a market of its own). Classic and the rest do not."""
    return ffscan.market_of(client_line(game)) is not None


def issue_body(scan: ffscan.RawScan, digest: str, gist_id: str, client: str = "") -> str:
    when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(scan.at))
    return (f"A full auction house scan shared by Forever Flip Sync. It is checked, archived and this issue is "
            f"closed automatically.\n\n"
            f"Taken {when}, {len(scan.rows)} auctions.\n\n"
            f"```\nscope: {scan.scope}\ntime: {scan.at}\nauctions: {len(scan.rows)}\nseal: {scan.seal}\n"
            f"sha256: {digest}\ngist: {gist_id}\nhelper: {VERSION}\n"
            + (f"client: {client}\n" if client else "") + "```\n")


def raw_section(path: pathlib.Path) -> str:
    """The part of a saved file from the line `ForeverFlipRaw = ` on, or "" without it. Only that part
    is decoded and read: the price history before it is most of the file (35 of 42 MB)."""
    data = path.read_bytes().removeprefix(b"\xef\xbb\xbf")
    name = b"ForeverFlipRaw"
    if not data.startswith(name):
        k = data.find(b"\n" + name)
        if k < 0:
            return ""
        data = data[k + 1:]
    # line ends as read_text gave them: Windows ones become \n
    return data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")


def shareable_scans(game: pathlib.Path, state: dict, paths=None):
    """The kept full scans not shared yet that pass the checks: (scan, ident, when)."""
    done = set(state.setdefault("uploaded", []))
    done.update(state.get("receipts", {}))
    done.update(entry.get("scan") for entry in state.get("pending", []))
    done.update(state.get("parked", {}))
    for path in saved_variable_files(game) if paths is None else paths:
        try:
            scans = ffscan.scans_from_saved_variables(raw_section(path), skip=done, parse=False)
        except (ffscan.LuaError, ValueError, OSError) as exc:
            log(f"Cannot read {path}: {exc}")
            continue
        # One scan's rows at a time: all eight parsed at once took 650 MB.
        while scans:
            scan = scans.pop(0)
            ident = f"{scan.scope}@{scan.at}"
            if ident in done:
                continue
            if not scan.rows and scan.text:
                scan.rows = ffscan.parse_rows(scan.text)
            when = time.strftime("%d.%m %H:%M", time.localtime(scan.at))
            why = ffscan.check(scan, time.time())
            if why:
                rejected = state.setdefault("rejected", {})
                if rejected.get(ident) != why:
                    log(f"Not sharing the scan of {scan.scope} from {when}: {why}.")
                rejected[ident] = why
                while len(rejected) > 500:
                    del rejected[next(iter(rejected))]
                continue
            done.add(ident)
            yield scan, ident, when


def scan_time(ident: str) -> int:
    try:
        return int(ident.rsplit("@", 1)[1])
    except (IndexError, ValueError):
        return 0


def _prune_receipts(state: dict) -> None:
    now = int(time.time())
    waiting = {entry.get("scan") for entry in state.get("pending", [])}
    for channel in ("receipts", "results"):
        records = state.get(channel, {})
        for ident, record in list(records.items()):
            at = record.get("at") if isinstance(record, dict) else None
            if ident not in waiting and (not isinstance(at, int) or now - at > RECEIPT_TTL):
                del records[ident]


def mark_uploaded(state: dict, ident: str, digest: str | None = None) -> None:
    """Remembers a shared scan; the newest 500 are kept. They are ordered by the time of the scan:
    sorted as text, the realms late in the alphabet pushed out the newest scans of the others."""
    done = set(state.setdefault("uploaded", []))
    done.add(ident)
    state["uploaded"] = sorted(done, key=lambda i: (scan_time(i), i))[-500:]
    now = int(time.time())
    state.setdefault("exchange", {})["shared_at"] = now
    if digest:
        state.setdefault("receipts", {})[ident] = {"at": now, "sha256": digest}


def park(state: dict, ident: str, when: str, why: str) -> None:
    """Sets aside a scan that can never be shared as it is, so the ones after it go out."""
    parked = state.setdefault("parked", {})
    parked[ident] = {"at": int(time.time()), "why": why[:300]}
    while len(parked) > 100:
        del parked[next(iter(parked))]
    log(f"The scan {ident} from {when} cannot be shared: {why}. The others go on; Sync now tries it again.")


def send(hub: GitHub, state: dict, scan, ident: str, when: str, client: str, packed: bytes, parts: dict,
         checkpoint) -> int:
    """Uploads one scan and returns its issue number. Each step is written down before the next one, so a
    lost answer or a closed Sync goes on with the same gist and does not open a second issue."""
    sending = state.setdefault("sending", {})
    title = f"Scan upload: {scan.scope} {scan.at}"
    step, issue = sending.get(ident), None
    if step:
        issue = hub.find_issue(title, step["gist"])
        if issue is None and step.get("owner") and step["owner"] != hub.login():
            # The player signed in with another account since. The data repository refuses an issue whose
            # gist belongs to somebody else, so this account uploads the scan again.
            state.setdefault("gists_to_delete", []).append(sending.pop(ident)["gist"])
            step = None
    if not step:
        gist = hub.create_gist(f"Forever Flip scan of {scan.scope}, {when}", parts)
        step = sending[ident] = {"gist": gist["id"], "sha256": hashlib.sha256(packed).hexdigest(),
                                 "at": int(time.time()), "owner": (gist.get("owner") or {}).get("login")}
        checkpoint()
    try:
        number = (issue or hub.create_issue(title, issue_body(scan, step["sha256"], step["gist"], client)))["number"]
    except BaseException as exc:
        # No answer, or a fault of the server: the issue may exist. Anything else made none.
        unknown = exc.code >= 500 if isinstance(exc, urllib.error.HTTPError) else isinstance(exc, (OSError, HTTPException))
        if not unknown:
            del sending[ident]
            try:
                hub.delete_gist(step["gist"])
            except (HTTPException, OSError):
                state.setdefault("gists_to_delete", []).append(step["gist"])
        raise
    state.setdefault("pending", []).append({"issue": number, "gist": step["gist"], "scan": ident})
    mark_uploaded(state, ident, step["sha256"])
    del sending[ident]
    checkpoint()
    return number


FARM_GAP = 15 * 60  # seconds between two uploads of farm data: a tour past ten merchants is one of them
FARM_DAY = 40  # uploads in 24 hours; the data repository takes 48 of an account (aggregate.MAX_PER_DAY)
FARM_AGAIN = 24 * 3600  # seconds until refused farm data goes again
FARM_OPEN = 20  # uploads followed at a time
# The refusals that pass by themselves (aggregate.accept_farm).
FARM_PASSING = re.compile(r"younger than \d+ days|uploads in 24 hours")


def _farm_turn(farm: dict, now: float) -> bool:
    """Whether another upload of farm data may go now."""
    farm["times"] = [at for at in farm.get("times") or [] if 0 <= now - at < 86400]
    return not (0 <= now - farm.get("sent_at", 0) < FARM_GAP or len(farm["times"]) >= FARM_DAY
                or 0 < farm.get("retry_at", 0) - now <= FARM_AGAIN)


def share_farm(game: pathlib.Path, hub: GitHub, state: dict, paths=None, checkpoint=None, *, rates=False) -> None:
    """Sends what the addon noted about merchants and zones since the last time (farm_data.collect). The switch
    "Share farm data" decides whether it is called at all. What one upload cannot hold waits in `queue`, and what
    was sent stays in `open` until the data repository answers."""
    farm, now = state.setdefault("farm", {}), time.time()
    _follow_farm(hub, farm, now)
    week = int(now // farm_data.WEEK)
    if paths is not None and not paths and not farm.get("waiting") and not (rates and farm.get("yield_week") != week):
        return
    if not _farm_turn(farm, now):
        farm["waiting"] = True
        return
    texts = []
    for path in saved_variable_files(game):  # all of them: one that waited may not have changed since
        try:
            texts.append((path.parent.parent.name, path.read_text(encoding="utf-8", errors="replace")))
        except OSError as exc:
            log(f"Cannot read {path}: {exc}")
    try:
        new, after = farm_data.collect(texts, farm, now, rates=rates)
    except ffscan.LuaError as exc:
        log(f"Cannot read the farm data: {exc}")
        return
    farm.update(after, queue=[*(farm.get("queue") or []), *new])
    if rates:
        farm["yield_week"] = week
    lines, rest = farm_data.batch(farm["queue"], now, rates=rates)
    if lines:
        client = client_line(game)
        title = f"{farm_data.TITLE} {ffscan.market_of(client) or 'forever'} {time.strftime('%Y-%m-%d %H:%M', time.gmtime(now))}"
        number = hub.create_issue(title, farm_data.issue_body(lines, client, VERSION))["number"]
        farm.update(sent_at=int(now), said=farm_data.describe(lines), times=[*farm["times"], int(now)],
                    open=[*(farm.get("open") or []), {"issue": number, "lines": lines}][-FARM_OPEN:])
        farm.pop("refused", None)
        log(f"Shared farm data: {farm['said']} (issue #{number}).")
    farm["queue"] = rest
    farm["waiting"] = bool(rest)
    if checkpoint:
        checkpoint()


def _follow_farm(hub: GitHub, farm: dict, now: float) -> None:
    """Whether the data repository took the farm uploads. A refusal is shown in the window, and what was refused
    for a reason that passes goes again a day later."""
    if farm.get("issue"):  # sent by Sync before it kept the lines
        farm["open"] = [*(farm.get("open") or []), {"issue": farm.pop("issue"), "lines": []}]
    for sent in list(farm.get("open") or []):
        try:
            if hub.issue(sent["issue"])["state"] != "closed":
                continue
            answer = hub.last_comment(sent["issue"])
        except urllib.error.HTTPError as exc:
            if exc.code not in (404, 410):
                raise
            answer = ""
        farm["open"].remove(sent)
        if "refused" in answer.lower():
            farm["refused"] = answer.partition(":")[2].strip() or answer
            log(f"Farm data: {answer}")
            if FARM_PASSING.search(answer):
                farm.update(queue=[*sent["lines"], *(farm.get("queue") or [])], retry_at=int(now) + FARM_AGAIN, waiting=True)


def upload_new_scans(game: pathlib.Path, hub: GitHub, state: dict, paths=None, checkpoint=None) -> None:
    checkpoint = checkpoint or (lambda: None)
    client = client_line(game)
    _prune_receipts(state)
    for ident, step in list(state.get("sending", {}).items()):
        if time.time() - step.get("at", 0) > RECEIPT_TTL:  # the scan is too old to share now
            state.setdefault("gists_to_delete", []).append(state["sending"].pop(ident)["gist"])
    for ident in [i for i in state.get("failed", {}) if time.time() - scan_time(i) > RECEIPT_TTL]:
        del state["failed"][ident]
    try:
        _upload_scans(game, hub, state, paths, checkpoint, client)
    finally:
        for name in ("sending", "failed"):
            if not state.get(name):
                state.pop(name, None)


def _upload_scans(game, hub, state, paths, checkpoint, client) -> None:
    scans = auctions = size = 0
    held = None  # the error of a scan that fails every time, shown once the others are out
    if state.get("upload_backlog"):
        paths = None
    for scan, ident, when in shareable_scans(game, state, paths):
        if scans and (scans >= SCAN_BATCH or auctions + len(scan.rows) > ROW_BATCH or size >= BYTE_BATCH):
            state["upload_backlog"] = True
            return
        try:
            packed, parts = package(scan)
        except ValueError as exc:
            park(state, ident, when, str(exc))
            continue
        if scans and size + len(packed) > BYTE_BATCH:
            state["upload_backlog"] = True
            return
        failed = state.setdefault("failed", {})
        try:
            number = send(hub, state, scan, ident, when, client, packed, parts, checkpoint)
        except urllib.error.HTTPError as exc:
            if exc.code in (413, 422):
                failed.pop(ident, None)
                park(state, ident, when, describe(exc))
                continue
            if signed_out(exc):
                raise  # says nothing about the scan
            failed[ident] = failed.get(ident, 0) + 1
            # The third time it may be this scan and not GitHub: the next one tells.
            if held is not None or failed[ident] < 3 or wait_of(exc):
                raise
            held = exc
            continue
        failed.pop(ident, None)
        log(f"Shared the scan of {scan.scope} from {when}: {len(scan.rows)} auctions, "
            f"{len(packed) // 1024} KB (issue #{number}).")
        scans += 1
        auctions += len(scan.rows)
        size += len(packed)
        del parts, packed, scan
    state.pop("upload_backlog", None)
    if held is not None:
        raise held


def upload_outcome(answer: str) -> str:
    """The data repository's answer in one word: published, waiting (for a confirming scan of
    another player), refused or closed."""
    text = answer.lower()
    # "Refused: this scan was uploaded already" means the scan is in the data already: a second copy
    # of it (one the game once saved without a realm name, resent under the right one) is no failure.
    if "uploaded already" in text:
        return "published"
    if "refused" in text:
        return "refused"
    if "published in the community prices now" in text or "in the community prices already" in text:
        return "published"
    if "as soon as" in text:
        return "waiting"
    # "Current status: confirmed." (an aggregator without a text for it) was read as waiting.
    if "status: confirmed" in text:
        return "published"
    if "confirm" in text:
        return "waiting"
    return "closed"


def refused_upload(state: dict) -> str | None:
    """Why the player's newest upload was refused, or None when it was not. A player whose
    uploads the data repository refuses (a GitHub account younger than 7 days, among others) took
    the zero they download for a broken helper (issue #14 of the addon)."""
    results = state.get("results") or {}
    newest = max(results.values(), key=lambda r: r.get("at", 0), default=None)
    if not newest or upload_outcome(newest.get("answer") or newest.get("outcome") or "") != "refused":
        return None
    answer = newest.get("answer", "").replace("❌", "").strip()
    for lead in ("The scan was refused:", "Refused:"):
        if answer.startswith(lead):
            answer = answer[len(lead):].strip()
    return f"your last upload was refused ({answer.rstrip('.')})" if answer else "your last upload was refused"


def zero_reasons(report: dict, state: dict) -> list[str]:
    """Why a download brought no scans, in short words for the log and the window."""
    reasons = []
    for info in report.values():
        reason = info.get("reason") if isinstance(info, dict) else None
        if reason:
            short = SHORT_REASONS.get(reason, reason)
            if short not in reasons:
                reasons.append(short)
    refused = refused_upload(state)
    if refused:
        reasons.append(refused)
    return reasons


WAITING_FOR = 26 * 3600  # the data repository's 24 hours of waiting, and a run or two
REFUSED_FOR = 7 * 86400  # a refusal stays on the window for a week, then the next uploads tell


def remember_outcome(state: dict, ident: str, outcome: str, answer: str) -> None:
    results = state.setdefault("results", {})
    results.pop(ident, None)
    results[ident] = {"outcome": outcome, "at": int(time.time()), "answer": answer[:300]}
    while len(results) > 100:
        del results[next(iter(results))]


def follow_uploads(hub: GitHub, state: dict) -> None:
    """Report each upload independently and delete its gist after the issue closes.

    Drop missing issues (404 or 410) and retry other read failures on the next pass.
    """
    waiting = []
    pending = state.get("pending", [])
    for place, item in enumerate(pending):
        if not item.get("issue"):
            continue  # nothing to follow without an issue
        try:
            issue = hub.issue(item["issue"])
            if issue["state"] != "closed":
                waiting.append(item)
                continue
            answer = hub.last_comment(item["issue"]) or issue.get("state_reason") or "closed"
        except (HTTPException, OSError, ValueError, KeyError, TypeError) as exc:
            if isinstance(exc, urllib.error.HTTPError) and exc.code in (404, 410):
                log(f"Scan {item['scan']}: its issue #{item['issue']} is gone; it is not followed any more.")
                remember_outcome(state, item["scan"], "closed", f"issue #{item['issue']} is gone")
                continue
            # Over GitHub's limit the other questions would only prolong it; signed out, all get the same answer.
            if wait_of(exc) or signed_out(exc):
                state["pending"] = waiting + pending[place:]
                raise
            waiting.append(item)
            log(f"Scan {item['scan']}: cannot read issue #{item['issue']} now ({describe(exc)}).")
            continue
        log(f"Scan {item['scan']}: {answer}")
        remember_outcome(state, item["scan"], upload_outcome(answer), answer)
        if item.get("gist"):
            state.setdefault("gists_to_delete", []).append(item["gist"])
    state["pending"] = waiting
    delete_gists(hub, state)


def delete_gists(hub: GitHub, state: dict) -> None:
    """Deletes the gists of finished uploads. One that cannot be deleted now (no connection, GitHub
    busy) is tried again at the next pass: dropped after one failure, the scan stayed in the
    player's account for good."""
    left, limited = [], False
    for gist_id in dict.fromkeys(state.get("gists_to_delete") or []):
        if limited:
            left.append(gist_id)
            continue
        try:
            hub.delete_gist(gist_id)
        except (HTTPException, OSError) as exc:
            if not (isinstance(exc, urllib.error.HTTPError) and exc.code == 404):
                left.append(gist_id)
                limited = wait_of(exc) > 0
                log(f"Could not delete the upload gist {gist_id} now ({describe(exc)}); it is tried again later.")
    if left:
        state["gists_to_delete"] = left
    else:
        state.pop("gists_to_delete", None)


# Download

SCOPE_KEY = re.compile(rb'\["([^"\]]+-(?:Alliance|Horde|Neutral|Server))"\]\s*=\s*\{')
_SCOPES: dict[str, tuple] = {}  # path: ((mtime_ns, size), scopes): the file is read again only when it changes


def scope_keys(data: bytes, piece: int = 4_000_000) -> set[str]:
    """The auction house keys in a saved file, read a few MB at a time (cut at line ends)."""
    found, start = set(), 0
    while start < len(data):
        end = data.find(b"\n", start + piece)
        end = len(data) if end < 0 else end + 1
        found.update(SCOPE_KEY.findall(data, start, end))
        start = end
    return {m.decode("utf-8", errors="replace") for m in found}


def my_scopes(game: pathlib.Path) -> set[str]:
    """Include the neutral house for every detected Forever region and ruleset, even before a visit."""
    if game.name.lower() == "_forever_":
        detected = profiles.forever_scopes(game)
        # The houses found are remembered for this game: a later save that names no character (the
        # addon's data lost, or not yet written) still gets prices for them (profiles.fallback_scopes).
        known_path = config_dir() / "houses.json"
        known = load_json(known_path, {})
        known = known if isinstance(known, dict) else {}
        key = str(game).casefold()
        if detected:
            if sorted(detected) != known.get(key):
                known[key] = sorted(detected)
                try:
                    save_json(known_path, known)
                except OSError:
                    pass
        else:
            remembered = known.get(key)
            detected = profiles.fallback_scopes(game, remembered if isinstance(remembered, list) else ())
        return detected | {scope.rsplit("-", 1)[0] + "-Neutral" for scope in detected}
    scopes = set()
    for path in saved_variable_files(game):
        try:
            st = path.stat()
            mark = (st.st_mtime_ns, st.st_size)
            known = _SCOPES.get(str(path))
            if known is None or known[0] != mark:
                found = scope_keys(path.read_bytes())
                known = _SCOPES[str(path)] = (mark, found)
        except OSError:
            continue
        scopes.update(known[1])
    # "?-Alliance" and "-Alliance" are what the addon wrote while the client gave no realm name.
    return {s for s in scopes if not s.startswith(("?-", "-"))}


def market_path(market: str, file: str) -> str:
    """The path of a file of the market under shared/: Forever's at its top, Retail's in its folder."""
    return f"{market}/{file}" if market else file


_SHARED: dict[str, tuple[str, str]] = {}  # url: (ETag, text) of the last download


def fetch_shared(repo: str, path: str) -> str | None:
    """A file under shared/ of the data repository, or None when it has none. One that has not changed since
    the last pass (they are megabytes, asked for every 15 minutes) is not downloaded again."""
    url = RAW_URL.format(repo=repo, file=path)
    req = urllib.request.Request(url, headers={"User-Agent": f"ForeverFlipSync/{VERSION}"})
    known = _SHARED.get(url)
    if known:
        req.add_header("If-None-Match", known[0])
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            text = resp.read().decode("utf-8")
            tag = getattr(resp, "headers", {}).get("ETag")
            if isinstance(tag, str):
                _SHARED[url] = (tag, text)
            return text
    except urllib.error.HTTPError as exc:
        if exc.code == 304 and known:
            return known[1]
        if exc.code == 404:
            return None
        raise


def fetch_status(repo: str, market: str = "") -> dict | None:
    """shared/status.json of the data repository (aggregate.write_status), or None when it has none
    yet or it cannot be read: then the summaries are used as before."""
    try:
        status = json.loads(fetch_shared(repo, market_path(market, "status.json")) or "null")
    except ValueError:
        return None
    return status if isinstance(status, dict) and isinstance(status.get("markets"), dict) else None


def download_shared(game: pathlib.Path, repo: str, uploaded: list[str] | None = None,
                    report: dict | None = None) -> int:
    """Writes the community summaries of the player's auction houses into ForeverFlip_Shared.
    `report` receives {scope: {scans, own, latest}}: own counts the player's own shared scans,
    which the addon skips (they are in its history already). With the data repository's status.json
    it also gets published_at (when the repository last published a scan of it), checked_at and,
    when the community price is not reliable yet, reason; such a market's summaries are withheld."""
    texts = []
    mine = set(uploaded or [])
    market = ffscan.market_of(client_line(game)) or ""
    status = fetch_status(repo, market)
    markets = (status or {}).get("markets", {})
    for_addon = {}
    wanted = []
    houses = my_scopes(game)
    for scope in sorted(houses):
        house = markets.get(scope)
        if status is not None:
            extra = {"checked_at": status.get("checked_at"),
                     "published_at": (house or {}).get("published_at"),
                     "uploaders": (house or {}).get("uploaders"),
                     "reason": (house or {}).get("reason") if house else "no scan of it is published yet"}
            for_addon[scope] = extra
            if house is None or not house.get("reliable"):
                if report is not None:
                    report[scope] = {"scans": 0, "own": 0, "latest": (house or {}).get("latest_published"),
                                     **extra}
                continue
        else:
            extra = {}
        wanted.append((scope, extra))

    def fetch_farm():
        # Farm data is an extra: the prices that came are written without it.
        path = market_path(market, "farm.txt")
        try:
            return fetch_shared(repo, path)
        except (HTTPException, OSError, ValueError) as exc:
            log(f"Farm data of other players cannot be read now: {describe(exc)}.")
            return _SHARED.get(RAW_URL.format(repo=repo, file=path), (None, None))[1]

    def fetch(scope):
        # The repository names the file: the rule for realm names outside ASCII changed after Sync 0xAGb2.
        name = (markets.get(scope) or {}).get("file")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9-]+\.txt", name):
            name = scope_file(scope)
        return fetch_shared(repo, urllib.parse.quote(market_path(market, name)))
    # The houses' files come at once, not one after another: each is a separate request.
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        farm = pool.submit(fetch_farm)
        bodies = list(pool.map(fetch, [scope for scope, _ in wanted]))
    # Scans of a house the installed site pack covers are dropped by the pack's loader before the
    # addon reads them: written here they only made Data.lua several megabytes larger.
    cover = ffscan.official_cover(game)
    downloaded = 0  # the count reported, whether or not the pack made a scan unnecessary
    for (scope, extra), body in zip(wanted, bodies):
        if body is None:
            if report is not None:
                report[scope] = {"scans": 0, "own": 0, "latest": None, **extra}
            continue
        # A summary belongs to one house even when two names have the same file slug.
        # The addon also identifies each scan by its house and timestamp.
        times = set()
        for line in body.splitlines():
            at = ffscan.summary_time(line, scope)
            if at is not None and at not in times:
                times.add(at)
                downloaded += 1
                if not ffscan.covered_by_official(line, cover):
                    texts.append(line)
        if report is not None:
            own = sum(1 for at in times if f"{scope}@{at}" in mine)
            report[scope] = {"scans": len(times), "own": own, "latest": max(times, default=None), **extra}
    addons = game / "Interface" / "AddOns"
    folder = addons / "ForeverFlip_Shared"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "ForeverFlip_Shared.toc").write_text(ffscan.pack_toc(ffscan.SHARED_TOC, game), encoding="utf-8")
    if not (folder / "Plans.lua").exists():  # the toc names it; the site link fills it
        (folder / "Plans.lua").write_text(site_link.plans_file([], int(time.time())), encoding="utf-8")
    # Swapped in whole: a /reload in the middle of a write would read half a file.
    site_link._write(folder / "Data.lua",
                     ffscan.lua_data_file(texts, time.time(), uploaded, for_addon or None, LATEST.get(str(game)),
                                          farm_data.for_addon(farm.result(), houses)))
    return downloaded


# Addon updates

def addon_settings(config: dict) -> tuple[bool, bool]:
    """(install updates automatically, beta tester as chosen; addon_update.channel adds the
    automatic choice from the installed build)."""
    return bool(config.get("update_addon", True)), bool(config.get("beta", False))


# The newest release of the player's channel per game folder (each installation has its own build and
# so its own channel), from the last update check: download_shared writes it into that game's addon
# data, so the addon can show that an update is out (it has no internet).
LATEST: dict = {}


def check_addon(game: pathlib.Path, config: dict) -> dict:
    """{installed, release (the newer release or None), development (a checkout, never replaced),
    beta, beta_auto (the beta was chosen from the installed build, not by the player)}."""
    installed = addon_update.installed_version(game)
    beta, auto = addon_update.channel(config, installed)
    releases = addon_update.fetch_releases(config.get("addon_repo") or ADDON_REPO, f"ForeverFlipSync/{VERSION}")
    found = addon_update.candidates(releases, beta)
    LATEST[str(game)] = {key: found[0][key] for key in ("version", "beta", "page")} if found else None
    return {"installed": installed, "release": addon_update.newer(installed, releases, beta),
            "development": addon_update.is_development_copy(game), "beta": beta, "beta_auto": auto}


def apply_beta_choice(config: dict, status: dict) -> bool:
    """Keeps an automatic beta choice in the config, not marked as the player's; True if changed."""
    if status.get("beta_auto") and not config.get("beta") and not config.get("beta_by_user"):
        config["beta"] = True
        config["beta_by_user"] = False
        return True
    return False


def update_addon(game: pathlib.Path, release: dict, backups: pathlib.Path | None = None) -> dict:
    """Installs `release`; returns what addon_update.install returns."""
    if addon_update.is_development_copy(game):
        raise addon_update.UpdateError("the installed addon is a development copy; it is not replaced")
    backups = backups or config_dir() / "addon-backups"
    result = addon_update.install(game, release, backups, f"ForeverFlipSync/{VERSION}")
    when = "restart the game (files were added or removed)" if result["restart"] else "use /reload in game"
    previous = addon_update.brand(result['previous']) if result['previous'] else 'nothing'
    log(f"Forever Flip updated from {previous} to {addon_update.brand(result['version'])}"
        f"{' (beta)' if release.get('beta') else ''}: {when}. The previous version is kept in {backups}.")
    return result


def check_helper(config: dict, fetch=None, exe=None) -> dict:
    """{current, release, frozen}: a newer Forever Flip Sync for the chosen channel (self_update)."""
    fetch = fetch or addon_update.fetch_releases
    releases = fetch(config.get("addon_repo") or ADDON_REPO, f"ForeverFlipSync/{VERSION}")
    exe = self_update.running_executable() if exe is None else exe
    return self_update.check(releases, bool(config.get("beta")), VERSION, exe or None)


def addon_pass(game: pathlib.Path, config: dict, install: bool | None = None) -> dict | None:
    """Looks for a newer release and installs it when updates are automatic (or `install`)."""
    automatic, _ = addon_settings(config)
    if addon_update.recover(game):
        log("The last addon update was interrupted. The previous version of Forever Flip is back in place.")
    status = check_addon(game, config)
    release = status["release"]
    if release is None:
        return status
    if status["development"]:
        log(f"Forever Flip {addon_update.brand(release['version'])} is out; this installation is a development copy and is left alone.")
        return status
    if automatic if install is None else install:
        profile = profiles.find_install(config, game)
        status["result"] = (update_addon(game, release, profiles.backups_folder(config_dir(), profile))
                            if profile else update_addon(game, release))
        status["installed"], status["release"] = release["version"], None
    else:
        version = addon_update.brand(release['version'])
        log(f"Forever Flip {version}{' (beta)' if release['beta'] else ''} is available. Run with --update-addon to install it.")
    return status


def update_retry(failures: int) -> int:
    """Seconds until the next look after `failures` failed ones in a row: 5 minutes, then twice as long
    each time. Sync starts with Windows, often before the network is up, and waiting the whole six hours
    left a PC that is on for less without updates."""
    return min(UPDATE_EVERY, 300 * 2 ** min(max(failures, 1) - 1, 10))


# Main loop

class SyncError(RuntimeError):
    retry_after = 0.0  # seconds the server asked for (wait_of)
    signed_out = False  # GitHub no longer accepts the sign-in


def describe(exc: BaseException) -> str:
    """A failure in words a player can act on. The missing file is named: a bare "[Errno 2] No such
    file or directory" from a build without its TLS resource said nothing about what was missing."""
    if isinstance(exc, urllib.error.HTTPError):
        return f"GitHub answered {exc.code} {exc.reason}"
    if isinstance(exc, urllib.error.URLError):
        reason = exc.reason
        return f"no connection to GitHub ({describe(reason) if isinstance(reason, BaseException) else reason})"
    if isinstance(exc, OSError) and exc.filename:
        return f"{exc.strerror or exc}: {exc.filename}"
    return str(exc) or type(exc).__name__


def run_once(game: pathlib.Path, repo: str, state: dict, token: str | None, upload: bool,
             paths=None, download=True, checkpoint=None, config=None, progress=None, farm=False) -> int | None:
    progress = progress or (lambda _message: None)
    if not community_market(game):
        if not state.get("other_game"):
            log("Community prices are not shared for this client (only WoW Forever and Retail with a "
                "known region are); it keeps its scans to itself.")
            state["other_game"] = True
        return None
    errors, wait, ended = [], 0.0, False
    if farm and token:
        progress("Sharing farm data…")
        try:
            share_farm(game, GitHub(repo, token), state, paths=paths, checkpoint=checkpoint,
                       rates=(config or {}).get("farmRates") is True)
        except (HTTPException, OSError, ValueError, KeyError, TypeError) as exc:
            state["farm"]["waiting"] = True
            ended = signed_out(exc)
            if not ended or not upload:
                errors.append("Sharing farm data: GitHub no longer accepts the sign-in. Sign in to GitHub again"
                              if ended else f"Sharing farm data: {describe(exc)}")
            wait = wait_of(exc)
    if upload:
        if token:
            progress("Uploading scans and journal entries…")
            hub = GitHub(repo, token)
            try:
                follow_uploads(hub, state)
                upload_new_scans(game, hub, state, paths=paths, checkpoint=checkpoint)
            except (HTTPException, OSError, ValueError) as exc:
                ended = ended or signed_out(exc)
                errors.append("Sharing: GitHub no longer accepts the sign-in. Sign in to GitHub again"
                              if ended else f"Sharing: {describe(exc)}")
                wait = max(wait, wait_of(exc))
        elif not state.get("warned"):
            log("Sign in with GitHub under Data sources to share scans (or run with --login). "
                "Community downloads still work.")
            state["warned"] = True
    count = None
    exchange = state.setdefault("exchange", {})
    if download:
        progress("Downloading community scans…")
        report = {}
        if config is not None and str(game) not in LATEST:
            # The update check runs beside the first download (the window starts both): without its
            # answer this Data.lua would lose the release the addon is to name.
            try:
                check_addon(game, config)
            except (addon_update.UpdateError, HTTPException, OSError, ValueError):
                pass
        try:
            count = download_shared(game, repo, state.get("uploaded", []), report=report)
            if count == 0:
                # The index can be reachable while a market still has no trustworthy prices. Keep
                # that reason beside the zero count so the Sync log does not look like a Wine or
                # network failure. The detailed market text is the same one shown in Prices.
                reasons = zero_reasons(report, state)
                if reasons:
                    exchange["download_notice"] = f"0 scans ready — {'; '.join(reasons)}"
                    log(f"Community data: {exchange['download_notice']}. In game, use /reload to read updated prices.")
                else:
                    exchange.pop("download_notice", None)
                    log("Community data: 0 scans ready. In game, use /reload to read updated prices.")
            else:
                exchange.pop("download_notice", None)
                log(f"Community data: {count} scans ready. In game, use /reload to read updated prices.")
            exchange["downloaded_at"] = int(time.time())
            exchange["scopes"] = report
        except (HTTPException, OSError, ValueError) as exc:
            errors.append(f"Community download: {describe(exc)}")
            wait = max(wait, wait_of(exc))
    if errors:
        exchange["error"], exchange["error_at"] = "; ".join(errors), int(time.time())
        failure = SyncError("; ".join(errors))
        failure.retry_after, failure.signed_out = wait, ended
        raise failure
    if download or ((upload or farm) and token):  # something was exchanged
        exchange["ok_at"] = int(time.time())
        exchange.pop("error", None)
    return count


def _when(at) -> str:
    return time.strftime("%d.%m %H:%M", time.localtime(at))


def _positive_count(count) -> int | None:
    return count if type(count) is int and count > 0 else None


def _price_count(count) -> str:
    if _positive_count(count) is None:
        return ""
    return " · 1 price" if count == 1 else f" · {count:,} prices"


def _price_result(link, count, at, installed, first):
    action = "Installed" if installed else "Up to date"
    houses = "auction house" if count == 1 else "auction houses"
    counts = link.get("price_counts", {})
    detail = _price_count(sum(counts.values())) if counts and len(counts) == count else ""
    # Keep the result across restarts. A reminder to restart WoW belongs to this run only.
    link["price_result"] = f"{action}{detail} · {count} {houses} · latest {_when(at)}"
    if link.get("price_missing"):
        link["price_result"] += " · no site prices now for " + ", ".join(map(house_name, link["price_missing"]))
    suffix = ". Restart WoW" if first else ". Use /reload in game" if installed else ""
    return link["price_result"] + suffix


def community_report(state: dict) -> dict:
    """Keep website price snapshots and GitHub scan summaries separate for each raw house key."""
    exchange = state.get("exchange") or {}
    link = state.get("site") or {}
    markets = {}
    report = {"markets": markets}
    if exchange.get("download_notice"):
        report["github_notice"] = exchange["download_notice"]
    farm = state.get("farm") or {}
    if farm.get("refused") or farm.get("said"):
        report["farm"] = f"refused: {farm['refused']}" if farm.get("refused") else \
            f"{farm['said']}, sent {_when(farm.get('sent_at') or 0)}"
    ok_at, error_at = exchange.get("ok_at"), exchange.get("error_at") or 0
    if exchange.get("error") and error_at >= (ok_at or 0):
        report["github_error"] = f"Error {_when(error_at)} · {exchange['error']}"
    if link.get("error") and (link.get("error_at") or 0) >= (link.get("ok_at") or 0):
        report["website"] = f"error {_when(link.get('error_at') or 0)} · {link['error']}"
    elif link.get("price_result"):
        report["website"] = link["price_result"]
    elif link.get("ok_at"):
        action = "prices and plans downloaded" if link.get("read_only") else "prices, plans and journal exchanged"
        report["website"] = f"{action} {_when(link['ok_at'])}"
    skew = link.get("clock_skew")
    if report.get("website") and isinstance(skew, (int, float)) and abs(skew) >= 300:
        # Times in this window follow the PC clock, so a wrong clock is said where the times are read.
        report["website"] += f" · this PC's clock is {round(abs(skew) / 60)} min {'behind' if skew > 0 else 'ahead of'} the site"
    price_times = link.get("price_times") or {}
    if link.get("pack_locked"):
        price_times = {}
        report["website_notice"] = "unavailable on this account"
    elif not price_times and link.get("price_check"):
        report["website_notice"] = "no detected character market or published snapshot"
    price_counts = link.get("price_counts")
    if not isinstance(price_counts, dict):
        price_counts = {}
    newest_shared = {}
    for ident in state.get("uploaded") or []:
        scope, at = ident.rsplit("@", 1)[0], scan_time(ident)
        newest_shared[scope] = max(newest_shared.get(scope, 0), at)
    scopes = exchange.get("scopes") or {}
    for scope in sorted(scopes.keys() | price_times.keys()):
        if scope.startswith(("?-", "-")):
            continue
        markets[scope] = {
            "name": house_name(scope),
            "prices": _positive_count(price_counts.get(scope)) if scope in price_times else None,
            "price_time": _when(price_times[scope]) if scope in price_times else "",
            "scans": "",
        }
        if scope not in scopes:
            continue
        info = scopes[scope]
        scans, own = info.get("scans") or 0, info.get("own") or 0
        reason = info.get("reason")
        if reason:
            said = SHORT_REASONS.get(reason, reason)
        elif not scans:
            said = "nothing published yet"
        elif scans <= own:
            said = "only your own scans so far"
        else:
            said = f"{scans} scans" + (f", newest {_when(info['latest'])}" if info.get("latest") else "")
        mine = newest_shared.get(scope)
        if mine and mine > (info.get("latest") or 0) and not reason:
            said += " · yours not published yet"
        markets[scope]["scans"] = said
    results = (state.get("results") or {}).values()
    # A waiting scan is confirmed or given up within the data repository's 24 hours; nothing tells
    # the helper which, so an older "waiting" is no longer counted (it only ever grew).
    now = time.time()
    counts = (("being checked", len(state.get("pending") or [])),
              ("awaiting a second player", sum(1 for r in results if r.get("outcome") == "waiting"
                                               and now - (r.get("at") or 0) <= WAITING_FOR)),
              ("refused", sum(1 for r in results if upload_outcome(r.get("answer") or r.get("outcome") or "")
                              == "refused" and now - (r.get("at") or 0) <= REFUSED_FOR)))
    parts = [f"{n} {what}" for what, n in counts if n]
    if exchange.get("shared_at"):
        parts.insert(0, f"sent {_when(exchange['shared_at'])}")
    report["uploads"] = parts
    return report


def community_status(state: dict) -> list[str]:
    """Render the source report in the existing line-oriented format."""
    report = community_report(state)
    lines = []
    if report.get("github_error"):
        lines.append(report["github_error"])
    elif report.get("github_notice"):
        lines.append(report["github_notice"])
    for row in report["markets"].values():
        if row["scans"]:
            lines.append(f"{row['name']}: {row['scans']}")
    if report["uploads"]:
        lines.append("Your scans: " + ", ".join(report["uploads"]))
    if report.get("website"):
        lines.append("Site: " + report["website"])
    if report.get("website_notice"):
        lines.append("Site prices: " + report["website_notice"])
    for scope, row in report["markets"].items():
        if row["price_time"]:
            lines.append(f"Site · {scope}: {row['price_time']}{_price_count(row['prices'])}")
    return lines


# The data repository's reasons (aggregate.py), as the window says them.
SHORT_REASONS = {
    "no scan of it is published yet": "nothing published yet",
    "the newest published scan is more than 7 days old": "prices older than 7 days",
}


def house_name(scope: str) -> str:
    """"CAMWOW EU4 Realm 3 PvE-Alliance" -> "CAMWOW EU4 Realm 3 PvE (Alliance)"."""
    realm, _, side = scope.rpartition("-")
    return f"{realm} ({side})" if realm else scope


def price_failure(text: str, exc: BaseException) -> site_link.LinkError:
    """A failed price download in words, with the wait the site asked for."""
    failure = site_link.LinkError(text)
    failure.retry_after = wait_of(exc)
    return failure


_copying = threading.Lock()  # a sync and the window's own timer may both ask for a copy


def copy_saves(game: pathlib.Path, state_path: pathlib.Path) -> None:
    """A dated copy of the saved game data, when one is due (saves_backup)."""
    try:
        with _copying:
            made = saves_backup.keep(saved_variable_files(game), state_path.parent / "saves-backup" / state_path.stem)
    except (OSError, ValueError) as exc:
        log(f"The saved game data was not copied: {describe(exc)}.")
    else:
        if made:
            log(f"Copied the saved game data to {made}.")


class SyncSession:
    def __init__(self, game, repo, state, state_path, token, upload, config=None, *, download_only=False):
        self.game, self.repo, self.state = game, repo, state
        self.state_path, self.token, self.upload = state_path, token, upload
        self.config = config or {}
        self.download_only = download_only
        self.last_seen = {}
        self.next_download = self.next_follow = self.retry_at = 0.0
        self.failures = 0
        self.site_wait = 0.0  # seconds the site asked to be left alone for
        self.site_until = 0.0  # and the moment that ends
        self.refused_token = None  # GitHub answered 401 to it
        self._progress = lambda _message: None

    @property
    def farm(self):
        """Whether the player shares farm data: a switch of its own, off until the player agrees."""
        return bool(self.config.get("farm")) and not self.download_only

    def refresh_credentials(self, config, force=False):
        if (self.upload or self.farm) and not self.download_only and (force or not self.token):
            token = find_token(config)
            if token and token == self.refused_token and not force:
                token = None  # the file still holds it until the player signs in again
            if token and token != self.token:
                self.last_seen = {}
                self.retry_at = 0
                self.state.pop('warned', None)
            self.token = token

    def site_failure(self, folder, exc):
        reason = f"No connection to the site ({exc.reason})" if isinstance(exc, urllib.error.URLError) else str(exc)
        if isinstance(exc, site_link.SignedOut):
            try:
                site_link.forget_site(folder, self.game, self.config)
            except OSError as error:
                reason += f". Local sign-out error: {error}"
        self.state.setdefault("site", {}).update(error=reason, error_at=int(time.time()))
        return reason

    def _retail_prices(self, token, progress):
        """The prices of the player's Retail realms, with what the window shows about them."""
        done = retail_prices.download(self.game, site_link.site_url(self.config), my_scopes(self.game),
                                      f"ForeverFlipSync/{VERSION}", token=token, progress=progress)
        link = self.state.setdefault("site", {})
        link.update(price_times=done["times"], price_counts=done["counts"], price_missing=done["missing"],
                    price_check=int(site_link.site_now()), pack_locked=False)
        link.pop("error", None)
        return done

    def download_retail_prices(self, progress=None):
        """The prices button on a Retail client: seven days without an account, thirty when the site gives them."""
        folder = config_dir()
        first = not (self.game / "Interface/AddOns/ForeverFlip_Official/ForeverFlip_Official.toc").is_file()
        try:
            done = self._retail_prices(site_link.load_token(folder) if edition.FULL else None, progress)
            return (_price_result(self.state["site"], done["houses"], done["at"], done["installed"], first)
                    + retail_prices.note(done))
        except (site_link.LinkError, HTTPException, OSError, ValueError) as exc:
            raise price_failure(f"Prices not downloaded: {self.site_failure(folder, exc)}", exc) from exc
        finally:
            save_json(self.state_path, self.state)

    def download_site_prices(self, progress=None):
        if retail_prices.is_retail(self.game):
            return self.download_retail_prices(progress)
        if not edition.FULL:
            return self.download_free_prices(progress)
        folder = config_dir()
        token = site_link.load_token(folder)
        if not token:
            raise site_link.LinkError("Sign in to the site to download prices")
        first = not (self.game / "Interface/AddOns/ForeverFlip_Official/ForeverFlip_Official.toc").is_file()
        try:
            done = site_link.exchange(self.game, folder, site_link.site_url(self.config), token, self.state,
                                      my_scopes(self.game), [], agent=f"ForeverFlipSync/{VERSION}", prices_only=True,
                                      progress=progress)
            return _price_result(self.state.setdefault("site", {}), done["houses"], done["at"], done["installed"], first)
        except (site_link.LinkError, HTTPException, OSError, ValueError) as exc:
            raise price_failure(self.site_failure(folder, exc), exc) from exc
        finally:
            save_json(self.state_path, self.state)

    def download_free_prices(self, progress=None):
        """Get 7 day prices of the public build: no account, the site's seven-day pack."""
        if retail_prices.is_retail(self.game):
            return self.download_retail_prices(progress)
        first = not (self.game / "Interface/AddOns/ForeverFlip_Official/ForeverFlip_Official.toc").is_file()
        report = {}
        link = self.state.setdefault("site", {})
        try:
            done = site_link.free_prices(self.game, site_link.site_url(self.config), my_scopes(self.game),
                                         agent=f"ForeverFlipSync/{VERSION}", progress=progress, report=report)
            installed = report.pop("installed")
            link.update(report, price_check=int(site_link.site_now()), pack_locked=False, price_missing=[])
            link.pop("error", None)
            return _price_result(link, done["houses"], max(report["price_times"].values()), installed, first)
        except (site_link.LinkError, HTTPException, OSError, ValueError) as exc:
            link.update(error=str(exc), error_at=int(time.time()))
            raise price_failure(f"Prices not downloaded: {exc}", exc) from exc
        finally:
            save_json(self.state_path, self.state)

    def site_pass(self, progress=None):
        """Prices and plans from the site, the journal back to it, when Sync is linked to the site.
        Return None when unlinked, False on failure, or the exchange summary on success."""
        if not edition.FULL:
            return None
        folder = config_dir()
        token = site_link.load_token(folder)
        if not token:
            return None
        first = not (self.game / "Interface/AddOns/ForeverFlip_Official/ForeverFlip_Official.toc").is_file()
        report = {}
        known = (self.state.get("site") or {}).get("price_missing")
        retail = retail_prices.is_retail(self.game)
        if retail and not site_prices_due(self.state):
            return {"houses": 0, "official": False, "plans": 0, "sent": 0}
        try:
            if retail:
                # The site has no plans or journal for Retail, only prices.
                report = self._retail_prices(token, progress or self._progress)
                done = {"houses": report["houses"], "official": report["installed"], "plans": 0, "sent": 0}
            else:
                done = site_link.exchange(self.game, folder, site_link.site_url(self.config), token, self.state,
                                          my_scopes(self.game), [] if self.download_only else saved_variable_files(self.game),
                                          agent=f"ForeverFlipSync/{VERSION}", progress=progress or self._progress,
                                          price_report=report)
        except (site_link.LinkError, HTTPException, OSError, ValueError) as exc:
            self.site_wait = wait_of(exc)
            self.site_until = time.monotonic() + self.site_wait
            log(f"Site: {self.site_failure(folder, exc)}.")
            return False
        self.site_wait = self.site_until = 0.0
        if report:
            _price_result(self.state["site"], report["houses"], report["at"], report["installed"], first)
        if done["official"]:
            log("Site: new hourly prices for your auction houses. In game, use /reload to read them.")
        missing = self.state["site"].get("price_missing") if self.state.get("site") else None
        if missing and missing != known:  # once, not on every pass
            log("Site: no prices are published now for " + ", ".join(map(house_name, missing)) + ".")
        if done["sent"]:
            log(f"Site: sent {done['sent']} journal entries.")
        return done

    def fingerprint(self):
        result = {}
        forever = self.game.name.lower() == "_forever_"
        for path in saved_variable_files(self.game):
            try:
                stat = path.stat()
                roster = profiles.roster_fingerprint(path.parent.parent) if forever else None
                result[str(path)] = (stat.st_mtime_ns, stat.st_size, roster)
            except FileNotFoundError:
                continue  # the game may replace the file while we inspect it
        return result

    def due(self, now=None):
        now = time.monotonic() if now is None else now
        queued = self.upload and not self.download_only and self.token and self.state.get("upload_backlog")
        return now >= self.retry_at and (self.fingerprint() != self.last_seen or now >= self.next_download
                                        or bool(self.state.get("pending") or queued) and now >= self.next_follow)

    def sync(self, force=False, progress=None):
        self._progress = progress or (lambda _message: None)
        if force:
            self.state.pop("parked", None)
        before = self.fingerprint()
        # A roster change or removed account refreshes prices. Only changed saves can add scans.
        changed = [pathlib.Path(path) for path, stamp in before.items()
                   if self.last_seen.get(path, ())[:2] != stamp[:2]]
        now = time.monotonic()
        download = force or before != self.last_seen or now >= self.next_download
        try:
            upload = self.upload and not self.download_only
            count = run_once(self.game, self.repo, self.state, self.token if upload or self.farm else None, upload,
                             paths=None if force else changed, download=download,
                             checkpoint=lambda: save_json(self.state_path, self.state), config=self.config,
                             progress=progress, farm=self.farm)
        except (HTTPException, OSError, ValueError, SyncError) as exc:
            # 30 s, then twice as long each time: GitHub down or over its limit is not asked every
            # half minute for hours. A time it names itself counts when it is longer.
            self.failures += 1
            self.retry_at = time.monotonic() + max(min(30 * 2 ** min(self.failures - 1, 5), 900), wait_of(exc))
            if getattr(exc, "signed_out", False):
                self.refused_token, self.token = self.token, None
            # The private site has its own server. A GitHub outage must not delay it, nor ask it more often than
            # it wants.
            if download and (force or time.monotonic() >= self.site_until):
                self.site_pass()
            raise
        else:
            self.last_seen = before  # a save made during the transfer must trigger another pass
            self.retry_at = self.failures = 0
            self.next_follow = time.monotonic() + 60
            if download and not force and now < self.site_until:
                self.next_download = self.site_until  # GitHub is back before the site wants to be asked
            elif download:
                # Keep the community progress, but report a failed site transfer to the GUI and --once.
                if self.site_pass() is False:
                    self.next_download = time.monotonic() + max(60, self.site_wait)
                    raise SyncError("Site sync failed")
                # Just after an upload the data repository has not published it yet: look again soon
                # instead of a quarter of an hour later.
                soon = bool(self.state.get("pending"))
                self.next_download = time.monotonic() + (3 if soon else 15) * 60
            return count
        finally:
            save_json(self.state_path, self.state)
            if self.config.get("backup_saves"):
                copy_saves(self.game, self.state_path)

    def woke(self):
        """The PC slept: what failed before, or was due meanwhile, is asked for at once."""
        self.retry_at = self.next_download = self.next_follow = self.site_until = 0.0
        self.failures = 0


def site_prices_due(state: dict, now: float | None = None) -> bool:
    """Whether "Get site prices automatically" should ask the site now. The collector saves a snapshot
    each hour, so ask once the newest one is over an hour old, and at most every ten minutes after a
    try, so a house the site has not published yet is not asked every few seconds. All times are the site's: a
    try in the future was saved by a PC clock that ran ahead (Sync up to 0xAGb2)."""
    site = state.get("site") if isinstance(state.get("site"), dict) else {}
    now = site_link.site_now() if now is None else now
    times = [t for t in (site.get("price_times") or {}).values() if isinstance(t, (int, float))]
    tried = site.get("price_check") if isinstance(site.get("price_check"), (int, float)) else 0
    if 0 <= now - tried < 600:
        return False
    return not times or now - max(times) >= 3900


def interval(text: str) -> int:
    """--interval: whole seconds, at least 5. 0 checked the files without a pause at full CPU, and a
    negative one ended the run with a ValueError from time.sleep."""
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("a whole number of seconds") from None
    if value < 5:
        raise argparse.ArgumentTypeError("at least 5 seconds")
    return value


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--game", help="Forever client, its parent installation folder, or Wow.exe")
    parser.add_argument("--repo", default=None, help="override the Forever Flip community data repository (owner/name)")
    parser.add_argument("--once", action="store_true", help="one console sync, then exit")
    sharing = parser.add_mutually_exclusive_group()
    sharing.add_argument("--download-only", action="store_true", help="download only, without sharing scans, journal entries or listings")
    sharing.add_argument("--site-prices", action="store_true", help="download site prices and history for detected WoW Forever and Retail characters, then exit")
    sharing.add_argument("--upload", action="store_true", help="enable sharing for this run")
    parser.add_argument("--interval", type=interval, default=60, help="console check interval (default 60 seconds, at least 5)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--gui", action="store_true", help="open the desktop window")
    mode.add_argument("--console", action="store_true", help="use console mode")
    parser.add_argument("--paused", action="store_true", help="open the window with automatic sync paused")
    parser.add_argument("--tray", action="store_true",
                        help="start hidden in the tray (how the system starts it at sign-in)")
    parser.add_argument("--minimized", action="store_true",
                        help="start with the window minimised (how an update restarts a minimised Sync)")
    parser.add_argument("--update-addon", action="store_true", help="install a newer Forever Flip release, then exit")
    parser.add_argument("--beta", action="store_true", help="be a beta tester: include pre-releases (remembered)")
    parser.add_argument("--no-beta", action="store_true", help="stop getting pre-releases (remembered)")
    account = parser.add_mutually_exclusive_group()
    account.add_argument("--login", action="store_true", help="sign in to GitHub (device code), then exit")
    account.add_argument("--logout", action="store_true", help="forget the GitHub sign-in, then exit")
    parser.add_argument("--export-licenses", type=pathlib.Path, metavar="NEW_FOLDER",
                        help="copy the software and dependency licenses to a new folder and exit offline")
    parser.add_argument("--self-test", action="store_true", help="check the packaged TLS and GUI runtime without syncing")
    parser.add_argument("--self-test-network", action="store_true", help="also test a public community-index download")
    parser.add_argument("--self-test-report", type=pathlib.Path, help="write the self-test result as JSON")
    setup = parser.add_mutually_exclusive_group()
    setup.add_argument("--setup", action="store_true", help="open the offline installation window")
    setup.add_argument("--install", choices=("portable", "full"), metavar="MODE",
                       help="install this packaged helper as portable or full")
    setup.add_argument("--uninstall", action="store_true",
                       help="remove this installed copy and its menu entry (Linux; the settings stay)")
    parser.add_argument("--destination", type=pathlib.Path, metavar="FOLDER",
                        help="destination for --install; full has a default one")
    return parser.parse_args(argv)


def runtime_check(check_gui=True, check_network=False):
    layers = tls.layers()
    if not all(tls.verified(context) for _name, context in layers):
        raise RuntimeError('HTTPS certificate and hostname verification must remain enabled')
    names = [name for name, _context in layers]
    # The release must carry both fallbacks (tls.py): without them a PC whose Windows lacks a
    # current root fails with "certificate has expired" while the browser works.
    if not tls.bundled_roots():
        raise RuntimeError('The bundled root certificates (certifi) are missing')
    if os.name == 'nt' and 'windows' not in names:
        raise RuntimeError("Windows' own certificate check (truststore) is missing")
    if check_gui:
        import tkinter
        import sync_gui
        root = tkinter.Tk()
        root.withdraw()
        try:
            if sync_gui.Images(root, sync_gui.Scale(root)).app_icon(32) is None:
                raise RuntimeError(f'The window images are missing from {sync_gui.ASSETS}')
            if linux_desktop.LINUX and getattr(sys, 'frozen', False):
                if root.tk.call('tk::pkgconfig', 'get', 'fontsystem') != 'xft':
                    raise RuntimeError("This Tk has only X11's bitmap fonts. Build with a Python whose Tk has Xft, "
                                       "such as the distribution's; the ones uv downloads lack it")
                import sni_tray
                if sni_tray.open_dbus_connection is None:
                    raise RuntimeError('The tray icon needs jeepney')
            root.update_idletasks()
            import smooth
            if getattr(sys, 'frozen', False):
                if not smooth.available():
                    raise RuntimeError('Pillow cannot draw into the window (smooth edges)')
                smooth.picture(root, (0, 0, 8, 8), lambda c: c.create_oval(0, 0, 8, 8, fill='#000000'))
        finally:
            root.destroy()
    if check_network:
        url = f'https://raw.githubusercontent.com/{DEFAULT_REPO}/main/shared/index.json'
        with urllib.request.urlopen(url, timeout=20) as response:
            response.read()
    import tray
    return {'ok': True, 'tls_verified': True, 'tls_layers': names, 'gui_checked': check_gui,
            'network_checked': check_network,
            'edition': 'full' if edition.FULL else 'public',
            'site_history_days': ffscan.HISTORY_DAYS if edition.FULL else ffscan.PUBLIC_DAYS,
            'site_account': sync_gui.WEBSITE_CONTROLS_ENABLED if check_gui else None,
            'tray': tray.available()}


def export_licenses(target):
    """Export only public notices. Never merge with an existing folder."""
    root = pathlib.Path(__file__).resolve().parent
    if getattr(sys, 'frozen', False):
        source = root / 'LICENSES'
        if not all((source / name).is_file() for name in ('LICENSE', 'THIRD_PARTY_NOTICES.md', 'RUNTIME.txt')):
            raise FileNotFoundError("Incomplete license bundle")
        # Read before creating the destination, which could be inside source.
        notices = {p.name: p.read_bytes() for p in source.iterdir() if p.is_file() and not p.is_symlink()}
    else:
        notices = {name: (root / name).read_bytes() for name in ('LICENSE', 'THIRD_PARTY_NOTICES.md')}
        for p in (root / 'LICENSES').glob('*.txt'):
            if p.is_file() and not p.is_symlink():
                notices[p.name] = p.read_bytes()
    target.mkdir()
    for name, data in notices.items():
        with (target / name).open('xb') as handle:
            handle.write(data)


def opens_window(args) -> bool:
    """Whether this start is the window's. The packaged file opens it without being asked to, on every system;
    a run from the sources on Linux stays in the console unless --gui is given."""
    console = (args.site_prices or args.once or args.console or args.update_addon or args.login or args.logout)
    return not console and (args.gui or args.tray or os.name == "nt" or bool(getattr(sys, "frozen", False)))


def main(argv=None) -> int:
    linux_desktop.settle()
    if argv is None and len(sys.argv) == 1 and getattr(sys, 'frozen', False):
        if pathlib.Path(sys.executable).name.lower() == 'foreverflipsyncsetup.exe':
            argv = ['--setup']
    args = arguments(argv)
    tls.install()
    if args.destination is not None and not args.install:
        print("--destination requires --install portable or full", file=sys.stderr)
        return 2
    if args.setup:
        import sync_gui
        return sync_gui.launch_setup()
    if args.uninstall:
        import sync_gui
        return sync_gui.uninstall()
    if args.install:
        if args.destination is None and args.install == "full":
            args.destination = installer.default_folder()
        if args.destination is None:
            print("--destination is required with --install portable", file=sys.stderr)
            return 2
        try:
            result = installer.install(args.install, args.destination)
        except (installer.InstallError, OSError, ValueError) as error:
            print(f"Installation failed: {error}", file=sys.stderr)
            return 1
        log(f"Installed {result.mode} Forever Flip Sync to {result.destination}")
        return 0
    if args.export_licenses is not None:
        try:
            export_licenses(args.export_licenses)
        except OSError as error:
            if sys.stderr:
                print(f"License export failed ({type(error).__name__}). Choose a new writable folder.", file=sys.stderr)
            return 1
        return 0
    if args.self_test:
        try:
            result = runtime_check(check_network=args.self_test_network)
        except Exception as error:
            result = {'ok': False, 'error': f'{type(error).__name__}: {error}'}
        if args.self_test_report:
            args.self_test_report.write_text(json.dumps(result, indent=2), encoding='utf-8')
        else:
            log(json.dumps(result))
        return 0 if result['ok'] else 1
    if opens_window(args) or args.login or args.logout:
        return _logged(args)  # the window takes the lock itself; signing in or out writes no state
    # A console run shares config.json and the state with the window: two copies uploaded every scan
    # twice and wrote the same temporary files at once. Only one copy runs, as the window does.
    instance = single_instance.Instance()
    try:
        if not instance.first:
            log("Forever Flip Sync is running already (the window or the tray). Quit it first, or use "
                "its Sync now; two copies would share one state file.")
            return 1
        return _logged(args, instance)
    finally:
        instance.close()


def _logged(args, instance=None) -> int:
    """_main with Sync's log file open."""
    sync_log.start(config_dir(), VERSION)
    try:
        return _main(args, instance)
    except Exception as error:
        sync_log.caught(error)
        raise
    finally:
        sync_log.stop()


def _main(args, instance=None) -> int:
    folder = config_dir()
    windowed = opens_window(args)
    try:
        config = load_json(folder / "config.json", {})
    except OSError as exc:
        text = (f"Sync cannot read its settings now ({describe(exc)}). Another program may be using the file. "
                "Nothing was changed. Start Sync again in a moment.")
        log(text)
        if windowed:
            import sync_gui
            sync_gui.tell(text)
        return 1
    if not isinstance(config, dict):
        config = {}
    if args.beta or args.no_beta:
        config["beta"] = bool(args.beta)
        config["beta_by_user"] = True
        save_json(folder / "config.json", config)
    if schema.upgrade("config", config, folder / "config.json"):
        save_json(folder / "config.json", config)
    if args.login:
        return console_login(config)
    if args.update_addon:
        try:
            game = find_game(args.game or os.environ.get("FF_GAME") or config.get("game"))
            status = addon_pass(game, config, install=True)
            if apply_beta_choice(config, status):
                save_json(folder / "config.json", config)
        except (GameNotFound, AmbiguousGame, addon_update.UpdateError, HTTPException, OSError, ValueError) as exc:
            log(f"Addon update: {describe(exc)}.")
            return 1
        if not status.get("result") and status.get("release") is None:
            have = addon_update.brand(status['installed']) if status['installed'] else '(not installed)'
            log(f"Forever Flip {have} is the newest"
                f"{' (beta releases included)' if status['beta'] else ''}.")
        return 0
    if args.logout:
        github_login.forget(folder)
        log("Signed out: the helper's GitHub sign-in was removed. To revoke it on GitHub too, see "
            "Settings > Applications > Authorized GitHub Apps.")
        return 0
    if windowed:
        if linux_desktop.LINUX and not os.environ.get("DISPLAY"):
            log("Sync's window needs a desktop with X11 or XWayland. Without one, run Sync with --console.")
            return 1
        import sync_gui
        return sync_gui.launch(args, config, folder, sys.modules[__name__])
    try:
        game = find_game(args.game or os.environ.get("FF_GAME") or config.get("game"))
    except (GameNotFound, AmbiguousGame) as exc:
        log(str(exc))
        log('Use --game "<your Forever folder>" or start the desktop window to choose it.')
        return 1
    install = profiles.add_install(config, game)
    save_json(folder / "config.json", config)
    repo = args.repo or config.get("repo") or DEFAULT_REPO
    state_path = profiles.state_path(folder, install)
    state = load_state(state_path)
    if args.site_prices:
        try:
            session = SyncSession(game, repo, state, state_path, None, False, config, download_only=True)
            log(session.download_site_prices())
            return 0
        except (site_link.LinkError, HTTPException, OSError, ValueError) as exc:
            log(f"Site prices: {exc}")
            return 1
    upload = not args.download_only and (args.upload or bool(config.get('upload', False)))
    farm = not args.download_only and bool(config.get("farm", False))
    token = find_token(config) if upload or farm else None
    session = SyncSession(game, repo, state, state_path, token, upload, config, download_only=args.download_only)
    mode = "sharing scans" if token and upload else "scan sharing off"
    if token and farm:
        mode += ", sharing farm data"
    if args.download_only:
        mode = "downloads only"
    elif edition.FULL and site_link.load_token(folder):
        mode += ", private site sync on"
    log(f"Forever Flip Sync {addon_update.sync_brand(VERSION)}: {game}. {mode}.")
    next_update, update_failures = 0.0, 0
    while True:
        failed = False
        if not args.once and time.monotonic() >= next_update:
            next_update = time.monotonic() + UPDATE_EVERY
            try:
                addon_pass(game, config)
                update_failures = 0
            except (addon_update.UpdateError, HTTPException, OSError, ValueError) as exc:
                log(f"Addon update: {describe(exc)}.")
                update_failures += 1
                next_update = time.monotonic() + update_retry(update_failures)
        if instance is not None and instance.asked():
            log("The window was asked for, but this console copy is running. Stop it to open the window.")
        try:
            if args.once or session.due():
                session.sync(force=args.once)
                while args.once and upload and token and state.get("upload_backlog"):
                    prior = state.get("uploaded", [])
                    session.sync()
                    if prior == state.get("uploaded", []):
                        break
        except (HTTPException, OSError, ValueError, SyncError) as exc:
            log(f"{exc}. Unsent scans are kept." if args.once else f"{exc}. Trying again soon; unsent scans are kept.")
            failed = True
        if args.once:
            return 1 if failed else 0
        time.sleep(max(5, min(args.interval, 30) if failed else args.interval))


if __name__ == "__main__":
    # The packaged GUI has no console. Explicit command-line runs may attach to their terminal.
    if os.name == 'nt' and sys.stdout is None and any(a in sys.argv for a in ('--console', '--once', '--site-prices', '--help', '--login', '--logout', '--update-addon', '--install')):
        import ctypes
        attached = ctypes.windll.kernel32.AttachConsole(-1)
        if not attached and any(a in sys.argv for a in ('--console', '--login', '--update-addon', '--install')):
            attached = ctypes.windll.kernel32.AllocConsole()
        if attached:
            sys.stdout = open('CONOUT$', 'w', encoding='utf-8', buffering=1)
            sys.stderr = open('CONOUT$', 'w', encoding='utf-8', buffering=1)
    raise SystemExit(main())
