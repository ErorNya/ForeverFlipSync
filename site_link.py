"""The link between the Sync helper and the Forever Flip site.

Signing in works like GitHub's device flow: the helper asks the site for a code of eight letters,
the player types it on the site's Link page while signed in there, and the helper receives a token
of its own. The token is kept beside the GitHub one, encrypted with Windows DPAPI.

With the token, each pass of the helper:
- brings Blizzard's hourly prices of the player's auction houses into ForeverFlip_Official, so the
  game has them without downloading the price pack by hand;
- writes the player's plans from the site into ForeverFlip_Shared/Plans.lua, which the addon reads
  as ForeverFlipPlans;
- sends the addon's journal (buys, posts, sales) back, so the site's Desk can say what to do next.
- when the account opts in, sends active buyouts to the private listing endpoint.

Characters are sent as a number made from the character's name and a secret that never leaves this
computer: the site can tell one character from another but not who they are.
"""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import functools
import gzip
import hashlib
import hmac
import http.client
import io
import json
import os
import pathlib
import re
import secrets
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from email.utils import parsedate_to_datetime

import ffscan
import github_login

SITE = "https://forflip.duckdns.org"
TOKEN_FILE = "site-token.bin"
SECRET_FILE = "site-secret.txt"
PACKS = "site-packs"
UPLOAD = 2000  # journal entries a request; the site takes up to 5000
UPLOAD_BYTES = 512 * 1024
COMPRESS_FROM = 256 * 1024
# Another number makes every saved journal go up once more; the site keeps an entry it has already. 2: fills
# of the same second had been taken for one. 3: entries booked late had been skipped.
JOURNAL_VERSION = 3
PROFILES = 60  # characters a request; the site refuses one with more
KINDS = ("buy", "sell", "post", "vendor", "expired", "cancel", "return")

# The site's house ids (site/export.py): ruleset -> Alliance, Horde, Neutral.
HOUSES = {
    "PvP": (110, 113, 116), "Normal": (111, 114, 117), "Hardcore": (112, 115, 118),
    "Roleplay": (119, 120, 121), "Roleplay PvP": (123, 124, 125),
}
SIDES = ("Alliance", "Horde", "Neutral")
site_scope = ffscan.site_scope

OFFICIAL_TOC = """## Interface: 16001
## Title: Forever Flip Official Prices
## Notes: Auction prices from Blizzard Entertainment's Game Data API. Written by Forever Flip Sync from the site.
## Group: ForeverFlip
## Dependencies: ForeverFlip
## OptionalDeps: ForeverFlip_Shared
## IconTexture: Interface\\AddOns\\ForeverFlip\\Media\\Logo

Data.lua
Index.lua
"""


class LinkError(RuntimeError):
    pass


class SignedOut(LinkError):
    """The site no longer knows the token: signed out there, or it expired."""


class Busy(LinkError):
    retry_after = 0  # seconds the site asked for
    """The site cannot answer now (too many requests, or an error of its own); it may in a while."""


class Preparing(Busy):
    """Nobody has asked for this house's seven-day prices lately, so the site is still making them."""


def site_url(config: dict | None = None) -> str:
    given = os.environ.get("FF_SITE") or (config or {}).get("site") or SITE
    return str(given).rstrip("/")


# Seconds the site's clock is ahead of this PC's. Snapshot times come from the site, and a
# PC clock an hour slow made every new snapshot look like it came from the future.
_skew = 0.0


def _measure(date: str | None) -> None:
    global _skew
    try:
        _skew = parsedate_to_datetime(date).timestamp() - time.time() if date else _skew
    except (TypeError, ValueError, OverflowError):
        pass


def site_now() -> float:
    """This PC's time moved onto the site's clock, for checks against snapshot times."""
    return time.time() + _skew


def _read_response(resp, limit, transfer):
    """Track bytes on the wire, including compressed responses. Bound both reads and UI events."""
    header = resp.headers.get("Content-Length", "")
    total = int(header) if isinstance(header, str) and header.isdecimal() and len(header) <= 12 else 0
    if total > limit:
        raise LinkError("The site response exceeds the download limit")
    if not transfer or total <= 128 * 1024:
        return resp.read(limit + 1)
    data = bytearray()
    step = max(128 * 1024, total // 25)
    while len(data) < total:
        chunk = resp.read(min(step, total - len(data)))
        if not chunk:
            raise LinkError("Incomplete price download")
        data.extend(chunk)
        transfer(100 * len(data) // total)
    return data


def _call(site: str, path: str, body=None, token: str | None = None, agent: str = "ForeverFlipSync",
          timeout: int = 60, transfer=None) -> dict:
    address = urllib.parse.urlsplit(site)
    if address.scheme != "https" and not (address.scheme == "http" and address.hostname in {"127.0.0.1", "localhost", "::1"}):
        raise LinkError("The site connection needs HTTPS")
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(site + path, data=data, method="GET" if body is None else "POST")
    req.add_header("Accept", "application/json")
    feed = path.startswith(("/api/sync/feed?", "/api/sync/free?"))
    if feed:
        req.add_header("Accept-Encoding", "gzip")
    req.add_header("User-Agent", agent)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            _measure(resp.headers.get("Date"))
            limit = (ffscan.PRICE_LIMIT if feed else 0) + 2 * 1024 * 1024
            data = _read_response(resp, limit, transfer)
            if feed and len(data) <= limit and resp.headers.get("Content-Encoding", "").lower() == "gzip":
                try:
                    with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
                        data = stream.read(limit + 1)
                except (OSError, EOFError, zlib.error) as exc:
                    raise LinkError("Incomplete or corrupt compressed price download") from exc
            if len(data) > limit:
                raise LinkError("The site response exceeds the download limit")
            answer = json.loads(data.decode("utf-8"))
            if not isinstance(answer, dict):
                raise LinkError("Invalid response from the site")
            return answer
    except urllib.error.HTTPError as exc:
        if exc.code == 401 and token:
            raise SignedOut("the site no longer knows this helper; sign in to the site again") from exc
        if exc.code == 429:
            raise _busy(exc, "the site is busy; try again in {}") from exc
        if exc.code == 503 and feed and "being prepared" in _refusal(exc):
            raise Preparing("the site is still preparing these prices; try again in a minute") from exc
        if exc.code >= 500:
            raise _busy(exc, f"the site answered {exc.code} {exc.reason}") from exc
        raise LinkError(f"the site answered {exc.code} {exc.reason}") from exc


def _busy(exc: urllib.error.HTTPError, text: str) -> Busy:
    """Busy with the wait the site named; its {} becomes that time in words."""
    try:
        wait = min(max(int((exc.headers or {}).get("Retry-After") or 0), 0), 3600)
    except ValueError:
        wait = 0
    minutes = -(-wait // 60)
    error = Busy(text.replace("{}", f"{minutes} minute{'s' if minutes > 1 else ''}" if wait else "a few minutes"))
    error.retry_after = wait
    return error


def _refusal(exc: urllib.error.HTTPError) -> str:
    """The start of the text the site sent with an error."""
    try:
        return exc.read(300).decode("utf-8", "replace")
    except (AttributeError, OSError, ValueError, http.client.HTTPException):  # no body, or it broke off
        return ""


# Signing in

def start(site: str, agent: str = "ForeverFlipSync") -> dict:
    """{device_code, user_code, verification_uri, interval, expires_in}."""
    answer = _call(site, "/api/sync/start", {}, agent=agent)
    device, code = answer.get("device_code"), answer.get("user_code")
    if not isinstance(device, str) or not device or not isinstance(code, str) or not re.fullmatch(
            r"[A-Z]{4}-[A-Z]{4}", code):
        raise LinkError("the site gave no valid sign-in code")
    answer.setdefault("interval", 5)
    answer.setdefault("expires_in", 900)
    answer["verification_uri"] = site.rstrip("/") + "/#/link"
    return answer


def wait_for_token(site: str, device: dict, cancelled=lambda: False, sleep=time.sleep, clock=time.monotonic,
                   agent: str = "ForeverFlipSync") -> str:
    """Polls until the code is typed on the site (returns the token) or it expires."""
    interval = max(1, int(device.get("interval", 5)))
    deadline = clock() + int(device.get("expires_in", 900))
    while clock() < deadline:
        for _ in range(interval * 4):
            if cancelled():
                raise LinkError("signing in was cancelled")
            if clock() >= deadline:
                break
            sleep(0.25)
        if clock() >= deadline:
            break
        try:
            answer = _call(site, "/api/sync/token", {"device_code": device["device_code"]}, agent=agent)
        except (Busy, http.client.HTTPException, OSError, ValueError) as exc:
            # The code stays valid on the site, so one lost answer must not end the sign-in.
            if isinstance(exc, Busy):
                interval += 5
            continue
        if cancelled():
            if answer.get("access_token"):
                _revoke(site, answer["access_token"], agent)
            raise LinkError("signing in was cancelled")
        if answer.get("access_token"):
            return answer["access_token"]
        error = answer.get("error")
        if error == "authorization_pending":
            continue
        if error == "slow_down":
            interval += 5
            continue
        if error == "expired_token":
            break
        raise LinkError(error or "the site gave no token")
    raise LinkError("the code expired before it was entered; sign in again")


def save_token(folder: pathlib.Path, token: str) -> None:
    github_login.save_token(folder, token, TOKEN_FILE)


def load_token(folder: pathlib.Path) -> str | None:
    return github_login.load_token(folder, TOKEN_FILE)


def _revoke(site: str, token: str, agent: str) -> bool:
    try:
        _call(site, "/api/sync/logout", {}, token=token, agent=agent, timeout=15)
        return True
    except SignedOut:
        return True
    except (LinkError, http.client.HTTPException, urllib.error.URLError, OSError, ValueError):
        return False


def forget_site(folder: pathlib.Path, game: pathlib.Path | None, config: dict | None = None) -> None:
    """The token belongs to the whole app. Clear its plans in every known installation."""
    failures = []
    try:
        github_login.forget(folder, TOKEN_FILE)
    except OSError as exc:
        failures.append(f"Could not remove the local token: {exc}")
    games = {pathlib.Path(p["game"]) for p in (config or {}).get("installs") or [] if p.get("game")}
    if game:
        games.add(game)
    for install in games:
        path = install / "Interface/AddOns/ForeverFlip_Shared/Plans.lua"
        try:
            if path.is_file():
                _write(path, plans_file([], int(time.time())))
        except OSError as exc:
            reason = exc.strerror or str(exc) or type(exc).__name__
            failures.append(f"Could not clear plans for {install}: {reason}")
    if failures:
        raise OSError(" ".join(failures))


def sign_out(folder: pathlib.Path, game: pathlib.Path | None, site: str, agent: str = "ForeverFlipSync",
             config: dict | None = None) -> bool:
    """Sign out locally even when offline. Report whether the server session ended too."""
    token = load_token(folder)
    try:
        forget_site(folder, game, config)
    except OSError as exc:
        if token and not _revoke(site, token, agent):
            raise OSError(f"{exc}. Revoke the device on the site when back online.") from exc
        raise
    return not token or _revoke(site, token, agent)


# Houses

def house_of(scope: str) -> tuple[str, int] | None:
    name = site_scope(scope)
    if not name:
        return None
    region, rest = name.split(" ", 1)
    ruleset, side = rest.rsplit("-", 1)
    return region.lower(), HOUSES[ruleset][SIDES.index(side)]


# Prices and plans into the game

def latest_prices(packs):
    kept = {}
    for pack in packs:
        for scope, row in pack.items():
            if scope not in kept or row[0] >= kept[scope][0]:
                kept[scope] = row
    return kept


def merged_prices(packs):
    kept = latest_prices(packs)
    if not kept:
        raise LinkError("No matching site prices")
    return ffscan.price_file([row[1] for row in kept.values()], {k: v[0] for k, v in kept.items()},
                              {k: v[2] for k, v in kept.items() if v[2] is not None})


def merge_packs(texts: list[str]) -> str:
    return merged_prices(ffscan.read_price_pack(text) for text in texts)


@functools.lru_cache(maxsize=3)
def _validated(text):
    return ffscan.read_price_pack(text)


def _prices(text, allowed=None):
    if isinstance(text, str) and len(text) <= min(8 * 1024 * 1024, ffscan.PRICE_LIMIT):
        # The installed file can be identical to a download. Check the requested
        # houses on every use, even if the bytes have already passed validation.
        rows = _validated(text)
        if allowed is not None and not rows.keys() <= allowed:
            raise ValueError("Unexpected site auction house")
        return rows
    return ffscan.read_price_pack(text, allowed)


def _estimate_format_matches(text: str, estimates: int | None) -> bool:
    """Whether forecast tags in a pack belong to the client asking for it.

    Packs with no forecast are valid for either client. A mixed pack is never
    valid because it can only be a partially replaced cache.
    """
    if not isinstance(text, str):
        return False
    if estimates not in (1, 2):
        return True
    return ("//fr." if estimates == 1 else "//fc.") not in text


def _read_cache(path, identity, allowed, estimates=None):
    if path.suffix == ".gz":
        try:
            with gzip.open(path, "rb") as stream:
                body = stream.read(ffscan.PRICE_LIMIT + 1)
            if len(body) > ffscan.PRICE_LIMIT:
                raise ValueError("Oversized price cache")
            text = body.decode("ascii")
        except (gzip.BadGzipFile, EOFError, zlib.error) as error:
            raise ValueError("Incomplete price cache") from error
    else:
        text = path.read_text(encoding="utf-8")
    if not _estimate_format_matches(text, estimates):
        raise ValueError("price cache belongs to another client")
    return _prices(text, allowed), hashlib.sha256(text.encode()).hexdigest()


_cached_prices = functools.lru_cache(maxsize=3)(_read_cache)
# One busy faction with a month of prices can exceed the small-cache threshold.
_large_price_cache = functools.lru_cache(maxsize=1)(_read_cache)


def _price_cache(path, allowed, estimates=None):
    compressed = path.with_suffix(".lua.gz")
    if compressed.is_file() and (not path.is_file() or compressed.stat().st_mtime_ns > path.stat().st_mtime_ns):
        path = compressed
    stat = path.stat()
    if stat.st_size > ffscan.PRICE_LIMIT:
        raise ValueError("Oversized price cache")
    identity = stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino
    read = _cached_prices if path.suffix != ".gz" and stat.st_size <= 8 * 1024 * 1024 else _large_price_cache
    return read(path, identity, frozenset(allowed), estimates)


def _write_cache(path, text):
    # Only Sync's private cache is compressed. Old helpers and the game can
    # still read the installed file, including its original revision strings.
    compressed = path.with_suffix(".lua.gz")
    if len(text) < COMPRESS_FROM:
        _write(path, text)
        compressed.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    tmp = pathlib.Path(handle.name)
    try:
        with handle, gzip.GzipFile(filename="", fileobj=handle, mode="wb", compresslevel=3, mtime=0) as writer:
            for start in range(0, len(text), 256 * 1024):
                writer.write(text[start:start + 256 * 1024].encode("ascii"))
        os.replace(tmp, compressed)
        path.unlink(missing_ok=True)
    finally:
        tmp.unlink(missing_ok=True)


def _installed_prices(path, estimates=None):
    if path.is_file() and path.stat().st_size <= 3 * ffscan.PRICE_LIMIT:
        try:
            text = path.read_text(encoding="utf-8")
            if not _estimate_format_matches(text, estimates):
                return {}
            return _prices(text) if len(text) <= ffscan.PRICE_LIMIT else ffscan.read_price_pack(text, installed=True)
        except ValueError:
            pass
    return {}


def _lua(value) -> str:
    if isinstance(value, str):
        return ffscan.lua_string(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(int(value)) if float(value).is_integer() else repr(float(value))
    return "nil"


def _held_rows(sells) -> list[dict]:
    """The site's stock rows (what the journal says you still hold) with whole numbers only."""
    out = []
    for row in sells or []:
        if not isinstance(row, dict) or not isinstance(row.get("scope"), str):
            continue
        values = {k: row.get(k) for k in ("item", "held", "cost", "expired")}
        if not all(type(v) is int and v >= 0 for v in values.values()) or not values["item"] or not values["held"]:
            continue
        out.append({"scope": row["scope"], **values})
    return out[:200]


def plans_file(plans: list[dict], generated: int, sells: list[dict] | None = None) -> str:
    lines = ["-- Written by Forever Flip Sync from your plans on the site. Replaced at every sync.",
             "ForeverFlipPlans = {", f"    generated = {int(generated)},", "    plans = {"]
    for plan in plans:
        lines.append("        {")
        for key in ("id", "title", "state", "scope"):
            lines.append(f"            {key} = {_lua(plan.get(key))},")
        lines.append("            items = {")
        for item in plan.get("items") or []:
            fields = ", ".join(f"{k} = {_lua(item.get(src))}" for k, src in (
                ("item", "item"), ("action", "action"), ("quantity", "quantity"), ("max", "max_price"),
                ("target", "target")) if item.get(src) is not None)
            lines.append(f"                {{ {fields} }},")
        lines += ["            },", "        },"]
    lines.append("    },")
    held = _held_rows(sells)
    if held:
        # What the site's journal says each house still holds: Advisor -> Stock review lists it.
        lines.append("    sells = {")
        for row in held:
            fields = ", ".join(f"{k} = {_lua(row[k])}" for k in ("scope", "item", "held", "cost", "expired"))
            lines.append(f"        {{ {fields} }},")
        lines.append("    },")
    lines.append("}")
    return "\n".join(lines) + "\n"


def _write(path: pathlib.Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8", newline="\n")
    tmp = pathlib.Path(handle.name)
    try:
        with handle:
            handle.write(text)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def write_plans(game: pathlib.Path, plans: list[dict], generated: int, sells: list[dict] | None = None) -> None:
    folder = game / "Interface" / "AddOns" / "ForeverFlip_Shared"
    toc = folder / "ForeverFlip_Shared.toc"
    text = ffscan.pack_toc(ffscan.SHARED_TOC, game)
    if not toc.exists() or toc.read_text(encoding="utf-8") != text:
        _write(toc, text)
    if not (folder / "Data.lua").exists():
        _write(folder / "Data.lua", "")
    _write(folder / "Plans.lua", plans_file(plans, generated, sells))


def write_official(game: pathlib.Path, packs: list[dict], toc: str = OFFICIAL_TOC) -> None:
    folder = game / "Interface" / "AddOns" / "ForeverFlip_Official"
    current = latest_prices(packs)
    data = merged_prices([current])
    # Keep the canonical Data.lua byte-for-byte readable by earlier Sync builds.
    # If the two writes are interrupted, an index for another revision is ignored.
    lines = ["local shared = ForeverFlipShared", "if shared and shared.revisions then", "    local blocks = {"]
    lines.extend(ffscan.scan_directory(row[1] for row in current.values()))
    lines += ["    }", "    shared.siteBlocks = {}"]
    for scope, (at, scan, sales) in current.items():
        rev = hashlib.sha256(scan.encode()).hexdigest()[:24]
        if sales is not None:
            rev += "." + hashlib.sha256(sales.encode()).hexdigest()[:24]
        key = ffscan.lua_string(f"{scope}@{at}")
        lines += [f"    if shared.revisions[{ffscan.lua_string(scope)}] == {ffscan.lua_string(rev)} then",
                  f"        shared.siteBlocks[{key}] = blocks[{key}]", "    end"]
    _write(folder / "Index.lua", "\n".join([*lines, "end", ""]))
    _write(folder / "Data.lua", data)
    _write(folder / "ForeverFlip_Official.toc", ffscan.pack_toc(toc, game))


def _signature(files):
    return [[st.st_size, st.st_mtime_ns] for st in (f.stat() for f in files if f.is_file())]


def free_prices(game: pathlib.Path, site: str, scopes: set[str], agent: str = "ForeverFlipSync",
                progress=None, *, report=None) -> dict:
    """Seven days of prices for the player's auction houses with no account (the public build's
    Get 7 day prices). A newer pack already installed for a house is kept. Returns {houses, at}."""
    progress = progress or (lambda _message: None)
    scopes_by_house = {house_of(s): site_scope(s) for s in scopes if house_of(s)}
    if not scopes_by_house:
        raise LinkError("No character market found in WTF/Account. Log in with Forever Flip and use /reload first")

    folder = game / "Interface" / "AddOns" / "ForeverFlip_Official"
    data, toc = folder / "Data.lua", folder / "ForeverFlip_Official.toc"
    files = data, toc
    before = _signature(files)
    installed = _installed_prices(data)

    def download(key):
        region, house = key
        scope = scopes_by_house[key]
        progress(f"Downloading {scope} prices…")
        allowed = {scope, scope.rsplit("-", 1)[0] + "-Neutral"}
        params = {"region": region, "house": house, "hours": 1}
        prior = {name: installed[name] for name in sorted(allowed)
                 if name in installed and ffscan.public_history(installed[name][1])}
        if scope in prior:
            # Only validated rows of this public market enter the comparison.
            params["digest"] = hashlib.sha256(merged_prices([prior]).encode()).hexdigest()
        query = urllib.parse.urlencode(params)
        started = time.monotonic()
        while True:
            try:
                feed = _call(site, "/api/sync/free?" + query, agent=agent, timeout=120,
                             transfer=lambda pct: progress(f"Downloading {scope} prices… {pct}%"))
                break
            except Preparing:
                # The site goes on making the pack after its answer. It takes 24 requests an hour from one
                # address, so ask a few times only.
                if time.monotonic() - started >= 180:
                    raise
                progress(f"Preparing {scope} prices…")
                time.sleep(20)
            except LinkError as exc:
                if "answered 404" in str(exc):
                    return {}
                raise
        if feed.get("scope", scope) != scope or feed.get("region", region) != region or feed.get("house", house) != house:
            raise LinkError("The site returned a different auction house")
        progress(f"Checking {scope} prices…")
        if "unchanged" in feed:
            if "digest" not in params or feed["unchanged"] != params["digest"] or "official" in feed:
                raise LinkError("The site could not confirm the requested price snapshot")
            pack = prior
        else:
            pack = _prices(feed.get("official"), allowed)
            if any(not ffscan.public_history(row[1]) for row in pack.values()):
                raise LinkError("The public price pack must contain at most seven days of daily prices")
        if scope not in pack:
            raise LinkError("The site price pack is missing the requested auction house")
        newest = max(row[0] for row in pack.values())
        if newest != feed.get("at") or newest > site_now() + 600:
            raise LinkError("Inconsistent site price timestamp")
        return pack

    # Fetch independent houses together. A faction may supply its neutral
    # house, so wait for all factions before asking for any missing ones.
    received = []
    for neutral in (False, True):
        pending = [key for key, name in sorted(scopes_by_house.items())
                   if name.endswith("-Neutral") == neutral and not any(name in p for p in received)]
        if len(pending) > 1:
            with ThreadPoolExecutor(max_workers=2) as pool:
                received.extend(pool.map(download, pending))
        elif pending:
            received.append(download(pending[0]))
    downloaded = latest_prices(received)
    if not downloaded:
        raise LinkError("No site prices are available for your auction houses yet")
    if _signature(files) != before:
        raise LinkError("The installed prices changed during the download. Try again.")
    kept = latest_prices([installed, downloaded])
    # A linked account may already have the hourly history for this same snapshot, and an earlier download the hours
    # of day the site was still working out for this one.
    def detail(scan):
        return not ffscan.public_history(scan), "//" in scan

    for name, row in downloaded.items():
        old = installed.get(name)
        if old and row[0] == old[0] and detail(old[1]) > detail(row[1]):
            kept[name] = old
    changed = (kept != installed or not toc.is_file() or toc.read_bytes() != ffscan.pack_toc(OFFICIAL_TOC, game).encode()
               or not (folder / "Index.lua").is_file())
    if changed:
        progress("Saving prices…")
        write_official(game, [kept])
    if report is not None:
        report.update(installed=changed, price_times={name: kept[name][0] for name in downloaded},
                      price_counts={name: kept[name][1].count(";") + 1 for name in downloaded})
    return {"houses": len(downloaded), "at": max(row[0] for row in downloaded.values())}


# The journal back to the site

def secret(folder: pathlib.Path) -> bytes:
    path = pathlib.Path(folder) / SECRET_FILE
    try:
        known = path.read_text(encoding="ascii").strip()
        if len(known) >= 32:
            return known.encode("ascii")
    except OSError:
        pass
    made = secrets.token_hex(32)
    _write(path, made)
    return made.encode("ascii")


def char_id(key: bytes, owner: str) -> int:
    """A stable number for a character, which says nothing about its name without this computer's secret."""
    return int(hmac.new(key, owner.encode("utf-8"), hashlib.sha256).hexdigest()[:13], 16)


def item_of(key) -> int | None:
    m = re.match(r"^[cig]:(\d+)", key) if isinstance(key, str) else None
    return int(m.group(1)) if m else None


def read_chars(text: str, *, listings=False) -> dict:
    return ffscan.saved_section(text, "chars", omit=() if listings else ("ownedSnapshots",))


MODES = ("vendor", "flip", "shop", "disenchant", "reset", "transfer", "bid")


def _context(e: dict) -> dict:
    """The market a buy or post was made against, and how: the site reads your style from these."""
    out = {}
    for field in ("mkt", "low"):
        value = e.get(field)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < value < 10 ** 12:
            out[field] = int(value)
    if e.get("kind") == "buy" and e.get("mode") in MODES:
        out["mode"] = e["mode"]
    if e.get("kind") == "post" and isinstance(e.get("hours"), (int, float)) and e["hours"] in (2, 8, 12, 24, 48):
        out["hours"] = int(e["hours"])
    return out


def profiles(text: str, key: bytes, *, chars=None) -> list[dict]:
    """Each character's class, level, faction, professions and gold by day, under its number only.
    Character names stay on this computer."""
    if chars is None:
        chars = read_chars(text)
    gold = ffscan.saved_section(text, "gold", omit=("ownedSnapshots",))
    out = []
    for owner, char in sorted(chars.items()) if isinstance(chars, dict) else ():
        profile = char.get("profile") if isinstance(char, dict) else None
        if not isinstance(owner, str) or not isinstance(profile, dict):
            continue
        home = char.get("homeScope")
        scope = site_scope(home) if isinstance(home, str) else None
        profs = []
        for p in profile.get("profs") or []:
            values = [p.get(k) for k in ("line", "rank", "max")] if isinstance(p, dict) else []
            if values and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values[:2]):
                profs.append({"line": int(values[0]), "rank": int(values[1]),
                              "max": int(values[2]) if isinstance(values[2], (int, float)) else None})
        days = gold.get(owner) if isinstance(gold, dict) else None
        money = {str(int(d)): int(c) for d, c in (days.items() if isinstance(days, dict) else ())
                 if isinstance(d, (int, float)) and isinstance(c, (int, float)) and 0 <= c < 10 ** 13}
        row = {"char": char_id(key, owner), "scope": scope, "at": int(profile.get("at") or 0),
               "class": profile.get("class") if isinstance(profile.get("class"), str) else None,
               "level": int(profile["level"]) if isinstance(profile.get("level"), (int, float)) else None,
               "faction": profile.get("faction") if isinstance(profile.get("faction"), str) else None,
               "profs": profs[:8], "gold": dict(sorted(money.items())[-60:])}
        out.append(row)
    return out


def _journal_rows(chars, key, sent, newest):
    """Keep the original file order and count same-second fills across request boundaries.

    The addon books some entries late, with the time of the click (a cancel, once its mail came), so
    they stand behind newer ones. Everything from the first entry at the mark on is sent, whatever its
    time; the site ignores what it has."""
    for owner, char in chars.items():
        journal = char.get("journal") if isinstance(char, dict) else None
        if not isinstance(journal, (list, dict)) or not isinstance(owner, str):
            continue
        entries = journal.values() if isinstance(journal, dict) else journal
        houses = {site_scope(e["scope"]) if isinstance(e["scope"], str) else None
                  for e in entries if isinstance(e, dict) and e.get("scope") is not None}
        house = next(iter(houses)) if len(houses) == 1 else None
        occurrences, reached = Counter(), False
        who = char_id(key, owner)
        last = sent.get(owner, 0)
        for e in entries:
            if not isinstance(e, dict):
                continue
            at, kind, item = e.get("at"), e.get("kind"), item_of(e.get("key"))
            if not isinstance(at, (int, float)) or kind not in KINDS or item is None:
                continue
            raw = e.get("scope")
            scope = house if raw is None else site_scope(raw) if isinstance(raw, str) else None
            if not scope:
                continue
            row = {"char": who, "scope": scope, "at": int(at), "kind": kind, "item": item,
                   "units": int(e.get("qty") or 0), "amount": int(e.get("amount") or 0)}
            # The addon timestamps a batch of fills to the second. Number identical rows before
            # splitting requests so repeating a batch or the newest second keeps the same identities.
            identity = (scope, row["at"], kind, item, row["units"], row["amount"])
            occurrences[identity] += 1
            reached = reached or at >= last
            if not reached:
                continue
            row["occurrence"] = occurrences[identity]
            if isinstance(e.get("plan"), (int, float)):
                row["plan"] = int(e["plan"])
            row.update(_context(e))
            newest[owner] = max(newest.get(owner, 0), int(at))
            yield row


def journal_entries(chars: dict, key: bytes, sent: dict) -> tuple[list[dict], dict]:
    """Callers that need the complete journal still get a list and a per-character cursor."""
    newest = dict(sent)
    return list(_journal_rows(chars, key, sent, newest)), newest


def _journal_batches(rows):
    # json.dumps uses ASCII escapes and two bytes between entries. Count the
    # envelope once so a long request stops at either limit without losing a row.
    empty = len(json.dumps({"entries": []}))
    batch, size = [], empty
    for row in rows:
        width = len(json.dumps(row))
        if width + empty > UPLOAD_BYTES:
            raise LinkError("A journal entry exceeds the upload limit. The journal will be retried.")
        if batch and (len(batch) >= UPLOAD or size + 2 + width > UPLOAD_BYTES):
            yield batch
            batch, size = [], empty
        size += width + (2 if batch else 0)
        batch.append(row)
    if batch:
        yield batch


def listing_snapshots(chars, key, now):
    """Only numeric keys, auction IDs, amounts and timestamps cross this private link."""
    for owner, char in chars.items():
        snapshots = char.get("ownedSnapshots") if isinstance(char, dict) else None
        if not isinstance(owner, str) or not isinstance(snapshots, dict):
            continue
        for raw_scope, snap in snapshots.items():
            scope = site_scope(raw_scope) if isinstance(raw_scope, str) else None
            if not scope or not isinstance(snap, dict) or not isinstance(snap.get("rows"), (dict, list)):
                continue
            at, rev = snap.get("at"), snap.get("revision")
            if (type(at) is not int or type(rev) is not int or not 0 < rev < 2 ** 52
                    or not now - 48 * 3600 < at <= now + 300):
                continue
            rows, complete = [], snap.get("complete") is True
            stored = snap["rows"]
            if isinstance(stored, list) and stored:
                continue
            for ident, row in (stored or {}).items():
                if not isinstance(row, dict) or not re.fullmatch(r"[1-9][0-9]{0,17}", str(ident)):
                    complete = False
                    continue
                item = row.get("key")
                if not isinstance(item, str) or not re.fullmatch(r"(?:[ci]:[1-9]\d{0,8}|g:[1-9]\d{0,8}:#\d{1,9})", item, re.ASCII):
                    complete = False
                    continue
                if (not all(type(row.get(f)) is int and row[f] > 0 for f in ("price", "qty", "expires"))
                        or row["price"] >= 10 ** 13 or row["qty"] > 10 ** 7 or row["expires"] > at + 172800):
                    complete = False
                    continue
                # Multipart retries must describe the same saved observation even
                # when a listing expires between parts. The site checks expiry at commit.
                if row["expires"] > at:
                    rows.append({"auction": int(ident), "key": item, "price": row["price"],
                                 "qty": row["qty"], "expires": row["expires"]})
            removed = snap.get("removed")
            closed = []
            if not complete and isinstance(removed, dict):
                active = {row["auction"] for row in rows}
                closed = sorted((int(ident) for ident, when in removed.items()
                                 if type(when) is int and at - 172800 < when <= at
                                 and re.fullmatch(r"[1-9][0-9]{0,17}", str(ident))
                                 and int(ident) not in active),
                                key=lambda n: (-(removed.get(str(n), removed.get(n, 0)) or 0), n))
            base = {"char": char_id(key, owner), "scope": scope, "at": at, "revision": rev,
                    "complete": complete}
            # Keep the legacy endpoint for the common case. Large snapshots use a
            # separate route so an older server can never replace a house after
            # accepting only the first part.
            if len(rows) + len(closed) <= 5000:
                packet = {**base, "rows": rows}
                if closed:
                    packet["removed"] = closed
                if len(json.dumps(packet)) <= UPLOAD_BYTES:
                    packet["rows"] = [row for row in rows if row["expires"] > now]
                    if closed:
                        recent = [n for n in closed if removed.get(str(n), removed.get(n)) > now - 172800]
                        if recent:
                            packet["removed"] = recent
                        else:
                            del packet["removed"]
                    yield packet
                    continue

            # Build bounded parts by both record count and encoded request size.
            # The latter leaves headroom below the site's 2 MiB request limit.
            digest = hashlib.sha256()
            for value in (base,):
                encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
                digest.update(len(encoded).to_bytes(4, "big"))
                digest.update(encoded)
            for values in (sorted(rows, key=lambda row: row["auction"]), closed):
                for value in values:
                    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
                    digest.update(len(encoded).to_bytes(4, "big"))
                    digest.update(encoded)
            upload = digest.hexdigest()[:32]
            # Keep only split points in the combined sequence of rows followed
            # by removals. Each request gets its own pair of slices when sent.
            overhead = len(json.dumps({**base, "rows": [], "removed": [], "chunk": 1000,
                                       "chunks": 1000, "upload": upload, "final": False}))
            ends, count, size = [0], 0, overhead
            for values in (rows, closed):
                for value in values:
                    width = len(json.dumps(value)) + 2
                    if overhead + width > UPLOAD_BYTES:
                        raise LinkError("A listing exceeds the upload limit. The snapshot will be retried.")
                    if count - ends[-1] >= 5000 or size + width > UPLOAD_BYTES:
                        ends.append(count)
                        size = overhead
                    count += 1
                    size += width
            total = len(ends)
            if total > 1000 or not count:
                raise LinkError("Too many listing parts. The snapshot will be retried.")
            ends.append(count)
            for number in range(1, total + 1):
                start, stop = ends[number - 1], ends[number]
                packet = {**base, "rows": rows[start:stop], "chunk": number, "chunks": total,
                          "upload": upload, "final": number == total}
                if stop > len(rows):
                    packet["removed"] = closed[max(0, start - len(rows)):stop - len(rows)]
                yield packet


def _require_stored(ack) -> None:
    """The site answers an upload the plan does not hold with `skipped`. Counted as sent, it would never go up again."""
    if ack.get("skipped") is True:
        raise LinkError("The site's Sync settings changed. Try again.")


def _send_profiles(site, token, agent, link, path, key, *, rows=None) -> None:
    """Characters go up when they change. A site without the profile route is left alone."""
    if rows is None:
        try:
            rows = profiles(path.read_text(encoding="utf-8", errors="replace"), key)
        except (OSError, ffscan.LuaError):
            return
    if not rows:
        return
    stamp = hashlib.sha256(json.dumps(rows, sort_keys=True).encode("utf-8")).hexdigest()[:16]
    seen = link.setdefault("profiles", {})
    if seen.get(str(path)) == stamp:
        return
    try:
        for start in range(0, len(rows), PROFILES):
            ack = _call(site, "/api/sync/profile", {"characters": rows[start:start + PROFILES]}, token=token,
                        agent=agent, timeout=60)
            _require_stored(ack)
    except LinkError as exc:
        if "answered 404" in str(exc):
            return
        raise
    seen[str(path)] = stamp


# One pass

def exchange(game: pathlib.Path, folder: pathlib.Path, site: str, token: str, state: dict, scopes: set[str],
             saved_files: list[pathlib.Path], agent: str = "ForeverFlipSync", *, prices_only=False,
             progress=None, price_report=None) -> dict:
    """Prices and plans in, journal out. Returns what happened, for the window:
    {houses, official, plans, sent}. Raises SignedOut or LinkError."""
    progress = progress or (lambda _message: None)
    scopes_by_house = {house_of(s): site_scope(s) for s in scopes if house_of(s)}
    # Read faction packs first: either faction can supply the shared neutral market.
    houses = sorted(scopes_by_house, key=lambda key: (scopes_by_house[key].endswith("-Neutral"), key))
    companions = {s.rsplit("-", 1)[0] + "-Neutral" for s in scopes_by_house.values() if not s.endswith("-Neutral")}
    if not houses:
        if prices_only:
            raise LinkError("No character market found in WTF/Account. Log in with Forever Flip and use /reload first")
        # A first login or a save being replaced supplies no identity for private uploads.
        return {"houses": 0, "official": False, "plans": 0, "sent": 0}
    link = state.setdefault("site", {})
    global _skew
    if not _skew and isinstance(link.get("clock_skew"), (int, float)):
        # The first request of a run has not measured the clock yet, and the cache check comes before it.
        _skew = float(link["clock_skew"])
    packs = pathlib.Path(folder) / PACKS
    estimates = ffscan.estimate_format(game)
    official = game / "Interface" / "AddOns" / "ForeverFlip_Official"
    files = (official / "Data.lua", official / "ForeverFlip_Official.toc")
    before = _signature(files)
    prices, plans, sells, fresh = [], [], [], False
    missing = []
    tracking, generation = None, 0
    upload_scope, scoped = None, False
    identity = None
    written = []
    locked = False
    for region, house in houses:
        scope = scopes_by_house[region, house]
        bundled = max((prior[scope][0] for prior in prices if scope in prior), default=0)
        if prices_only and bundled:
            continue
        progress(f"Downloading {scope} prices…")
        allowed = {scope, scope.rsplit("-", 1)[0] + "-Neutral"}
        key = f"{region}-{house}"
        cached = packs / f"{key}.lua"
        pack, digest, since = None, None, 0
        try:
            parsed, saved_digest = _price_cache(cached, allowed, estimates)
            if scope in parsed and max(v[0] for v in parsed.values()) <= site_now() + 600:
                pack = parsed
                since = max(v[0] for v in pack.values())
                digest = saved_digest
        except (FileNotFoundError, ValueError):
            pass
        # A regular sync still needs the neutral house's plans. Its prices are
        # already verified in a faction pack, so request only a newer snapshot.
        if bundled and bundled >= since:
            pack, digest, since = None, None, bundled
        params = {"region": region, "house": house, "since": since}
        if digest:
            params["digest"] = digest
        params["history_days"] = ffscan.HISTORY_DAYS
        params["estimates"] = estimates
        params["hours"] = 1  # in the seven-day pack; an older site takes no notice
        if prices_only:
            params["prices_only"] = 1
        query = urllib.parse.urlencode(params)
        # A first month of prices can take several minutes to prepare on a busy house.
        # Retry only that read. A pending response must never replace a complete pack.
        def transfer(pct, name=scope):
            progress(f"Downloading {name} prices… {pct}%")

        started = time.monotonic()
        while True:
            feed = _call(site, "/api/sync/feed?" + query, token=token, agent=agent, timeout=120,
                         transfer=transfer)
            if feed.get("scope", scope) != scope or feed.get("region", region) != region or feed.get("house", house) != house:
                raise LinkError("The site returned a different auction house")
            if feed.get("pending") is not True:
                break
            progress(f"Preparing {scope} prices…")
            if time.monotonic() - started >= 600:
                raise LinkError(f"The site is still preparing {scope} prices. Try again shortly")
            time.sleep(5)
        account = feed.get("account") or feed.get("user")
        if identity is not None and account != identity:
            raise LinkError("The linked account changed while reading auction houses. Try again.")
        identity = account
        # Older servers allow the journal and profile, with separate listing consent.
        scoped = scoped or "sync_scope" in feed
        access = feed.get("sync_scope", "full")
        if access not in ("basic", "journal", "listings", "full") or upload_scope not in (None, access):
            raise LinkError("The site's Sync settings changed. Try again.")
        upload_scope = access
        consent = access in ("listings", "full") and feed.get("track_listings") is True
        current_generation = feed.get("listing_generation", 0)
        if tracking is None:
            tracking, generation = consent, current_generation
        elif not consent or generation != current_generation:
            tracking = False
        if feed.get("pack_access") is False:
            locked = True
            pack = None
        elif feed.get("official") is not None:
            current = feed["official"]
            if not _estimate_format_matches(current, estimates):
                raise LinkError("The site returned prices for another client")
            progress(f"Checking {scope} prices…")
            received = _prices(current, allowed)
            if scope not in received:
                raise LinkError("The site price pack is missing the requested auction house")
            at = max(v[0] for v in received.values())
            if at != feed.get("at") or at > site_now() + 600 or (
                    pack and scope in pack and received[scope][0] < pack[scope][0]):
                raise LinkError("Inconsistent site price timestamp")
            if prices_only and scope not in companions and site_now() - received[scope][0] > ffscan.MAX_AGE:
                raise LinkError(f"The latest {scope} prices are over seven days old. Installed prices were kept")
            # A faction feed can contain a companion house whose latest collector snapshot is
            # older than the copy already cached locally. Keep that newer companion instead of
            # rejecting the whole faction update, because the two houses are collected separately.
            merged = dict(pack or {})
            for name, row in received.items():
                if name not in merged or row[0] >= merged[name][0]:
                    merged[name] = row
            if merged != received:
                revisions = "\nshared.revisions = {\n" in current
                current = ffscan.price_file(
                    [row[1] for row in merged.values()],
                    {name: row[0] for name, row in merged.items()},
                    {name: row[2] for name, row in merged.items() if row[2] is not None},
                    revisions=revisions,
                )
                received = merged
            pack = received
            digest = hashlib.sha256(current.encode()).hexdigest()
            _write_cache(cached, current)
            link.setdefault("packs", {})[key] = at
            fresh = True
        elif feed.get("at") is None:
            # The site has nothing for this house. The others are installed all the same, and what
            # Data.lua holds for this one stays. A neutral house is often empty: not worth a word.
            if scope not in companions:
                missing.append(scope)
                pack = None
        elif feed["at"] != since or not (pack or bundled):
            raise LinkError("The site could not confirm the requested price snapshot")
        if pack:
            if prices_only and scope not in companions and site_now() - pack[scope][0] > ffscan.MAX_AGE:
                raise LinkError(f"The latest {scope} prices are over seven days old. Installed prices were kept")
            # Never let stale bundled prices suppress a separate neutral request.
            cutoff = site_now() - ffscan.MAX_AGE
            pack = {name: row for name, row in pack.items()
                    if row[0] >= cutoff or (not prices_only and name not in companions)}
        if pack:
            prices.append(pack)
            written.append([key, digest])
        if not prices_only:
            for plan in feed.get("plans") or []:
                plans.append({**plan, "scope": scope})
            # An older site sends no stock rows: Stock review then lists the game's own stock only.
            for row in feed.get("sells") or []:
                if isinstance(row, dict):
                    sells.append({**row, "scope": scope})
    installed = False
    if prices_only and locked:
        raise LinkError("Site price packs are unavailable on this account")
    if prices_only and missing and not prices:
        raise LinkError("No current site prices for " + ", ".join(missing) + ". Installed prices were kept")
    now, clock = int(time.time()), int(site_now())
    link["clock_skew"] = round(_skew)
    latest = latest_prices(prices)
    times = {name: row[0] for name, row in latest.items()}
    if prices and not locked:
        expected = set(scopes_by_house.values())
        expected.update(companions)
        old_times = link.get("price_times", {})
        expired = any(name in companions and clock - stamp > ffscan.MAX_AGE for name, stamp in old_times.items())
        rewrite = (expired or link.get("written") != written or link.get("files") != before or len(before) != 2
                   or not old_times or not (official / "Index.lua").is_file())
        if not rewrite:
            times = old_times
        elif link.get("files") != before or any(old_times.get(name, 0) > times.get(name, 0) for name in expected):
            previous = _installed_prices(files[0], estimates)
            keep = {name: previous[name] for name in sorted(expected) if name in previous
                    and times.get(name, 0) < previous[name][0] <= clock + 600
                    and (name not in companions or clock - previous[name][0] <= ffscan.MAX_AGE)}
            if keep:
                prices.append(keep)
                latest.update(keep)
                times.update((k, row[0]) for k, row in keep.items())
        if rewrite:
            if before != _signature(files):
                raise LinkError("The installed prices changed during the download. Try again.")
            progress("Saving prices…")
            write_official(game, prices)
            link.update(written=written, files=_signature(files))
            installed = True
        counts = link.get("price_counts")
        if (rewrite or not isinstance(counts, dict) or counts.keys() != times.keys()
                or not all(type(count) is int and count > 0 for count in counts.values())):
            link["price_counts"] = {name: row[1].count(";") + 1 for name, row in latest.items()
                                    if times.get(name) == row[0]}
        link["price_times"] = times
        if price_report is not None:
            price_report.update(houses=len(times), at=max(times.values()), installed=installed)
    link.update(price_check=clock, pack_locked=locked, price_missing=missing)
    if prices_only:
        if not prices:
            raise LinkError("Site price packs are unavailable on this account" if locked else
                            "No site prices are available for the saved auction houses yet")
        link.pop("error", None)
        return {"houses": len(times), "official": fresh, "installed": installed, "at": max(times.values())}
    write_plans(game, plans, now, sells)

    if not saved_files or upload_scope == "basic":
        # A download-only pass has no authority to alter the next private upload.
        link.update(ok_at=now, read_only=True)
        link.pop("error", None)
        return {"houses": len(houses), "official": fresh, "plans": len(plans), "sent": 0}
    key, sent_total = secret(folder), 0
    # Store only a local fingerprint. A new destination has never received these saves,
    # even when both accounts have the same listing consent generation.
    target = json.dumps([site.rstrip("/"), identity, token if not identity else None]).encode()
    fingerprint = hmac.new(key, target, hashlib.sha256).hexdigest()
    if link.get("destination") != fingerprint:
        for field in ("journal", "read", "listing_read", "profiles"):
            link.pop(field, None)
        link["destination"] = fingerprint
    if scoped and "upload_scope" not in link:
        # Earlier versions counted what the site skipped as sent. The site keeps each entry once, so all of it goes again.
        for field in ("journal", "read", "profiles"):
            link.pop(field, None)
    sent = link.setdefault("journal", {})
    if upload_scope == "full" and link.get("upload_scope", "full") != "full":
        # A newly allowed profile needs a pass even when the game has not saved again.
        link.pop("read", None)
    link["upload_scope"] = upload_scope
    if not tracking:
        link.pop("listing_read", None)
    refused = None
    for path in saved_files:
        try:
            stamp = path.stat()
            mark = [stamp.st_mtime_ns, stamp.st_size]
            checkpoint = link.get("read", {}).get(str(path))
            journal_done = checkpoint == [*mark, JOURNAL_VERSION]
            listing_mark = [*mark, generation]
            listings_due = tracking and link.get("listing_read", {}).get(str(path)) != listing_mark
            if journal_done and not listings_due:
                continue
            # Use one saved file for the journal and profile, even if WoW saves again during upload.
            saved = path.read_text(encoding="utf-8", errors="replace")
            chars = read_chars(saved, listings=True) if listings_due else read_chars(saved)
            try:
                characters = profiles(saved, key, chars=chars) if upload_scope == "full" and not journal_done else []
            except ffscan.LuaError:
                characters = []  # A broken gold history should not hold up the journal.
            del saved
        except (OSError, ffscan.LuaError):
            continue
        if not journal_done:
            upgrade = isinstance(checkpoint, list) and checkpoint[2:] != [JOURNAL_VERSION]
            old = {} if upgrade else sent
            newest = dict(old)
            for batch in _journal_batches(_journal_rows(chars, key, old, newest)):
                _require_stored(_call(site, "/api/sync/journal", {"entries": batch}, token=token, agent=agent,
                                      timeout=120))
                sent_total += len(batch)
            for owner, at in newest.items():
                sent[owner] = max(sent.get(owner, 0), at)
            try:
                if upload_scope == "full":
                    _send_profiles(site, token, agent, link, path, key, rows=characters)
            except SignedOut:
                raise
            except LinkError as exc:
                refused = exc  # the listings still go up; without its mark the file is read again
            else:
                link.setdefault("read", {})[str(path)] = [*mark, JOURNAL_VERSION]
        if listings_due:
            committed = None
            for snapshot in listing_snapshots(chars, key, now):
                multipart = snapshot.get("chunk") is not None
                if multipart and snapshot["upload"] == committed:
                    continue
                route = "/api/sync/listings/part" if multipart else "/api/sync/listings"
                ack = _call(site, route, snapshot, token=token, agent=agent, timeout=120)
                if ack.get("accepted") is not True:
                    raise LinkError("The site did not accept the listing snapshot.")
                # A lost response after the final part can make the next pass
                # replay part one. The server's monotonic update says it is
                # already committed, so the remaining parts are unnecessary.
                if multipart and ack.get("changed") is False and "chunk" not in ack and not ack.get("pending"):
                    committed = snapshot["upload"]
                    continue
                if multipart and (ack.get("chunk") != snapshot["chunk"]
                                  or (snapshot["final"] and ack.get("pending") is True)
                                  or (not snapshot["final"] and ack.get("pending") is not True)):
                    raise LinkError("The site did not finish the listing snapshot.")
            link.setdefault("listing_read", {})[str(path)] = listing_mark
    if refused:
        raise refused
    link["ok_at"] = now
    link.pop("read_only", None)
    link.pop("error", None)
    return {"houses": len(houses), "official": fresh, "plans": len(plans), "sent": sent_total}
