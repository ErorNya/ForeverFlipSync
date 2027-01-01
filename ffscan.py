"""Formats shared by the Forever Flip Sync helper and the community data aggregator.

* SavedVariables: a reader for the Lua tables World of Warcraft writes (`lua_assignments`).
* Raw scans (FFR1): a full scan as the addon read it, one line per auction, in scan order.
* Summaries (FF1): per item the usual price, cheapest unit price and units listed, the same text the
  addon uses for sharing in game (`ForeverFlip/Modules/Share.lua`).

Only the Python standard library is used.
"""

from __future__ import annotations

import hashlib
import math
import operator
import pathlib
import re
from dataclasses import dataclass, field

RAW_FORMAT = "FFR1"
SUMMARY_VERSION = 1
SEAL_MOD = 2147483647
MAX_AGE = 7 * 86400
MIN_ROWS = 50
MAX_ROWS = 3_000_000
BUCKET = math.log(1.02)
DIGITS = "0123456789abcdefghijklmnopqrstuvwxyz"


# SavedVariables

class LuaError(ValueError):
    pass


class _Reader:
    """A reader for the subset of Lua that SavedVariables files use: tables, strings, numbers,
    booleans and nil, assigned to global names."""

    ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'", "a": "\a", "b": "\b",
               "f": "\f", "v": "\v", "\n": "\n"}
    # Compiled once: compiling them again for every value cost two seconds of a large file.
    LONG_OPEN = re.compile(r"\[(=*)\[")
    NUMBER = re.compile(r"-?(0[xX][0-9a-fA-F]+|\d+\.?\d*(?:[eE][-+]?\d+)?|\.\d+(?:[eE][-+]?\d+)?)")
    NAME_KEY = re.compile(r"([A-Za-z_]\w*)\s*=(?!=)")
    # A whole quoted string, escapes included, matched in one step, then its escapes replaced in
    # one split: a saved full scan is one string of several megabytes (6.5 MB took 235 ms read
    # piece by piece between escapes, 150 ms this way; a character at a time took most of a minute).
    ESCAPE = re.compile(r"\\(\d{1,3}|[\s\S])")

    def __init__(self, text: str, omit=()):
        self.s, self.i = text, 0
        self.omit = omit

    def skip(self):
        s, n = self.s, len(self.s)
        while self.i < n:
            c = s[self.i]
            if c in " \t\r\n,;":
                self.i += 1
            elif s.startswith("--", self.i):
                if s.startswith("--[[", self.i):
                    end = s.find("]]", self.i)
                    self.i = n if end < 0 else end + 2
                else:
                    end = s.find("\n", self.i)
                    self.i = n if end < 0 else end + 1
            else:
                break

    def value(self, discard=False):
        self.skip()
        s = self.s
        if self.i >= len(s):
            raise LuaError("unexpected end")
        c = s[self.i]
        if c == "{":
            return self.table(discard)
        if c in "\"'":
            return self.string(discard)
        if c == "[" and self.LONG_OPEN.match(self.s, self.i):
            return self.long_string(discard)
        m = self.NUMBER.match(s, self.i)
        if m:
            self.i = m.end()
            text = m.group(0)
            if "x" in text.lower():
                return int(text, 16)
            number = float(text)
            return int(number) if number.is_integer() and "." not in text and "e" not in text.lower() else number
        for word, result in (("true", True), ("false", False), ("nil", None)):
            if s.startswith(word, self.i):
                self.i += len(word)
                return result
        raise LuaError(f"unexpected {c!r} at {self.i}")

    def string(self, discard=False):
        # str.find, not a regex: a scan's rows are one string of 7 MB, and matching it character by
        # character held the interpreter (and so the window) for a tenth of a second at a time.
        s = self.s
        quote, start = s[self.i], self.i + 1
        end = s.find(quote, start)
        while end >= 0:
            back = end - 1
            while back >= start and s[back] == "\\":
                back -= 1
            if (end - 1 - back) % 2 == 0:  # not escaped
                break
            end = s.find(quote, end + 1)
        if end < 0:
            raise LuaError("unfinished string")
        self.i = end + 1
        if discard:
            return None
        body = s[start:end]
        slashes = body.count("\\")
        if not slashes:
            return body
        if slashes == body.count("\\n"):  # only line ends, as in a scan's rows
            return body.replace("\\n", "\n")
        parts = self.ESCAPE.split(body)
        escapes = self.ESCAPES
        parts[1::2] = [chr(int(e)) if e[0] in "0123456789" else escapes.get(e, e) for e in parts[1::2]]
        return "".join(parts)

    def long_string(self, discard=False):
        m = self.LONG_OPEN.match(self.s, self.i)
        close = "]" + m.group(1) + "]"
        start = self.i + len(m.group(0))
        end = self.s.find(close, start)
        if end < 0:
            raise LuaError("unfinished long string")
        self.i = end + len(close)
        if discard:
            return None
        text = self.s[start:end]
        return text[1:] if text.startswith("\n") else text

    def table(self, discard=False):
        self.i += 1
        result, n = None if discard else {}, 1
        while True:
            self.skip()
            if self.i >= len(self.s):
                raise LuaError("unfinished table")
            if self.s[self.i] == "}":
                self.i += 1
                break
            if self.s[self.i] == "[" and not self.LONG_OPEN.match(self.s, self.i):
                self.i += 1
                key = self.value()
                if key is None or not isinstance(key, (str, int, float, bool)):
                    raise LuaError("invalid table key")
                self.skip()
                if self.i >= len(self.s) or self.s[self.i] != "]":
                    raise LuaError("expected ]")
                self.i += 1
                self.skip()
                if self.i >= len(self.s) or self.s[self.i] != "=":
                    raise LuaError("expected =")
                self.i += 1
            else:
                m = self.NAME_KEY.match(self.s, self.i)
                if m:
                    self.i = m.end()
                    key = m.group(1)
                else:
                    key, n = n, n + 1
            if discard or key in self.omit:
                self.value(discard=True)
            else:
                result[key] = self.value()
        if result and all(isinstance(k, int) for k in result) and sorted(result) == list(range(1, len(result) + 1)):
            return [result[k] for k in range(1, len(result) + 1)]
        return result


GLOBAL = re.compile(r"([A-Za-z_]\w*)\s*=")


def lua_assignment(text: str, name: str, *, omit=()):
    """The value assigned to the global `name` in a SavedVariables file, None when it is not there.
    The game writes each global at the start of a line; only that one value is read, not the
    whole file (the addon's price history is most of it)."""
    # str.find, not a multiline regex: the regex took half a second over a 40 MB file, holding
    # the interpreter (and so the helper's window) all that time.
    pattern = re.compile(r"\s*=")
    line = "\n" + name
    pos = 0 if text.startswith(name) else text.find(line) + 1
    while pos > 0 or (pos == 0 and text.startswith(name)):
        m = pattern.match(text, pos + len(name))
        if m:
            reader = _Reader(text, omit)
            reader.i = m.end()
            return reader.value()
        pos = text.find(line, pos + len(name)) + 1
        if pos == 0:
            break
    return None


def saved_files(game: pathlib.Path) -> list[pathlib.Path]:
    """One file per account."""
    return [folder / "ForeverFlip.lua" for folder in sorted(pathlib.Path(game).glob("WTF/Account/*/SavedVariables"))
            if (folder / "ForeverFlip.lua").is_file()]


def saved_section(text: str, name: str, *, omit=()) -> dict:
    prefix = "ForeverFlip"
    start = text.find(prefix + "Data")
    if start < 0:
        return {}
    end = text.find("\n" + prefix + "Raw", start)
    if end < 0:
        end = len(text)
    at = text.find(f'\n["{name}"] = {{', start, end)
    if at >= 0:
        reader = _Reader(text, omit)
        reader.i = text.index("{", at)
        value = reader.value()
    elif end - start <= 2_000_000:
        data = lua_assignment(text, prefix + "Data", omit=omit)
        value = data.get(name) if isinstance(data, dict) else None
    else:
        return {}
    if isinstance(value, list):
        return dict(enumerate(value, 1))
    return value if isinstance(value, dict) else {}


def lua_assignments(text: str) -> dict:
    """Global assignments of a SavedVariables file: {name: value}."""
    reader, out = _Reader(text), {}
    while True:
        reader.skip()
        if reader.i >= len(text):
            return out
        m = GLOBAL.match(text, reader.i)
        if not m:
            raise LuaError(f"expected an assignment at {reader.i}")
        reader.i = m.end()
        out[m.group(1)] = reader.value()


# Raw scans

LEVEL = re.compile(r"(@[1-9][0-9]{0,3}):")
PET = re.compile(r"p[1-9][0-9]{0,6}")


@dataclass(slots=True)
class Auction:
    item: int
    count: int
    buyout: int
    min_bid: int | None
    bid: int | None
    band: int | None
    own: bool
    kind: str  # "c", "i", "g" or "" when unknown
    name: str  # Retail puts a piece's item level before it ("@610:Oilskin Vest"); a caged pet's is its species ("p1155")

    def key(self) -> str | None:
        if self.kind == "c":
            return f"c:{self.item}"
        if self.kind == "i":
            return f"i:{self.item}" + (f":{self.name}" if PET.fullmatch(self.name) else "")
        if self.kind == "g" and self.name:
            level = LEVEL.match(self.name)
            return f"g:{self.item}:" + (level[1] if level else self.name.lower())
        return None


@dataclass
class RawScan:
    scope: str
    at: int
    realm: str
    faction: str
    addon: str
    rows: list = field(default_factory=list)  # Auction, in scan order (None for unreadable rows)
    seal: int | None = None  # the checksum the addon computed while reading the scan
    text: str | None = None  # the auction lines exactly as the addon wrote them


def _int(text: str) -> int | None:
    if text in ("", None):
        return None
    try:
        return int(text)
    except ValueError:
        # Lua 5.1 writes numbers of more than 14 digits in exponent form: a Retail stack of 3000
        # at 4 million gold each is "1.200000225e+14". Exact below 2^53.
        return int(float(text))


def parse_rows(text: str) -> list:
    rows = []
    for line in text.split("\n"):
        parts = line.split(",", 8)
        if len(parts) < 7 or not parts[0]:
            rows.append(None)
            continue
        parts += [""] * (9 - len(parts))
        try:
            rows.append(Auction(
                item=_int(parts[0]), count=_int(parts[1]) or 0, buyout=_int(parts[2]) or 0,
                min_bid=_int(parts[3]), bid=_int(parts[4]), band=_int(parts[5]), own=parts[6] == "1",
                kind=parts[7], name=parts[8],
            ))
        except (ValueError, OverflowError):
            rows.append(None)  # an unreadable line counts as one (check)
    return rows


def scans_from_saved_variables(text: str, skip=None, parse: bool = True) -> list[RawScan]:
    """Raw scans the addon kept in ForeverFlipRaw (newest first). Scans named in `skip`
    ("scope@time", already shared) come without their rows parsed; with `parse` off none are, and
    the caller parses each (parse_rows of its text) when it gets to it."""
    data = lua_assignment(text, "ForeverFlipRaw")
    if not isinstance(data, dict):
        return []
    scans = data.get("scans") or []
    if isinstance(scans, dict):
        scans = [scans[k] for k in sorted(scans)]
    out = []
    for s in scans:
        if isinstance(s, dict) and s.get("scope") and s.get("at") and isinstance(s.get("rows"), str):
            skipped = skip is not None and f'{s["scope"]}@{int(s["at"])}' in skip
            rows = parse_rows(s["rows"]) if parse and s.get("count") and not skipped else []
            seal = s.get("seal")
            out.append(RawScan(scope=s["scope"], at=int(s["at"]), realm=s.get("realm") or "",
                               faction=s.get("faction") or "", addon=str(s.get("addon") or ""),
                               rows=rows, seal=int(seal) if isinstance(seal, (int, float)) else None,
                               text=s["rows"]))
    return out


# Seal

# _hash is h = (h * 31 + byte) % SEAL_MOD over the bytes, which is the sum of byte * 31^(n-1-i):
# with the powers worked out once the sum runs in C. Byte by byte a full scan took a second.
_SPAN = 4096
_POW = [1]
for _ in range(_SPAN - 1):
    _POW.append(_POW[-1] * 31 % SEAL_MOD)
_POW.reverse()  # _POW[k] = 31 ** (_SPAN - 1 - k)


def _hash(data: bytes) -> int:
    n = len(data)
    if n <= _SPAN:
        return sum(map(operator.mul, data, _POW[_SPAN - n:])) % SEAL_MOD
    h = 0
    for k in range(0, n, _SPAN):
        block = data[k:k + _SPAN]
        h = (h * pow(31, len(block), SEAL_MOD) + sum(map(operator.mul, block, _POW[_SPAN - len(block):]))) \
            % SEAL_MOD
    return h


def _chain(seal: int, text: str) -> int:
    return (seal * 1000003 + _hash(text.encode("utf-8")) + 1) % SEAL_MOD


def rows_text(scan: RawScan) -> str:
    """The auction lines: as the addon wrote them, or written again from the parsed rows."""
    if scan.text is not None:
        return scan.text
    lines = []
    for r in scan.rows:
        if r is None:
            lines.append("")
            continue
        lines.append(",".join([
            str(r.item), str(r.count), str(r.buyout), "" if r.min_bid is None else str(r.min_bid),
            "" if r.bid is None else str(r.bid), "" if r.band is None else str(r.band), "1" if r.own else "0",
            r.kind, r.name,
        ]))
    return "\n".join(lines)


def compute_seal(scan: RawScan) -> int:
    """The checksum the addon computes while reading a scan (Raw.lua: R.chain over every line, then
    over "<scope>|<time>|<auctions>"). Any changed line, number or header field changes it."""
    seal = 0
    if scan.rows:
        mul, pw, span, mod = operator.mul, _POW, _SPAN, SEAL_MOD
        for line in rows_text(scan).encode("utf-8").split(b"\n"):
            n = len(line)
            h = sum(map(mul, line, pw[span - n:])) % mod if n <= span else _hash(line)
            seal = (seal * 1000003 + h + 1) % mod
    return _chain(seal, f"{scan.scope}|{scan.at}|{len(scan.rows)}")


def check(scan: RawScan, now: float) -> str | None:
    """Why a scan cannot be shared, or None. The helper checks before uploading and the data
    repository checks again before archiving."""
    if not re.fullmatch(r"[^|\n]+-(Alliance|Horde|Neutral|Server)", scan.scope):
        return "bad auction house name"
    if scan.scope.startswith("?-"):
        return "the game gave no realm name"
    if scan.at > now + 600:
        return "the scan is from the future"
    if now - scan.at > MAX_AGE:
        return "the scan is more than 7 days old"
    if not MIN_ROWS <= len(scan.rows) <= MAX_ROWS:
        return "implausible number of auctions"
    if scan.seal is None:
        return "the scan has no seal (it was made by a Forever Flip version before 1.1.0)"
    if compute_seal(scan) != scan.seal:
        return "the seal does not match: the scan was changed after the game read it"
    # Retail lists a commodity once per price with all its units (19000 herbs in one row);
    # WoW Forever lists stacks, never more than 10000.
    most = 10 ** 7 if scan.scope.endswith("-Server") else 10000
    unreadable = 0
    for r in scan.rows:
        if r is None:
            unreadable += 1
        elif r.item <= 0 or r.count <= 0 or r.count > most or r.buyout < 0 or r.buyout > r.count * 10 ** 12 \
                or r.kind not in ("c", "i", "g", "") or (r.band is not None and not 0 <= r.band <= 3):
            return "implausible values"
    if unreadable > len(scan.rows) // 2:
        return "most auctions are unreadable"
    return None


def raw_header(scan: RawScan) -> str:
    header = "|".join([RAW_FORMAT, scan.scope, str(scan.at), scan.realm, scan.faction, scan.addon,
                       str(len(scan.rows)), "" if scan.seal is None else str(scan.seal)])
    return header + "\n" if scan.rows else header


def encode_raw(scan: RawScan) -> str:
    """The file a raw scan is uploaded as: a header line, then one line per auction."""
    return raw_header(scan) + (rows_text(scan) if scan.rows else "")


def decode_raw(text: str) -> RawScan:
    header, _, body = text.partition("\n")
    parts = header.split("|")
    if len(parts) < 7 or parts[0] != RAW_FORMAT:
        raise ValueError("not a Forever Flip raw scan")
    scan = RawScan(scope=parts[1], at=int(parts[2]), realm=parts[3], faction=parts[4], addon=parts[5])
    scan.seal = int(parts[7]) if len(parts) > 7 and parts[7].isdigit() else None
    scan.rows = parse_rows(body) if int(parts[6]) > 0 else []
    scan.text = body
    if len(scan.rows) != int(parts[6]):
        raise ValueError(f"expected {parts[6]} auctions, found {len(scan.rows)}")
    return scan


# Summaries

REGIONS = ("us", "eu", "kr", "tw", "cn")


def market_of(client: str) -> str | None:
    """The data repository's market space of a scan's client line ("<product> <version> [region]"):
    "" for WoW Forever (its realm names carry the region; an older helper sent no line at all),
    "retail-eu", "retail-us", ... for Retail, whose realm names repeat across regions (Silvermoon
    is in Europe and in America) and whose market is another game's. None for any other client."""
    parts = (client or "").split()
    product = parts[0] if parts else "wowf"
    if product == "wowf":
        return ""
    if product == "wow" and len(parts) >= 3 and parts[2].lower() in REGIONS:
        return f"retail-{parts[2].lower()}"
    return None


def scope_file(scope: str) -> str:
    """The summary file of an auction house. A realm name outside ASCII (Cyrillic or Korean on Retail) becomes
    dashes alone, the same ones for each name of its length, so a hash of the name tells these apart."""
    name = re.sub(r"[^A-Za-z0-9-]", "-", scope)
    if not scope.isascii():
        name += "-" + hashlib.sha256(scope.encode("utf-8")).hexdigest()[:8]
    return name + ".txt"


def enc36(n: float) -> str:
    n = int(math.floor(n or 0))
    if n <= 0:
        return "0"
    out = ""
    while n > 0:
        n, d = divmod(n, 36)
        out = DIGITS[d] + out
    return out


def _esc(text: str) -> str:
    return re.sub(r"[%,;|]", lambda m: "%%%02X" % ord(m.group(0)), text)


def usual_price(units_by_price: list[tuple[float, int]]) -> int | None:
    """The addon's usual price (Market.bucketValue): 2% price buckets, the cheapest price of the
    bucket that reaches 30% of the listed units."""
    buckets: dict[int, list] = {}
    total = 0
    for unit, qty in units_by_price:
        if unit <= 0 or qty <= 0:
            continue
        b = math.floor(math.log(unit) / BUCKET)
        if b in buckets:
            buckets[b][0] += qty
            buckets[b][1] = min(buckets[b][1], unit)
        else:
            buckets[b] = [qty, unit]
        total += qty
    if total == 0:
        return None
    seen = 0
    for b in sorted(buckets):
        seen += buckets[b][0]
        if seen >= total * 0.3:
            return int(math.floor(buckets[b][1]))
    return None


def summarize(scan: RawScan) -> dict:
    """{key: (usual, cheapest, units)} of other players' auctions with a buyout."""
    groups: dict[str, list] = {}
    for r in scan.rows:
        if r is None or r.own or r.buyout <= 0 or r.count <= 0:
            continue
        key = r.key()
        if key:
            groups.setdefault(key, []).append((r.buyout / r.count, r.count))
    out = {}
    for key, lots in groups.items():
        usual = usual_price(lots)
        if usual:
            out[key] = (usual, int(math.floor(min(u for u, _ in lots))), sum(q for _, q in lots))
    return out


def encode_summary(scope: str, at: int, items: dict) -> str:
    """The FF1 text the addon decodes (Share.decode)."""
    parts = [f"{_esc(k)},{enc36(m)},{enc36(low)},{enc36(n)}" for k, (m, low, n) in sorted(items.items())]
    return f"FF{SUMMARY_VERSION}|{_esc(scope)}|{enc36(at)}|" + ";".join(parts)


def summary_time(line: str, scope: str) -> int | None:
    """Read a nonempty FF1 summary for this exact house, including escaped realm names."""
    prefix = f"FF{SUMMARY_VERSION}|{_esc(scope)}|"
    if not line.startswith(prefix):
        return None
    end = line.find("|", len(prefix))
    if end == -1 or end == len(line) - 1:
        return None
    stamp = line[len(prefix):end]
    if not re.fullmatch(r"[0-9a-zA-Z]{1,8}", stamp):
        return None
    return int(stamp, 36) or None


def lua_string(text: str) -> str:
    """A quoted Lua string."""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "\\r").replace("\0", "\\000") + '"'


PRICE_REPLACE = """local kept = {}
for _, text in ipairs(type(shared.scans) == "table" and shared.scans or {}) do
    local scope, at = text:match("^FF%d+|([^|]+)|(%w+)|")
    if not (scope and covered[scope] and (tonumber(at, 36) or 0) <= covered[scope] + 3600) then
        kept[#kept + 1] = text
    end
end"""


PRICE_HEADER = """-- Written by the Forever Flip collector. Do not edit: it is replaced every hour.
-- Auction data: Blizzard Entertainment.
local shared = type(ForeverFlipShared) == "table" and ForeverFlipShared or {}
ForeverFlipShared = shared
"""
def price_file(texts, covered, sales, revisions=True):
    """`covered`: {scope: time of its official scan}; `sales`: {scope: text of encode_sales}."""
    lines = [
        PRICE_HEADER.rstrip(),
        f"shared.generated = shared.generated or {max(covered.values())}",
        "local covered = {",
    ]
    lines += [f"    [{lua_string(scope)}] = {at}," for scope, at in sorted(covered.items())]
    lines += ["}", "shared.official = covered", "shared.sales = {"]
    lines += [f"    [{lua_string(scope)}] = {lua_string(text)}," for scope, text in sorted(sales.items())]
    if revisions:
        lines += ["}", "shared.revisions = {"]
        for scan in texts:
            scope = scan.split("|", 2)[1]
            revision = hashlib.sha256(scan.encode()).hexdigest()[:24]
            if revisions != "scan" and scope in sales:
                revision += "." + hashlib.sha256(sales[scope].encode()).hexdigest()[:24]
            lines.append(f'    [{lua_string(scope)}] = "{revision}",')
    lines += ["}", PRICE_REPLACE]
    lines += [f"kept[#kept + 1] = {lua_string(text)}" for text in texts]
    lines.append("shared.scans = kept")
    return "\n".join(lines) + "\n"


OFFICIAL_DATA = pathlib.Path("Interface/AddOns/ForeverFlip_Official/Data.lua")


def official_cover(game) -> dict[str, int]:
    """{scope: time} of the site price pack installed in this game (its `covered` table).

    The pack's loader drops every community scan of such a house up to an hour past that time
    (PRICE_REPLACE), so ForeverFlip_Shared need not carry them. Empty when the pack is missing or a
    character has it disabled in the AddOns list: then the community scans are all the addon gets."""
    game = pathlib.Path(game)
    try:
        with (game / OFFICIAL_DATA).open(encoding="utf-8", errors="replace") as source:
            head = source.read(20_000)
    except OSError:
        return {}
    block = re.search(r"\nlocal covered = \{\n(.*?)\n\}\nshared\.official = covered\n", head, re.S)
    if not block:
        return {}
    for listing in (game / "WTF" / "Account").glob("**/AddOns.txt"):
        try:
            if re.search(r"^ForeverFlip_Official: disabled\s*$", listing.read_text(encoding="utf-8", errors="replace"),
                         re.M):
                return {}
        except OSError:
            return {}
    return {scope: int(at) for scope, at in re.findall(r'^    \["([^"\\]+)"\] = (\d+),$', block[1], re.M)}


def covered_by_official(line: str, cover: dict[str, int]) -> bool:
    """The addon would drop this community scan at load: the site pack covers its house (PRICE_REPLACE)."""
    match = re.match(r"FF\d+\|([^|]+)\|([0-9a-zA-Z]+)\|", line)
    if not match or match[1] not in cover:
        return False
    return int(match[2], 36) <= cover[match[1]] + 3600


PRICE_SCOPE = re.compile(r"(US|EU|KR|TW) (PvP|Normal|Hardcore|Roleplay|Roleplay PvP)-(Alliance|Horde|Neutral)")
PRICE_KEY = r"(?:[ci]:[1-9][0-9]{0,8}|g:[1-9][0-9]{0,8}:#[0-9]{1,9})"
PRICE_ROW = re.compile(PRICE_KEY + r",[0-9a-z]{1,10},[0-9a-z]{1,10},[0-9a-z]{1,8}")
# Retail's houses are named by realm, in any language. The characters left out have a meaning in a pack.
RETAIL_SCOPE = re.compile(r'[^\x00-\x1f\x7f-\xa0\u2028\u2029%,;|"\\]{1,64}-Server')
RETAIL_KEY = r"(?:c:[1-9][0-9]{0,8}|i:[1-9][0-9]{0,8}(?::p[1-9][0-9]{0,6})?|g:[1-9][0-9]{0,8}:(?:#[0-9]{1,9}|@[1-9][0-9]{0,3}))"
RETAIL_ROW = re.compile(RETAIL_KEY + r",[0-9a-z]{1,10},[0-9a-z]{1,10},[0-9a-z]{1,8}")
PRICE_FILLED = re.compile(r"fd\.([0-9a-z])")  # days from this age on are another collector's and have no sales
HISTORY_DAYS = 30
PUBLIC_DAYS = 7
HISTORY_HOURS = 24
PRICE_DAY = re.compile(r"[0-9a-z]{1,2}(?:\.[0-9a-z]{1,10}){4}")
PRICE_HOUR = re.compile(r"[0-9a-z]{1,2}\.[0-9a-z]{1,10}")
PRICE_RATE = re.compile(r"fr\.(?P<rate>[0-9a-z]{1,9})\.(?P<hours>[0-9a-z]{1,5})")
PRICE_FORECAST_038 = re.compile(r"fc\.(?P<rate>[0-9a-z]{1,9})\.(?P<chance>[0-9a-z]{1,4})\.(?P<hours>[0-9a-z]{1,5})")
PRICE_PROFILE = re.compile(r"hp\.[0-9a-z]{1,2}(?:\.[0-9a-z]{1,3}){24}")
PRICE_SOLD = re.compile(r"sh\.([0-9a-z]{1,2})\.([0-9a-z]{1,6})")
PRICE_SALES = re.compile(PRICE_KEY + r",[0-9a-z]{1,8},[0-9a-z]{1,4}")
RETAIL_SALES = re.compile(RETAIL_KEY + r",[0-9a-z]{1,8},[0-9a-z]{1,4}")
PRICE_LIMIT = 48 * 1024 * 1024


def _ordered_history(length, fields, prefix=""):
    # One optional record per age enforces the same increasing order as the
    # numeric reader, including gaps. Each age uses one base-36 digit.
    return "".join(rf"(?:{prefix}{age}\.{fields}/)?" for age in DIGITS[:length])


# Most rows fit these narrower bounds (36**7 < 10**12 and 36**5 < 10**9).
# Match a whole month at once. Larger numbers and padded fields still take
# the full numeric checks below, including the upper bounds.
_SHORT_PRICE = r"[1-9a-z][0-9a-z]{0,6}"
_SHORT_COUNT = r"[0-9a-z]{1,5}"
_DAY_FIELDS = rf"{_SHORT_PRICE}\.{_SHORT_PRICE}\.{_SHORT_COUNT}\.{_SHORT_COUNT}"
_DAY_SERIES = {n: re.compile(_ordered_history(n, _DAY_FIELDS)) for n in (PUBLIC_DAYS, HISTORY_DAYS)}
_HOUR_SERIES = re.compile(_ordered_history(HISTORY_HOURS, r"[1-9a-z][0-9a-z]{0,4}", r"sh\.") +
                          _ordered_history(HISTORY_HOURS, _SHORT_PRICE))


def site_scope(scope: str) -> str | None:
    """Map a supported Forever realm to its site house, including the addon's Hardcore suffix."""
    if not isinstance(scope, str):
        return None
    realm, _, side = scope.rpartition("-")
    base = realm.removesuffix(" (HC)")
    if not PRICE_SCOPE.fullmatch(f"{base}-{side}"):
        return None
    return f"{base[:2]} Hardcore-{side}" if base != realm else scope


def _price_values(data, history, version, retail=False):
    _, price, low, units = data.split(",")
    if not (0 < int(low, 36) <= int(price, 36) <= 10**12 and 0 < int(units, 36) <= 10**9):
        return False
    if not history:
        return True
    # FF3 appends optional hourly prices after "//". A missing observation stays a gap.
    # Bound the record before splitting it, even for an untrusted cached download.
    if len(history) > HISTORY_DAYS * 47 + 26 + 102 + 5 + HISTORY_HOURS * 27:
        return False
    days, sep, hours = history.partition("//")
    if sep and (version != "FF3" or not hours):
        return False
    last = -1
    day_limit = HISTORY_DAYS if version == "FF3" else PUBLIC_DAYS
    if days and _DAY_SERIES[day_limit].fullmatch(days + "/"):
        days = ""
    for day in days.split("/") if days else ():
        if not PRICE_DAY.fullmatch(day):
            return False
        offset, low, price, count, sold = (int(field, 36) for field in day.split("."))
        if not (last < offset < day_limit and 0 < low <= 10**12 and 0 < price <= 10**12 and count <= 10**9 and sold <= 10**9):
            return False
        last = offset
    # FF3 carries a daily rate in ten-thousandths and hours watched in tenths.
    # Only the 0x38 format has a probability between the two numbers.
    if hours.startswith(("fr.", "fc.")):
        first, slash, hours = hours.partition("/")
        pattern = PRICE_RATE if first.startswith("fr.") else PRICE_FORECAST_038
        forecast = pattern.fullmatch(first)
        if not forecast or (slash and not hours):
            return False
        if pattern is PRICE_FORECAST_038 and int(forecast["chance"], 36) > 10**6:
            return False
        if not (int(forecast["rate"], 36) <= 10**13 and 0 < int(forecast["hours"], 36) <= 10**7):
            return False
    # A local install may already contain the site's two-week profile of prices by UTC hour.
    if hours.startswith("hp."):
        first, slash, hours = hours.partition("/")
        if not PRICE_PROFILE.fullmatch(first) or (slash and not hours):
            return False
        _, days, *factors = first.split(".")
        if not 5 <= int(days, 36) <= 14 or any(int(f, 36) > 9999 for f in factors):
            return False
    if retail and hours.startswith("fd."):
        first, slash, hours = hours.partition("/")
        filled = PRICE_FILLED.fullmatch(first)
        if not filled or int(filled[1], 36) >= HISTORY_DAYS or (slash and not hours):
            return False
    if not hours or _HOUR_SERIES.fullmatch(hours + "/"):
        return True
    last = last_sale = -1
    for hour in hours.split("/"):
        if last == -1 and hour.startswith("sh."):
            sale = PRICE_SOLD.fullmatch(hour)
            if not sale:
                return False
            age, quantity = (int(field, 36) for field in sale.groups())
            if not (last_sale < age < HISTORY_HOURS and 0 < quantity <= 10**9):
                return False
            last_sale = age
            continue
        if not PRICE_HOUR.fullmatch(hour):
            return False
        age, value = hour.split(".")
        offset = int(age, 36)
        if not (last < offset < HISTORY_HOURS and 0 < int(value, 36) <= 10**12):
            return False
        last = offset
    return True


# What a public row may carry after its days: on Retail from which age on they are filled in, on WoW Forever the
# price by hour of day, which sums up two weeks and names none of their days.
PUBLIC_TAIL = {True: re.compile(r"//fd\.[0-9a-z](?=;|$)"), False: re.compile(r"//hp(?:\.[0-9a-z]{1,3}){25}(?=;|$)")}


def public_history(scan: str, *, retail=False) -> bool:
    """A validated FF3 row orders its daily records by age, youngest first."""
    scan = PUBLIC_TAIL[retail].sub("", scan)
    if "//" in scan:
        return False
    if not scan.startswith("FF3|"):
        return True  # FF1 has no history and FF2 already limits each age to 0..6.
    for row in scan.split("|", 3)[3].split(";"):
        history = row.rpartition(",")[2]
        if history and int(history.rpartition("/")[2].partition(".")[0], 36) >= PUBLIC_DAYS:
            return False
    return True


def _price_sales(data, record=PRICE_SALES):
    seen = set()
    for row in data.split(";") if data else ():
        if not record.fullmatch(row):
            return False
        key, sold, hours = row.split(",")
        if key in seen or not (0 < int(sold, 36) <= 10**9 and 0 < int(hours, 36) <= 260):
            return False
        seen.add(key)
    return True


def read_price_pack(text, allowed=None, *, installed=False, retail=False):
    # Only the local Data.lua can combine multiple independently validated downloads.
    limit = PRICE_LIMIT * (3 if installed else 1)
    house, item, sold = (RETAIL_SCOPE, RETAIL_ROW, RETAIL_SALES) if retail else (PRICE_SCOPE, PRICE_ROW, PRICE_SALES)
    if not isinstance(text, str) or not text or len(text) > limit or not (retail or text.isascii()):
        raise ValueError("Invalid site price pack size or encoding")
    scans, covered, sales = {}, {}, {}
    section = None
    for line in text.split("\n"):
        if line in ("local covered = {", "shared.sales = {"):
            section = covered if line.startswith("local") else sales
        elif line == "}":
            section = None
        elif section is not None:
            scope, sep, value = line.removeprefix('    ["').partition('"] = ')
            if not sep or scope in section or not house.fullmatch(scope) or allowed is not None and scope not in allowed:
                raise ValueError("Unexpected site auction house")
            if section is covered:
                if not re.fullmatch(r"[1-9][0-9]{0,9},", value):
                    raise ValueError("Invalid site price time")
                covered[scope] = int(value[:-1])
            else:
                data = value[1:-2]
                if scope not in covered or not _price_sales(data, sold):
                    raise ValueError("Invalid site sales")
                sales[scope] = data
        elif line.startswith('kept[#kept + 1] = "'):
            scan = line[len('kept[#kept + 1] = "'):-1]
            version, scope, stamp, body = scan.split("|", 3)
            if (version not in {"FF1", "FF2", "FF3"} or scope not in covered or scope in scans
                    or not re.fullmatch(r"[a-z0-9]{1,8}", stamp) or int(stamp, 36) != covered[scope]):
                raise ValueError("Mismatched site price snapshot")
            seen = set()
            for record in body.split(";"):
                base, comma, days = record.rpartition(",") if version != "FF1" else (record, None, None)
                key = base.partition(",")[0]
                if (key in seen or not item.fullmatch(base)
                        or version != "FF1" and not comma
                        or not _price_values(base, days, version, retail)):
                    raise ValueError("Invalid site price row")
                seen.add(key)
            scans[scope] = scan
    revisions = "\nshared.revisions = {\n" in text
    if revisions and sales and "." not in text.split("\nshared.revisions = {\n", 1)[1].split("\n}", 1)[0]:
        revisions = "scan"
    if not covered or covered.keys() != scans.keys() or text != price_file(
            list(scans.values()), covered, sales, revisions=revisions):
        raise ValueError("Incomplete or unrecognized site price pack")
    return {scope: (at, scans[scope], sales.get(scope)) for scope, at in covered.items()}


def scan_directory(summaries):
    """The addon reads the directory before opening a house. FF1–FF3 stay unchanged."""
    for text in summaries:
        head = re.match(r"^FF[123]\|([^|]+)\|([0-9A-Za-z]{1,8})\|", text)
        if not head or head.end() == len(text):
            continue
        data = text.encode("utf-8")
        ident = lua_string(f"{head[1]}@{int(head[2], 36)}")
        yield (f"        [{ident}] = {{ version = 1, bytes = {len(data)}, "
               f"rows = {text.count(';') + 1}, checksum = {_hash(data)} }},")


def _long_string(text: str) -> str:
    level = 1
    while "]" + "=" * level + "]" in text:
        level += 1
    eq = "=" * level
    return f"[{eq}[{text}]{eq}]"


def lua_data_file(summaries: list[str], generated: int, uploaded: list[str] | None = None,
                  status: dict | None = None, latest: dict | None = None, farm: str | None = None) -> str:
    """Data.lua of the ForeverFlip_Shared addon. `uploaded`: the scans ("scope@time") this helper
    uploaded, so the addon stops keeping them (Raw.lua). `status`: {scope: {checked_at, published_at,
    uploaders, reason}} from the data repository's status.json, so the addon can say when the community
    data was published, how many players' scans it rests on and why there is no community price. `latest`: {version, beta, page}, the newest
    Forever Flip release of the player's channel, so the addon can say an update is out (it has no
    internet of its own). `farm`: what other players tell about farming (farm_data.for_addon)."""
    lines = ["-- Written by the Forever Flip Sync helper. Do not edit: it is replaced on every update.",
             "ForeverFlipShared = {", f"    generated = {int(generated)},", "    uploaded = {"]
    for ident in uploaded or []:
        lines.append(f"        [{lua_string(ident)}] = true,")
    if status:
        lines += ["    },", "    status = {"]
        for scope, info in sorted(status.items()):
            fields = [f"{key} = {int(info[key])}" for key in ("checked_at", "published_at", "uploaders")
                      if isinstance(info.get(key), (int, float))]
            if info.get("reason"):
                fields.append(f"reason = {lua_string(str(info['reason']))}")
            lines.append(f"        [{lua_string(scope)}] = {{ {', '.join(fields)} }},")
    lines.append("    },")
    if latest and latest.get("version"):
        fields = [f"version = {lua_string(str(latest['version']))}",
                  f"beta = {'true' if latest.get('beta') else 'false'}"]
        if latest.get("page"):
            fields.append(f"page = {lua_string(str(latest['page']))}")
        lines.append(f"    latest = {{ {', '.join(fields)} }},")
    if farm:
        lines.append(f"    farm = {_long_string(farm)},")
    lines += ["    blocks = {", *scan_directory(summaries), "    },", "    scans = {"]
    lines += [f"        {_long_string(text)}," for text in summaries]
    lines += ["    },", "}", ""]
    return "\n".join(lines)


def _addon_toc(game) -> str:
    own = pathlib.Path(game) / "Interface" / "AddOns" / "ForeverFlip" / "ForeverFlip.toc"
    try:
        return own.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return ""


def estimate_format(game) -> int:
    """Only the released 0x38 still needs the old FF3 forecast."""
    toc = _addon_toc(game)
    # Development builds can have the release number until the next release.
    if re.search(r"^##\s*Version:\s*3\.8\.0\s*$", toc, re.M):
        if not any(line.strip().replace("\\", "/").lower() == "modules/dealchance.lua" for line in toc.splitlines()):
            return 1
    return 2


def scan_hint(game) -> str:
    """How the Forever Flip installed in this game hands a full scan to Sync: a button since 0x39, a switch before."""
    version = re.search(r"^##\s*Version:\s*(\d+)\.(\d+)", _addon_toc(game), re.M)
    if version and (int(version[1]), int(version[2])) < (3, 9):
        return "Turn on Keep scans for Forever Flip Sync in the settings of Forever Flip, then make a full scan in game."
    return "After a full scan in game, use Send my scan to the community in the settings of Forever Flip."


def retail_client(game) -> bool:
    return pathlib.Path(game).name.lower() == "_retail_"


def pack_toc(text: str, game) -> str:
    """A price pack's TOC for the Forever Flip installed in this game.

    Up to 3.7.0-beta.3 Forever Flip listed the packs as its own optional dependencies. Beside such a
    version (Sync updated first) a pack that needs Forever Flip would wait for the addon that waits
    for it, so it does not ask for it until the addon is updated too.

    Retail raises its interface number every few weeks and turns off addons that do not name it. Forever Flip names it,
    so the pack beside it takes the same line."""
    if retail_client(game):
        own = re.search(r"^## Interface: [0-9, ]+$", _addon_toc(game), re.M)
        if own:
            text = re.sub(r"^## Interface: .*$", own[0], text, count=1, flags=re.M)
    listed = re.search(r"^## OptionalDeps:.*\bForeverFlip_(?:Shared|Official)\b", _addon_toc(game), re.M)
    return text.replace("## Dependencies: ForeverFlip\n", "") if listed else text


SHARED_TOC = """## Interface: 16001, 120105
## Title: Forever Flip Shared Data
## Notes: Auction prices shared by the Forever Flip community. Written by the Forever Flip Sync helper.
## Author: Forever Flip contributors
## Group: ForeverFlip
## Dependencies: ForeverFlip
## Category-enUS: Auctions
## Category-deDE: Auktionen
## Category-esES: Subastas
## Category-esMX: Subastas
## Category-frFR: Ventes
## Category-itIT: Aste
## Category-koKR: 경매
## Category-ptBR: Leilões
## Category-ruRU: Лоты
## Category-zhCN: 拍卖
## Category-zhTW: 拍賣
## IconTexture: Interface\\AddOns\\ForeverFlip\\Media\\Logo

Data.lua
Plans.lua
"""
