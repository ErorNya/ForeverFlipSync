"""Import the same packs that Sync writes and exercise retries without network access."""

__import__('_setup')
import base64
import gzip
import json
import pathlib
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import ffscan
import foreverflip_sync as helper
import site_link
from test_addon import ADDON, SETUP, runtime
from test_sync import make_scan, market


SITE = pathlib.Path(__file__).resolve().parents[2] / "site"


class StreamingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.game = pathlib.Path(temp.name)

    def test_journal_uploads_bound_bytes_and_count_and_preserve_same_second_fills(self):
        entry = dict(at=50, kind="buy", key="c:1", scope="EU Normal-Alliance", amount=10, qty=4)
        chars = {"owner": {"journal": [entry] * 25}}
        expected, sent = site_link.journal_entries(chars, b"k", {})
        newest = {}
        with patch.object(site_link, "UPLOAD", 3), patch.object(site_link, "UPLOAD_BYTES", 310):
            batches = list(site_link._journal_batches(site_link._journal_rows(chars, b"k", {}, newest)))
            self.assertTrue(all(0 < len(b) <= 3 and len(json.dumps({"entries": b})) <= 310 for b in batches))
            self.assertEqual([row for batch in batches for row in batch], expected)
            self.assertEqual(newest, sent)
            with self.assertRaises(site_link.LinkError):
                list(site_link._journal_batches([{"bad": "x" * 320}]))

    def test_listing_consent_is_checked_while_reading_both_save_layouts(self):
        for key in ('["ownedSnapshots"]', 'ownedSnapshots'):
            text = ('ForeverFlipData = {\n["chars"] = {["owner"]={journal={{at=1}}, ' + key +
                    ' = {rows={{name=[=[private }]=]}, {qty=2}}}, profile={level=10}}}}')
            for save in (text, text.replace("\n", "")):
                self.assertEqual(site_link.read_chars(save)["owner"], {"journal": [{"at": 1}], "profile": {"level": 10}})
                self.assertEqual(site_link.read_chars(save, listings=True)["owner"]["ownedSnapshots"]["rows"][1]["qty"], 2)

    def test_compressed_cache_round_trip_corruption_and_legacy_rollback(self):
        scope = "EU Normal-Alliance"
        data = ffscan.price_file([f"FF3|{scope}|a|c:1,a,9,1,"], {scope: 10}, {})
        path = self.game / "test.lua"
        site_link._write_cache(path, data)
        original = site_link._price_cache(path, {scope})
        with patch.object(site_link, "COMPRESS_FROM", 1):
            site_link._write_cache(path, data)
        packed = path.with_suffix(".lua.gz")
        self.assertEqual(gzip.decompress(packed.read_bytes()), data.encode())
        self.assertEqual(site_link._price_cache(path, {scope}), original)
        packed.write_bytes(packed.read_bytes()[:-2])
        with self.assertRaises(ValueError):
            site_link._price_cache(path, {scope})
        site_link._write_cache(path, data)
        self.assertEqual(site_link._price_cache(path, {scope}), original)
        self.assertFalse(packed.exists())

    def test_raw_upload_backpressure_resumes_without_another_save_and_receipts_expire(self):
        now = int(time.time())
        scans = [make_scan(now - 900 * n, market()) for n in range(3)]
        state = {}
        hub = Mock()
        hub.create_gist.return_value = {"id": "test"}
        hub.create_issue.return_value = {"number": 7}
        with patch.object(helper, "SCAN_BATCH", 1), patch.object(helper, "saved_variable_files", return_value=[None]), \
                patch.object(helper, "raw_section", return_value=""), patch.object(helper, "log"), \
                patch.object(ffscan, "scans_from_saved_variables", side_effect=lambda *a, **k: list(scans)):
            for i in range(3):
                helper.upload_new_scans(self.game, hub, state, paths=[] if i else None)
                self.assertEqual(hub.create_issue.call_count, i + 1)
                self.assertEqual(bool(state.get("upload_backlog")), i < 2)
        self.assertEqual(len(state["receipts"]), 3)
        packed = hub.create_gist.call_args.args[1]
        self.assertEqual(gzip.decompress(base64.b64decode("".join(packed.values()))), ffscan.encode_raw(scans[-1]).encode())
        self.assertTrue(all(len(item["sha256"]) == 64 for item in state["receipts"].values()))
        with patch.object(helper.time, "time", return_value=now + helper.RECEIPT_TTL + 60):
            helper._prune_receipts(state)
            self.assertEqual(len(state["receipts"]), 3)
            state["pending"].clear()
            helper._prune_receipts(state)
            self.assertFalse(state["receipts"])
            self.assertEqual(len(state["uploaded"]), 3)

    def test_site_and_legacy_records_reach_the_real_addon_in_one_row_batches(self):
        # CI can run against the 0x38 tag. A current addon also reads the previous pack after an upgrade.
        toc = self.game / "Interface/AddOns/ForeverFlip/ForeverFlip.toc"
        toc.parent.mkdir(parents=True)
        toc.write_bytes((ADDON / toc.name).read_bytes())
        installed = ffscan.estimate_format(self.game)
        for estimates in range(installed, 0, -1):
            with self.subTest(estimates=estimates):
                self.check_price_import(estimates, installed)

    def check_price_import(self, estimates, installed):
        lua = runtime()
        lua.execute(SETUP + '''
            local E=ForeverFlip.Engine
            E.realmName=function() return "EU Normal" end
            ForeverFlip.Raw.IMPORT_BATCH=1
            ForeverFlip.db.settings.shareReceive=true
        ''')
        at = lua.eval('now-60')
        scope = "EU Normal-Alliance"
        neutral = "EU Normal-Neutral"
        stamp = ffscan.enc36(at)
        # CI can check out just the addon and Sync. Also run the site's producer in ACX.
        predictions = {"c:10": dict(perDay=3.25, hours=2), "c:12": dict(perDay=0, hours=2)}
        rate, zero = f"fr.{ffscan.enc36(32500)}.k", "fr.0.k"
        if estimates == 1:
            predictions["c:10"]["sure"], predictions["c:12"]["sure"] = 0.825, 0
            rate, zero = f"fc.{ffscan.enc36(32500)}.{ffscan.enc36(825000)}.k", "fc.0.0.k"
        scan = f"FF3|{scope}|{stamp}|c:10,2s,28,5,//{rate};c:11,2s,28,5,;c:12,2s,28,5,//{zero}"
        if (SITE / "export.py").is_file():
            with patch.object(sys, "path", [str(SITE), *sys.path]):
                import export
                generated = export.encode_history(scope, at, dict.fromkeys(("c:10", "c:11", "c:12"), (100, 80, 5)),
                                                  {}, {}, predictions, estimates=estimates)
                self.assertEqual(generated, scan)
                scan = generated
        legacy = f"FF1|{neutral}|{stamp}|c:10,5k,4f,1"
        text = ffscan.price_file([scan, legacy], {scope: at, neutral: at}, {})
        parsed = ffscan.read_price_pack(text)
        site_link.write_official(self.game, [parsed])
        folder = self.game / ffscan.OFFICIAL_DATA.parent
        lua.execute(ffscan.lua_data_file([], at))
        for name in ("Data.lua", "Index.lua"):
            lua.execute((folder / name).read_text(encoding="utf-8"))
        lua.execute('''
            local F=ForeverFlip
            local R,D=F.Raw,F.Deals
            assert(next(ForeverFlipShared.siteBlocks))
            R.startImport()
            local j=R.job
            while R.job do R.step() end
            assert(j.peakRows==1 and j.rows==4 and R.community.merged==2)
            local h=F.db.markets["EU Normal-Alliance"].history
            assert(D.rateOf("c:10",h["c:10"],100,now).perDay==3.25)
            local quote=h["c:10"].shared
            assert(quote.hours==2 and quote.perDay==3.25)
            assert(h["c:11"].shared.hours==nil and h["c:11"].shared.perDay==nil)
            assert(h["c:12"].shared.hours==2 and h["c:12"].shared.perDay==0)
            local other=F.db.markets["EU Normal-Neutral"].history["c:10"].shared
            assert(other.m==200 and not other.hours and not other.perDay)
        ''')
        if installed == 1:
            lua.execute('''
                local p=ForeverFlip.Deals.sureOf("c:10",100,1,now)
                assert(p<=0.825 and p>0.824)
            ''')
            return
        lua.execute('''
            -- Both formats supply the same rate. The old percentage must not affect the result.
            local F=ForeverFlip
            local D,M=F.Deals,F.Market
            assert(M.MAX_LISTING_HOURS==24)
            local deal={key="c:10",mode="flip",exit=100,qty=5}
            local fresh=M.freshness(60)
            for _,hours in ipairs({24,48,24}) do
                local expected=M.rateChances(3.25,hours)(deal.qty)*fresh
                local p,approx=D.saleChanceOf(deal.key,deal.exit,deal.qty,now,nil,hours)
                assert(approx and math.abs(p-expected)<1e-10)
                if hours==24 then
                    assert(p<D.saleChanceOf(deal.key,deal.exit,1,now))
                    assert(F.UI.dealSaleChanceText(deal,now)==F.UI.saleChanceEstimateText(expected))
                end
            end
        ''')
