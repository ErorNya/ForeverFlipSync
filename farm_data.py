"""Farm data players share: what merchants have left, the minutes farmed in a zone and new places of ore and herbs.

The addon keeps what may be shared in ForeverFlipData.farm.out (FarmShare.lua). Sync sends it as the text of an
issue "Farm upload: ..." once the player agreed; `aggregate.py` keeps the accepted ones in `registry/farm.jsonl`
and writes `shared/farm.txt` (`shared/retail-eu/farm.txt`), which every Sync puts into the ForeverFlip_Shared addon.

The lines of an upload, numbers in base 10 unless said otherwise:

    S|<auction house>|<merchant>|<hour since 1970>|<item>.<left>:<item>.<left>   (item and left in base 36)
    H|<UTC week>|<map>|<hour of the day, UTC>:<minutes> ...
    P|<map>|<item>|<x>,<y> <x>,<y> ...                                           (0 to 8099 across the map)

    R|<UTC week>|<map>|<target>|<runs>|<seconds>|<stops>|<found>|<item>:<quantity> ...     (or - for none)

Published R lines carry game, oldest week, map, target, contributors, hits per thousand, seconds per stop and
median tenths of a unit per hour by item. Only completed weeks go out. Older readers ignore this optional line.
The published file is FFM1 (FarmShare.load): S and P lines carry how many players said so, H lines hold the sums of
the 24 hours of a UTC day, because one file serves players of every time zone."""

from __future__ import annotations

import hashlib
import json
import pathlib
import re
import time
from statistics import median

import ffscan

TITLE = "Farm upload:"
FORMAT = "FFM1"
FULL = 8099  # the largest number of a spot
SHELVES, ITEMS, ZONES, PLACES = 60, 20, 80, 600  # of one upload
LETTERS = 60_000  # of the lines of one upload: GitHub takes 65,536 in an issue
SPOTS = 100  # in one line, so that many places can be divided between uploads
WAITING = 2000  # lines kept for the next uploads
KEEP_STOCK = 48  # hours
KEEP_WEEKS = 8
WEEK = 7 * 86400
MIN_REPORTS = 3
TARGET = r"(?:ore|herb|both|cloth|[1-9][0-9]{0,6})"
KEEP_LINE = 8 * 86400  # an upload with nothing left in it is remembered so long, for the limits
WEEK_MINUTES = 7 * 60  # one hour of the day in one week
JOIN = 0.015  # shares of a map: reports this near to each other are one place
MOST_PLACES = 40_000  # in the published file
HOUSE = re.compile(r"[^|\r\n\"\\`@]{1,60}-(?:Alliance|Horde|Neutral|Server)")

DIGITS = [chr(c) for c in range(35, 127) if c not in (92, 124)]  # FarmRoute.lua: 90 of them
VALUE = {c: n for n, c in enumerate(DIGITS)}


def _spot(text: str) -> tuple[int, int] | None:
    values = [VALUE.get(c) for c in text]
    if len(values) != 4 or None in values:
        return None
    return values[0] * 90 + values[1], values[2] * 90 + values[3]


def _text(spot: tuple[int, int]) -> str:
    return "".join(DIGITS[n // 90] + DIGITS[n % 90] for n in spot)


def this_week(now: float) -> int:
    """The addon's number of the week: days of the player's own calendar since 1970, by sevens."""
    return int((now + (time.localtime(now).tm_gmtoff or 0)) // 86400 // 7)


# What Sync sends

def collect(texts, sent: dict, now: float, *, rates=False) -> tuple[list[str], dict]:
    """What is new in the accounts' saved files as lines for the next uploads (batch), and what `sent` is after it.
    A shelf goes once; the sums and places of a week once it is over."""
    shelves, hours, places, samples = {}, {}, {}, {}
    week, utc, hour = this_week(now), int(now // WEEK), int(now // 3600)
    done = {mark: at for mark, at in (sent.get("shelves") or {}).items() if hour - at <= KEEP_STOCK}
    weeks = list(sent.get("weeks") or [])
    for account, text in texts:
        farm = ffscan.saved_section(text, "farm", omit=("loot", "sessions", "places", "rates", "flights"))
        out = farm.get("out")
        if not isinstance(out, dict):
            continue
        for line in _values(out.get("stock")):
            m = re.fullmatch(rf"({HOUSE.pattern})\|(\d{{1,9}})\|(\d{{1,7}})\|([0-9a-z.:]{{3,250}})", str(line))
            if not m or not 0 <= hour - int(m[3]) <= KEEP_STOCK:
                continue
            mark = hashlib.sha256(m[0].encode()).hexdigest()[:16]
            if mark not in done:
                done[mark] = int(m[3])
                shelves[m[1], m[2]] = max(shelves.get((m[1], m[2]), (0, "")), (int(m[3]), m[4]))
        if rates is True:
            for n, value in _weeks(out.get("yields")):
                mark = f"{account}:yields:{n}"
                if utc - KEEP_WEEKS <= n < utc and mark not in weeks:
                    weeks.append(mark)
                    _totals(samples, n, value)
        for name, target, this in (("hours", hours, utc), ("fresh", places, week)):
            for n, value in _weeks(out.get(name)):
                mark = f"{account}:{name}:{n}"
                if this - KEEP_WEEKS <= n < this and mark not in weeks:
                    weeks.append(mark)
                    (_hours if name == "hours" else _places)(target, n, value)
    lines = [f"S|{house}|{npc}|{at}|{items}" for (house, npc), (at, items) in sorted(shelves.items())]
    lines += [f"H|{n}|{area}|" + " ".join(f"{h}:{m}" for h, m in sorted(spent.items()))
              for (n, area), spent in sorted(hours.items())]
    for (area, item), spots in sorted(places.items()):
        spots = [f"{x},{y}" for x, y in sorted(spots)]
        lines += [f"P|{area}|{item}|" + " ".join(spots[i:i + SPOTS]) for i in range(0, len(spots), SPOTS)]
    for (n, area, what), (runs, secs, stops, hits, items) in sorted(samples.items(), reverse=True):
        line = f"{n}|{area}|{what}|{runs}|{secs}|{stops}|{hits}|{_quantities(items)}"
        try:
            _read_sample(line, utc)
        except ValueError:
            continue
        lines.append("R|" + line)
    return lines, {"shelves": done, "weeks": weeks[-100:]}


def batch(waiting: list[str], now: float, *, rates=False) -> tuple[list[str], list[str]]:
    """What of the waiting lines goes into one upload and what stays for the next one. Out go lines that say
    nothing any more: a shelf seen again since, weeks and stock too old, and yields once their switch is off."""
    newest = {}
    for line in waiting:
        if line.startswith("S|") and line.count("|") == 4:
            _, house, npc, at, _ = line.split("|")
            if int(at) >= newest.get((house, npc), (0, ""))[0]:
                newest[house, npc] = (int(at), line)
    shelves = {line for _, line in newest.values()}
    room = {"S": SHELVES, "H": ZONES, "P": PLACES, "R": ZONES}
    taken, left, goals, letters = [], [], [], 0
    for line in dict.fromkeys(waiting):
        kind = line[:1]
        if kind == "S" and line not in shelves or kind == "R" and not rates:
            continue
        try:
            read_upload(line, now)  # one line the repository refuses would take the others with it
        except ValueError:
            continue
        size = line.count(",") if kind == "P" else 1
        goal = line.split("|")[1:4] if kind == "R" else None
        if size > room[kind] or letters + len(line) >= LETTERS or goal in goals:
            left.append(line)
            continue
        room[kind] -= size
        letters += len(line) + 1
        if goal:
            goals.append(goal)
        taken.append(line)
    return taken, left[-WAITING:]


def _values(value) -> list:
    return list(value.values()) if isinstance(value, dict) else value if isinstance(value, list) else []


def _weeks(value):
    if isinstance(value, dict):
        yield from ((n, v) for n, v in value.items() if isinstance(n, int))


def _hours(target: dict, week: int, value) -> None:
    for key, secs in value.items() if isinstance(value, dict) else ():
        m = re.fullmatch(r"(\d{1,6}):(\d{1,2})", str(key))
        minutes = round(secs / 60) if isinstance(secs, (int, float)) else 0
        if m and int(m[2]) < 24 and minutes > 0:
            spent = target.setdefault((week, int(m[1])), {})
            spent[int(m[2])] = min(WEEK_MINUTES, spent.get(int(m[2]), 0) + minutes)


def _places(target: dict, _week: int, value) -> None:
    for line in str(value).split("\n"):
        m = re.fullmatch(r"(\d{1,6}) (\S{4}) (\d{1,7})", line)
        spot = _spot(m[2]) if m else None
        if spot:
            target.setdefault((int(m[1]), int(m[3])), set()).add(spot)


def _quantities(items):
    return " ".join(f"{i}:{q}" for i, q in sorted(items.items()) if q) or "-"


def _read_sample(text, week):
    m = re.fullmatch(rf"([0-9]{{1,6}})\|([1-9][0-9]{{0,5}})\|({TARGET})\|([0-9]{{1,5}})\|([0-9]{{1,6}})"
                     r"\|([0-9]{1,6})\|([0-9]{1,6})\|(.{1,320})", text)
    if not m:
        raise ValueError
    n, area, runs, secs, stops, hits = (int(m[k]) for k in (1, 2, 4, 5, 6, 7))
    if not (n < week and 600 <= secs <= WEEK and 2 <= runs <= secs // 60
            and 0 <= hits <= stops <= secs):
        raise ValueError
    counts = {}
    if m[8] != "-":
        for pair in m[8].split(" "):
            parts = re.fullmatch(r"([1-9][0-9]{0,6}):([1-9][0-9]{0,6})", pair)
            if not parts or int(parts[1]) in counts or len(counts) >= ITEMS:
                raise ValueError
            counts[int(parts[1])] = int(parts[2])
    if sum(counts.values()) * 3600 > 10000 * secs:
        raise ValueError
    return [n, area, m[3], runs, secs, stops, hits, counts]


def _totals(samples, n, value):
    """Combine valid saved totals across local accounts. Never copy free text into an upload."""
    for key, entry in value.items() if isinstance(value, dict) else ():
        match = re.fullmatch(rf"([1-9][0-9]{{0,5}}):({TARGET})", str(key))
        if not match or not isinstance(entry, dict):
            continue
        fields = [entry.get(k) for k in ("runs", "secs", "stops", "found")]
        counts = entry.get("counts")
        if counts == []:  # an empty Lua table
            counts = {}
        if not isinstance(counts, dict) or len(counts) > ITEMS:
            continue
        if not all(type(v) is int and 0 <= v <= WEEK for v in fields):
            continue
        if not all(type(i) is int and type(q) is int and 0 < i < 10**7 and 0 < q < 10**7 for i, q in counts.items()):
            continue
        runs, secs, stops, hits = fields
        if not (1 <= runs <= secs // 60 and hits <= stops <= secs):
            continue
        total = samples.setdefault((n, int(match[1]), match[2]), [0, 0, 0, 0, {}])
        for k, v in enumerate(fields):
            total[k] += v
        for item, qty in counts.items():
            total[4][item] = total[4].get(item, 0) + qty


def describe(lines: list[str]) -> str:
    """"2 merchants, 3 new places, the week by zone and hour": for the log and the window."""
    shops = sum(line.startswith("S|") for line in lines)
    spots = sum(line.count(",") for line in lines if line.startswith("P|"))
    said = [f"{n} {one if n == 1 else many}" for n, one, many in
            ((shops, "merchant", "merchants"), (spots, "new place", "new places")) if n]
    if any(line.startswith("H|") for line in lines):
        said.append("the week by zone and hour")
    if any(line.startswith("R|") for line in lines):
        said.append("weekly yields")
    return ", ".join(said)


def issue_body(lines: list[str], client: str, version: str) -> str:
    return ("Farm data shared by Forever Flip Sync. It is checked, added to the community file and this issue is "
            "closed automatically.\n\n```\n" + f"client: {client}\nhelper: {version}\n" + "\n".join(lines) + "\n```\n")


# What the data repository accepts

def read_upload(body: str, now: float) -> dict:
    """{stock: [[house, npc, hour, {item: left}]], hours: [[week, map, {hour: minutes}]], places: [[map, item,
    [[x, y], ...]]]} of an issue; ValueError says what is wrong with it."""
    out = {"stock": [], "hours": [], "places": []}
    hour, week, spots = int(now // 3600), int(now // 86400 // 7), 0
    samples = set()
    for line in (body or "").replace("\r", "").split("\n"):
        kind, _, rest = line.partition("|")
        if kind not in ("S", "H", "P", "R") or not rest:
            continue
        fields = rest.split("|")
        try:
            if kind == "S":
                house, npc, at, items = fields
                at, shelf = int(at), {}
                for pair in items.split(":"):
                    item, left = pair.split(".")
                    if len(item) > 6 or len(left) > 3:
                        raise ValueError
                    shelf[int(item, 36)] = min(1000, int(left, 36))
                if not HOUSE.fullmatch(house) or not 0 < int(npc) < 10 ** 9 or len(shelf) > ITEMS:
                    raise ValueError
                if at > hour + 1:
                    raise ValueError("a merchant was seen in the future")
                if hour - at <= KEEP_STOCK:
                    out["stock"].append([house, int(npc), at, shelf])
            elif kind == "R":
                row = _read_sample(rest, week)
                key = tuple(row[:3])
                if key in samples or len(samples) >= ZONES:
                    raise ValueError
                samples.add(key)
                if week - row[0] <= KEEP_WEEKS:
                    out.setdefault("yields", []).append(row)
            elif kind == "H":
                n, area, spent = int(fields[0]), int(fields[1]), {}
                for pair in fields[2].split(" "):
                    h, minutes = (int(v) for v in pair.split(":"))
                    if not 0 <= h < 24 or not 0 < minutes <= WEEK_MINUTES:
                        raise ValueError
                    spent[h] = minutes
                if n > week:
                    raise ValueError("a week is not over")
                if week - n <= KEEP_WEEKS:
                    out["hours"].append([n, area, spent])
            else:
                area, item, found = int(fields[0]), int(fields[1]), []
                for pair in fields[2].split(" "):
                    x, y = (int(v) for v in pair.split(","))
                    if not (0 <= x <= FULL and 0 <= y <= FULL):
                        raise ValueError
                    found.append([x, y])
                spots += len(found)
                out["places"].append([area, item, found])
        except (ValueError, IndexError) as exc:
            said = str(exc)
            why = said if said.startswith("a ") else "a line cannot be read"
            raise ValueError(f"{why}: {line[:80]!r}") from exc
    if len(out["stock"]) > SHELVES or len(out["hours"]) > ZONES or spots > PLACES:
        raise ValueError("more farm data than one upload may hold")
    if not any(out.values()):
        raise ValueError("no farm data that is still of use")
    return out


def load(data: pathlib.Path) -> list[dict]:
    path = data / "registry" / "farm.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def prune(uploads: list[dict], now: float) -> list[dict]:
    """Drops what is too old to tell anything. Places stay."""
    hour, week = int(now // 3600), int(now // 86400 // 7)
    out = []
    for u in uploads:
        u["stock"] = [s for s in u.get("stock", []) if hour - s[2] <= KEEP_STOCK]
        u["hours"] = [h for h in u.get("hours", []) if week - h[0] <= KEEP_WEEKS]
        if "yields" in u:
            u["yields"] = [row for row in u["yields"] if 1 <= week - row[0] <= KEEP_WEEKS]
        if u["stock"] or u["hours"] or u.get("yields") or u.get("places") or now - u["received"] < KEEP_LINE:
            out.append(u)
    return out


def save(data: pathlib.Path, uploads: list[dict]) -> None:
    folder = data / "registry"
    folder.mkdir(parents=True, exist_ok=True)
    text = "".join(json.dumps(u, sort_keys=True, separators=(",", ":")) + "\n" for u in uploads)
    (folder / "farm.jsonl").write_text(text, encoding="utf-8")


def _medians(samples, space):
    """Each uploader has one vote, from their latest completed week. Include real zeroes."""
    game = "wow" if space else "wowf"
    for (area, what), people in sorted(samples.items()):
        if len(people) < MIN_REPORTS:
            continue
        rows = list(people.values())
        oldest = min(r[0] for r in rows)
        rates = [{int(i): q * 36000 / r[4] for i, q in r[7].items()} for r in rows]
        units = {i: round(median(rate.get(i, 0) for rate in rates)) for i in {i for rate in rates for i in rate}}
        # Counted after the median: what one uploader alone names cannot fill the line.
        units = dict(sorted(units.items(), key=lambda unit: (-unit[1], unit[0]))[:ITEMS])
        # A run without a loop measures yield but says nothing about empty stops.
        loops = [r for r in rows if r[5] >= 30]
        hits = pace = 0
        if len(loops) >= MIN_REPORTS:
            hits = round(median(r[6] * 1000 / r[5] for r in loops))
            pace = round(median(r[4] / r[5] for r in loops))
        yield f"R|{game}|{oldest}|{area}|{what}|{len(rows)}|{hits}|{pace}|{_quantities(units)}"


def published(uploads: list[dict], space: str) -> str:
    """The file of one market. Places are the same in every region of a game, so Retail's regions share them; stock
    and the usual hours are the region's own."""
    lines = [FORMAT]
    samples = {}
    newest: dict[tuple, dict] = {}  # (house, npc, item): {who: (hour, left)}
    spent: dict[int, dict] = {}  # map: {who: {(week, hour of the day): minutes}}
    found: dict[tuple, list] = {}  # (map, item): [[x, y, {who}]]
    for u in uploads:
        who, own = u["who"], u.get("market", "") == space
        for house, npc, at, shelf in u.get("stock", []) if own else ():
            for item, left in shelf.items():
                said = newest.setdefault((house, npc, int(item)), {})
                said[who] = max(said.get(who, (0, 0)), (at, left))
        for week, area, hours in u.get("hours", []) if own else ():
            mine = spent.setdefault(area, {}).setdefault(who, {})
            for h, minutes in hours.items():
                mine[week, int(h)] = max(mine.get((week, int(h)), 0), minutes)
        for row in u.get("yields", []) if own else ():
            people = samples.setdefault((row[1], row[2]), {})
            if who not in people or row[0] > people[who][0]:
                people[who] = row
        if bool(u.get("market")) != bool(space):
            continue
        for area, item, spots in u.get("places", []):
            known = found.setdefault((area, item), [])
            for x, y in spots:
                near = next((p for p in known if abs(p[0] - x) <= JOIN * FULL and abs(p[1] - y) <= JOIN * FULL), None)
                if near:
                    near[2].add(who)
                else:
                    known.append([x, y, {who}])
    shelves: dict[tuple, list] = {}
    for (house, npc, item), said in sorted(newest.items()):
        at, left = max(said.values())
        players = sum((other > 0) == (left > 0) for _, other in said.values())
        shelves.setdefault((house, npc, at, players), []).append(f"{ffscan.enc36(item)}.{ffscan.enc36(left)}")
    lines += [f"S|{house}|{npc}|{at}|{players}|{':'.join(items)}" for (house, npc, at, players), items in shelves.items()]
    places: dict[tuple, list] = {}
    for (area, item), known in sorted(found.items()):
        for x, y, who in known:
            places.setdefault((area, min(len(who), 9), item), []).append((x, y))
    left = MOST_PLACES
    # The confirmed ones first: they are the ones a loop is made of.
    for (area, players, item), spots in sorted(places.items(), key=lambda e: (-e[0][1], e[0])):
        spots = spots[:left]
        left -= len(spots)
        if spots:
            lines.append(f"P|{area}|{players}|{item}|{''.join(map(_text, spots))}")
    for area, people in sorted(spent.items()):
        if len(people) > 1:  # one player's hours are no habit of the zone
            sums = [sum(m for mine in people.values() for (_, h), m in mine.items() if h == at) for at in range(24)]
            lines.append(f"H|{area}|" + " ".join(map(str, sums)))
    lines.extend(_medians(samples, space))
    return "\n".join(lines) + "\n"


def write(shared: pathlib.Path, uploads: list[dict]) -> None:
    """farm.txt of every market that has farm data; a file is written only when it changed."""
    spaces = {u.get("market", "") for u in uploads}
    # Clear the last expired estimate even when its market has no other reports.
    for space in ["", *(f"retail-{region}" for region in ffscan.REGIONS)]:
        if (shared / space / "farm.txt").exists():
            spaces.add(space)
    for space in spaces:
        folder = shared / space if space else shared
        path, text = folder / "farm.txt", published(uploads, space)
        if not path.exists() or path.read_text(encoding="utf-8") != text:
            folder.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")


def for_addon(text: str | None, scopes: set[str]) -> str | None:
    """The part of the community file this player's addon needs: places and hours, and the merchants of the player's
    own houses."""
    if not text or not text.startswith(FORMAT + "\n"):
        return None
    lines = [line for line in text.splitlines()[1:]
             if line[:2] in ("P|", "H|", "R|") or line.startswith("S|") and line.split("|", 2)[1] in scopes]
    return "\n".join([FORMAT, *lines]) + "\n" if lines else None
