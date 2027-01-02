"""Community data aggregator, run by GitHub Actions in the data repository.

Anyone with a GitHub account can contribute scans. The Forever Flip Sync helper checks a scan, puts it
into a secret gist of the uploader and opens an issue "Scan upload: ..." that points to the gist. For
every such issue this script:

1. reads the gist, which must belong to the author of the issue, and compares its bytes with the
   SHA-256 written in the issue;
2. checks the scan again (`ffscan.check`): format, age, plausible values and the seal, the checksum
   the addon computed while it read the scan, so a scan changed afterwards is refused;
3. applies the uploader limits (banned uploaders, new GitHub accounts, too many uploads);
4. archives the file unchanged in the release `raw-YYYY-MM-DD` of its day (UTC);
5. records it in `registry/scans.jsonl`, comments on the issue and closes it.

A scan is published (its summary added to `shared/<realm>-<faction>.txt`) once it is confirmed:

* scans of trusted uploaders (`registry/uploaders.json`) at once;
* other scans when a scan of another uploader of the same auction house, taken within 3 hours,
  shares at least half of its auctions. Only the items whose prices agree with that scan are
  published, so a lot added or changed by hand never reaches the summaries.

A scan that finds no such scan within 24 hours stays in the archive, marked unconfirmed. The
confirming scan must be independent: another uploader's copy of the same scan (same seal) never
confirms it, and the same scan uploaded twice (same file, or same auction house, time and seal) is
one observation, refused the second time.

Markets are kept apart: a scan belongs to one auction house, "<realm>-<faction>", of one game.
WoW Forever (product wowf) is filed at the top of `shared/` and `registry/scans.jsonl`: its realm
names the region, e.g. "CAMWOW EU4 Realm 3 PvE", and the faction is the auction house: Alliance,
Horde or the Neutral one. WoW Retail (product wow) is a market per region, `shared/retail-eu/`,
`shared/retail-us/`, ... (Silvermoon is a realm in both), with one house per realm, "<realm>-Server";
its registry entries carry `"market": "retail-eu"`. A scan whose header contradicts its auction
house, whose issue names another house or time, whose client is another game (or Retail without
its region), or whose house would share a summary file with another house is refused.

Raw scans stay the primary source: an archived scan whose registry line was lost (a run that failed
to push after archiving) is registered again from the archive (`reconcile_archive`). The summaries
are computed from them separately, and `shared/status.json` tells per auction house when the data
repository last checked it, the newest scan it holds, the newest one published, counts of every
status and, when the community price cannot be trusted yet, why.

Before a confirmed scan is published, its prices are compared with the community's history (the
published summaries of the last 3 days): an item more than twice or less than half its usual price
there is left out, and a scan with more than a quarter of its compared items out of line is not
published at all ("disputed"). A trusted scan is published whole, unless more than a tenth of its prices
are ten times off: that is a broken scan or somebody else using the account.

Two uploaders who both sent their first scan in the last 3 days do not confirm each other, so a pair
of fresh accounts cannot publish prices of its own. One of the two has to be known longer or trusted.

Farm data comes the same way, in the text of an issue "Farm upload: ..." (farm_data.py): what merchants have
left, minutes farmed by zone and hour, new places of ore and herbs. It is checked for its form only, kept in
`registry/farm.jsonl` under a number instead of the uploader's name, and written with the count of players who
said the same, because one report is shown in the game and never counted.

Usage (in the workflow): python aggregate.py --data <data repository checkout>
Locally, without changing anything on GitHub: python aggregate.py --data <copy> --dry-run
(reads issues and archives, writes only into the copy; archiving, comments and closing are skipped).
Start it in a folder above the checkout: one that is not inside the folder you start in is refused.
Environment: GITHUB_TOKEN, GITHUB_REPOSITORY.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import calendar
import gzip
import hashlib
import http.client
import io
import json
import os
import pathlib
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections import Counter

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import farm_data  # noqa: E402
import ffscan  # noqa: E402
from ffscan import scope_file  # noqa: E402

API = "https://api.github.com"
GIST_RAW = "https://gist.githubusercontent.com/"
TITLE = "Scan upload:"
KEEP = 12  # summaries kept per auction house
MAX_BYTES = 40 * 1024 * 1024  # base64 text of one upload
MAX_UNPACKED = 200 * 1024 * 1024  # the scan inside it
PEER_WINDOW = 3 * 3600  # a confirming scan is at most this far apart
MIN_OVERLAP = 0.5  # share of auctions a confirming scan must have in common
PRICE_AGREES = 0.25  # usual prices within 25% agree
WAIT = 24 * 3600  # how long a scan waits for a confirming scan
MIN_ACCOUNT_AGE = 7 * 86400
MAX_PER_DAY = 48  # uploads per uploader in 24 hours, farm data counted for itself
MIN_GAP = 10 * 60  # between two uploads of one uploader for the same auction house
HISTORY_DAYS = 3  # summaries the prices of a new scan are compared with
HISTORY_RATIO = 2.0  # a usual price more than twice or less than half the community's is out of line
HISTORY_MIN_ITEMS = 20  # items in common needed to judge a whole scan
HISTORY_MAX_OFF = 0.25  # share of out-of-line items that disputes a whole scan
# Of 85 published trusted scans none had more than 2.5% of its prices ten times off, while up to 23% were
# twice off and most of those were real: the next scan had them too.
TRUSTED_RATIO = 10.0
TRUSTED_MAX_OFF = 0.1
KNOWN_AFTER = 3 * 86400  # an uploader whose first scan came this long ago can vouch for a newcomer
PRODUCT = "wowf"  # WoW Forever, the market at the top of shared/
RETAIL = "wow"  # WoW Retail: shared/retail-<region>/, one market per region
FRESH = ffscan.MAX_AGE  # published scans older than this give no community price
MIN_OBSERVATIONS = 2  # published scans (server snapshots) within FRESH needed for a price
STATUS_FORMAT = 1
CHECKED_EVERY = 6 * 3600  # status.json's checked_at is renewed at least this often
# GitHub did not answer, or not with the whole answer: a dropped or timed-out connection, its rate
# limit, JSON cut off halfway. None of it says anything about the scan, so it is tried again later.
HUB_ERRORS = (OSError, http.client.HTTPException, json.JSONDecodeError)



class Hub:
    def __init__(self, repo: str, token: str):
        self.repo, self.token = repo, token

    def call(self, method, url, data=None, content_type=None, accept="application/vnd.github+json", auth=True):
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Accept", accept)
        if auth:
            # Not to the storage host a release file is redirected to.
            req.add_unredirected_header("Authorization", f"Bearer {self.token}")
        req.add_header("User-Agent", "ForeverFlip-aggregator")
        req.add_header("X-GitHub-Api-Version", "2022-11-28")
        if content_type:
            req.add_header("Content-Type", content_type)
        with urllib.request.urlopen(req, timeout=300) as resp:
            body = resp.read()
        if accept.endswith("json") and body:
            return json.loads(body)
        return body

    def json(self, method, path, value=None):
        data = json.dumps(value).encode() if value is not None else None
        return self.call(method, f"{API}{path}", data, "application/json" if data else None)

    # Releases
    def release(self, tag, create_body=None):
        try:
            return self.json("GET", f"/repos/{self.repo}/releases/tags/{urllib.parse.quote(tag)}")
        except urllib.error.HTTPError as exc:
            if exc.code != 404 or create_body is None:
                raise
        return self.json("POST", f"/repos/{self.repo}/releases",
                         {"tag_name": tag, "name": tag, "body": create_body, "prerelease": True})

    def assets(self, release):
        out, page = [], 1
        while True:
            batch = self.json("GET", f"/repos/{self.repo}/releases/{release['id']}/assets?per_page=100&page={page}")
            out += batch
            if len(batch) < 100:
                return out
            page += 1

    def upload(self, release, name, data):
        url = release["upload_url"].split("{")[0] + "?name=" + urllib.parse.quote(name)
        try:
            self.call("POST", url, data, "application/gzip")
        except urllib.error.HTTPError as exc:
            # 422 is also GitHub's answer to an upload it refused for another reason: only an asset
            # of that name in the release means the scan is archived already. A registry line without
            # its file stopped every later run (confirm_pending could not load it).
            if exc.code != 422:
                raise
            found = next((a for a in self.assets(release) if a.get("name") == name), None)
            if found is None:
                raise
            if found.get("state", "uploaded") == "uploaded":
                return
            # An upload that broke off leaves an empty asset in the state "starter", which keeps the
            # name taken. GitHub's advice is to delete it and upload the file again.
            self.json("DELETE", f"/repos/{self.repo}/releases/assets/{found['id']}")
            self.call("POST", url, data, "application/gzip")

    def raw_releases(self, since: float) -> list[dict]:
        """The archive releases raw-YYYY-MM-DD of the days from `since` on."""
        first = time.strftime("%Y-%m-%d", time.gmtime(since))
        out, page = [], 1
        while True:
            batch = self.json("GET", f"/repos/{self.repo}/releases?per_page=100&page={page}")
            out += [r for r in batch if re.fullmatch(r"raw-\d{4}-\d{2}-\d{2}", r.get("tag_name", ""))
                    and r["tag_name"][4:] >= first]
            if len(batch) < 100:
                return out
            page += 1

    def asset_bytes(self, asset) -> bytes:
        return self.call("GET", asset["url"], accept="application/octet-stream")

    def download_archived(self, tag, name) -> bytes:
        for asset in self.assets(self.release(tag)):
            if asset["name"] == name:
                return self.call("GET", asset["url"], accept="application/octet-stream")
        raise FileNotFoundError(f"{tag}/{name}")

    # Issues, gists, users
    def scan_issues(self):
        return self.open_issues(TITLE)

    def farm_issues(self):
        return self.open_issues(farm_data.TITLE)

    def open_issues(self, title):
        # Every page: with only the first, a hundred older issues of any kind hid all the uploads.
        out, page = [], 1
        while True:
            batch = self.json("GET", f"/repos/{self.repo}/issues?state=open&per_page=100&sort=created"
                                     f"&direction=asc&page={page}")
            out += [i for i in batch if "pull_request" not in i and i["title"].startswith(title)]
            if len(batch) < 100:
                return out
            page += 1

    def comment(self, number, text):
        self.json("POST", f"/repos/{self.repo}/issues/{number}/comments", {"body": text})

    def close(self, number, completed):
        self.json("PATCH", f"/repos/{self.repo}/issues/{number}",
                  {"state": "closed", "state_reason": "completed" if completed else "not_planned"})

    # The workflow's token has no access to gists. Without one, secret gists are read under the
    # anonymous limit (60 requests an hour per address, shared by the runners): GIST_TOKEN, a token
    # of an account that can read public data, lifts it when the workflow passes one.
    def gist(self, gist_id):
        token = os.environ.get("GIST_TOKEN")
        if token:
            return Hub(self.repo, token).call("GET", f"{API}/gists/{gist_id}")
        return self.call("GET", f"{API}/gists/{gist_id}", auth=False)

    def raw(self, url) -> bytes:
        if not url.startswith(GIST_RAW):
            raise ValueError("unexpected gist address")
        return self.call("GET", url, accept="text/plain", auth=False)

    def account_created(self, login) -> float:
        user = self.json("GET", f"/users/{urllib.parse.quote(login)}")
        return calendar.timegm(time.strptime(user["created_at"], "%Y-%m-%dT%H:%M:%SZ"))


class DryHub(Hub):
    """Reads GitHub like Hub and changes nothing there: no release, archive, comment or closing.
    For checking the pipeline locally against a copy of the data repository."""

    def __init__(self, repo: str, token: str):
        super().__init__(repo, token)
        self.skipped: list[str] = []

    def release(self, tag, create_body=None):
        try:
            return super().release(tag, None)
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
        self.skipped.append(f"create release {tag}")
        return {"id": None, "tag_name": tag, "upload_url": ""}

    def upload(self, release, name, data):
        self.skipped.append(f"archive {name}")

    def comment(self, number, text):
        self.skipped.append(f"comment #{number}: {text[:80]}")

    def close(self, number, completed):
        self.skipped.append(f"close #{number}")


# Registry

def load_registry(data: pathlib.Path) -> list[dict]:
    path = data / "registry" / "scans.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def save_registry(data: pathlib.Path, entries: list[dict]) -> None:
    folder = data / "registry"
    folder.mkdir(parents=True, exist_ok=True)
    text = "".join(json.dumps(e, sort_keys=True) + "\n" for e in sorted(entries, key=lambda e: (e["at"], e["name"])))
    (folder / "scans.jsonl").write_text(text, encoding="utf-8")


def load_uploaders(data: pathlib.Path) -> dict:
    path = data / "registry" / "uploaders.json"
    value = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    return {"trusted": [u.lower() for u in value.get("trusted", [])],
            "banned": [u.lower() for u in value.get("banned", [])]}


# Uploads

def parse_issue(body: str) -> dict:
    fields = dict(re.findall(r"^(scope|time|auctions|seal|sha256|gist|helper|client): *(.+?) *$", body or "",
                             re.M))
    if not re.fullmatch(r"[0-9a-f]{20,40}", fields.get("gist", "")):
        raise ValueError("the issue does not name a gist")
    if not re.fullmatch(r"[0-9a-f]{64}", fields.get("sha256", "")):
        raise ValueError("the issue does not give the SHA-256 of the scan")
    return fields


def read_gist(hub: Hub, gist_id: str, author: str) -> bytes:
    """The uploaded file: the gist's parts (scan.001.b64, scan.002.b64, ...) joined and decoded."""
    try:
        gist = hub.gist(gist_id)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise ValueError("the gist was not found") from exc
        raise
    owner = (gist.get("owner") or {}).get("login", "")
    if owner.lower() != author.lower():
        raise ValueError("the gist does not belong to the author of the issue")
    files = gist.get("files") or {}
    names = sorted(n for n in files if re.fullmatch(r"scan\.\d{3}\.b64", n))
    if not names or sum(files[n].get("size", 0) for n in names) > MAX_BYTES:
        raise ValueError("the gist has no scan or is too large")
    text = []
    for name in names:
        f = files[name]
        content = f.get("content")
        if f.get("truncated") or content is None:
            content = hub.raw(f["raw_url"]).decode("ascii")
        text.append(content.strip())
    try:
        return base64.b64decode("".join(text), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("the gist is not valid base64") from exc


def safe(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9-]", "-", text) or "x"


def market(entry: dict) -> str:
    """The market space of a registry entry: "" for WoW Forever, "retail-eu" and so on for Retail."""
    return entry.get("market") or ""


def market_folder(shared: pathlib.Path, space: str) -> pathlib.Path:
    return shared / space if space else shared


def archive_name(scan: ffscan.RawScan, uploader: str, space: str = "") -> str:
    prefix = f"{space}_" if space else ""
    return f"{prefix}{safe(scan.realm)}_{safe(scan.faction)}_{scan.at}_{safe(uploader)}.ffr.gz"


def archived_market(name: str) -> str:
    """The market of an archive file name (archive_name): Retail's start with "retail-<region>_"."""
    m = re.match(r"(retail-[a-z]{2})_", name)
    return m.group(1) if m else ""


def client_market(fields: dict) -> str:
    """The market the issue's client line names (ffscan.market_of); ValueError for another game."""
    space = ffscan.market_of(fields.get("client") or "")
    if space is None:
        product = (fields.get("client") or "").split(" ")[0]
        if product == RETAIL:
            raise ValueError("the Retail scan does not name its region (update Forever Flip Sync)")
        raise ValueError(f"the scan comes from another game ({product}), not WoW Forever or Retail")
    return space


def market_problem(scan: ffscan.RawScan, fields: dict, entries: list[dict], space: str = "") -> str | None:
    """Why the scan cannot be filed under its market, or None. The market is the auction house
    "<realm>-<faction>" of WoW Forever, or "<realm>-Server" of a Retail region (`space`); the issue,
    the file's header and the summary file must agree."""
    houses = ("Server",) if space else ("Alliance", "Horde", "Neutral")
    if scan.faction not in houses or not scan.realm.strip() \
            or scan.scope != f"{scan.realm}-{scan.faction}":
        return "the auction house in the scan does not match its realm and faction (wrong market id)"
    if fields.get("scope") is not None and fields["scope"] != scan.scope:
        return "the issue names another auction house than the scan (wrong market id)"
    if fields.get("time") is not None and fields["time"] != str(scan.at):
        return "the issue names another time than the scan"
    other = next((e["scope"] for e in entries if market(e) == space and e["scope"] != scan.scope
                  and scope_file(e["scope"]) == scope_file(scan.scope)), None)
    if other:
        return f"the auction house name collides with {other!r}"
    return None


def limits(entries: list[dict], uploader: str, scan: ffscan.RawScan, digest: str, now: float,
           space: str = "") -> str | None:
    mine = [e for e in entries if e["uploader"].lower() == uploader.lower()]
    house = [e for e in entries if market(e) == space and e["scope"] == scan.scope]
    if any(e["sha256"] == digest for e in entries):
        return "this scan was uploaded already"
    if any(e["at"] == scan.at and e.get("seal") == scan.seal for e in house):
        return "this scan was uploaded already (the same scan counts once)"
    if sum(1 for e in mine if now - e["received"] < 86400) >= MAX_PER_DAY:
        return f"more than {MAX_PER_DAY} uploads in 24 hours"
    if any(e in house and abs(e["at"] - scan.at) < MIN_GAP for e in mine):
        return "another scan of this auction house was uploaded less than 10 minutes apart"
    return None


def unpack(packed: bytes) -> bytes:
    """The uploaded gzip, read no further than MAX_UNPACKED: a small upload can unpack into gigabytes,
    and running out of memory would leave the issue open for every later run."""
    with gzip.GzipFile(fileobj=io.BytesIO(packed)) as stream:
        data = stream.read(MAX_UNPACKED + 1)
    if len(data) > MAX_UNPACKED:
        raise ValueError("the scan unpacks to more than is accepted")
    return data


def accept_upload(hub: Hub, issue: dict, entries: list[dict], uploaders: dict, now: float) -> tuple[dict, ffscan.RawScan]:
    """Checks one upload issue and archives the scan; raises ValueError with the reason to refuse."""
    author = issue["user"]["login"]
    if author.lower() in uploaders["banned"]:
        raise ValueError("uploads of this account are not accepted")
    trusted = author.lower() in uploaders["trusted"]
    if not trusted and now - hub.account_created(author) < MIN_ACCOUNT_AGE:
        raise ValueError("GitHub accounts younger than 7 days cannot upload yet")
    fields = parse_issue(issue.get("body") or "")
    packed = read_gist(hub, fields["gist"], author)
    digest = hashlib.sha256(packed).hexdigest()
    if digest != fields["sha256"]:
        raise ValueError("the gist does not match the SHA-256 in the issue (it was changed)")
    try:
        scan = ffscan.decode_raw(unpack(packed).decode("utf-8"))
    except (OSError, EOFError, UnicodeDecodeError, zlib.error) as exc:
        raise ValueError("the file is not a gzip-compressed scan") from exc
    space = client_market(fields)
    why = (ffscan.check(scan, now) or market_problem(scan, fields, entries, space)
           or limits(entries, author, scan, digest, now, space))
    if why:
        raise ValueError(why)
    entry = archive_scan(hub, scan, packed, digest, author, now, "trusted" if trusted else "pending", space)
    entry["issue"] = issue["number"]
    if fields.get("client"):
        entry["client"] = fields["client"][:40]
    return entry, scan


def archive_scan(hub, scan: ffscan.RawScan, packed: bytes, digest: str, uploader: str, now: float,
                 status: str, space: str = "") -> dict:
    day = time.strftime("%Y-%m-%d", time.gmtime(scan.at))
    tag = f"raw-{day}"
    name = archive_name(scan, uploader, space)
    archive = hub.release(tag, f"Full auction house scans of {day} (UTC), unchanged, one file per scan.")
    hub.upload(archive, name, packed)
    entry = {
        "name": name, "archive": tag, "scope": scan.scope, "at": scan.at, "uploader": uploader,
        "auctions": len(scan.rows), "seal": scan.seal, "sha256": digest, "addon": scan.addon,
        "issue": None, "received": int(now), "status": status, "peers": [], "compared": [], "items": 0,
    }
    if space:
        entry["market"] = space
    return entry



# Confirmation

# What reading an archived scan can raise: the file gone or unreadable, GitHub not answering.
LOAD_ERRORS = (*HUB_ERRORS, EOFError, ValueError, KeyError, zlib.error)


def lots(scan: ffscan.RawScan) -> Counter:
    return Counter((r.item, r.count, r.buyout, r.name) for r in scan.rows if r is not None and r.buyout > 0)


def overlap(a: Counter, b: Counter) -> float:
    smaller = min(sum(a.values()), sum(b.values()))
    return sum((a & b).values()) / smaller if smaller else 0.0


def agreeing_items(scan: ffscan.RawScan, peer: ffscan.RawScan) -> set[str]:
    """Items of `scan` the peer scan backs: their usual prices agree, or the cheap lots that set the
    usual price are listed in the peer scan too."""
    mine, theirs = ffscan.summarize(scan), ffscan.summarize(peer)
    peer_lots = lots(peer)
    by_key: dict[str, list] = {}
    for r in scan.rows:
        if r is not None and not r.own and r.buyout > 0 and r.count > 0 and r.key():
            by_key.setdefault(r.key(), []).append(r)
    agree = set()
    for key, (usual, _, _) in mine.items():
        other = theirs.get(key)
        if other and abs(usual - other[0]) <= PRICE_AGREES * other[0]:
            agree.add(key)
            continue
        cheap = [r for r in by_key.get(key, []) if r.buyout / r.count <= usual * 1.02]
        units = sum(r.count for r in cheap)
        seen = Counter()
        backed = 0
        for r in cheap:
            lot = (r.item, r.count, r.buyout, r.name)
            seen[lot] += 1
            if seen[lot] <= peer_lots[lot]:
                backed += r.count
        if units and backed >= units / 2:
            agree.add(key)
    return agree


def read_summaries(path: pathlib.Path) -> list[tuple[int, dict]]:
    """The published summaries of an auction house: [(time, {key: (usual, cheapest, units)})]."""
    out = []
    if not path.exists():
        return out
    unesc = lambda t: re.sub(r"%([0-9A-Fa-f]{2})", lambda m: chr(int(m.group(1), 16)), t)
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.split("|", 3)
        if len(parts) != 4 or not parts[0].startswith("FF"):
            continue
        items = {}
        for record in parts[3].split(";"):
            fields = record.split(",")
            if len(fields) == 4:
                try:
                    items[unesc(fields[0])] = tuple(int(f, 36) for f in fields[1:])
                except ValueError:
                    continue
        out.append((int(parts[2], 36), items))
    return out


def community_history(shared: pathlib.Path, scope: str, at: int) -> dict[str, float]:
    """Median usual price of each item in the summaries of the 3 days before `at` (not the same scan)."""
    prices: dict[str, list[int]] = {}
    for when, items in read_summaries(shared / scope_file(scope)):
        if at - HISTORY_DAYS * 86400 <= when <= at + PEER_WINDOW and abs(when - at) >= 120:
            for key, (usual, _, _) in items.items():
                if usual > 0:
                    prices.setdefault(key, []).append(usual)
    out = {}
    for key, values in prices.items():
        values.sort()
        n = len(values)
        out[key] = values[n // 2] if n % 2 else (values[n // 2 - 1] + values[n // 2]) / 2
    return out


def out_of_line(items: dict, history: dict[str, float], ratio: float = HISTORY_RATIO) -> tuple[int, set[str]]:
    """Items compared with the history and those whose usual price is more than `ratio` times off."""
    compared, off = 0, set()
    for key, (usual, _, _) in items.items():
        past = history.get(key)
        if past:
            compared += 1
            if usual > past * ratio or usual * ratio < past:
                off.add(key)
    return compared, off


def add_summary(shared: pathlib.Path, scope: str, at: int, items: dict) -> bool:
    """Adds a scan's summary to its auction house file; False for a scan already there."""
    path = shared / scope_file(scope)
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    entries = []
    for line in lines:
        m = re.match(r"^FF1\|[^|]+\|(\w+)\|", line)
        if m:
            entries.append((int(m.group(1), 36), line))
    if any(abs(t - at) < 120 for t, _ in entries):
        return False  # the same server scan, read by another player
    if len(entries) >= KEEP and at < min(t for t, _ in entries):
        return False  # archived, but outside the published window: keep published_at unchanged
    entries.append((at, ffscan.encode_summary(scope, at, items)))
    entries.sort(key=lambda e: e[0], reverse=True)
    path.parent.mkdir(parents=True, exist_ok=True)  # a Retail region's folder, on its first scan
    path.write_text("\n".join(text for _, text in entries[:KEEP]) + "\n", encoding="utf-8")
    return True


def publish(shared: pathlib.Path, entry: dict, scan: ffscan.RawScan, keys: set[str] | None) -> bool:
    """Adds the scan's summary (only `keys` when given); True when the summary file changed."""
    items = ffscan.summarize(scan)
    if keys is not None:
        items = {k: v for k, v in items.items() if k in keys}
    entry["items"] = len(items)
    return bool(items) and add_summary(market_folder(shared, market(entry)), scan.scope, scan.at, items)


def publish_trusted(shared: pathlib.Path, entry: dict, scan: ffscan.RawScan) -> bool:
    """Publishes a trusted uploader's whole scan, or disputes it when its prices make no sense."""
    history = community_history(market_folder(shared, market(entry)), scan.scope, scan.at)
    compared, off = out_of_line(ffscan.summarize(scan), history, TRUSTED_RATIO)
    if compared >= HISTORY_MIN_ITEMS and len(off) > TRUSTED_MAX_OFF * compared:
        entry["history"] = {"compared": compared, "off": len(off)}
        entry["status"] = "disputed"
        return False
    return publish(shared, entry, scan, None)


def vouched(entry: dict, entries: list[dict]) -> bool:
    """Whether the uploader or one who confirms the scan is trusted or has been here for KNOWN_AFTER."""
    names = set(entry["peers"])
    group = [entry, *(e for e in entries if e["name"] in names)]
    if any(e["status"] == "trusted" for e in group):
        return True
    since = entry["received"] - KNOWN_AFTER
    people = {e["uploader"].lower() for e in group}
    return any(e["received"] <= since and e["uploader"].lower() in people and e["status"] != "disputed"
               for e in entries)


def confirm_pending(entries: list[dict], load, shared: pathlib.Path, now: float,
                    published: dict | None = None) -> list[str]:
    """Compares waiting scans with the new scans of other uploaders. `load(entry)` returns a scan."""
    report = []
    for entry in entries:
        if entry["status"] != "pending":
            continue
        peers = [e for e in entries
                 if e is not entry and market(e) == market(entry) and e["scope"] == entry["scope"]
                 and e["status"] != "refused"
                 and e["uploader"].lower() != entry["uploader"].lower()
                 and (e.get("seal") is None or e.get("seal") != entry.get("seal"))
                 and abs(e["at"] - entry["at"]) <= PEER_WINDOW and e["name"] not in entry["compared"]]
        keys: set[str] = set()
        scan = None
        # A scan whose archive cannot be read now (deleted, never stored, GitHub down) is left for a
        # later run: one missing file raised out of every run, which then saved nothing at all.
        if peers:
            try:
                scan = load(entry)
            except LOAD_ERRORS as exc:
                report.append(f"cannot read {entry['name']} now: {exc}")
                peers = []
        for peer in peers:
            try:
                other = load(peer)
            except LOAD_ERRORS as exc:
                report.append(f"cannot read {peer['name']} now: {exc}")
                continue  # not marked compared: tried again at the next run
            entry["compared"].append(peer["name"])
            if overlap(lots(scan), lots(other)) >= MIN_OVERLAP:
                entry["peers"].append(peer["name"])
                keys |= agreeing_items(scan, other)
        agreed = bool(entry["peers"]) and vouched(entry, entries)
        if agreed and scan is None:
            try:
                scan = load(entry)
            except LOAD_ERRORS as exc:
                report.append(f"cannot read {entry['name']} now: {exc}")
                continue
        if agreed:
            history = community_history(market_folder(shared, market(entry)), entry["scope"], entry["at"])
            compared, off = out_of_line(ffscan.summarize(scan), history)
            entry["history"] = {"compared": compared, "off": len(off)}
            if compared >= HISTORY_MIN_ITEMS and len(off) > HISTORY_MAX_OFF * compared:
                entry["status"] = "disputed"
                report.append(f"disputed {entry['name']}: {len(off)} of {compared} prices far from the community's")
                continue
            keys -= off
            entry["status"] = "confirmed"
            if publish(shared, entry, scan, keys) and published is not None:
                published[(market(entry), entry["scope"])] = int(now)
            report.append(f"confirmed {entry['name']} by {', '.join(entry['peers'])}: {entry['items']} items")
        elif now - entry["received"] > WAIT:
            entry["status"] = "unconfirmed"
            report.append(f"unconfirmed {entry['name']}")
    return report


def write_index(shared: pathlib.Path) -> None:
    index = {}
    for path in sorted(shared.glob("*.txt")):
        lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.startswith("FF1|")]
        if lines:
            scope = re.sub(r"%([0-9A-Fa-f]{2})", lambda m: chr(int(m.group(1), 16)), lines[0].split("|")[1])
            latest = max(int(line.split("|")[2], 36) for line in lines)
            index[scope] = {"file": path.name, "scans": len(lines), "latest": latest}
    (shared / "index.json").write_text(json.dumps(index, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def reconcile_archive(hub, entries: list[dict], uploaders: dict, shared: pathlib.Path, now: float,
                      loaded: dict, published: dict) -> list[str]:
    """Registers archived scans that have no registry line. A run archived them and closed their
    issues, then failed to push the registry (its checkout was older than main): the scans were in
    the archive and nowhere else. Only this workflow writes the archive, so the file names (house,
    time, uploader) are the ones it gave; the scan is checked again all the same."""
    if not hasattr(hub, "raw_releases"):
        return []
    known = {(e["archive"], e["name"]) for e in entries}
    report = []
    for release in hub.raw_releases(now - FRESH - 86400):
        tag = release["tag_name"]
        for asset in hub.assets(release):
            name = asset["name"]
            m = re.fullmatch(r".+_\d+_([A-Za-z0-9-]+)\.ffr\.gz", name)
            if (tag, name) in known or not m:
                continue
            uploader = m.group(1)
            if uploader.lower() in uploaders["banned"]:
                continue
            # One file GitHub does not hand out (an upload that broke off) must not stop the run:
            # it is looked at again on every run while its release is recent.
            try:
                packed = hub.asset_bytes(asset)
                scan = ffscan.decode_raw(gzip.decompress(packed).decode("utf-8"))
            except LOAD_ERRORS as exc:
                report.append(f"archive {tag}/{name} unreadable: {exc}")
                continue
            digest = hashlib.sha256(packed).hexdigest()
            # It was accepted when it arrived: only its age is not held against it now.
            space = archived_market(name)
            why = (ffscan.check(scan, scan.at + 60) or market_problem(scan, {}, entries, space)
                   or (None if archive_name(scan, uploader, space) == name else "its name does not match the scan"))
            if not why and any(e["sha256"] == digest or (market(e) == space and e["scope"] == scan.scope
                                                          and e["at"] == scan.at
                                                          and e.get("seal") == scan.seal) for e in entries):
                why = "the same scan is registered already"
            if why:
                report.append(f"archive {tag}/{name} not registered: {why}")
                continue
            trusted = uploader.lower() in uploaders["trusted"]
            entry = {
                "name": name, "archive": tag, "scope": scan.scope, "at": scan.at, "uploader": uploader,
                "auctions": len(scan.rows), "seal": scan.seal, "sha256": digest, "addon": scan.addon,
                "issue": None, "received": int(now), "status": "trusted" if trusted else "pending",
                "peers": [], "compared": [], "items": 0, "recovered": True,
            }
            if space:
                entry["market"] = space
            entries.append(entry)
            known.add((tag, name))
            loaded[name] = scan
            if trusted and now - scan.at <= FRESH and publish_trusted(shared, entry, scan):
                published[(space, scan.scope)] = int(now)
            report.append(f"recovered {tag}/{name} from the archive ({entry['status']})")
    return report


def write_status(shared: pathlib.Path, entries: list[dict], now: float, published: dict,
                 product: str = PRODUCT) -> dict:
    """status.json of one market's folder (shared/ for Forever, shared/retail-eu/ ...; `entries` and
    `published` of that market only): per auction house what the data repository holds and publishes, so the
    helper and the addon can tell an upload, a publication and a download apart, and say why there
    is no community price when there is none."""
    path = shared / "status.json"
    try:
        previous = json.loads(path.read_text(encoding="utf-8"))
        before = previous.get("markets", {})
    except (OSError, ValueError, AttributeError):
        previous, before = None, {}
    summaries = {}
    for text_path in sorted(shared.glob("*.txt")):
        lines = [line for line in text_path.read_text(encoding="utf-8").splitlines() if line.startswith("FF1|")]
        if lines:
            scope = re.sub(r"%([0-9A-Fa-f]{2})", lambda m: chr(int(m.group(1), 16)), lines[0].split("|")[1])
            summaries[scope] = (text_path.name, sorted(int(line.split("|")[2], 36) for line in lines))
    markets = {}
    for scope in sorted({e["scope"] for e in entries} | set(summaries)):
        mine = [e for e in entries if e["scope"] == scope]
        counts = Counter(e["status"] for e in mine)
        file, times = summaries.get(scope, (scope_file(scope), []))
        recent = [t for t in times if now - t <= FRESH]
        if not times:
            waiting = counts.get("pending", 0)
            reason = "no scan is published yet" + (
                f"; {waiting} wait for another player's scan to confirm them" if waiting else "")
        elif not recent:
            reason = "the newest published scan is more than 7 days old"
        elif len(recent) < MIN_OBSERVATIONS:
            reason = f"only {len(recent)} published scan in the last 7 days, {MIN_OBSERVATIONS} needed"
        else:
            reason = None
        published_at = published.get(scope) or (before.get(scope) or {}).get("published_at")
        if published_at is None and times:
            published_at = max((e["received"] for e in mine if e["at"] in times), default=None)
        markets[scope] = {
            "file": file,
            "product": product,
            "latest_scan": max((e["at"] for e in mine if e["status"] != "refused"), default=None),
            "latest_published": times[-1] if times else None,
            "published_at": published_at,
            "published": len(times),
            "recent": len(recent),
            "registered": len(mine),
            "statuses": dict(sorted(counts.items())),
            "uploaders": len({e["uploader"].lower() for e in mine if e["status"] in ("trusted", "confirmed")}),
            "reliable": reason is None,
            "reason": reason,
        }
    # Nothing changed: no commit every half hour just for the time, but checked_at is renewed every
    # CHECKED_EVERY, so readers never take a quiet house for one nobody has looked at for days.
    if (previous and previous.get("format") == STATUS_FORMAT and before == markets
            and isinstance(previous.get("checked_at"), (int, float))
            and 0 <= now - previous["checked_at"] < CHECKED_EVERY):
        return previous
    status = {"format": STATUS_FORMAT, "checked_at": int(now), "min_observations": MIN_OBSERVATIONS,
              "markets": markets}
    path.write_text(json.dumps(status, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return status


STATUS_TEXT = {
    "trusted": "It is published in the community prices now.",
    "confirmed": "Another player's scan confirmed it: it is published in the community prices now.",
    "pending": "It is published as soon as a scan of another player, taken within 3 hours, confirms it "
               "(within 24 hours). One of the two has to have sent a first scan at least 3 days ago.",
    "disputed": "It was refused for the community prices: too many of its prices are far from the community's.",
    "unconfirmed": "It was refused for the community prices: no other player's scan confirmed it within 24 hours.",
}
# A trusted scan whose summary was not added: the same server scan is published already, or it is
# older than the summaries kept.
NOT_ADDED = "It is archived; the same scan is in the community prices already."


def who_is(login: str) -> str:
    """The number an uploader's farm data is kept under: enough to tell two players apart."""
    return hashlib.sha256(f"farm:{login.lower()}".encode()).hexdigest()[:12]


def accept_farm(hub, issue: dict, uploads: list[dict], uploaders: dict, now: float) -> dict:
    """Checks one issue with farm data; raises ValueError with the reason to refuse."""
    author = issue["user"]["login"]
    who = who_is(author)
    if author.lower() in uploaders["banned"]:
        raise ValueError("uploads of this account are not accepted")
    if sum(1 for u in uploads if u["who"] == who and now - u["received"] < 86400) >= MAX_PER_DAY:
        raise ValueError(f"more than {MAX_PER_DAY} uploads in 24 hours")
    if author.lower() not in uploaders["trusted"] and now - hub.account_created(author) < MIN_ACCOUNT_AGE:
        raise ValueError("GitHub accounts younger than 7 days cannot upload yet")
    body = issue.get("body") or ""
    client = re.search(r"^client: *(.+?) *$", body, re.M)
    space = client_market({"client": client.group(1) if client else ""})
    return {"issue": issue["number"], "who": who, "received": int(now), "market": space,
            **farm_data.read_upload(body, now)}


def process_farm(hub, data: pathlib.Path, now: float, defer_completion: bool = False) -> list[str]:
    """Handles the open issues with farm data and writes the community files anew: a report grows old by itself."""
    if not hasattr(hub, "farm_issues"):
        return []
    uploads, uploaders, report, accepted = farm_data.load(data), load_uploaders(data), [], []
    issues = hub.farm_issues()
    if not uploads and not issues:
        return []
    # Places never grow old: what an account sent before it was banned has to go with it.
    banned = {who_is(login) for login in uploaders["banned"]}
    uploads = [u for u in uploads if u["who"] not in banned]
    known = {u["issue"] for u in uploads}
    for issue in issues:
        number = issue["number"]
        if number not in known:
            try:
                uploads.append(accept_farm(hub, issue, uploads, uploaders, now))
            except HUB_ERRORS as exc:  # tried again at the next run
                report.append(f"#{number} postponed: {exc}")
                continue
            except ValueError as exc:
                report.append(f"refused #{number}: {exc}")
                try:
                    hub.comment(number, f"The farm data was refused: {exc}.")
                    hub.close(number, completed=False)
                except HUB_ERRORS as error:
                    report.append(f"#{number} refusal pending: {error}")
                continue
            report.append(f"farm data of #{number} added")
        accepted.append(number)
    uploads = farm_data.prune(uploads, now)
    farm_data.save(data, uploads)
    farm_data.write(data / "shared", uploads)
    if not defer_completion:
        report += acknowledge_farm(hub, accepted)
    return report


def acknowledge_farm(hub, numbers) -> list[str]:
    report = []
    for number in numbers:
        try:
            hub.comment(number, "Added to the community's farm data. One report is shown in the game, a second one of "
                                "another player makes it count.")
            hub.close(number, completed=True)
        except HUB_ERRORS as exc:
            report.append(f"#{number} completion pending: {exc}")
    return report


def process(hub, data: pathlib.Path, now: float, defer_completion: bool = False) -> list[str]:
    """Handles the open upload issues and the waiting scans; returns a report."""
    shared = data / "shared"
    shared.mkdir(parents=True, exist_ok=True)
    entries, uploaders = load_registry(data), load_uploaders(data)
    loaded: dict[str, ffscan.RawScan] = {}
    report = []
    accepted = []
    published: dict[tuple[str, str], int] = {}  # (market, scope)
    registered = {entry["issue"]: entry for entry in entries if entry.get("issue") is not None}

    def load(entry):
        if entry["name"] not in loaded:
            packed = hub.download_archived(entry["archive"], entry["name"])
            loaded[entry["name"]] = ffscan.decode_raw(gzip.decompress(packed).decode("utf-8"))
        return loaded[entry["name"]]

    def refuse(number, reason):
        report.append(f"refused #{number}: {reason}")
        try:
            hub.comment(number, f"The scan was refused: {reason}.")
            hub.close(number, completed=False)
        except HUB_ERRORS as exc:  # the issue is still open, so the next run refuses it again
            report.append(f"#{number} refusal pending: {exc}")

    per_author: Counter = Counter()
    for issue in hub.scan_issues():
        number = issue["number"]
        if number in registered:
            # A previous run saved this scan but failed while acknowledging its issue.
            accepted.append(registered[number])
            continue
        # Refused uploads are never registered, so MAX_PER_DAY did not count them: one account's
        # junk issues spent the gist reads every upload needs. Past the limit within one run, an
        # account's further issues are refused before any request is made for them.
        author = str((issue.get("user") or {}).get("login") or "").lower()
        per_author[author] += 1
        if per_author[author] > MAX_PER_DAY:
            refuse(number, f"more than {MAX_PER_DAY} upload issues at once")
            continue
        try:
            entry, scan = accept_upload(hub, issue, entries, uploaders, now)
        except HUB_ERRORS as exc:  # before ValueError: a cut-off JSON answer is one too
            opened = calendar.timegm(time.strptime(issue["created_at"], "%Y-%m-%dT%H:%M:%SZ"))
            if now - opened < WAIT:
                report.append(f"#{number} postponed: {exc}")
            else:
                refuse(number, "GitHub could not be read for 24 hours")
            continue
        except ValueError as exc:
            refuse(number, str(exc))
            continue
        entries.append(entry)
        loaded[entry["name"]] = scan
        if entry["status"] == "trusted":
            if publish_trusted(shared, entry, scan):
                published[(market(entry), entry["scope"])] = int(now)
            elif entry["status"] == "trusted":
                entry["not_added"] = True
        report.append(f"archived #{number} as {entry['archive']}/{entry['name']} ({entry['status']})")
        accepted.append(entry)

    try:
        report += reconcile_archive(hub, entries, uploaders, shared, now, loaded, published)
    except HUB_ERRORS as exc:  # the scans accepted above are still saved
        report.append(f"archive not compared with the registry now: {exc}")
    report += confirm_pending(entries, load, shared, now, published)
    save_registry(data, entries)
    spaces = {""} | {market(e) for e in entries} | {p.name for p in shared.glob("retail-*") if p.is_dir()}
    for space in sorted(spaces):
        folder = market_folder(shared, space)
        folder.mkdir(parents=True, exist_ok=True)
        write_index(folder)
        write_status(folder, [e for e in entries if market(e) == space], now,
                     {scope: at for (where, scope), at in published.items() if where == space},
                     RETAIL if space else PRODUCT)
    try:
        report += process_farm(hub, data, now, defer_completion)
    except HUB_ERRORS as exc:  # the scans are saved all the same
        report.append(f"farm data not read now: {exc}")
    # Workflows defer completion until the generated files have been pushed.
    if not defer_completion:
        report += acknowledge_entries(hub, accepted)
    report.append(f"done: {len(entries)} scans in the registry")
    return report


def acknowledge_entries(hub, entries: list[dict]) -> list[str]:
    """Acknowledge registered scans; failed notifications remain retryable."""
    report = []
    for entry in entries:
        number = entry["issue"]
        status = NOT_ADDED if entry.get("not_added") else STATUS_TEXT.get(
            entry["status"], f"Current status: {entry['status']}.")
        try:
            hub.comment(number, f"Archived unchanged as `{entry['name']}` in "
                                f"[{entry['archive']}](https://github.com/{hub.repo}/releases/tag/{entry['archive']}): "
                                f"{entry['auctions']} auctions. {status}")
            hub.close(number, completed=True)
        except HUB_ERRORS as exc:
            report.append(f"#{number} completion pending: {exc}")
    return report


def complete_registered(hub, data: pathlib.Path) -> list[str]:
    """Complete only open issues already present in the persisted registry."""
    registered = {entry["issue"]: entry for entry in load_registry(data) if entry.get("issue") is not None}
    entries = [registered[issue["number"]] for issue in hub.scan_issues() if issue["number"] in registered]
    report = acknowledge_entries(hub, entries)
    farm = {u["issue"] for u in farm_data.load(data)}
    if farm:
        report += acknowledge_farm(hub, [i["number"] for i in hub.farm_issues() if i["number"] in farm])
    return report


def data_folder(typed: str) -> pathlib.Path:
    """The checkout named on the command line, when it is inside the folder the command was started in."""
    here = os.path.join(os.path.realpath(os.curdir), "")
    folder = os.path.realpath(typed)
    if not folder.startswith(here):
        raise SystemExit(f"{folder} is not inside {here}. Start the command in a folder above it.")
    return pathlib.Path(folder)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", required=True, help="checkout of the data repository")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--defer-completion", action="store_true",
                      help="keep accepted issues open until registry and summaries are committed and pushed")
    mode.add_argument("--complete-only", action="store_true",
                      help="acknowledge registered open issues without processing uploads or changing data")
    parser.add_argument("--dry-run", action="store_true",
                        help="change nothing on GitHub (no archive, comment or closing); write only into --data")
    args = parser.parse_args()
    data = data_folder(args.data)
    hub = (DryHub if args.dry_run else Hub)(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
    if args.complete_only:
        report = [] if args.dry_run else complete_registered(hub, data)
    else:
        report = process(hub, data, time.time(), defer_completion=args.defer_completion or args.dry_run)
    for line in report:
        print(line)
    for line in getattr(hub, "skipped", []):
        print(f"dry run, skipped: {line}")


if __name__ == "__main__":
    main()
