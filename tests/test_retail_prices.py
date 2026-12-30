"""Site prices for a Retail client: which realms are asked for, what is accepted and what the game gets."""

__import__('_setup')  # this repository and the addon's test helpers on the path
import hashlib
import os
import pathlib
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import ffscan
import foreverflip_sync as helper
import retail_prices
import site_link

NOW = 1798633200
HOME, RUSSIAN = "Silvermoon-Server", "Вечная Песня-Server"
WEEK = "/".join(f"{ffscan.enc36(age)}.9.a.1.0" for age in range(7))
MONTH = "/".join(f"{ffscan.enc36(age)}.9.a.1.0" for age in range(30))
ROWS = f"c:1,a,9,1,{WEEK}//fd.2;g:222:@610,a,9,1,;i:82800:p39,a,9,1,"
LONG = f"c:1,a,9,1,{MONTH}//hp.5{'.a' * 24}/fd.k/sh.0.1/0.a"


def pack(scope, rows=ROWS, at=NOW, sales="c:1,3,2"):
    return ffscan.price_file([f"FF3|{scope}|{ffscan.enc36(at)}|{rows}"], {scope: at}, {scope: sales})


class Packs(unittest.TestCase):
    def read(self, rows, scope=HOME, **options):
        return ffscan.read_price_pack(pack(scope, rows), {scope}, retail=True, **options)

    def test_levels_pets_filled_days_and_realms_in_any_language_are_read(self):
        self.assertEqual(self.read(ROWS, RUSSIAN)[RUSSIAN], (NOW, f"FF3|{RUSSIAN}|{ffscan.enc36(NOW)}|{ROWS}", "c:1,3,2"))
        self.read(LONG)
        self.assertEqual(self.read("g:1:@610,a,9,1,")[HOME][0], NOW)

    def test_what_the_game_could_not_read_is_refused(self):
        for rows in ("g:1:@0,a,9,1,", "g:1:@12345,a,9,1,", "i:1:p0,a,9,1,", "x:1,a,9,1,", "c:1,9,a,1,", "c:1,a,9,1,//fd.z",
                     "c:1,a,9,1,//fd.", "c:1,a,9,1,//fd.2/", "c:1,a,9,1,//0.a/fd.2", "c:1,a,9,1,;c:1,a,9,1,"):
            with self.subTest(rows), self.assertRaises(ValueError):
                self.read(rows)

    def test_a_forever_pack_stays_as_strict_as_before(self):
        house = "EU Normal-Alliance"
        ffscan.read_price_pack(pack(house, "c:1,a,9,1,"))
        for scope, rows in ((HOME, "c:1,a,9,1,"), (house, "g:1:@610,a,9,1,"), (house, "i:1:p39,a,9,1,"), (house, "c:1,a,9,1,//fd.2")):
            with self.subTest(scope=scope, rows=rows), self.assertRaises(ValueError):
                ffscan.read_price_pack(pack(scope, rows, sales=""))
        with self.assertRaises(ValueError):
            ffscan.read_price_pack(pack(house, "c:1,a,9,1,"), retail=True)

    def test_a_realm_name_cannot_carry_anything_else_into_the_file(self):
        for name in ('a"]=1', "a\\", "a|b", "a;b", "a,b", "a%b", "a\u2028b", "", "x" * 65):
            self.assertIsNone(ffscan.RETAIL_SCOPE.fullmatch(name + "-Server"), name)
        for name in ("Mal'Ganis", "Azjol-Nerub", "Aggra (Português)", "아즈샤라", "Silvermoon"):
            self.assertTrue(ffscan.RETAIL_SCOPE.fullmatch(name + "-Server"), name)

    def test_a_raw_scan_keeps_levels_and_pets_apart(self):
        key = lambda kind, name: ffscan.Auction(81, 1, 500, None, None, None, False, kind, name).key()
        self.assertEqual(key("g", "@610:Oilskin Vest"), "g:81:@610")
        self.assertEqual(key("g", "Oilskin Vest of the Owl"), "g:81:oilskin vest of the owl")
        self.assertIsNone(key("g", ""))
        self.assertEqual(key("i", "p1155"), "i:81:p1155")
        self.assertEqual((key("i", "Pet Cage"), key("i", ""), key("c", "Cloth")), ("i:81", "i:81", "c:81"))

    def test_a_week_with_filled_days_is_public_and_a_month_is_not(self):
        scan = lambda rows: f"FF3|{HOME}|1|{rows}"
        self.assertTrue(ffscan.public_history(scan(ROWS), retail=True))
        self.assertFalse(ffscan.public_history(scan(ROWS)))
        for rows in (LONG, f"c:1,a,9,1,{MONTH}", "c:1,a,9,1,//0.a", "c:1,a,9,1,//fd.2/0.a"):
            self.assertFalse(ffscan.public_history(scan(rows), retail=True), rows)


class Client(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.game = pathlib.Path(temp.name) / "World of Warcraft" / "_retail_"
        self.addons = self.game / "Interface" / "AddOns"
        (self.addons / "ForeverFlip").mkdir(parents=True)
        (self.addons / "ForeverFlip" / "ForeverFlip.toc").write_text(
            "## Interface: 16001, 120105, 120107\n## Title: Forever Flip\n", encoding="utf-8")
        (self.game.parent / ".build.info").write_text(
            "Branch!STRING:0|Active!DEC:1|Version!STRING:0|Product!STRING:0\neu|1|12.1.7.71586|wow\n", encoding="utf-8")
        self.data = self.addons / "ForeverFlip_Official" / "Data.lua"
        self.asked = []
        for patched in (patch.object(site_link, "site_now", return_value=NOW + 60), patch.object(site_link, "_call", self.call),
                        patch.object(retail_prices.time, "sleep")):
            patched.start()
            self.addCleanup(patched.stop)
        self.answers = {}

    def call(self, _site, path, token=None, **_):
        where = urlsplit(path)
        query = {key: values[0] for key, values in parse_qs(where.query).items()}
        self.asked.append((where.path, token, query))
        answer = self.answers.get(query["realm"], {})
        if isinstance(answer, list):
            answer = answer.pop(0)
        if isinstance(answer, Exception):
            raise answer
        scope = query["realm"] + "-Server"
        full = {"product": "retail", "region": query["region"], "scope": scope, "at": NOW, "items": "ready",
                "official": pack(scope), **answer}
        if full["official"] and query.get("digest") == hashlib.sha256(full["official"].encode()).hexdigest():
            full["unchanged"] = query["digest"]
            del full["official"]
        return full

    def played(self, realm, at):
        folder = self.game / "WTF" / "Account" / "A" / realm / "Lasqa"
        folder.mkdir(parents=True)
        os.utime(folder, (at, at))
        os.utime(folder.parent, (at, at))

    def download(self, *scopes, **options):
        return retail_prices.download(self.game, "https://s", set(scopes or (HOME,)), **options)

    def installed(self):
        return ffscan.read_price_pack(self.data.read_text(encoding="utf-8"), installed=True, retail=True)

    def test_each_realm_is_asked_for_by_region_and_name_without_an_account(self):
        done = self.download(HOME, RUSSIAN)
        self.assertEqual(self.asked, [
            ("/api/sync/free", None, {"product": "retail", "region": "eu", "realm": "Silvermoon"}),
            ("/api/sync/free", None, {"product": "retail", "region": "eu", "realm": "Вечная Песня"})])
        self.assertEqual(set(self.installed()), {HOME, RUSSIAN})
        self.assertEqual((done["houses"], done["at"], done["installed"]), (2, NOW, True))
        self.assertEqual(done["counts"], {HOME: 3, RUSSIAN: 3})

    def test_an_account_asks_for_thirty_days_and_takes_what_it_gets(self):
        self.answers["Silvermoon"] = {"official": pack(HOME, LONG), "days": 30}
        self.download(token="secret")
        path, token, query = self.asked[0]
        self.assertEqual((path, token, query["history_days"]), ("/api/sync/feed", "secret", "30"))
        self.assertIn(MONTH, self.installed()[HOME][1])
        self.answers["Silvermoon"] = {}
        self.assertEqual(self.download(RUSSIAN, token="secret")["houses"], 1)

    def test_more_than_a_week_without_an_account_is_refused(self):
        self.answers["Silvermoon"] = {"official": pack(HOME, LONG)}
        with self.assertRaisesRegex(site_link.LinkError, "at most seven days"):
            self.download()
        self.assertFalse(self.data.exists())

    def test_the_same_hour_is_not_downloaded_again_and_a_month_is_not_lost_to_a_week(self):
        self.download()
        self.assertEqual(self.download()["installed"], False)
        self.assertIn("digest", self.asked[-1][2])
        self.answers["Silvermoon"] = {"official": pack(HOME, LONG)}
        self.download(token="secret")
        self.answers["Silvermoon"] = {}
        self.assertEqual(self.download()["installed"], False)
        self.assertIn(MONTH, self.installed()[HOME][1])
        self.answers["Silvermoon"] = {"official": pack(HOME, at=NOW + 30), "at": NOW + 30}
        self.assertEqual(self.download()["installed"], True)
        self.assertNotIn(MONTH, self.installed()[HOME][1])

    def test_the_pack_names_the_interface_of_the_installed_addon(self):
        self.download()
        toc = (self.addons / "ForeverFlip_Official" / "ForeverFlip_Official.toc").read_text(encoding="utf-8")
        self.assertTrue(toc.startswith("## Interface: 16001, 120105, 120107\n"), toc)
        self.assertIn("azerothauctions.com", toc)
        self.assertTrue(ffscan.pack_toc(ffscan.SHARED_TOC, self.game).startswith("## Interface: 16001, 120105, 120107\n"))
        forever = self.game.with_name("_forever_")
        self.assertEqual(ffscan.pack_toc(ffscan.SHARED_TOC, forever), ffscan.SHARED_TOC)

    def test_a_realm_that_fails_does_not_hold_up_the_others(self):
        self.answers["Silvermoon"] = site_link.LinkError("the site answered 404 Not Found")
        done = self.download(HOME, RUSSIAN)
        self.assertEqual((done["missing"], list(done["times"])), ([HOME], [RUSSIAN]))
        self.answers["Silvermoon"] = site_link.Busy("the site is busy")
        self.assertEqual(self.download(HOME, RUSSIAN)["missing"], [HOME])
        with self.assertRaisesRegex(site_link.LinkError, "busy"):
            self.download(HOME)
        with self.assertRaises(site_link.SignedOut):
            self.answers["Silvermoon"] = site_link.SignedOut("sign in again")
            self.download(HOME, RUSSIAN, token="old")

    def test_a_pack_being_prepared_is_asked_for_again(self):
        self.answers["Silvermoon"] = [site_link.Preparing("in a minute"), {}]
        said = []
        self.assertEqual(self.download(progress=said.append)["houses"], 1)
        self.assertIn("Preparing Silvermoon prices…", said)

    def test_a_site_without_retail_says_so(self):
        self.answers["Silvermoon"] = site_link.LinkError("the site answered 400 Bad Request")
        with self.assertRaisesRegex(site_link.LinkError, "no Retail prices yet"):
            self.download()

    def test_a_wrong_answer_is_refused(self):
        for answer in ({"scope": RUSSIAN}, {"region": "us"}, {"product": None}, {"official": pack(RUSSIAN)}, {"at": NOW - 5},
                       {"official": pack(HOME, at=NOW + 9999), "at": NOW + 9999}, {"unchanged": "x", "official": None}):
            self.answers["Silvermoon"] = answer
            with self.subTest(answer), self.assertRaises((site_link.LinkError, ValueError)):
                self.download()
        self.assertFalse(self.data.exists())

    def test_prices_over_a_week_old_are_not_installed(self):
        old = NOW - 8 * 86400
        self.answers["Silvermoon"] = {"official": pack(HOME, at=old), "at": old}
        with self.assertRaisesRegex(site_link.LinkError, "No site prices"):
            self.download()

    def test_the_realms_played_last_come_first_and_only_six(self):
        names = [f"Realm{n}" for n in range(8)]
        for n, name in enumerate(names):
            self.played(name, 1000 + n)
        scopes = {name + "-Server" for name in names} | {"Never Played-Server", "EU Normal-Alliance"}
        self.assertEqual(retail_prices.realms_of(self.game, scopes), names[:1:-1])
        self.download(*scopes)
        self.assertEqual(len(self.installed()), 6)

    def test_what_is_on_its_way_is_said(self):
        self.answers["Silvermoon"] = {"items": "next"}
        self.answers["Вечная Песня"] = {"items": "full"}
        said = retail_prices.note(self.download(HOME, RUSSIAN))
        self.assertIn("Gear and other items of Silvermoon come", said)
        self.assertIn("no room for the gear of Вечная Песня", said)

    def test_the_button_works_on_retail_and_the_hourly_pass_asks_only_when_due(self):
        saved = self.game / "WTF" / "Account" / "A" / "SavedVariables" / "ForeverFlip.lua"
        saved.parent.mkdir(parents=True)
        saved.write_text('ForeverFlipData = {\n["markets"] = {\n["Silvermoon-Server"] = {\n},\n},\n}\n', encoding="utf-8")
        state = self.game.parent / "state.json"
        session = helper.SyncSession(self.game, "r", {}, state, None, False)
        with patch.object(helper.edition, "FULL", False), patch.object(helper, "config_dir", return_value=self.game.parent):
            self.assertIn("Installed · 3 prices · 1 auction house", session.download_site_prices())
            self.assertIn("Up to date", session.download_free_prices())
        self.assertEqual(session.state["site"]["price_times"], {HOME: NOW})
        with patch.object(helper.edition, "FULL", True), patch.object(helper, "config_dir", return_value=self.game.parent), \
                patch.object(helper.site_link, "load_token", return_value="secret"):
            asked = len(self.asked)
            self.assertEqual(session.site_pass()["houses"], 0)  # the newest prices are a minute old
            self.assertEqual(len(self.asked), asked)
            session.state["site"].update(price_times={HOME: NOW - 4000}, price_check=0)
            self.assertEqual(session.site_pass()["houses"], 1)
            self.assertEqual(self.asked[-1][:2], ("/api/sync/feed", "secret"))
            session.state["site"].update(price_times={HOME: NOW - 4000}, price_check=0)
            self.answers["Silvermoon"] = site_link.Busy("the site is busy")
            self.assertIs(session.site_pass(), False)


if __name__ == "__main__":
    unittest.main()
