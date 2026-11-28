import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from index_corporate_originals import build, sha256
from test_data_integrity import make_fixture, distribution
from test_data_integrity import spec_fixture
from lqw.data_integrity import DataQualityGate, DataRequirementPlanner, infer_requirement
from dataclasses import replace


class CorporateOriginalIndexTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.base, self.out, self.ledger = (self.root / n for n in ("base", "out", "ledger"))
        (self.ledger / "bodies").mkdir(parents=True)
        (self.ledger / "receipts").mkdir()
        rows = [{"ts_code": "000001.SZ", "div_proc": "实施", "record_date": "20200102",
                 "ex_date": "20200103", "pay_date": "20200103", "div_listdate": None,
                 "imp_ann_date": "20200101", "stk_div": 0, "cash_div_tax": 0.1},
                {"ts_code": "000001.SZ", "div_proc": "实施", "record_date": "20200106",
                 "ex_date": "20200107", "pay_date": "20200107", "div_listdate": None,
                 "imp_ann_date": "20200103", "stk_div": 0, "cash_div_tax": 0.2}]
        body = self.ledger / "bodies/temp.bin"
        body.write_text(json.dumps({"code": 0, "data": {"fields": list(rows[0]),
            "items": [list(row.values()) for row in rows], "has_more": False}}))
        self.digest = sha256(body)
        self.body = body.with_name(self.digest + ".bin");body.rename(self.body)
        receipt = {"body_sha256": self.digest, "finished_at": "2026-11-12T01:00:00Z",
                   "call": {"api": "dividend", "limit": 2000},
                   "result": {"accepted": True, "at_limit": False, "response_sha256": self.digest,
                              "row_count": 2, "rows": rows}}
        (self.ledger / "receipts/1.json").write_text(json.dumps(receipt))
        events = []
        for n, row in enumerate(rows):
            events.append(distribution(event_id="E" + str(n), bonus_ratio="0", cash_gross_per_share=str(row["cash_div_tax"]),
                record_date="2020-01-02" if n == 0 else "2020-01-06",
                ex_date="2020-01-03" if n == 0 else "2020-01-07",
                pay_date="2020-01-03" if n == 0 else "2020-01-07", share_available_date=None,
                implementation_announcement_date="2020-01-01" if n == 0 else "2020-01-03",
                source_refs=[self.digest], original_rows=[{"body_sha256": self.digest,
                    "body_path": "/old/missing.bin", "receipt_path": "/old/1.json", "row_index": n}]))
        make_fixture(self.base, corporate={"distributions": events, "issues": [], "share_exchanges": []})
        (self.base / "evidence-index.json").write_text(json.dumps({"records": []}))
        self.seal()

    def tearDown(self):
        self.temp.cleanup()

    def seal(self):
        p = self.base / "manifest.json"
        manifest = json.loads(p.read_text())
        for name in ("corporate.json", "evidence-index.json"):
            manifest["files_sha256"][name] = sha256(self.base / name)
        manifest["evidence_index"] = "evidence-index.json"
        p.write_text(json.dumps(manifest))

    def test_each_row_binds_its_values_and_keeps_public_time_unknown(self):
        old = sha256(self.base / "corporate.json")
        result = build(self.base, self.ledger, self.out)
        self.assertEqual(result["new_records"], 2)
        self.assertEqual(old, sha256(self.base / "corporate.json"))
        events = json.loads((self.out / "corporate.json").read_text())["distributions"]
        self.assertNotEqual(events[0]["source_refs"], events[1]["source_refs"])
        self.assertEqual(events[0]["sources"][0]["verified_claims"]["cash_gross_per_share"], "0.1")
        for record in json.loads((self.out / "evidence-index.json").read_text())["records"]:
            self.assertIsNone(record["earliest_visible_at"])
            self.assertEqual(len(record["event_ids"]), 1)
        manifest = json.loads((self.out / "manifest.json").read_text())
        self.assertTrue(all(sha256(self.out / p) == h for p, h in manifest["files_sha256"].items()))

    def test_mismatching_field_is_recorded_and_not_backed_by_other_fields(self):
        path = self.base / "corporate.json"
        value = json.loads(path.read_text());value["distributions"][0]["cash_gross_per_share"] = "9"
        path.write_text(json.dumps(value));self.seal()
        result = build(self.base, self.ledger, self.out)
        self.assertEqual(result["issue_count"], 1)
        events = json.loads((self.out / "corporate.json").read_text())["distributions"]
        self.assertEqual(events[0]["cash_gross_per_share"], "9")
        self.assertNotIn("cash_gross_per_share", events[0]["sources"][0]["verified_claims"])

    def test_latest_observation_does_not_grant_historical_visibility(self):
        import indicators as I
        build(self.base, self.ledger, self.out)
        panel = I.load(self.out)
        panel.meta['evidence_kind'] = 'latest_series'
        req = infer_requirement(spec_fixture(), '2020-01-01', '2020-01-07')
        for mode, missing in [('latest_exploration', False), ('historical_as_of', True)]:
            plan = DataRequirementPlanner(panel).plan(replace(req, point_in_time_mode=mode))
            gate = DataQualityGate(panel)
            evidence = gate._load_evidence(json.loads((self.out / 'manifest.json').read_text()))
            gate._corporate(plan, evidence)
            self.assertEqual(any(r['kind'] == 'historical_visibility_unproven' for r in gate.groups.values()), missing)
            if not missing:
                self.assertEqual(gate.counters['corporate_latest_observed_fields'], 14)
                self.assertEqual(gate.counters['corporate_historical_fields_verified'], 0)

    def test_modified_original_is_rejected_before_copy(self):
        self.body.write_bytes(self.body.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "摘要"):
            build(self.base, self.ledger, self.out)
        self.assertFalse(self.out.exists())

    def test_relocated_legacy_receipt_is_found_by_verified_content_hash(self):
        archive = self.root / "archive";archive.mkdir()
        receipt = archive / "temp.json"
        receipt.write_text(json.dumps({"api": "dividend", "raw_sha256": self.digest,
            "acquired_at": "2026-11-12T01:00:00Z", "limit": 2000, "accepted": True,
            "at_limit": False, "row_count": 2}))
        name = sha256(receipt) + ".json";receipt.rename(archive / name)
        path = self.base / "corporate.json";value = json.loads(path.read_text())
        for event in value["distributions"]:
            event["original_rows"][0]["receipt_path"] = "/old/" + name
        path.write_text(json.dumps(value));self.seal()
        result = build(self.base, self.ledger, self.out, originals_roots=[archive])
        self.assertEqual(result["new_records"], 2)
