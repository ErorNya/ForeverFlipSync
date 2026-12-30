"""Site prices for WoW Retail: the stackable goods of the player's region and the other items of their realms.

The site makes one pack for a realm (retail_export.py there): seven days for everybody, thirty for the owner's own
account, which the site decides. The installed pack is what the next request compares with, so there is no second copy.
"""

from __future__ import annotations

import hashlib
import pathlib
import time
import urllib.parse

import ffscan
import profiles
import site_link

SERVER = "-Server"
MOST_REALMS = 6  # each is a pack of several megabytes the game loads, and the site takes 24 requests an hour
PREPARING_FOR, ASK_AGAIN = 180, 20  # seconds

OFFICIAL_TOC = """## Interface: 16001
## Title: Forever Flip Official Prices
## Notes: Auction prices from Blizzard Entertainment's Game Data API, past prices of stackable goods from AzerothAuctions (azerothauctions.com). Written by Forever Flip Sync from the site.
## Group: ForeverFlip
## Dependencies: ForeverFlip
## OptionalDeps: ForeverFlip_Shared
## IconTexture: Interface\\AddOns\\ForeverFlip\\Media\\Logo

Data.lua
Index.lua
"""


def is_retail(game) -> bool:
    return ffscan.retail_client(game) or profiles.client_info(game)["product"] == "wow"


def realms_of(game: pathlib.Path, scopes) -> list[str]:
    """The realms to ask for, the last played first. A save can name realms the player no longer plays on."""
    played = {}
    for realm in pathlib.Path(game).glob("WTF/Account/*/*"):
        if realm.name == "SavedVariables" or not realm.is_dir():
            continue
        for place in (realm, *realm.iterdir()):
            try:
                played[realm.name] = max(played.get(realm.name, 0), place.stat().st_mtime)
            except OSError:
                continue
    found = {scope.removesuffix(SERVER) for scope in scopes if ffscan.RETAIL_SCOPE.fullmatch(scope)}
    return sorted(found, key=lambda realm: (-played.get(realm, 0), realm))[:MOST_REALMS]


def _installed(path: pathlib.Path) -> dict:
    try:
        if path.stat().st_size > 3 * ffscan.PRICE_LIMIT:
            return {}
        return ffscan.read_price_pack(path.read_text(encoding="utf-8"), installed=True, retail=True)
    except (OSError, ValueError):
        return {}


def _ask(site, path, token, agent, realm, progress):
    started = time.monotonic()
    while True:
        try:
            return site_link._call(site, path, token=token, agent=agent, timeout=120,
                                   transfer=lambda pct: progress(f"Downloading {realm} prices… {pct}%"))
        except site_link.Preparing:
            if time.monotonic() - started >= PREPARING_FOR:
                raise
            progress(f"Preparing {realm} prices…")
            time.sleep(ASK_AGAIN)
        except site_link.LinkError as exc:
            if "answered 404" in str(exc):
                return None
            if "answered 400" in str(exc):
                raise site_link.LinkError("The site has no Retail prices yet") from exc
            raise


def _download(site, region, realm, old, token, agent, progress):
    """(the realm's row for the price file or None, what the site said about its own items)."""
    scope = realm + SERVER
    query = {"product": "retail", "region": region, "realm": realm}
    if token:
        query["history_days"] = ffscan.HISTORY_DAYS
    if old:
        query["digest"] = hashlib.sha256(site_link.merged_prices([{scope: old}]).encode()).hexdigest()
    progress(f"Downloading {realm} prices…")
    feed = _ask(site, f"/api/sync/{'feed' if token else 'free'}?{urllib.parse.urlencode(query)}", token, agent, realm, progress)
    if feed is None:
        return None, None
    if (feed.get("product"), feed.get("region"), feed.get("scope")) != ("retail", region, scope):
        raise site_link.LinkError("The site returned a different auction house")
    if feed.get("at") is None:
        return None, feed.get("items")
    progress(f"Checking {realm} prices…")
    if "unchanged" in feed:
        if not old or feed["unchanged"] != query["digest"] or "official" in feed:
            raise site_link.LinkError("The site could not confirm the requested price snapshot")
        row = old
    else:
        pack = ffscan.read_price_pack(feed.get("official"), {scope}, retail=True)
        if scope not in pack:
            raise site_link.LinkError("The site price pack is missing the requested auction house")
        row = pack[scope]
        if not token and not ffscan.public_history(row[1], retail=True):
            raise site_link.LinkError("The public price pack must contain at most seven days of daily prices")
    if row[0] != feed["at"] or row[0] > site_link.site_now() + 600:
        raise site_link.LinkError("Inconsistent site price timestamp")
    if site_link.site_now() - row[0] > ffscan.MAX_AGE:
        return None, feed.get("items")  # what is installed is no worse
    return row, feed.get("items")


def download(game: pathlib.Path, site: str, scopes, agent: str = "ForeverFlipSync", *, token: str | None = None,
             progress=None) -> dict:
    """Installs the prices of the player's realms. Returns {houses, at, installed, times, counts, missing, waiting, full}:
    `waiting` and `full` are the realms with stackable goods only, because the site begins to collect a realm once somebody
    asks for it, and only as many as it can count."""
    progress = progress or (lambda _message: None)
    game = pathlib.Path(game)
    region = profiles._region(game)
    if not region:
        raise site_link.LinkError("Sync cannot tell the region of this game. Start the game once and try again")
    realms = realms_of(game, scopes)
    if not realms:
        raise site_link.LinkError("No Retail realm found in WTF/Account. Log in with Forever Flip and use /reload first")
    folder = game / "Interface" / "AddOns" / "ForeverFlip_Official"
    data, toc = folder / "Data.lua", folder / "ForeverFlip_Official.toc"
    before = site_link._signature((data, toc))
    installed = _installed(data)
    received, missing, waiting, full, failed = {}, [], [], [], None
    for realm in realms:
        scope = realm + SERVER
        try:
            row, items = _download(site, region.lower(), realm, installed.get(scope), token, agent, progress)
        except site_link.SignedOut:
            raise
        except (site_link.LinkError, ValueError) as exc:
            # The realms already here are worth installing. This one is asked for again next time.
            failed = failed or exc
            missing.append(scope)
            continue
        if row is None:
            missing.append(scope)
        else:
            received[scope] = row
        {"next": waiting, "full": full}.get(items, []).append(realm)
    if not received:
        raise failed or site_link.LinkError("No site prices are available for your realms yet")
    if site_link._signature((data, toc)) != before:
        raise site_link.LinkError("The installed prices changed during the download. Try again.")
    wanted = {realm + SERVER for realm in realms}
    kept = {scope: row for scope, row in installed.items() if scope in wanted}
    for scope, row in received.items():
        old = kept.get(scope)
        # Signed out of the account with the longer history, the same hour is no reason to lose it.
        longer = (old and old[0] == row[0] and ffscan.public_history(row[1], retail=True)
                  and not ffscan.public_history(old[1], retail=True))
        if not old or row[0] >= old[0] and not longer:
            kept[scope] = row
    text = ffscan.pack_toc(OFFICIAL_TOC, game)
    changed = (kept != installed or not toc.is_file() or toc.read_bytes() != text.encode()
               or not (folder / "Index.lua").is_file())
    if changed:
        progress("Saving prices…")
        site_link.write_official(game, [kept], OFFICIAL_TOC)
    return {"houses": len(received), "at": max(kept[scope][0] for scope in received), "installed": changed,
            "times": {scope: kept[scope][0] for scope in received},
            "counts": {scope: kept[scope][1].count(";") + 1 for scope in received},
            "missing": missing, "waiting": waiting, "full": full}


def note(done: dict) -> str:
    """What the player should know beside the usual result."""
    said = ""
    if done["waiting"]:
        said += (f". Gear and other items of {', '.join(done['waiting'])} come within about two hours, "
                 "because the site collects a realm once it is asked for")
    if done["full"]:
        said += f". The site has no room for the gear of {', '.join(done['full'])} now, so only stackable goods are in"
    return said
