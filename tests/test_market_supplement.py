import json
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from supplement_daily_basic import supplement, sha256
from apply_market_repairs import apply as apply_reviewed
from prepare_halt_repairs import prepare as prepare_halts
from test_data_integrity import make_fixture


class MarketSupplementTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.base = self.root / "base"
        self.panel = make_fixture(self.base)
        self.out = self.root / "new"

    def tearDown(self):
        self.temp.cleanup()

    def observation(self, value, *, raw_name="source"):
        fields = ["ts_code", "trade_date", "circ_mv"]
        values = ["000001.SZ", "20200102", value]
        body = self.root / (raw_name + ".json")
        body.write_text(json.dumps({"code": 0, "data": {"fields": fields, "items": [values]}}))
        digest = sha256(body)
        body.rename(self.root / (digest + ".json"))
        receipt = self.root / (raw_name + ".receipt.json")
        receipt.write_text(json.dumps({"acquired_at": "2026-11-12T01:00:00+00:00",
            "bodies": [{"body_sha256": digest}], "result": {"accepted": True, "at_limit": False,
                "api": "daily_basic", "response_sha256": digest, "row_count": 1,
                "rows": [dict(zip(fields, values))],
                "request": {"params": {"trade_date": "20200102"}, "limit": 6000}}}))
        return receipt

    def missing_cap(self):
        self.panel.arrays["circ_mv"][1] = np.nan
        np.savez_compressed(self.base / "bars.npz", **self.panel.arrays)
        path = self.base / "manifest.json"
        manifest = json.loads(path.read_text())
        manifest["files_sha256"]["bars.npz"] = sha256(self.base / "bars.npz")
        path.write_text(json.dumps(manifest))

    def test_missing_only_new_snapshot_with_raw_provenance(self):
        self.missing_cap()
        old_digest = sha256(self.base / "bars.npz")
        report = supplement(self.base, [self.observation(12.5)], self.out)
        self.assertEqual(report["coverage"]["filled_missing"], 1)
        with np.load(self.out / "bars.npz") as data:
            self.assertEqual(data["circ_mv"][1], 12.5)
            self.assertEqual(data["circ_mv_unit"][1], 0)
            np.testing.assert_array_equal(data["close"], self.panel.arrays["close"])
        self.assertEqual(sha256(self.base / "bars.npz"), old_digest)
        manifest = json.loads((self.out / "manifest.json").read_text())
        self.assertTrue(all(sha256(self.out / p) == h for p, h in manifest["files_sha256"].items()))
        with self.assertRaises(FileExistsError):
            supplement(self.base, [self.observation(12.5)], self.out)

    def test_existing_value_conflict_cannot_publish_or_overwrite(self):
        with self.assertRaisesRegex(ValueError, "冲突"):
            supplement(self.base, [self.observation(12.5)], self.out)
        self.assertFalse(self.out.exists())

    def test_changed_original_and_duplicate_source_refuse(self):
        receipt = self.observation(12.5)
        digest = json.loads(receipt.read_text())["result"]["response_sha256"]
        path = self.root / (digest + ".json")
        original = path.read_bytes()
        path.write_bytes(original + b" ")
        with self.assertRaisesRegex(ValueError, "摘要"):
            supplement(self.base, [receipt], self.out)
        path.write_bytes(original)
        with self.assertRaisesRegex(ValueError, "重复"):
            supplement(self.base, [receipt, receipt], self.out)

    def test_equivalent_units_are_compared_before_deciding_conflict(self):
        report = supplement(self.base, [self.observation(0.01)], self.out)
        self.assertEqual(report["coverage"], {"existing_equal": 1})
        self.assertEqual(report["changes"], [])

    def repair_plan(self):
        source = self.root / "notice.txt"
        source.write_text("issuer suspension notice")
        plan = {"base_manifest_sha256": sha256(self.base / "manifest.json"), "review": "fixture-reviewed",
                "sources": {"source": {"path": source.name, "sha256": sha256(source),
                                       "url": "https://example.test/notice", "acquired_at": "2026-11-12T01:00:00Z"}},
                "changes": [{"security_id": "S1", "date": "2020-01-02", "field": "suspended",
                             "before": 0, "after": 1, "basis": "verified issuer notice",
                             "source_refs": ["source"]}]}
        target = self.root / "repairs.json"
        target.write_text(json.dumps(plan))
        return target

    def test_reviewed_repair_preserves_source_snapshot_and_retains_original(self):
        original = sha256(self.base / "bars.npz")
        result = apply_reviewed(self.base, self.repair_plan(), self.out)
        self.assertEqual(result["changes"], 1)
        self.assertEqual(original, sha256(self.base / "bars.npz"))
        with np.load(self.out / "bars.npz") as bars:
            self.assertEqual(bars["suspended"][1], 1)
        self.assertEqual(len(list((self.out / "market-repair-originals").rglob("*.txt"))), 1)

    def test_successive_repairs_keep_each_prior_report_and_original(self):
        target = self.repair_plan()
        first = apply_reviewed(self.base, target, self.out)
        old_manifest = sha256(self.out / "manifest.json")
        plan = json.loads(target.read_text())
        plan["base_manifest_sha256"] = old_manifest
        plan["changes"][0].update(field="opening_blocked", before=0, after=1)
        second_plan = self.root / "second.json"
        second_plan.write_text(json.dumps(plan))
        second = self.root / "second-snapshot"
        apply_reviewed(self.out, second_plan, second)
        manifest = json.loads((second / "manifest.json").read_text())
        self.assertEqual(len(manifest["reviewed_market_repairs"]), 2)
        self.assertEqual(old_manifest, sha256(self.out / "manifest.json"))
        self.assertEqual(sha256(self.out / first["report"]), sha256(second / first["report"]))
        self.assertTrue(all(sha256(second / p) == h for p, h in manifest["files_sha256"].items()))

    def test_reviewed_repair_rejects_changed_notice_or_stale_before_value(self):
        target = self.repair_plan()
        (self.root / "notice.txt").write_text("changed notice")
        with self.assertRaisesRegex(ValueError, "原件"):
            apply_reviewed(self.base, target, self.out)
        target = self.repair_plan()
        plan = json.loads(target.read_text());plan["changes"][0]["before"] = 1
        target.write_text(json.dumps(plan))
        with self.assertRaisesRegex(ValueError, "前值"):
            apply_reviewed(self.base, target, self.out)
        self.assertFalse(self.out.exists())

    def test_halt_inference_needs_positive_resumption_and_no_contradicting_quote(self):
        for field in ("open", "high", "low", "close", "volume"):
            self.panel.arrays[field][1] = 0
        np.savez_compressed(self.base / "bars.npz", **self.panel.arrays)
        observations = self.root / "observations"
        (observations / "raw").mkdir(parents=True)
        reviewed = self.root / "reviewed.json";reviewed.write_text("[]")

        def save_case(api, rows):
            fields = list(rows[0])
            raw = observations / "raw" / "pending.json"
            raw.write_text(json.dumps({"code": 0, "data": {"fields": fields, "items": [list(r.values()) for r in rows]}}))
            digest = sha256(raw);raw.rename(raw.with_name(digest + ".json"))
            (observations / (api + ".json")).write_text(json.dumps({
                "case": {"api": api, "limit": 6000, "params": {"ts_code": "000001.SZ", "start_date": "20200101", "end_date": "20200108"}},
                "retrieved_at": "2026-11-12T01:00:00Z",
                "result": {"accepted": True, "at_limit": False, "row_count": len(rows), "rows": rows, "response_sha256": digest}}))

        quote = {"ts_code": "000001.SZ", "trade_date": "20200103", "open": 1, "high": 1, "low": 1, "close": 1, "vol": 100}
        save_case("suspend", [{"ts_code": "000001.SZ", "suspend_date": "20200102", "resume_date": "20200103"}])
        save_case("daily", [quote])
        result = prepare_halts(self.base, observations, reviewed, self.root / "valid.json")
        self.assertEqual(result["changes"], {"suspended": 1, "opening_blocked": 1})
        save_case("daily", [quote, {**quote, "trade_date": "20200102"}])
        result = prepare_halts(self.base, observations, reviewed, self.root / "conflict.json")
        self.assertEqual(result["changes"], {})
        self.assertEqual(result["unresolved_stock_days"], 1)
        save_case("daily", [{**quote, "vol": 0}])
        result = prepare_halts(self.base, observations, reviewed, self.root / "no-trade.json")
        self.assertEqual(result["changes"], {})
