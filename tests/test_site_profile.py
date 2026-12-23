"""What Sync tells a linked site about the player's style: the market behind a buy or post, and each character."""

__import__('_setup')  # this repository and the addon's test helpers on the path
import pathlib
import tempfile
import unittest
from unittest.mock import patch

import site_link

SAVED = '''
ForeverFlipData = {
["gold"] = {
["EU Normal-Lasqa"] = {
[20800] = 1500000,
[20801] = 1720000,
},
},
["chars"] = {
["EU Normal-Lasqa"] = {
["homeScope"] = "EU Normal-Alliance",
["profile"] = {
["at"] = 1797000000,
["class"] = "MAGE",
["level"] = 60,
["faction"] = "Alliance",
["profs"] = {
{["line"] = 197, ["rank"] = 285, ["max"] = 300},
{["line"] = 185, ["rank"] = 150},
},
},
["journal"] = {
{["at"] = 100, ["kind"] = "buy", ["key"] = "c:2589", ["qty"] = 4, ["amount"] = 3600, ["scope"] = "EU Normal-Alliance",
 ["mkt"] = 1000, ["low"] = 880, ["mode"] = "flip"},
{["at"] = 101, ["kind"] = "post", ["key"] = "c:2589", ["qty"] = 4, ["amount"] = 4400, ["scope"] = "EU Normal-Alliance",
 ["mkt"] = 1000, ["low"] = 1120, ["hours"] = 24},
{["at"] = 102, ["kind"] = "sell", ["key"] = "c:2589", ["qty"] = 4, ["amount"] = 4180, ["scope"] = "EU Normal-Alliance",
 ["mkt"] = "x"},
},
},
["EU Normal-Nobody"] = {
["journal"] = {},
},
},
}
'''


class ProfileTests(unittest.TestCase):
    key = b"k" * 32

    def test_buys_and_posts_carry_the_market_they_were_made_against(self):
        chars = site_link.read_chars(SAVED)
        rows, _ = site_link.journal_entries(chars, self.key, {})
        buy, post, sale = rows
        self.assertEqual((buy["mkt"], buy["low"], buy["mode"]), (1000, 880, "flip"))
        self.assertEqual((post["mkt"], post["low"], post["hours"]), (1000, 1120, 24))
        self.assertNotIn("mkt", sale)
        self.assertNotIn("mode", post)

    def test_a_profile_names_the_character_only_by_its_number(self):
        rows = site_link.profiles(SAVED, self.key)
        self.assertEqual(len(rows), 1)  # a character without a profile is left out
        p = rows[0]
        self.assertEqual(p["char"], site_link.char_id(self.key, "EU Normal-Lasqa"))
        self.assertEqual((p["class"], p["level"], p["faction"]), ("MAGE", 60, "Alliance"))
        self.assertEqual(p["profs"], [{"line": 197, "rank": 285, "max": 300}, {"line": 185, "rank": 150, "max": None}])
        self.assertEqual(p["gold"], {"20800": 1500000, "20801": 1720000})
        self.assertNotIn("Lasqa", repr(p))

    def test_profiles_go_up_once_per_change_and_an_older_site_is_left_alone(self):
        calls = []
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / "ForeverFlip.lua"
            path.write_text(SAVED, encoding="utf-8")
            link = {}

            def call(site, route, body=None, **kw):
                calls.append((route, body))
                return {"ok": True}
            with patch.object(site_link, "_call", call):
                site_link._send_profiles("https://x", "t", "a", link, path, self.key)
                site_link._send_profiles("https://x", "t", "a", link, path, self.key)
            self.assertEqual([c[0] for c in calls], ["/api/sync/profile"])
            self.assertEqual(len(calls[0][1]["characters"]), 1)

            def old_site(*a, **kw):
                raise site_link.LinkError("the site answered 404 Not Found")
            with patch.object(site_link, "_call", old_site):
                site_link._send_profiles("https://x", "t", "a", {}, path, self.key)

    def test_no_request_holds_more_characters_than_the_site_takes(self):
        sizes, link = [], {}
        rows = [{"char": n} for n in range(61)]
        path = pathlib.Path("ForeverFlip.lua")
        with patch.object(site_link, "_call", lambda s, r, body=None, **_: sizes.append(len(body["characters"])) or {}):
            site_link._send_profiles("https://x", "t", "a", link, path, self.key, rows=rows)
            site_link._send_profiles("https://x", "t", "a", link, path, self.key, rows=rows)
        self.assertEqual(sizes, [60, 1])


if __name__ == "__main__":
    unittest.main()
