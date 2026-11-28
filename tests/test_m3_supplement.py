"""M3 对抗测试：公告解析、补证校验、门禁负例与可复现性。

这些测试只使用合成文本与小型夹具，不访问网络，也不改动任何既有验收数据。
"""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest

WORKSPACE = Path(__file__).resolve().parents[1]
SOURCE = WORKSPACE / "source" if (WORKSPACE / "source" / "lqw").is_dir() else WORKSPACE
sys.path.insert(0, str(SOURCE))
sys.path.insert(0, str(SOURCE / "scripts"))
sys.path.insert(0, str(SOURCE / "audit/rebuild"))

from lqw import data_integrity as D  # noqa: E402
from lqw import supplement as S  # noqa: E402
from lqw.v04_strategy import test_strategy  # noqa: E402
import m3_supplement as M  # noqa: E402

TEMP_ROOT = WORKSPACE / "evidence" if (WORKSPACE / "evidence").is_dir() else None
HAS_BASELINE = (WORKSPACE / "m2" / "data2-r019-conservative-visibility" / "evidence-index.json").is_file()

SHANGHAI_NOTICE = """
上海某某股份有限公司2017年年度权益分派实施公告
重要内容提示：每股派发现金红利0.5元（含税），每股转增0.4股。
一、通过分配、转增股本方案的股东大会届次和日期
二、权益分派方案
每股派发现金红利0.5元（含税），以资本公积金向全体股东每股转增0.4股。
三、相关日期
股份类别股权登记日最后交易日除权（息）日新增无限售条件流通股份上市日现金红利发放日
Ａ股2018/7/16－2018/7/172018/7/182018/7/17
四、分配、转增股本实施办法
"""

SHENZHEN_NOTICE = """
某某股份有限公司2017年年度权益分派实施公告
二、权益分派方案
以公司现有总股本407,083,000股为基数，向全体股东每10股派1.50元人民币现金（含税；扣税后每10股派1.35元）。
三、股权登记日与除权除息日
本次权益分派股权登记日为：2018年5月24日，除权除息日为：2018年5月25日。
五、现金红利发放
A股股东现金红利将于2018年5月25日通过股东托管证券公司直接划入其资金账户。
六、本次所送（转）的无限售流通股的起始交易日为2018年5月25日。
"""


def shanghai_with_placeholder() -> str:
    return SHANGHAI_NOTICE.replace("Ａ股2018/7/16－2018/7/172018/7/182018/7/17",
                                   "Ａ股2018/7/16－2018/7/17－2018/7/17")


class NoticeParserTests(unittest.TestCase):
    def test_shanghai_notice_parsed_exactly(self):
        notice = S.parse_implementation_notice(SHANGHAI_NOTICE)
        self.assertEqual(notice.claims["cash_gross_per_share"], "0.5")
        self.assertEqual(notice.claims["bonus_ratio"], "0.4")
        self.assertEqual(notice.claims["record_date"], "2018-07-16")
        self.assertEqual(notice.claims["ex_date"], "2018-07-17")
        self.assertEqual(notice.claims["share_available_date"], "2018-07-18")
        self.assertEqual(notice.claims["pay_date"], "2018-07-17")
        self.assertEqual(notice.claims["retained_ratio"], "1")
        self.assertIn("table", notice.notes["date_sources"])

    def test_shenzhen_notice_parsed_exactly(self):
        notice = S.parse_implementation_notice(SHENZHEN_NOTICE)
        self.assertEqual(notice.claims["cash_gross_per_share"], "0.15")
        self.assertEqual(notice.claims["bonus_ratio"], "0")
        self.assertEqual(notice.claims["record_date"], "2018-05-24")
        self.assertEqual(notice.claims["ex_date"], "2018-05-25")
        self.assertEqual(notice.claims["pay_date"], "2018-05-25")

    def test_placeholder_means_no_share_available_date(self):
        notice = S.parse_implementation_notice(shanghai_with_placeholder())
        self.assertNotIn("share_available_date", notice.claims)

    def test_cash_conflict_is_refused(self):
        text = SHANGHAI_NOTICE.replace("每股派发现金红利0.5元（含税），以资本公积金",
                                       "每10股派1.50元，另每股派发现金红利0.5元（含税），以资本公积金")
        with self.assertRaises(S.SupplementRefused) as caught:
            S.parse_implementation_notice(text)
        self.assertEqual(caught.exception.code, "supplement_cash_conflict")

    def test_split_terms_are_unsupported(self):
        text = SHANGHAI_NOTICE.replace("四、分配、转增股本实施办法",
                                       "四、本次方案同时按每10股缩股2股执行")
        with self.assertRaises(S.SupplementRefused) as caught:
            S.parse_implementation_notice(text)
        self.assertEqual(caught.exception.code, "supplement_split_terms_unsupported")

    def test_missing_plan_section_is_refused(self):
        text = SHANGHAI_NOTICE.replace("二、权益分派方案", "二、其他事项")
        with self.assertRaises(S.SupplementRefused) as caught:
            S.parse_implementation_notice(text)
        self.assertEqual(caught.exception.code, "supplement_plan_section_missing")

    def test_wrong_notice_kind_is_refused(self):
        with self.assertRaises(S.SupplementRefused) as caught:
            S.parse_implementation_notice("某某公司2017年年度报告摘要")
        self.assertEqual(caught.exception.code, "supplement_notice_kind")

    def test_notice_date_uses_beijing_time(self):
        # 2018-05-18T16:30:00Z 在北京时间已经是 2018-05-19 00:30；按 UTC 取日期会错一天。
        self.assertEqual(M._visible_from_ms(1526661000000), "2018-05-19T23:59:59+08:00")


class ReconciliationTests(unittest.TestCase):
    def event(self, **overrides):
        event = {"event_id": "E1", "security_id": "S1", "kind": "distribution", "record_date": "2018-07-16",
                 "ex_date": "2018-07-17", "pay_date": "2018-07-17", "share_available_date": "2018-07-18",
                 "implementation_announcement_date": "2018-07-09", "cash_gross_per_share": "0.5",
                 "bonus_ratio": "0.4", "retained_ratio": "1", "source_refs": []}
        event.update(overrides)
        return event

    def test_mismatch_blocks_version(self):
        provider = {"cash_gross_per_share": "0.5", "bonus_ratio": "0.4"}
        announcement = {"cash_gross_per_share": "0.5", "bonus_ratio": "0.3"}
        reconciliation = S.reconcile(self.event(), provider, announcement)
        self.assertFalse(reconciliation.ok)
        with self.assertRaises(S.SupplementRefused):
            S.require_reconciled([reconciliation])

    def test_missing_event_value_is_not_silently_filled(self):
        announcement = {"cash_gross_per_share": "0.5"}
        reconciliation = S.reconcile(self.event(cash_gross_per_share=None), {}, announcement)
        self.assertFalse(reconciliation.ok)
        self.assertEqual(reconciliation.mismatches[0]["reason"], "event_missing")


def make_fixture(folder, *, corporate=None):
    import numpy as np
    folder = Path(folder)
    calendar = ["2020-01-01", "2020-01-02", "2020-01-03", "2020-01-06", "2020-01-07", "2020-01-08"]
    securities = [{"security_id": "S1", "code": "000001.SZ", "market": "SZSE", "list_date": "2019-01-01",
                   "delist_date": None, "membership_status": "known", "source_refs": ["synthetic-membership"]}]
    rows = [(0, day) for day in range(6)]
    arrays = {"sid": np.zeros(len(rows), dtype=np.int32), "date": np.array([r[1] for r in rows], dtype=np.int32),
              "suspended": np.zeros(len(rows), dtype=np.int8), "st": np.zeros(len(rows), dtype=np.int8),
              "delisting": np.zeros(len(rows), dtype=np.int8), "circ_mv_unit": np.ones(len(rows), dtype=np.int8),
              "rule": np.zeros(len(rows), dtype=np.int32), "terms_rule": np.zeros(len(rows), dtype=np.int32),
              "corporate_action_pending": np.zeros(len(rows), dtype=np.int8),
              "share_unit_changed": np.zeros(len(rows), dtype=np.int8),
              "adj_factor": np.ones(len(rows)), "circ_mv": np.full(len(rows), 100.0),
              "volume": np.full(len(rows), 100000, dtype=np.int64),
              "amount": np.full(len(rows), 1000000, dtype=np.int64)}
    for name in ("open", "high", "low", "close"):
        arrays[name] = np.full(len(rows), 10000, dtype=np.int64)
    meta = {"dataset_identity": "synthetic-contract-v1", "evidence_kind": "synthetic",
            "calendar": calendar, "securities": securities, "rules": []}
    (folder / "corporate.json").write_text(json.dumps(corporate or {"distributions": [], "issues": [], "share_exchanges": []}))
    (folder / "manifest.json").write_text(json.dumps({"files_sha256": {"corporate.json": D.sha256(folder / "corporate.json")}}))
    panel = type("Panel", (), {})()
    panel.meta, panel.calendar, panel.securities = meta, calendar, securities
    panel.arrays, panel.root = arrays, str(folder)
    panel.day_ptr = np.arange(7)
    panel.day_rows = np.arange(6)
    return panel


def spec_fixture():
    spec = test_strategy("momentum")
    spec["entry"]["window"] = 2
    spec["price_basis"] = "raw"
    spec["universe"]["include_codes"] = ["000001.SZ"]
    return spec


def evidence(root, *, proves=("distribution_terms", "ex_date", "record_date",
                              "implementation_announcement_date", "pay_date"),
             visible="2020-01-01T23:59:59+08:00"):
    original = Path(root) / "notice.pdf"
    original.write_bytes(b"synthetic issuer notice")
    return D.EvidenceRecord("SRC", "issuer_announcement", None, str(original), D.sha256(original),
                            "2026-01-01T00:00:00+00:00", None, visible, ("S1",), ("E1",), proves,
                            ("account_settlement",))


class GateNegativeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=TEMP_ROOT)
        self.root = Path(self.temp.name)
        self.panel = make_fixture(self.root)
        self.requirement = D.infer_requirement(spec_fixture(), "2020-01-01", "2020-01-06")

    def tearDown(self):
        self.temp.cleanup()

    def plan(self):
        return D.DataRequirementPlanner(self.panel).plan(self.requirement, actual_fills=[])

    def write_event(self, event):
        (self.root / "corporate.json").write_text(json.dumps(
            {"distributions": [event], "issues": [], "share_exchanges": []}))
        (self.root / "manifest.json").write_text(json.dumps(
            {"files_sha256": {"corporate.json": D.sha256(self.root / "corporate.json")}}))

    def event(self, **overrides):
        event = {"event_id": "E1", "security_id": "S1", "kind": "distribution", "record_date": "2020-01-02",
                 "ex_date": "2020-01-03", "pay_date": "2020-01-03", "implementation_announcement_date": "2020-01-01",
                 "cash_gross_per_share": "0.1", "bonus_ratio": "0", "retained_ratio": "1",
                 "source_refs": ["SRC"], "sources": None}
        event.update(overrides)
        return event

    def kinds(self, report):
        return [finding["kind"] for finding in report["findings"]]

    def test_null_sources_do_not_crash(self):
        self.write_event(self.event())
        report = D.DataQualityGate(self.panel, evidence_records={"SRC": evidence(self.root)}).run(self.plan())
        self.assertEqual(report["status"], "VERIFIED", report["findings"])

    def test_unregistered_reference_blocks(self):
        self.write_event(self.event())
        report = D.DataQualityGate(self.panel).run(self.plan())
        self.assertEqual(report["status"], "MISSING")
        self.assertIn("evidence_not_indexed", self.kinds(report))

    def test_claim_value_conflict_blocks(self):
        self.write_event(self.event(sources=[{"id": "SRC", "verified_claims": {"cash_gross_per_share": "0.2"}}]))
        report = D.DataQualityGate(self.panel, evidence_records={"SRC": evidence(self.root)}).run(self.plan())
        self.assertEqual(report["status"], "CONFLICT")
        self.assertIn("evidence_claim_value_mismatch", self.kinds(report))

    def test_numerically_equal_claim_is_not_conflict(self):
        self.write_event(self.event(sources=[{"id": "SRC", "verified_claims": {"cash_gross_per_share": "0.100000"}}]))
        report = D.DataQualityGate(self.panel, evidence_records={"SRC": evidence(self.root)}).run(self.plan())
        self.assertEqual(report["status"], "VERIFIED", report["findings"])

    def test_null_terms_do_not_crash(self):
        self.write_event(self.event(cash_gross_per_share=None, bonus_ratio=None))
        report = D.DataQualityGate(self.panel, evidence_records={"SRC": evidence(self.root)}).run(self.plan())
        self.assertIn("corporate_terms_null", self.kinds(report))
        claims = D.DataQualityGate._required_event_claims(self.event(cash_gross_per_share=None), "legacy_research_gross")
        self.assertNotIn("pay_date", claims)

    def test_future_visibility_blocks(self):
        self.write_event(self.event())
        record = evidence(self.root, visible="2020-01-04T23:59:59+08:00")
        report = D.DataQualityGate(self.panel, evidence_records={"SRC": record}).run(self.plan())
        self.assertIn("historical_visibility_unproven", self.kinds(report))

    def test_missing_field_scope_blocks(self):
        self.write_event(self.event())
        record = evidence(self.root, proves=("ex_date",))
        report = D.DataQualityGate(self.panel, evidence_records={"SRC": record}).run(self.plan())
        self.assertIn("evidence_field_scope_missing", self.kinds(report))


@unittest.skipUnless(HAS_BASELINE, "需要 M3 工作区里的 r019 基线版本")
class DeterminismTests(unittest.TestCase):
    def test_index_payload_has_no_wall_clock(self):
        payload = M._index_payload({"created_at": "2026-11-10T00:00:00+00:00", "records": [],
                                    "acquisition_records": [], "reconciliations": [],
                                    "evidence_root": "x", "parser_versions": {}}, {})
        self.assertNotIn("created_at", payload)
        self.assertIn("base_index_sha256", payload)

    def test_visible_from_ms_round_trip(self):
        self.assertEqual(M._visible_from_ms(None), None)
        self.assertEqual(M._visible_from_ms(0), None)


if __name__ == "__main__":
    unittest.main()
