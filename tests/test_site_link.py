"""The link to the Forever Flip site: signing in by code, prices and plans into the game, the journal back."""

__import__('_setup')  # this repository and the addon's test helpers on the path
import gzip
import hashlib
import io
import json
import pathlib
import tempfile
import threading
import time
import unittest
import urllib.error
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import foreverflip_sync as helper
import ffscan
import site_link


def pack(scopes, scans):
    return ffscan.price_file(scans, dict(scopes), {})


SAVED = '''
ForeverFlipData = {
["markets"] = {
["EU Normal-Alliance"] = {
},
},
["chars"] = {
["EU Normal-Lasqa"] = {
["journal"] = {
{
["at"] = 100,
["kind"] = "buy",
["key"] = "c:2589",
["qty"] = 40,
["amount"] = 36000,
["scope"] = "EU Normal-Alliance",
["plan"] = 7,
},
{
["at"] = 200,
["kind"] = "post",
["key"] = "c:2589",
["qty"] = 40,
["amount"] = 60000,
},
{
["at"] = 250,
["kind"] = "expired",
["name"] = "no key, so not sent",
["qty"] = 1,
},
},
},
["Other Server Realm-Lasqa"] = {
["journal"] = {
{
["at"] = 300,
["kind"] = "buy",
["key"] = "i:1",
["qty"] = 1,
["amount"] = 1,
["scope"] = "Other Server Realm-Horde",
},
},
},
},
}
ForeverFlipRaw = {
}
'''


class Clock:
    def __init__(self):
        self.now = 0.0

    def sleep(self, seconds):
        self.now += seconds

    def __call__(self):
        return self.now


class Houses(unittest.TestCase):
    def test_site_names_of_houses(self):
        self.assertEqual(site_link.house_of("EU Normal-Alliance"), ("eu", 111))
        self.assertEqual(site_link.house_of("US PvP-Neutral"), ("us", 116))
        self.assertEqual(site_link.site_scope("EU Normal (HC)-Horde"), "EU Hardcore-Horde")
        self.assertIsNone(site_link.house_of("CAMWOW EU4 Realm 3 PvE-Alliance"))
        self.assertIsNone(site_link.house_of("EU Unknown-Alliance"))
        self.assertIsNone(site_link.house_of("EU Unknown (HC)-Alliance"))

    def test_compressed_download_checks_the_expanded_size_and_integrity(self):
        def fetch(raw):
            response = io.BytesIO(raw)
            response.headers = {"Content-Encoding": "gzip"}
            with patch.object(site_link.urllib.request, "urlopen", return_value=response) as opened:
                data = site_link._call("https://s", "/api/sync/feed?house=111")
                self.assertEqual(opened.call_args.args[0].get_header("Accept-encoding"), "gzip")
                return data
        blob = gzip.compress(b'{"at": 120}')
        self.assertEqual(fetch(blob), {"at": 120})
        with self.assertRaisesRegex(site_link.LinkError, "corrupt"):
            fetch(blob[:-3])
        with patch.object(ffscan, "PRICE_LIMIT", 4), self.assertRaisesRegex(site_link.LinkError, "limit"):
            fetch(gzip.compress(b" " * (2 * 1024 * 1024 + 8)))


class SignIn(unittest.TestCase):
    def test_a_lost_answer_does_not_end_the_sign_in(self):
        def answer(code):
            return urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(b""))
        clock = Clock()
        replies = [urllib.error.URLError("offline"), TimeoutError(), answer(502), answer(429),
                   io.BytesIO(b'{"access_token": "t1"}')]
        replies[-1].headers = {}
        with patch.object(site_link.urllib.request, "urlopen", side_effect=replies):
            self.assertEqual(site_link.wait_for_token("https://s", {"device_code": "d", "interval": 1},
                                                      sleep=clock.sleep, clock=clock), "t1")
        self.assertEqual(clock(), 1 + 1 + 1 + 6 + 11)  # a busy site is asked less often
        with patch.object(site_link.urllib.request, "urlopen", side_effect=answer(400)), \
                self.assertRaisesRegex(site_link.LinkError, "400"):
            site_link.wait_for_token("https://s", {"device_code": "d", "interval": 1}, sleep=clock.sleep, clock=clock)

    def test_only_a_valid_user_code_can_be_shown_on_the_configured_site(self):
        reply = {"device_code": "private", "user_code": "BCDF-GHJK", "verification_uri": "https://other.invalid"}
        with patch.object(site_link, "_call", return_value=reply):
            device = site_link.start("https://s")
        self.assertEqual(device["verification_uri"], "https://s/#/link")
        self.assertEqual(device["user_code"], "BCDF-GHJK")
        for invalid in (None, "", 42, "ABCDEFGH", "BCDF-GHJK\n", "BCDF-GHJK extra"):
            with self.subTest(invalid=invalid), patch.object(site_link, "_call", return_value=dict(reply, user_code=invalid)):
                with self.assertRaisesRegex(site_link.LinkError, "sign-in code"):
                    site_link.start("https://s")

    def test_expiry_during_the_poll_interval_does_not_send_another_request(self):
        clock = Clock()
        with patch.object(site_link, "_call") as call, self.assertRaisesRegex(site_link.LinkError, "expired"):
            site_link.wait_for_token("https://s", {"device_code": "d", "expires_in": 1},
                                     sleep=clock.sleep, clock=clock)
        call.assert_not_called()
        self.assertEqual(clock(), 1)

    def test_waits_for_the_code_then_takes_the_token(self):
        replies = [{"error": "authorization_pending"}, {"access_token": "t1"}]
        calls, clock = [], Clock()

        def call(site, path, body=None, **_):
            calls.append((path, body))
            return replies.pop(0)
        with patch.object(site_link, "_call", call):
            token = site_link.wait_for_token("https://s", {"device_code": "d", "interval": 1}, sleep=clock.sleep,
                                             clock=clock)
        self.assertEqual(token, "t1")
        self.assertEqual(calls, [("/api/sync/token", {"device_code": "d"})] * 2)

    def test_cancelling_while_the_site_is_replying_does_not_finish_sign_in(self):
        cancelled = False

        def reply(*args, **kwargs):
            nonlocal cancelled
            cancelled = True
            return {"access_token": "temporary-token"}

        with patch.object(site_link, "_call", reply):
            with self.assertRaisesRegex(site_link.LinkError, "cancelled"):
                site_link.wait_for_token("https://s", {"device_code": "d", "interval": 1},
                                         cancelled=lambda: cancelled, sleep=lambda _: None)

    def test_an_expired_code_ends_the_wait(self):
        with patch.object(site_link, "_call", lambda *a, **k: {"error": "expired_token"}):
            with self.assertRaises(site_link.LinkError):
                site_link.wait_for_token("https://s", {"device_code": "d", "interval": 1}, sleep=Clock().sleep,
                                         clock=Clock())


class Files(unittest.TestCase):
    def test_packs_of_two_houses_share_their_neutral_house_once(self):
        a = pack([("EU Normal-Alliance", 10), ("EU Normal-Neutral", 11)], ["FF1|EU Normal-Alliance|a|c:1,a,9,1", "FF1|EU Normal-Neutral|b|i:3,2,2,1"])
        h = pack([("EU Normal-Horde", 12), ("EU Normal-Neutral", 11)], ["FF1|EU Normal-Horde|c|c:2,b,7,1", "FF1|EU Normal-Neutral|b|i:3,2,2,1"])
        merged = site_link.merge_packs([a, h])
        self.assertEqual(merged.split("shared.official")[0].count('"EU Normal-Neutral"'), 1)
        self.assertEqual(merged.count('FF1|EU Normal-Neutral|b|i:3,2,2,1'), 1)
        self.assertIn('"EU Normal-Horde"', merged)
        self.assertTrue(merged.index("shared.official") > merged.index('"EU Normal-Horde"'))
        self.assertTrue(merged.rstrip().endswith("shared.scans = kept"))
        self.assertEqual(site_link.merge_packs([a]), a)

    def test_merged_sales_follow_latest_coverage_without_losing_other_houses(self):
        from lupa import lua51
        alliance, horde, neutral = "EU Normal-Alliance", "EU Normal-Horde", "EU Normal-Neutral"

        def dated(side, stamp, item, include=True):
            codes = [f"FF3|{scope}|{ffscan.enc36(stamp)}|{item},2,1,1," for scope in (side, neutral)]
            text = pack([(side, stamp), (neutral, stamp)], codes)
            if include:
                body = f'    ["{side}"] = "{item},3,a",\n    ["{neutral}"] = "{item},4,k",'
                text = text.replace("shared.sales = {", "shared.sales = {\n" + body)
            return text

        a = dated(alliance, 10, "c:1")
        h = dated(horde, 12, "c:2")
        for order in ([a, h], [h, a]):
            lua = lua51.LuaRuntime()
            lua.execute(site_link.merge_packs(order))
            shared = lua.globals().ForeverFlipShared
            self.assertEqual(dict(shared.official.items()), {alliance: 10, horde: 12, neutral: 12})
            self.assertEqual(dict(shared.sales.items()),
                             {alliance: "c:1,3,a", horde: "c:2,3,a", neutral: "c:2,4,k"})
            self.assertCountEqual(list(shared.scans.values()),
                                  [f"FF3|{alliance}|a|c:1,2,1,1,", f"FF3|{neutral}|c|c:2,2,1,1,", f"FF3|{horde}|c|c:2,2,1,1,"])
        # Never attach the older source's sales to a newer legacy pack without them.
        lua.execute(site_link.merge_packs([a, dated(horde, 12, "c:2", include=False)]))
        self.assertEqual(dict(lua.globals().ForeverFlipShared.sales.items()), {alliance: "c:1,3,a"})

    def test_plans_file_reads_back_as_lua(self):
        text = site_link.plans_file([{"id": 7, "title": 'Cloth "run"', "state": "active", "scope": "EU Normal-Alliance",
                                      "items": [{"item": 2589, "action": "buy_and_sell", "quantity": 40,
                                                 "max_price": 900, "target": 1500}]}], 1000)
        plans = ffscan.lua_assignment(text, "ForeverFlipPlans")
        self.assertEqual(plans["generated"], 1000)
        first = plans["plans"][0]
        self.assertEqual((first["id"], first["title"], first["scope"]), (7, 'Cloth "run"', "EU Normal-Alliance"))
        self.assertEqual(first["items"][0], {"item": 2589, "action": "buy_and_sell", "quantity": 40, "max": 900,
                                             "target": 1500})

    def test_plans_file_carries_the_sites_stock_rows_and_drops_bad_ones(self):
        text = site_link.plans_file([], 1000, [
            {"scope": "EU Normal-Alliance", "item": 2589, "held": 40, "cost": 36000, "expired": 1},
            {"scope": "EU Normal-Alliance", "item": 2590, "held": "x", "cost": 1, "expired": 0},
            {"scope": "EU Normal-Alliance", "item": 2591, "held": 0, "cost": 1, "expired": 0}])
        plans = ffscan.lua_assignment(text, "ForeverFlipPlans")
        self.assertEqual(plans["sells"], [{"scope": "EU Normal-Alliance", "item": 2589, "held": 40, "cost": 36000,
                                           "expired": 1}])
        self.assertNotIn("sells", site_link.plans_file([], 1000))

    def test_journal_rows_name_no_character_and_skip_what_the_site_cannot_place(self):
        chars = site_link.read_chars(SAVED)
        self.assertEqual(set(chars), {"EU Normal-Lasqa", "Other Server Realm-Lasqa"})
        rows, newest = site_link.journal_entries(chars, b"k" * 32, {})
        self.assertEqual([(r["kind"], r["scope"], r["item"], r["units"]) for r in rows],
                         [("buy", "EU Normal-Alliance", 2589, 40), ("post", "EU Normal-Alliance", 2589, 40)])
        self.assertEqual(rows[0]["plan"], 7)
        self.assertNotIn("plan", rows[1])
        self.assertEqual(rows[0]["char"], site_link.char_id(b"k" * 32, "EU Normal-Lasqa"))
        self.assertNotEqual(rows[0]["char"], site_link.char_id(b"j" * 32, "EU Normal-Lasqa"))
        self.assertNotIn("Lasqa", repr(rows))
        self.assertEqual(newest, {"EU Normal-Lasqa": 200})
        again, _ = site_link.journal_entries(chars, b"k" * 32, newest)
        self.assertEqual([r["kind"] for r in again], ["post"])  # the newest second again; the site drops repeats

    def test_journal_never_invents_a_market_for_ambiguous_mail_or_unknown_realms(self):
        buy = dict(at=100, kind="buy", key="c:7", scope="EU Normal-Alliance", qty=1, amount=10)
        sale = dict(at=200, kind="sell", key="c:7", qty=1, amount=20)
        other = dict(buy, at=300, scope="EU Normal-Neutral")
        for entries in [[buy, sale, other], [other, sale, buy]]:
            rows, _ = site_link.journal_entries({"a": {"journal": entries}}, b"s", {})
            self.assertCountEqual([r["scope"] for r in rows], [buy["scope"], other["scope"]])
        rows, _ = site_link.journal_entries({"a": {"journal": [buy, dict(sale, scope="Unknown-Alliance")]}}, b"s", {})
        self.assertEqual([r["kind"] for r in rows], ["buy"])

    def test_journal_distinguishes_same_second_events_and_replays_the_same_ordinals(self):
        sale = dict(at=200, kind="sell", key="c:7", scope="EU Normal-Alliance", qty=1, amount=20)
        entries = [dict(sale, at=100), sale, dict(sale, scope="EU Normal-Neutral"), dict(sale)]
        chars = {"a": {"journal": entries}}
        rows, sent = site_link.journal_entries(chars, b"s", {})
        self.assertEqual([r["occurrence"] for r in rows], [1, 1, 1, 2])
        entries.pop(0)
        entries.append(dict(sale))
        retry, _ = site_link.journal_entries(chars, b"s", sent)
        self.assertEqual(retry[:-1], rows[1:])
        self.assertEqual(retry[-1]["occurrence"], 3)

    def test_an_entry_booked_late_behind_a_newer_one_is_sent(self):
        sale = dict(at=200, kind="sell", key="c:7", scope="EU Normal-Alliance", qty=1, amount=20)
        cancel = dict(sale, at=150, kind="cancel")
        entries = [dict(sale, at=100), dict(cancel), sale]
        chars = {"a": {"journal": entries}}
        _, sent = site_link.journal_entries(chars, b"s", {})
        entries.append(dict(cancel))  # the addon books it with the time of the click
        rows, newest = site_link.journal_entries(chars, b"s", sent)
        self.assertEqual([(r["kind"], r["at"], r["occurrence"]) for r in rows], [("sell", 200, 1), ("cancel", 150, 2)])
        self.assertEqual(newest, {"a": 200})


class Exchange(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = pathlib.Path(self.tmp.name)
        self.game, self.folder = root / "game", root / "config"
        self.folder.mkdir()
        saved = self.game / "WTF" / "Account" / "A" / "SavedVariables"
        saved.mkdir(parents=True)
        self.saved = saved / "ForeverFlip.lua"
        self.saved.write_text(SAVED, encoding="utf-8")
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def test_seven_days_of_prices_need_no_account_and_keep_a_newer_installed_house(self):
        game = self.game
        alliance, neutral = "EU Normal-Alliance", "EU Normal-Neutral"
        report = {}
        def free(_site, path, token=None, **_):
            self.assertIsNone(token)
            self.assertTrue(path.startswith("/api/sync/free?"))
            query = parse_qs(urlsplit(path).query)
            self.calls.append((query["region"][0], query["house"][0]))
            codes = [f"FF3|{scope}|3c|c:1,a,9,1," for scope in (alliance, neutral)]
            return {"scope": alliance, "at": 120, "official": pack({alliance: 120, neutral: 120}, codes)}
        installed = game / "Interface/AddOns/ForeverFlip_Official/Data.lua"
        installed.parent.mkdir(parents=True)
        installed.write_text(pack({neutral: 500}, [f"FF3|{neutral}|dw|c:2,a,9,1,"]), encoding="utf-8")
        with patch.object(site_link, "_call", side_effect=free):
            done = site_link.free_prices(game, "https://example.test", {alliance, neutral}, report=report)
        self.assertEqual(self.calls, [("eu", "111")])  # the faction pack carried the neutral house
        self.assertEqual(done, {"houses": 2, "at": 120})
        self.assertEqual(report["installed"], True)
        self.assertEqual(report["price_times"], {alliance: 120, neutral: 500})
        self.assertEqual(set(report["price_counts"]), {alliance, neutral})
        merged = ffscan.read_price_pack(installed.read_text(encoding="utf-8"), installed=True)
        self.assertEqual((merged[alliance][0], merged[neutral][0]), (120, 500))
        with patch.object(site_link, "_call", side_effect=site_link.LinkError("The site answered 404")):
            with self.assertRaises(site_link.LinkError):
                site_link.free_prices(game, "https://example.test", {alliance})

    def test_public_download_accepts_seven_days_and_rejects_longer_or_hourly_history(self):
        home, neutral = "EU Normal-Alliance", "EU Normal-Neutral"
        days = "/".join(f"{i}.9.a.1.0" for i in range(7))
        def feed(history):
            return {"at": 120, "official": pack({home: 120, neutral: 120}, [
                f"FF3|{home}|3c|c:1,a,9,1,{days}", f"FF3|{neutral}|3c|c:2,b,9,1,{history}"])}
        data = self.game / "Interface/AddOns/ForeverFlip_Official/Data.lua"
        session = helper.SyncSession(self.game, "o/r", {}, self.folder / "state.json", None, False)
        with patch.object(helper.edition, "FULL", False), patch.object(site_link, "load_token") as token, \
                patch.object(helper, "my_scopes", return_value={home}), \
                patch.object(site_link, "_call", return_value=feed(days)) as call:
            session.download_site_prices()
            token.assert_not_called()
            self.assertEqual(call.call_args.args[1], "/api/sync/free?region=eu&house=111&hours=1")
            hours = "//hp.e" + ".rs" * 24  # a price by hour of day sums up two weeks and names no day
            call.return_value = feed(days + hours)
            session.download_site_prices()
            original = data.read_bytes()
            self.assertIn((days + hours).encode(), original)
            for extra in (days + "/7.9.a.1.0", "t.9.a.1.0", "07.9.a.1.0", "//0.a", "//fr.1.1", "//fc.1.1.1",
                          hours + "/0.a", hours + "/sh.0.1", "//fr.1.1/" + hours[2:], "7.9.a.1.0" + hours):
                with self.subTest(extra=extra):
                    call.return_value = feed(extra)
                    # The same bytes may already have passed the linked build's checks.
                    site_link._prices(call.return_value["official"])
                    with self.assertRaisesRegex(site_link.LinkError, "seven days"):
                        session.download_site_prices()
                    self.assertEqual(data.read_bytes(), original)

    def test_public_download_reopens_with_the_installed_totals_and_skips_identical_writes(self):
        state_file = self.folder / "state.json"
        home, neutral = "EU Normal-Alliance", "EU Normal-Neutral"
        text = pack({home: 120, neutral: 100}, [f"FF3|{home}|3c|c:1,a,9,1,;c:2,b,9,1,",
                                              f"FF3|{neutral}|2s|c:3,c,9,1,"])
        session = helper.SyncSession(self.game, "o/r", {}, state_file, None, False)
        feed = {"official": text, "at": 120, "scope": home}
        with patch.object(helper, "my_scopes", return_value={home, neutral}), \
                patch.object(site_link, "_call", return_value=feed) as call:
            self.assertIn("Restart WoW", session.download_free_prices())
            state = helper.load_json(state_file, {})
            report = helper.community_report(state)
            self.assertIn("Installed · 3 prices · 2 auction houses", report["website"])
            self.assertNotIn("Restart", report["website"])
            self.assertEqual(report["markets"][home]["prices"], 2)
            self.assertEqual(report["markets"][neutral]["price_time"], helper._when(100))
            self.assertNotIn("ok_at", state["site"])
            session = helper.SyncSession(self.game, "o/r", state, state_file, None, False)
            with patch.object(site_link, "write_official", side_effect=AssertionError("identical write")), \
                    patch.object(ffscan, "read_price_pack", side_effect=AssertionError("reparsed identical pack")):
                self.assertIn("Up to date", session.download_free_prices())
            self.assertEqual(call.call_count, 2)
            call.side_effect = site_link.LinkError("no response")
            with self.assertRaisesRegex(site_link.LinkError, "no response"):
                session.download_free_prices()
            after = helper.community_report(helper.load_json(state_file, {}))
            self.assertIn("no response", after["website"])
            self.assertEqual(after["markets"], report["markets"])
            call.side_effect = busy = site_link.Busy("the site is busy; try again in 50 minutes")
            busy.retry_after = 3000
            with self.assertRaises(site_link.LinkError) as caught:
                session.download_free_prices()
            self.assertEqual(helper.wait_of(caught.exception), 3000)

    def test_public_download_rechecks_market_and_timestamp_including_cached_packs(self):
        home, neutral = "EU Normal-Alliance", "EU Normal-Neutral"
        text = pack({home: 120, neutral: 130}, [f"FF3|{home}|3c|c:1,a,9,1,", f"FF3|{neutral}|3m|c:3,c,9,1,"])
        site_link._prices(text, {home, neutral})
        with self.assertRaises(ValueError):
            site_link._prices(text, {neutral})
        for reply in [{"at": 120}, {"at": 130, "house": 117}, {"at": 130, "region": "us"}]:
            with self.subTest(reply=reply), patch.object(site_link, "_call", return_value=dict(reply, official=text)), \
                    self.assertRaises(site_link.LinkError):
                site_link.free_prices(self.game, "https://example.test", {home})
        self.assertFalse((self.game / "Interface/AddOns/ForeverFlip_Official").exists())

    def test_public_download_cannot_reuse_an_unconfirmed_or_replaced_file(self):
        home = 'EU Normal-Alliance'
        text = pack({home: 120}, [f'FF3|{home}|3c|c:1,a,9,1,'])
        site_link.write_official(self.game, [ffscan.read_price_pack(text)])
        data = self.game / 'Interface/AddOns/ForeverFlip_Official/Data.lua'
        with patch.object(site_link, '_call', return_value={'unchanged': 'wrong', 'at': 120}):
            with self.assertRaisesRegex(site_link.LinkError, 'confirm'):
                site_link.free_prices(self.game, 'https://s', {home})
        self.assertEqual(data.read_text(), text)

        def replace(_site, path, **_):
            data.write_text('another process wrote this')
            return {'at': 120, 'unchanged': parse_qs(urlsplit(path).query)['digest'][0]}

        with patch.object(site_link, '_call', side_effect=replace):
            with self.assertRaisesRegex(site_link.LinkError, 'changed during'):
                site_link.free_prices(self.game, 'https://s', {home})
        self.assertEqual(data.read_text(), 'another process wrote this')

    def test_public_download_preserves_hourly_history_at_the_same_time(self):
        home = "EU Normal-Alliance"
        profile = "hp.e" + ".rs" * 24
        hourly = pack({home: 120}, [f"FF3|{home}|3c|c:1,a,9,1,t.9.a.1.0//fc.1.1.1/{profile}/sh.0.1/0.a"])
        weekly = pack({home: 120}, [f"FF3|{home}|3c|c:1,a,9,1,"])
        site_link.write_official(self.game, [ffscan.read_price_pack(hourly)])
        with patch.object(site_link, "_call", return_value={"official": weekly, "at": 120}) as request:
            site_link.free_prices(self.game, "https://example.test", {home})
            self.assertNotIn("digest", request.call_args.args[1])
            # A free pack that carries the hours of day still has less than the installed month.
            hours = pack({home: 120}, [f"FF3|{home}|3c|c:1,a,9,1,//{profile}"])
            request.return_value = {"official": hours, "at": 120}
            site_link.free_prices(self.game, "https://example.test", {home})
            self.assertEqual((self.game / "Interface/AddOns/ForeverFlip_Official/Data.lua").read_text(), hourly)
        self.assertEqual((self.game / "Interface/AddOns/ForeverFlip_Official/Data.lua").read_text(), hourly)

    def test_installed_free_hours_are_confirmed_and_outlive_a_pack_without_them(self):
        home = "EU Normal-Alliance"
        hours = pack({home: 120}, [f"FF3|{home}|3c|c:1,a,9,1,0.9.a.1.0//hp.e" + ".rs" * 24])
        plain = pack({home: 120}, [f"FF3|{home}|3c|c:1,a,9,1,0.9.a.1.0"])
        data = self.game / "Interface/AddOns/ForeverFlip_Official/Data.lua"
        site_link.write_official(self.game, [ffscan.read_price_pack(hours)])
        digest = hashlib.sha256(hours.encode()).hexdigest()
        with patch.object(site_link, "_call", return_value={"unchanged": digest, "at": 120}) as request:
            site_link.free_prices(self.game, "https://example.test", {home})
            self.assertIn("digest=" + digest, request.call_args.args[1])
            request.return_value = {"official": plain, "at": 120}
            site_link.free_prices(self.game, "https://example.test", {home})
        self.assertEqual(data.read_text(), hours)

    def test_public_factions_download_together_before_requesting_missing_neutral_prices(self):
        requests = []
        together = threading.Barrier(2, timeout=3)
        alliance, horde, neutral = "EU Normal-Alliance", "EU Normal-Horde", "EU Normal-Neutral"

        def fetch(_site, path, **_):
            house = int(parse_qs(urlsplit(path).query)["house"][0])
            requests.append(house)
            name = {111: alliance, 114: horde}[house]
            together.wait()
            stamp = 100 if name == alliance else 120
            names = [name, neutral]
            text = pack(dict.fromkeys(names, stamp),
                        [f"FF3|{s}|{ffscan.enc36(stamp)}|c:1,a,9,1," for s in names])
            return {"scope": name, "official": text, "at": stamp}

        report = {}
        with patch.object(site_link, "_call", side_effect=fetch):
            site_link.free_prices(self.game, "https://s", {alliance, horde, neutral}, report=report)
        self.assertCountEqual(requests, [111, 114])
        self.assertEqual(report["price_times"], {alliance: 100, horde: 120, neutral: 120})

    def test_prices_the_site_is_still_preparing_are_waited_for(self):
        home = "EU Normal-Alliance"
        text = pack({home: 100}, [f"FF3|{home}|{ffscan.enc36(100)}|c:1,a,9,1,"])
        def preparing(*_a, **_k):
            return urllib.error.HTTPError("u", 503, "Service Unavailable", {}, io.BytesIO(
                b"prices are being prepared, try again in a minute"))
        ready = io.BytesIO(json.dumps({"scope": home, "official": text, "at": 100}).encode())
        ready.headers = {}
        clock, said = Clock(), []
        with patch.object(site_link.time, "sleep", clock.sleep), patch.object(site_link.time, "monotonic", clock):
            with patch.object(site_link.urllib.request, "urlopen", side_effect=[preparing(), ready]):
                self.assertEqual(site_link.free_prices(self.game, "https://s", {home}, progress=said.append)["at"], 100)
            self.assertIn(f"Preparing {home} prices…", said)
            with patch.object(site_link.urllib.request, "urlopen", side_effect=[preparing() for _ in range(30)]) as asked, \
                    self.assertRaisesRegex(site_link.LinkError, "still preparing"):
                site_link.free_prices(self.game, "https://s", {home})
            self.assertLessEqual(asked.call_count, 12)  # the site takes 24 an hour from one address
            down = urllib.error.HTTPError("u", 503, "Service Unavailable", {}, io.BytesIO(b"<html>maintenance"))
            with patch.object(site_link.urllib.request, "urlopen", side_effect=down) as asked, \
                    self.assertRaisesRegex(site_link.LinkError, "answered 503"):
                site_link.free_prices(self.game, "https://s", {home})
            self.assertEqual(asked.call_count, 1)

    def test_automatic_and_manual_downloads_follow_only_this_installs_characters(self):
        game = self.game / "_forever_"
        state = {}
        def account(account_id, name, realm, home):
            path = game / "WTF/Account" / account_id
            (path / "93" / (name + "-Surname")).mkdir(parents=True)
            (path / "SavedVariables").mkdir()
            (path / "SavedVariables/ForeverFlip.lua").write_text(
                'ForeverFlipData={["markets"]={["KR Normal-Alliance"]={}},["chars"]={'
                f'["{realm}-{name}"]={{["homeScope"]="{home}"}}' + '}}')
        account("private1", "First", "EU Normal", "EU Normal-Alliance")
        account("private2", "Second", "US Normal", "US Normal (HC)-Horde")
        account("private3", "Third", "EU Normal", "EU Normal-Alliance")
        expected = {("eu", "111"): "EU Normal-Alliance", ("us", "115"): "US Hardcore-Horde",
                    ("eu", "117"): "EU Normal-Neutral", ("us", "118"): "US Hardcore-Neutral"}
        session = helper.SyncSession(game, "o/r", state, self.folder / "state.json", None, False, download_only=True)
        def feed(_site, path, **_):
            query = parse_qs(urlsplit(path).query)
            self.assertEqual(query["history_days"], ["30"])
            self.assertFalse(query.keys() - {"since", "digest", "region", "house", "history_days", "prices_only", "estimates", "hours"})
            self.assertEqual(query["hours"], ["1"])
            key = query["region"][0], query["house"][0]
            self.calls.append(key)
            scope = expected[key]
            text = pack({scope: 120}, [f"FF3|{scope}|3c|c:1,a,9,1,t.8.9.1.0//0.a/n.b"])
            return {"scope": scope, "at": 120, "official": None if "digest" in query else text}
        with patch.object(helper, "config_dir", return_value=self.folder), \
                patch.object(site_link, "load_token", return_value="token"), \
                patch.object(site_link, "_call", side_effect=feed), patch.object(site_link, "time") as clock:
            clock.time.return_value = 120
            self.assertEqual(session.site_pass()["houses"], 4)
            self.assertCountEqual(self.calls, expected)
            self.assertEqual(set(state["site"]["price_times"]), set(expected.values()))
            self.assertIn("Installed", state["site"]["price_result"])
            self.assertIn("latest", state["site"]["price_result"])
            self.calls.clear()
            (game / "WTF/Account/private2/93/Second-Surname").rmdir()
            session.download_site_prices()
        self.assertEqual(self.calls, [("eu", "111"), ("eu", "117")])
        installed = (game / "Interface/AddOns/ForeverFlip_Official/Data.lua").read_text()
        self.assertEqual(set(ffscan.read_price_pack(installed)), {"EU Normal-Alliance", "EU Normal-Neutral"})
        self.assertIn("t.8.9.1.0//0.a/n.b", installed)

    def test_estimates_follow_the_installed_addon_even_at_the_same_snapshot(self):
        scope, state = "EU Normal-Alliance", {}
        toc = self.game / "Interface/AddOns/ForeverFlip/ForeverFlip.toc"
        data = self.game / "Interface/AddOns/ForeverFlip_Official/Data.lua"
        toc.parent.mkdir(parents=True)
        released = "## Version: 3.8.0\nModules\\Deals.lua\n"
        current = released + "Modules\\DealChance.lua\n"
        tags = {1: "fc.1.2.k", 2: "fr.1.k"}

        def feed(_site, path, **_):
            query = parse_qs(urlsplit(path).query)
            self.assertEqual(query["estimates"], [str(expected)])
            text = pack({scope: 120}, [f"FF3|{scope}|3c|c:1,a,9,1,//{tags[expected]}"])
            digest = hashlib.sha256(text.encode()).hexdigest()
            return {"scope": scope, "at": 120, "official": None if query.get("digest") == [digest] else text}

        args = (self.game, self.folder, "https://s", "tok", state, {scope}, [])
        with patch.object(site_link, "_call", side_effect=feed), patch.object(site_link.time, "time", return_value=125):
            for manifest, expected, changed in ((None, 2, True), (released, 1, True), (current, 2, True),
                                                (current, 2, False), (released, 1, True)):
                with self.subTest(manifest=manifest, changed=changed):
                    if manifest:
                        toc.write_text(manifest, encoding="utf-8-sig")
                    result = site_link.exchange(*args, prices_only=True)
                    self.assertEqual(result["installed"], changed)
                    scan = ffscan.read_price_pack(data.read_text(encoding="utf-8"))[scope][1]
                    self.assertTrue(scan.endswith("//" + tags[expected]))

    def test_a_delayed_cache_in_the_other_format_cannot_install_its_companion(self):
        home, neutral = "EU Normal-Alliance", "EU Normal-Neutral"
        toc = self.game / "Interface/AddOns/ForeverFlip/ForeverFlip.toc"
        cache = self.folder / site_link.PACKS / "eu-111.lua"
        installed = self.game / "Interface/AddOns/ForeverFlip_Official/Data.lua"

        def dated(tag, home_at, neutral_at):
            return pack({home: home_at, neutral: neutral_at}, [
                f"FF3|{home}|{ffscan.enc36(home_at)}|c:1,a,9,1,//{tag}",
                f"FF3|{neutral}|{ffscan.enc36(neutral_at)}|c:2,b,9,1,//{tag}",
            ])

        # The cached neutral row is newer than the faction row, so a timestamp-only
        # check would ask with the old cache's maximum and accept it unchanged.
        old_cache = {1: "fr.1.k", 2: "fc.1.2.k"}
        current = {1: "fc.2.3.k", 2: "fr.2.k"}
        self.addCleanup(setattr, site_link, "_skew", 0.0)
        for expected in (1, 2):
            with self.subTest(estimates=expected):
                self.folder.joinpath(site_link.PACKS).mkdir(parents=True, exist_ok=True)
                cache.write_text(dated(old_cache[expected], 220, 300), encoding="utf-8")
                if expected == 1:
                    toc.parent.mkdir(parents=True, exist_ok=True)
                    toc.write_text("## Version: 3.8.0\nModules\\Deals.lua\n", encoding="utf-8-sig")
                else:
                    toc.unlink(missing_ok=True)
                state = {}
                response = dated(current[expected], 240, 250)
                requests = []

                def feed(_site, path, **_):
                    query = parse_qs(urlsplit(path).query)
                    requests.append(query)
                    self.assertEqual(query["estimates"], [str(expected)])
                    # A stale cache would request 300 and receive no body. A
                    # format-aware read must retry from zero and take this pack.
                    since = int(query["since"][0])
                    return {"scope": home, "at": 300 if since else 250,
                            "official": None if since else response}

                with patch.object(site_link, "_call", side_effect=feed), \
                        patch.object(site_link.time, "time", return_value=500):
                    result = site_link.exchange(self.game, self.folder, "https://s", "tok", state,
                                                {home}, [], prices_only=True)
                self.assertTrue(result["installed"])
                self.assertEqual(requests[0]["since"], ["0"])
                text = installed.read_text(encoding="utf-8")
                self.assertIn("//" + current[expected].split(".", 1)[0] + ".", text)
                self.assertNotIn("//" + old_cache[expected].split(".", 1)[0] + ".", text)
                rows = ffscan.read_price_pack(text)
                self.assertEqual((rows[home][0], rows[neutral][0]), (240, 250))

    def test_bad_or_mixed_estimates_never_replace_a_working_pack(self):
        scope = "EU Normal-Alliance"
        data = self.game / "Interface/AddOns/ForeverFlip_Official/Data.lua"
        data.parent.mkdir(parents=True, exist_ok=True)
        original = pack({scope: 120}, [f"FF3|{scope}|3c|c:1,a,9,1,//fr.1.k"])
        data.write_text(original, encoding="utf-8")
        for value in (42, pack({scope: 121}, [f"FF3|{scope}|3d|c:1,a,9,1,//fr.2.k;c:2,b,9,1,//fc.1.2.k"])):
            with self.subTest(value=type(value)), patch.object(site_link, "_call", return_value={
                "scope": scope, "at": 121, "official": value,
            }), patch.object(site_link.time, "time", return_value=125):
                with self.assertRaises(site_link.LinkError):
                    site_link.exchange(self.game, self.folder, "https://s", "tok", {}, {scope}, [], prices_only=True)
                self.assertEqual(data.read_text(encoding="utf-8"), original)

    def test_bundled_neutral_prices_are_not_downloaded_again_for_plans(self):
        home, neutral = "EU Normal-Alliance", "EU Normal-Neutral"
        state = {}
        text = pack({home: 120, neutral: 115}, [f"FF3|{s}|{ffscan.enc36(t)}|c:1,a,9,1,"
                                               for s, t in [(home, 120), (neutral, 115)]])
        def feed(_site, path, **_):
            query = parse_qs(urlsplit(path).query)
            self.calls.append(query["house"][0])
            if query["house"] == ["111"]:
                return {"scope": home, "at": 120, "official": None if "digest" in query else text}
            self.assertEqual(query["house"], ["117"])
            self.assertEqual(query["since"], ["115"])
            return {"scope": neutral, "at": 115, "official": None,
                    "plans": [{"id": 8, "title": "Gadgetzan", "state": "active", "items": []}]}
        args = (self.game, self.folder, "https://s", "tok", state, {neutral, home}, [])
        with patch.object(site_link, "_call", side_effect=feed), patch.object(site_link.time, "time", return_value=125):
            done = site_link.exchange(*args)
            self.assertEqual((done["houses"], done["plans"]), (2, 1))
            self.assertEqual(self.calls, ["111", "117"])
            self.calls.clear()
            self.assertFalse(site_link.exchange(*args, prices_only=True)["installed"])
            self.assertEqual(self.calls, ["111"])
        self.assertEqual(state["site"]["price_times"], {home: 120, neutral: 115})

    def test_unpublished_companion_does_not_prevent_a_faction_price_update(self):
        home, neutral = "EU Normal-Alliance", "EU Normal-Neutral"
        state = {}
        replies = [{"scope": home, "at": 120, "official": pack({home: 120}, [f"FF3|{home}|3c|c:1,a,9,1,"])},
                   {"scope": neutral, "at": None, "official": None}]
        with patch.object(site_link, "_call", side_effect=replies), patch.object(site_link.time, "time", return_value=125):
            result = site_link.exchange(self.game, self.folder, "https://s", "tok", state,
                                        {home, neutral}, [], prices_only=True)
        self.assertTrue(result["installed"])
        self.assertEqual(state["site"]["price_times"], {home: 120})

    def test_a_house_the_site_has_nothing_for_does_not_hold_back_the_others(self):
        home, other = "EU Normal-Alliance", "EU Hardcore-Alliance"
        state, data = {}, self.game / "Interface/AddOns/ForeverFlip_Official/Data.lua"
        published, stamp = {other}, 100

        def feed(_site, path, **_):
            house = parse_qs(urlsplit(path).query)["house"][0]
            scope = {"111": home, "112": other}[house]
            if scope == other and other not in published:
                return {"scope": scope, "at": None, "official": None}
            return {"scope": scope, "at": stamp,
                    "official": pack({scope: stamp}, [f"FF3|{scope}|{ffscan.enc36(stamp)}|c:1,a,9,1,"])}
        session = helper.SyncSession(self.game, "o/r", state, self.folder / "state.json", None, False, download_only=True)
        lines = []
        with patch.object(helper, "config_dir", return_value=self.folder), patch.object(helper, "log", lines.append), \
                patch.object(helper, "my_scopes", return_value={home, other}), \
                patch.object(site_link, "load_token", return_value="token"), \
                patch.object(site_link, "_call", side_effect=feed), patch.object(site_link.time, "time", return_value=150):
            session.site_pass()
            published.clear()
            stamp = 120
            session.site_pass()
            installed = ffscan.read_price_pack(data.read_text(encoding="utf-8"))
            self.assertEqual({k: v[0] for k, v in installed.items()}, {home: 120, other: 100})  # its last prices stay
            self.assertEqual(state["site"]["price_times"], {home: 120, other: 100})
            session.site_pass()
            self.assertEqual(sum("no prices are published" in line for line in lines), 1, lines)
            self.assertIn("no site prices now for EU Hardcore (Alliance)", session.download_site_prices())
            data.unlink()
            state.clear()
            session.site_pass()
        self.assertEqual(set(ffscan.read_price_pack(data.read_text(encoding="utf-8"))), {home})

    def test_expired_neutral_cache_cannot_block_a_new_faction_snapshot(self):
        home, neutral = "EU Normal-Alliance", "EU Normal-Neutral"
        state = {}
        def feed(scope, stamp):
            return {"scope": scope, "at": stamp, "official": pack({scope: stamp},
                    [f"FF3|{scope}|{ffscan.enc36(stamp)}|c:1,a,9,1,"])}
        later = ffscan.MAX_AGE + 125
        args = (self.game, self.folder, "https://s", "tok", state, {home, neutral}, [])
        replies = [feed(home, 120), feed(neutral, 110), feed(home, later), {"scope": neutral, "at": None}]
        with patch.object(site_link, "_call", side_effect=replies), patch.object(site_link.time, "time") as clock:
            clock.return_value = 125
            self.assertEqual(site_link.exchange(*args, prices_only=True)["houses"], 2)
            clock.return_value = later
            self.assertEqual(site_link.exchange(*args, prices_only=True)["houses"], 1)
        self.assertEqual(state["site"]["price_times"], {home: later})

    def test_new_faction_snapshot_keeps_a_newer_cached_companion(self):
        home, neutral = "EU Normal-Alliance", "EU Normal-Neutral"
        state = {}
        first = pack({home: 100, neutral: 130}, [
            f"FF3|{home}|{ffscan.enc36(100)}|c:1,a,9,1,",
            f"FF3|{neutral}|{ffscan.enc36(130)}|c:2,b,9,1,",
        ])
        (self.folder / site_link.PACKS).mkdir(parents=True)
        site_link._write(self.folder / site_link.PACKS / "eu-111.lua", first)
        newer_home = pack({home: 140, neutral: 120}, [
            f"FF3|{home}|{ffscan.enc36(140)}|c:1,c,9,1,",
            f"FF3|{neutral}|{ffscan.enc36(120)}|c:2,d,9,1,",
        ])
        with patch.object(site_link, "_call", return_value={"scope": home, "at": 140, "official": newer_home}), \
                patch.object(site_link.time, "time", return_value=200):
            result = site_link.exchange(self.game, self.folder, "https://s", "tok", state,
                                        {home}, [], prices_only=True)
        self.assertTrue(result["installed"])
        installed = ffscan.read_price_pack(
            (self.game / "Interface/AddOns/ForeverFlip_Official/Data.lua").read_text())
        self.assertEqual(installed[home][0], 140)
        self.assertEqual(installed[neutral][0], 130)

    def test_a_pc_clock_an_hour_slow_takes_the_sites_new_snapshot_and_keeps_its_cache(self):
        from email.utils import formatdate
        home = "EU Normal-Alliance"
        state, pc, stamp = {}, 1_000_000, 1_000_000 + 3600
        official = pack({home: stamp}, [f"FF3|{home}|{ffscan.enc36(stamp)}|c:1,a,9,1,"])
        requests = []
        def reply(_site, path, *a, **k):
            requests.append(path)
            site_link._measure(formatdate(stamp + 60, usegmt=True))
            since = int(path.rsplit("since=", 1)[1].split("&")[0])
            return {"scope": home, "at": stamp, "official": None if since >= stamp else official}
        args = (self.game, self.folder, "https://s", "tok", state, {home}, [])
        self.addCleanup(setattr, site_link, "_skew", 0.0)
        with patch.object(site_link, "_call", reply), patch.object(site_link.time, "time", return_value=pc):
            self.assertEqual(site_link.exchange(*args, prices_only=True)["at"], stamp)
            self.assertNotIn("error", state["site"])
            self.assertEqual(state["site"]["clock_skew"], 3660)
            # A new run starts with no measurement: the saved offset keeps the cached pack usable.
            site_link._skew = 0.0
            site_link.exchange(*args, prices_only=True)
        self.assertIn(f"since={stamp}&digest=", requests[-1])

    def site(self, _site, path, body=None, token=None, **_):
        self.calls.append((path, body, token))
        if path.startswith("/api/sync/feed"):
            since = int(path.rsplit("since=", 1)[1].split("&")[0])
            return {"user": getattr(self, "user", "Alice"), "account": getattr(self, "account", "1:123"),
                    "scope": "EU Normal-Alliance", "at": 50, "track_listings": getattr(self, "track", False),
                    "official": None if since >= 50 else pack([("EU Normal-Alliance", 50)], ["FF1|EU Normal-Alliance|1e|c:1,a,9,1"]),
                    "plans": [{"id": 7, "title": "Cloth", "state": "active",
                               "items": [{"item": 2589, "action": "buy_and_sell", "quantity": 40, "max_price": 900,
                                          "target": 1500}]}]}
        if path == "/api/sync/journal":
            return {"added": len(body["entries"])}
        if path == "/api/sync/listings":
            return {"accepted": getattr(self, "accept", False)}
        if path == "/api/sync/listings/part":
            return getattr(self, "multipart_ack", {"accepted": getattr(self, "accept", False)})
        raise AssertionError(path)

    def run_pass(self, state, site="https://s", token="tok"):
        with patch.object(site_link, "_call", self.site):
            return site_link.exchange(self.game, self.folder, site, token, state, {"EU Normal-Alliance"},
                                      [self.saved])

    def test_feed_scopes_limit_private_uploads_and_allow_upgrade_without_new_save(self):
        profile = '["profile"] = {["at"] = 100, ["class"] = "MAGE", ["level"] = 60},\n'
        now = int(time.time())
        listings = '["ownedSnapshots"] = {["EU Normal-Alliance"] = {["at"] = %d, ["revision"] = 1, ["complete"] = true, ' \
                   '["rows"] = {["712"] = {["key"]="c:7", ["qty"]=1, ["price"]=55, ["expires"]=%d}}}},\n' % (now, now + 800)
        self.saved.write_text(SAVED.replace('["journal"]', profile + listings + '["journal"]', 1), encoding="utf-8")
        self.track = self.accept = True
        ordinary, state = self.site, {}

        def limited(site, path, body=None, token=None, **_):
            if path == "/api/sync/profile":
                self.calls.append((path, body, token))
                return {}
            response = ordinary(site, path, body, token)
            if path.startswith("/api/sync/feed"):
                response["sync_scope"] = scope
            return response

        self.site = limited
        for scope, expected in (("basic", []), ("journal", ["journal"]), ("listings", ["listings"]),
                                ("full", ["journal", "profile"]), ("full", []), ("basic", [])):
            with self.subTest(scope=scope):
                self.calls.clear()
                self.run_pass(state)
                self.assertEqual([url.split("/")[-1] for url, body, _ in self.calls if body], expected)
        scope = "unknown"
        with self.assertRaises(site_link.LinkError):
            self.run_pass(state)

    def test_what_the_site_skipped_goes_up_once_the_plan_allows_it(self):
        ordinary, state, answer = self.site, {}, {}

        def planned(site, path, body=None, token=None, **_):
            response = ordinary(site, path, body, token)
            if path.startswith("/api/sync/feed") and scope:
                response["sync_scope"] = scope
            return {**response, **answer} if path == "/api/sync/journal" else response

        def uploads():
            return [len(body["entries"]) for path, body, _ in self.calls if path == "/api/sync/journal"]

        self.site = planned
        # A Sync without upload scopes counted every answer as stored, also on a plan without the journal.
        scope = None
        self.run_pass(state)
        del state["site"]["upload_scope"]
        for scope, expected in (("basic", []), ("journal", [2]), ("journal", [])):
            with self.subTest(scope=scope):
                self.calls.clear()
                self.run_pass(state)
                self.assertEqual(uploads(), expected)
        # The plan ends between the feed and the upload.
        state, answer = {}, {"skipped": True, "sync_scope": "basic", "added": 0}
        with self.assertRaisesRegex(site_link.LinkError, "settings changed"):
            self.run_pass(state)
        self.assertFalse(state["site"].get("read") or state["site"]["journal"])
        answer = {}
        self.calls.clear()
        self.assertEqual((self.run_pass(state)["sent"], uploads()), (2, [2]))

    def test_a_skipped_character_is_sent_again(self):
        with patch.object(site_link, "_call", return_value={"skipped": True, "sync_scope": "journal", "stored": 0}):
            link = {}
            with self.assertRaisesRegex(site_link.LinkError, "settings changed"):
                site_link._send_profiles("https://s", "tok", "agent", link, self.saved, b"key", rows=[{"level": 60}])
            self.assertEqual(link["profiles"], {})

    def test_prices_and_plans_come_in_and_the_journal_goes_out_once(self):
        state = {}
        with patch.object(site_link, "read_chars", wraps=site_link.read_chars) as read:
            done = self.run_pass(state)
            read.assert_called_once_with(SAVED)
        self.assertEqual(done, {"houses": 1, "official": True, "plans": 1, "sent": 2})
        addons = self.game / "Interface" / "AddOns"
        self.assertIn("FF1|EU Normal-Alliance|1e|c:1,a,9,1", (addons / "ForeverFlip_Official" / "Data.lua").read_text(encoding="utf-8"))
        self.assertIn("Data.lua", (addons / "ForeverFlip_Official" / "ForeverFlip_Official.toc").read_text())
        plans = ffscan.lua_assignment((addons / "ForeverFlip_Shared" / "Plans.lua").read_text(encoding="utf-8"),
                                      "ForeverFlipPlans")
        self.assertEqual(plans["plans"][0]["scope"], "EU Normal-Alliance")
        self.assertTrue(all(token == "tok" for _, _, token in self.calls))
        self.assertTrue(any("region=eu&house=111&since=0" in path for path, _, _ in self.calls))

        self.calls.clear()
        done = self.run_pass(state)
        self.assertEqual(done, {"houses": 1, "official": False, "plans": 1, "sent": 0})
        self.assertTrue(any("since=50&digest=" in path for path, _, _ in self.calls))
        self.assertFalse(any(path == "/api/sync/journal" for path, _, _ in self.calls))
        self.assertIn("Site: prices, plans and journal exchanged", "\n".join(helper.community_status(state)))

    def test_price_build_polls_the_same_house_before_installing_or_uploading(self):
        state = {}
        pending = {"pending": True, "region": "eu", "house": 111}
        ready = self.site("https://s", "/api/sync/feed?since=0")
        progress = []
        args = (self.game, self.folder, "https://s", "tok", state, {"EU Normal-Alliance"}, [self.saved])
        with patch.object(site_link, "_call", side_effect=[pending, ready, {}]) as call, \
                patch.object(site_link.time, "sleep") as pause:
            self.assertEqual(site_link.exchange(*args, progress=progress.append)["sent"], 2)
            pause.assert_called_once_with(5)
            self.assertEqual(call.call_args_list[0], call.call_args_list[1])
            self.assertEqual(call.call_args_list[2].args[1], "/api/sync/journal")
        self.assertEqual(progress, ["Downloading EU Normal-Alliance prices…", "Preparing EU Normal-Alliance prices…",
                                    "Checking EU Normal-Alliance prices…", "Saving prices…"])
        before = repr(state)
        with patch.object(site_link, "_call", return_value=pending), \
                patch.object(site_link.time, "monotonic", side_effect=[0, 605]):
            with self.assertRaisesRegex(site_link.LinkError, "still preparing"):
                site_link.exchange(*args)
        self.assertEqual(repr(state), before)

    def test_missing_roster_leaves_prices_plans_and_private_state_intact(self):
        state = {"site": {"read": {"saved": [10, 20]}, "destination": "old"}}
        before = repr(state)
        with patch.object(site_link, "_call", side_effect=AssertionError), \
                patch.object(site_link, "write_plans", side_effect=AssertionError):
            args = (self.game, self.folder, "https://s", "token", state, set(), [self.saved])
            self.assertEqual(site_link.exchange(*args)["houses"], 0)
            with self.assertRaisesRegex(site_link.LinkError, "/reload"):
                site_link.exchange(*args, prices_only=True)
        self.assertEqual(repr(state), before)

    def test_read_only_site_pass_keeps_private_upload_checkpoints(self):
        state = {"site": {"read": {"saved": [10, 20]}, "destination": "old"}}
        with patch.object(site_link, "_call", self.site):
            done = site_link.exchange(self.game, self.folder, "https://s", "token", state, {"EU Normal-Alliance"}, [])
        self.assertEqual(done, {"houses": 1, "official": True, "plans": 1, "sent": 0})
        self.assertEqual(state["site"]["read"], {"saved": [10, 20]})
        self.assertEqual(state["site"]["destination"], "old")
        self.assertFalse((self.folder / site_link.SECRET_FILE).exists())
        self.assertNotIn("journal exchanged", "\n".join(helper.community_status(state)))

    def test_revoked_token_empties_site_plans_on_each_game_and_keeps_market_prices(self):
        other, missing = self.folder / "other", self.folder / "missing"
        config = {"installs": [{"game": str(game)} for game in (self.game, other, missing)]}
        for game in (self.game, other):
            site_link.write_plans(game, [{"title": "Private plans"}], 123)
            (game / "Interface/AddOns/ForeverFlip_Shared/Data.lua").write_text("-- prices")
        session = helper.SyncSession(self.game, "o/r", {}, self.folder / "state.json", None, False, config)
        with patch.object(helper, "config_dir", return_value=self.folder), \
                patch.object(site_link, "load_token", return_value="token"), \
                patch.object(site_link, "exchange", side_effect=site_link.SignedOut("expired")), \
                patch.object(site_link.github_login, "forget") as forget:
            session.site_pass()
            forget.assert_called_once_with(self.folder, site_link.TOKEN_FILE)
        for game in (self.game, other):
            shared = game / "Interface/AddOns/ForeverFlip_Shared"
            self.assertNotIn("Private plans", (shared / "Plans.lua").read_text())
            self.assertEqual((shared / "Data.lua").read_text(), "-- prices")
        self.assertFalse(missing.exists())

    def test_manual_price_check_respects_a_revoked_device(self):
        session = helper.SyncSession(self.game, "o/r", {}, self.folder / "state.json", None, False, {})
        with patch.object(helper, "config_dir", return_value=self.folder), \
                patch.object(site_link, "load_token", return_value="token"), \
                patch.object(site_link, "exchange", side_effect=site_link.SignedOut("expired")), \
                patch.object(site_link, "forget_site") as forget:
            with self.assertRaisesRegex(site_link.LinkError, "expired"):
                session.download_site_prices()
        forget.assert_called_once_with(self.folder, self.game, {})
        self.assertIn("expired", session.state["site"]["error"])

    def test_official_pack_survives_restart_and_a_missing_file_is_restored_from_cache(self):
        state = {}
        self.run_pass(state)
        helper.save_json(self.folder / 'state.json', state)
        state = helper.load_json(self.folder / 'state.json', {})
        with patch.object(site_link, 'write_official', wraps=site_link.write_official) as write:
            self.run_pass(state)
            write.assert_not_called()
            data = self.game / 'Interface/AddOns/ForeverFlip_Official/Data.lua'
            original = data.read_bytes()
            data.unlink()
            self.run_pass(state)
            self.assertEqual(data.read_bytes(), original)
            write.assert_called_once()

    def test_cache_repair_with_the_same_time_is_retried_after_a_failed_install(self):
        state = {}
        self.run_pass(state)
        data = self.game / "Interface/AddOns/ForeverFlip_Official/Data.lua"
        revised = pack([("EU Normal-Alliance", 50)], ["FF1|EU Normal-Alliance|1e|c:1,b,8,2"])
        with patch.object(site_link, "_call", return_value={"official": revised, "at": 50, "account": "1:123"}), \
                patch.object(site_link, "write_official", side_effect=OSError("busy")), self.assertRaises(OSError):
            site_link.exchange(self.game, self.folder, "https://s", "tok", state, {"EU Normal-Alliance"}, [])
        self.assertNotIn("c:1,b,8,2", data.read_text())
        self.run_pass(state)
        self.assertIn("c:1,b,8,2", data.read_text())

    def test_site_prices_only_keeps_plans_and_private_state_intact(self):
        state = {"site": {"read": {"existing": 1}}}
        with patch.object(site_link, "_call", self.site), patch.object(site_link, "time") as clock:
            clock.time.return_value = 120
            out = site_link.exchange(self.game, self.folder, "https://s", "token", state, {"EU Normal-Alliance"},
                                     [self.saved], prices_only=True)
        self.assertEqual(out, {"houses": 1, "at": 50, "official": True, "installed": True})
        self.assertEqual(state["site"]["price_counts"], {"EU Normal-Alliance": 1})
        self.assertIn(" · 1 price", "\n".join(helper.community_status(state)))
        self.assertEqual(len(self.calls), 1)
        self.assertIn("prices_only=1", self.calls[0][0])
        self.assertFalse((self.game / "Interface/AddOns/ForeverFlip_Shared").exists())
        self.assertEqual(state["site"]["read"], {"existing": 1})
        self.assertNotIn("journal", state["site"])

    def test_regular_linked_pass_reports_installed_prices_including_bundled_houses(self):
        home, neutral = 'EU Normal-Alliance', 'EU Normal-Neutral'
        text = pack({home: 120, neutral: 100}, [f'FF3|{home}|3c|c:1,a,9,1,', f'FF3|{neutral}|2s|c:2,b,9,1,'])
        state = {'site': {'price_result': 'Outdated result'}}
        session = helper.SyncSession(self.game, 'o/r', state, self.folder / 'state.json', None, False, download_only=True)
        with patch.object(helper, 'config_dir', return_value=self.folder), \
                patch.object(site_link, 'load_token', return_value='token'), \
                patch.object(helper, 'my_scopes', return_value={home}), \
                patch.object(site_link, 'site_now', return_value=130), \
                patch.object(site_link, '_call', side_effect=[{'at': 120, 'official': text}, {'at': 120}]):
            session.site_pass()
            self.assertIn('Installed · 2 prices · 2 auction houses', helper.community_report(state)['website'])
            session.site_pass()
            self.assertIn('Up to date · 2 prices · 2 auction houses', helper.community_report(state)['website'])

    def test_public_edition_skips_the_private_exchange_with_a_previous_link(self):
        session = helper.SyncSession(self.game, 'o/r', {}, self.folder / 'state.json', None, False)
        with patch.object(helper.edition, 'FULL', False), patch.object(site_link, 'load_token') as token:
            self.assertIsNone(session.site_pass())
            token.assert_not_called()

    def test_price_cache_preserves_each_house_and_skips_identical_input(self):
        home, neutral = "EU Normal-Alliance", "EU Normal-Neutral"
        state = {}
        data = self.game / "Interface/AddOns/ForeverFlip_Official/Data.lua"
        def prices(**houses):
            stamps = {f"EU Normal-{name}": t for name, t in houses.items()}
            text = pack(stamps, [f"FF1|{s}|{ffscan.enc36(t)}|c:1,a,9,1" for s, t in stamps.items()])
            return {"at": max(stamps.values()), "official": text}
        def fetch(feed, current=200):
            with patch.object(site_link, "_call", return_value=feed), patch.object(site_link, "time") as clock:
                clock.time.return_value = current
                return site_link.exchange(self.game, self.folder, "https://s", "tok", state, {home}, [], prices_only=True)
        first = prices(Alliance=120, Neutral=125)
        self.assertTrue(fetch(first)["installed"])
        before = data.read_bytes()
        for reply in [prices(Neutral=130), prices(Alliance=119, Neutral=135),
                      {"at": None}, {"pack_access": False}, {"at": 150, "official": None}]:
            with self.subTest(reply=reply.get("at")), self.assertRaises(site_link.LinkError):
                fetch(reply)
            self.assertEqual(data.read_bytes(), before)
        merged = fetch(prices(Alliance=140, Neutral=124))
        self.assertTrue(merged["installed"])
        installed = ffscan.read_price_pack(data.read_text())
        self.assertEqual(installed[neutral][0], 125)
        self.assertEqual(state["site"]["price_times"], {home: 140, neutral: 125})
        before = data.read_bytes()
        with self.assertRaisesRegex(site_link.LinkError, "seven days"):
            fetch(prices(Alliance=140), 141 + ffscan.MAX_AGE)
        self.assertEqual(data.read_bytes(), before)
        self.assertFalse(fetch(prices(Alliance=140))["installed"])
        self.assertEqual(state["site"]["price_times"], {home: 140, neutral: 125})
        self.assertEqual(state["site"]["price_counts"], {home: 1, neutral: 1})
        self.assertEqual(set(ffscan.read_price_pack(data.read_text())), {home, neutral})
        with patch.object(ffscan, "read_price_pack", side_effect=AssertionError("identical pack parsed twice")):
            self.assertFalse(fetch({"at": 140, "official": None})["installed"])
        state.clear()
        (self.folder / site_link.PACKS / "eu-111.lua").unlink()
        fetch(prices(Alliance=110, Neutral=130))
        self.assertEqual(state["site"]["price_times"], {home: 140, neutral: 130})

    def test_local_multi_market_file_can_exceed_one_download_limit(self):
        names = ["EU Normal-Alliance", "US Hardcore-Horde"]
        rows = [f"FF1|{s}|3c|c:1,a,9,1" for s in names]
        data = pack(dict.fromkeys(names, 120), rows)
        path = self.folder / "Data.lua"
        site_link._write(path, data)
        with patch.object(ffscan, "PRICE_LIMIT", len(data) - 1):
            with self.assertRaises(ValueError):
                ffscan.read_price_pack(data)
            with self.assertRaises(ValueError):
                site_link._price_cache(path, set(names))
            self.assertEqual(set(site_link._installed_prices(path)), set(names))

    def test_cache_retains_verified_rows_only_while_the_same_file_is_installed(self):
        path = self.folder / "house.lua"
        scope = "EU Normal-Alliance"
        def prices(price):
            return pack({scope: 120}, [f"FF1|{scope}|3c|c:1,{price},9,1"])
        site_link._write(path, prices("a"))
        first = site_link._price_cache(path, {scope})
        with patch.object(pathlib.Path, "read_text", side_effect=AssertionError("reread unchanged cache")):
            self.assertEqual(site_link._price_cache(path, {scope}), first)
        site_link._write(path, prices("b"))
        self.assertNotEqual(site_link._price_cache(path, {scope}), first)
        site_link._write(path, "incomplete")
        with self.assertRaises(ValueError):
            site_link._price_cache(path, {scope})

    def test_stale_secondary_house_cannot_skip_its_own_requested_download(self):
        home, neutral = "EU Normal-Alliance", "EU Normal-Neutral"
        state = {}
        t = 100 + ffscan.MAX_AGE
        def feed(houses):
            return dict(at=max(houses.values()), official=pack(houses, [
                f"FF1|{s}|{ffscan.enc36(stamp)}|c:1,a,9,1" for s, stamp in houses.items()]))
        replies = [feed({home: t, neutral: 10}), feed({neutral: t-100})]
        with patch.object(site_link, "_call", side_effect=replies) as request, patch.object(site_link, "time") as clock:
            clock.time.return_value = t
            site_link.exchange(self.game, self.folder, "https://s", "tok", state, {home, neutral}, [], prices_only=True)
        self.assertEqual(request.call_count, 2)
        self.assertEqual(state["site"]["price_times"], {home: t, neutral: t-100})

    def test_legacy_revisions_and_numeric_bounds(self):
        scope = "EU Normal-Alliance"
        def build(body="c:1,a,9,1,0.c.9.1.0", sales="c:1,2,k", revisions=True):
            return ffscan.price_file([f"FF3|{scope}|a|{body}"], {scope: 10}, {scope: sales}, revisions)
        for revision in (False, "scan", True):
            self.assertIn(scope, ffscan.read_price_pack(build(revisions=revision)))
        days = "/".join(ffscan.enc36(age) + ".9.a.1.0" for age in range(30))
        hours = "/".join(ffscan.enc36(age) + ".a" for age in range(24))
        tagged = "fc.0.0.1/sh.0.1/sh.n.2/"
        rate = f"fr.{ffscan.enc36(10**13)}.{ffscan.enc36(10**7)}"
        for history in (days, days + "//" + hours, "//" + hours, days + "//" + tagged + hours,
                        "//fc.1.1.1", "//sh.0.1", "//fr.0.1", "//" + rate,
                        days + "//" + rate + "/hp.e" + ".rs" * 24 + "/sh.0.1/" + hours):
            self.assertIn(scope, ffscan.read_price_pack(build("c:1,a,9,1," + history)))
        for invalid in ("//o.a", "//1.0", "0.9.a.1.0//", "//1.a/1.b", "//1.a/0.a", "//0.zzzzzzzzzz",
                        "//hp.e" + ".rs" * 23, "//hp.f" + ".rs" * 24, "//hp.e" + ".zzz" * 24,
                        "//1.a//2.b", "u.1.1.1.1", "0.a.9.1.0/", "//fc.1.1.0", "//fc.1.zzzz.1",
                        "//fr.1", "//fr.1.0", "//fr.1.1.1", "//fr.1.1/", "//fr.1.1/fr.1.1",
                        "//fr.1.1/fc.1.1.1", "//fc.1.1.1/fr.1.1", "//0.a/fr.1.1",
                        f"//fr.{ffscan.enc36(10**13 + 1)}.1", f"//fr.1.{ffscan.enc36(10**7 + 1)}",
                        "//fc.zzzzzzzzz.1.1", "//fc.1.1.1/fc.1.1.1", "//0.a/fc.1.1.1", "//sh.o.1",
                        "//sh.0.0", "//sh.1.1/sh.1.2", "//sh.1.1/sh.0.1", "//0.a/sh.1.2"):
            with self.subTest(history=invalid), self.assertRaises(ValueError):
                ffscan.read_price_pack(build("c:1,a,9,1," + invalid))
        for body in ("c:1,a,b,1,", "c:1,a,9,0,", "c:1,zzzzzzzzzz,9,1,", "c:1,a,9,1,u.9.a.1.0",
                     "c:1,a,9,1,0.9.a.1.0/0.8.b.1.0"):
            with self.assertRaises(ValueError):
                ffscan.read_price_pack(build(body))
        for sales in ("c:1,2,0", "c:1,2,zz", "c:1,0,k", "c:1,2,k;c:1,2,k"):
            with self.assertRaises(ValueError):
                ffscan.read_price_pack(build(sales=sales))

    def test_short_and_full_history_checks_accept_the_same_offsets_and_reject_bad_bounds(self):
        values = ffscan._price_values
        base = "c:1,a,9,1"
        for version, last in [("FF2", 6), ("FF3", 29)]:
            for price, count in [(9, 0), (10**12, 10**9)]:
                row = f".{ffscan.enc36(price)}.a.{ffscan.enc36(count)}.0"
                for ages, valid in [([0, last], True), ([last, 0], False), ([last, last], False),
                                    ([last + 1], False), ([1, 3, 5], True)]:
                    history = "/".join(ffscan.enc36(age) + row for age in ages)
                    self.assertEqual(values(base, history, version), valid, history)
        for value in [9, 10**12]:
            hour = "." + ffscan.enc36(value)
            for ages, valid in [([0, 7, 23], True), ([23, 0], False), ([23, 23], False), ([24], False)]:
                history = "//fc.4.2.1/sh.0.4/sh.n.7/" + "/".join(ffscan.enc36(age) + hour for age in ages)
                self.assertEqual(values(base, history, "FF3"), valid, history)
        for bad in ["//fc.1.1.1/", "//sh.0.1/", "0.a.0.1.1", "0.a.b.1.1/", "0.a.b.gjdgxt.0", "0.cre66i9t.b.1.1"]:
            self.assertFalse(values(base, bad, "FF3"), bad)

    def test_invalid_or_unrelated_packs_leave_previous_download_in_place(self):
        state = {}
        self.run_pass(state)
        data = self.game / "Interface/AddOns/ForeverFlip_Official/Data.lua"
        old = data.read_bytes()
        valid = pack([("EU Normal-Alliance", 50)], ["FF1|EU Normal-Alliance|1e|c:1,b,8,2"])
        for bad in (valid + "unexpected text", valid[:-15], valid.replace("1e|", "1f|"),
                    valid.replace("a,9", "b,7") + " ", valid.replace("c:1,b", "c:1,!"),
                    pack([("US Normal-Alliance", 50)], ["FF1|US Normal-Alliance|1e|c:1,a,9,1"])):
            with self.subTest(bad=bad[-18:]), patch.object(site_link, "_call", return_value={"official": bad, "at": 50}):
                with self.assertRaises((ValueError, site_link.LinkError)):
                    site_link.exchange(self.game, self.folder, "https://s", "tok", state, {"EU Normal-Alliance"}, [])
                self.assertEqual(data.read_bytes(), old)
        data.write_text("partial")
        self.run_pass(state)
        self.assertEqual(data.read_bytes(), old)

    def test_failure_to_clear_local_plans_does_not_skip_device_revocation(self):
        site_link.write_plans(self.game, [{"title": "Plan"}], 123)
        with patch.object(site_link, "load_token", return_value="token"), \
                patch.object(site_link, "_write", side_effect=OSError("locked")), \
                patch.object(site_link, "_call", return_value={}) as remote:
            with self.assertRaisesRegex(OSError, "locked"):
                site_link.sign_out(self.folder, self.game, "https://s")
            remote.assert_called_once()
            self.assertEqual(remote.call_args.args[1], "/api/sync/logout")

    def test_legacy_journal_checkpoint_replays_saved_history_once(self):
        stamp = self.saved.stat()
        state = {"site": {"read": {str(self.saved): [stamp.st_mtime_ns, stamp.st_size]},
                          "journal": {"EU Normal-Lasqa": 200}}}
        self.assertEqual(self.run_pass(state)["sent"], 2)
        self.assertEqual(self.run_pass(state)["sent"], 0)

    def test_journal_and_listing_checkpoints_follow_the_linked_account_and_site(self):
        state = {}
        self.track = self.accept = True
        raw = '''["ownedSnapshots"] = {
["EU Normal-Alliance"] = {["at"] = %d, ["revision"] = 1, ["complete"] = true,
["rows"] = {["712"] = {["key"]="c:7", ["qty"]=1, ["price"]=55, ["expires"]=%d}}},
},
''' % (int(time.time()), int(time.time()) + 800)
        self.saved.write_text(SAVED.replace('["journal"]', raw + '["journal"]', 1), encoding="utf-8")
        for self.user, self.account, site in [("Alice", "1:123", "https://s"), ("Bob", "2:124", "https://s"),
                                              ("Bob", "2:125", "https://s"), ("Bob", "2:125", "https://other")]:
            with self.subTest(user=self.user, account=self.account, site=site):
                self.calls.clear()
                self.assertEqual(self.run_pass(state, site, "first-token")["sent"], 2)
                self.assertEqual(self.run_pass(state, site, "new-token")["sent"], 0)
                self.assertEqual([path for path, _, _ in self.calls if "feed?" not in path],
                                 ["/api/sync/journal", "/api/sync/listings"])
                for private in (self.user, self.account, "first-token", "new-token"):
                    self.assertNotIn(private, repr(state))

    def test_characters_go_to_a_newly_linked_account_and_again_after_a_failure(self):
        profile = '["profile"] = {["at"] = 100, ["class"] = "MAGE", ["level"] = 60},\n'
        listings = '["ownedSnapshots"] = {["EU Normal-Alliance"] = {["at"] = %d, ["revision"] = 1, ["complete"] = true,\n' \
                   '["rows"] = {["712"] = {["key"]="c:7", ["qty"]=1, ["price"]=55, ["expires"]=%d}}}},\n' \
                   % (int(time.time()), int(time.time()) + 800)
        self.saved.write_text(SAVED.replace('["journal"]', profile + listings + '["journal"]', 1), encoding="utf-8")
        self.track = self.accept = True
        state, ordinary, failing = {}, self.site, True

        def site(_site, path, body=None, token=None, **_):
            if path != "/api/sync/profile":
                return ordinary(_site, path, body, token)
            self.calls.append((path, body, token))
            if failing:
                raise site_link.Busy("the site answered 502 Bad Gateway")
            return {}

        def sent(path):
            return sum(call[0] == path for call in self.calls)
        self.site = site
        with self.assertRaisesRegex(site_link.LinkError, "502"):
            self.run_pass(state)
        self.assertEqual((sent("/api/sync/profile"), sent("/api/sync/listings")), (1, 1), "the listings still go up")
        failing = False
        self.run_pass(state)
        self.run_pass(state)
        self.assertEqual((sent("/api/sync/profile"), sent("/api/sync/listings")), (2, 1))
        self.account = "2:124"  # signed out and linked to another account
        self.run_pass(state)
        self.assertEqual(sent("/api/sync/profile"), 3)

    def test_private_listing_consent_retry_and_empty_snapshot(self):
        now = int(time.time())
        raw = '''["ownedSnapshots"] = {
["EU Normal-Alliance"] = {
["at"] = %d, ["revision"] = 1, ["complete"] = true,
["rows"] = {
["712"] = {["key"]="g:21:#7", ["name"]="Private", ["qty"]=1, ["price"]=55, ["expires"]=%d},
},
},
},
''' % (now, now + 800)
        self.saved.write_text(SAVED.replace('["journal"]', raw + '["journal"]', 1), encoding="utf-8")
        state = {}
        self.run_pass(state)
        def uploads():
            return [body for path, body, _ in self.calls if path == "/api/sync/listings"]
        self.assertFalse(uploads())
        self.track, self.accept = True, False
        with self.assertRaises(site_link.LinkError):
            self.run_pass(state)
        self.accept = True
        self.assertEqual(self.run_pass(state)["sent"], 0)
        self.run_pass(state)
        self.assertEqual(len(uploads()), 2)
        self.assertEqual(uploads()[0], uploads()[1])
        self.assertEqual(uploads()[0]["rows"], [dict(auction=712, key="g:21:#7", qty=1, price=55, expires=now + 800)])
        self.assertNotIn("Lasqa", repr(uploads()))
        self.track = False
        self.run_pass(state)
        self.track = True
        self.run_pass(state)
        self.assertEqual(len(uploads()), 3)
        empty = raw.replace('["revision"] = 1', '["revision"] = 2').split('["712"]')[0] + '},},},\n'
        self.saved.write_text(SAVED.replace('["journal"]', empty + '["journal"]', 1), encoding="utf-8")
        self.run_pass(state)
        self.assertTrue(uploads()[-1]["complete"])
        self.assertEqual(uploads()[-1]["rows"], [])

    def test_listing_checkpoint_recovers_when_final_ack_was_lost(self):
        self.track, self.accept = True, False
        state = {}
        packets = [dict(char=1, scope="EU Normal-Alliance", at=int(time.time()), revision=4,
                        complete=True, rows=[], chunk=1, chunks=2, upload="c" * 32, final=False),
                   dict(char=1, scope="EU Normal-Alliance", at=int(time.time()), revision=4,
                        complete=True, rows=[], chunk=2, chunks=2, upload="c" * 32, final=True),
                   dict(char=1, scope="EU Normal-Neutral", at=int(time.time()), revision=4,
                        complete=True, rows=[]),
                   dict(char=2, scope="EU Normal-Alliance", at=int(time.time()), revision=4,
                        complete=True, rows=[], chunk=1, chunks=2, upload="d" * 32, final=False)]
        self.multipart_ack = {"accepted": True, "changed": False}
        with patch.object(site_link, "listing_snapshots", return_value=packets):
            with self.assertRaises(site_link.LinkError):
                self.run_pass(state)
            self.assertNotIn(str(self.saved), state["site"].get("listing_read", {}))
            self.accept = True
            self.calls.clear()
            result = self.run_pass(state)
            self.run_pass(state)
        self.assertEqual(result["sent"], 0)
        sent = [body for path, body, _ in self.calls if "/api/sync/listings" in path]
        self.assertEqual(sent, [packets[0], packets[2], packets[3]])
        self.assertIn(str(self.saved), state["site"]["listing_read"])

    def test_expiry_during_retry_keeps_part_identity_and_the_byte_limit(self):
        now = int(time.time())
        rows = {str(i): dict(key="c:7", price=100, qty=4, expires=now + i) for i in range(1, 21)}
        removed = {str(i): now - 172799 for i in range(21, 28)}
        snap = dict(at=now, revision=3, complete=False, rows=rows, removed=removed)
        chars = {"private": {"ownedSnapshots": {"EU Normal-Alliance": snap}}}
        with patch.object(site_link, "UPLOAD_BYTES", 512):
            parts = list(site_link.listing_snapshots(chars, b"k", now))
            self.assertEqual(parts, list(site_link.listing_snapshots(chars, b"k", now + 8)))
            self.assertGreater(len(parts), 1)
            self.assertTrue(all(len(json.dumps(p).encode()) <= 512 for p in parts))
            self.assertEqual([r["auction"] for p in parts for r in p["rows"]], list(range(1, 21)))
            self.assertEqual([n for p in parts for n in p.get("removed", [])], list(range(21, 28)))
        # A regular snapshot has no server-side staging. Keep the existing expiry filter.
        single, = site_link.listing_snapshots(chars, b"k", now + 8)
        self.assertNotIn("removed", single)
        self.assertEqual([r["auction"] for r in single["rows"]], list(range(9, 21)))

    def test_partial_snapshot_sends_only_current_numeric_removed_ids(self):
        now = int(time.time())
        snap = dict(at=now, revision=2, complete=False, rows={
            "7": dict(key="c:7", price=100, qty=4, expires=now + 120)},
            removed={"12": now, "7": now, "13": now - 172800, "14": now + 1,
                     "Private": now, "15": True, "16": now - 30})
        chars = {"private": {"ownedSnapshots": {"EU Normal-Alliance": snap}}}
        result, = site_link.listing_snapshots(chars, b"k", now)
        self.assertEqual(result["removed"], [12, 16])
        self.assertNotIn("Private", repr(result))
        snap["complete"] = True
        result, = site_link.listing_snapshots(chars, b"k", now)
        self.assertNotIn("removed", result)

    def test_large_listing_snapshot_is_split_without_truncating_rows_or_removals(self):
        now = int(time.time())
        rows = {str(i): dict(key="c:7", price=100, qty=1, expires=now + 120)
                for i in range(1, 5002)}
        removed = {str(i): now for i in range(6000, 11001)}
        chars = {"private": {"ownedSnapshots": {"EU Normal-Alliance":
            dict(at=now, revision=2, complete=False, rows=rows, removed=removed)}}}
        parts = list(site_link.listing_snapshots(chars, b"k", now))
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(part["chunk"] == number for number, part in enumerate(parts, 1)))
        self.assertTrue(all(part["chunks"] == len(parts) for part in parts))
        self.assertTrue(all(len(part["rows"]) + len(part.get("removed", [])) <= 5000 for part in parts))
        self.assertEqual({row["auction"] for part in parts for row in part["rows"]}, set(range(1, 5002)))
        self.assertEqual({auction for part in parts for auction in part.get("removed", [])}, set(range(6000, 11001)))
        self.assertEqual(len({part["upload"] for part in parts}), 1)

    def test_malformed_listing_keeps_other_rows_and_cannot_clear_a_house(self):
        now = int(time.time())
        row = dict(key="c:7", price=100, qty=4, expires=now + 120)
        snap = dict(at=now, revision=1, complete=True, rows={
            "1": row, "2": {**row, "qty": 10 ** 7 + 1}, "3": {**row, "price": 10 ** 13},
            "4": {**row, "expires": now + 172801}, "5": {**row, "key": "c:7\u0661"}})
        chars = {"private": {"ownedSnapshots": {"EU Normal-Alliance": snap}}}
        result, = site_link.listing_snapshots(chars, b"k", now)
        self.assertEqual(result["rows"], [dict(row, auction=1)])
        self.assertFalse(result["complete"])
        snap["revision"] = 0
        self.assertFalse(list(site_link.listing_snapshots(chars, b"k", now)))

    def test_shared_toc_names_the_plans(self):
        self.assertIn("Plans.lua", ffscan.SHARED_TOC)


if __name__ == "__main__":
    unittest.main()
