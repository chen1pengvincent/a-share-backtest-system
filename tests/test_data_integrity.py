from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np

STAGE = Path(__file__).resolve().parents[1]
ROOT = STAGE
SOURCE = ROOT
TEMP = Path(__file__).resolve().parent
sys.path.insert(0, str(SOURCE))
sys.path.insert(0, str(SOURCE / "audit/rebuild"))

from lqw import data_integrity as D
from lqw.v04_strategy import test_strategy as build_test_strategy


def make_fixture(folder, *, corporate=None):
    """Create temporary bytes and load them through the production panel reader."""
    import indicators as I
    import synth as S

    folder = Path(folder)
    calendar = ["2020-01-01", "2020-01-02", "2020-01-03", "2020-01-06", "2020-01-07", "2020-01-08"]
    securities = [
        {"security_id": "S1", "code": "000001.SZ", "market": "SZSE", "board": "main",
         "list_date": "2019-01-01", "delist_date": None, "membership_status": "known",
         "membership_intervals": [], "provider_addresses": [], "source_refs": ["synthetic-membership"]},
        {"security_id": "S2", "code": "600000.SH", "market": "SSE", "board": "main",
         "list_date": "2019-01-01", "delist_date": "2020-01-03", "membership_status": "known",
         "membership_intervals": [], "provider_addresses": [], "source_refs": ["synthetic-membership"]},
    ]
    rows = {row["security_id"]: [S.bar(day, 1, 1, 1, 1, prev_close=1, circ_mv=100, volume=100000,
                                      terms_rule=0)
                                 for day in calendar] for row in securities}
    rules = [{"identity": "synthetic-rule", "buy_min": 100, "buy_step": 100,
              "sell_min": 100, "sell_step": 100, "sell_odd_lot": True,
              "max_order_quantity": 1000000, "price_tick": "0.01", "t_plus": 1,
              "stamp_tax_sell": "0", "transfer_fee": "0", "transfer_basis": "notional",
              "transfer_minimum": "0"}]
    S.write_dataset(folder, calendar, securities, rows, rules,
                    corporate=corporate or {"distributions": [], "issues": [], "share_exchanges": []})
    names = ("bars.npz", "day_index.npz", "meta.json", "corporate.json")
    (folder / "manifest.json").write_text(json.dumps(
        {"files_sha256": {name: D.sha256(folder / name) for name in names}}))
    return I.load(folder)


def spec_fixture():
    spec = build_test_strategy("momentum")
    spec["entry"]["window"] = 2
    spec["price_basis"] = "raw"
    spec["universe"]["include_codes"] = ["000001.SZ", "600000.SH"]
    return spec


def distribution(**overrides):
    event = {"event_id": "E1", "security_id": "S1", "kind": "distribution", "record_date": "2020-01-02",
             "ex_date": "2020-01-03", "pay_date": "2020-01-03", "share_available_date": "2020-01-03",
             "implementation_announcement_date": "2020-01-01", "cash_gross_per_share": "0",
             "bonus_ratio": "0.1", "retained_ratio": "1", "source_refs": []}
    event.update(overrides)
    return event


class RequirementTests(unittest.TestCase):
    def test_five_real_strategies_infer_from_actual_formulas(self):
        expected = {"bbi": 80, "ma20": 20, "momentum20": 21, "factor": 21, "stateful_python": 80}
        for name, window in expected.items():
            with self.subTest(name=name):
                spec = json.loads((SOURCE / f"audit/expanded-20261107/strategies/{name}.json").read_text())
                req = D.infer_requirement(spec, "2012-01-04", "2012-04-23")
                self.assertEqual(req.lookback_window, window)
                self.assertIn("current.suspended", req.required_fields)
                needs_cap = spec["kind"] == "bbi_pullback" or spec["universe"]["min_circ_mv_yuan"] is not None
                self.assertEqual("current.circ_mv" in req.required_fields, needs_cap)
                self.assertEqual("current.circ_mv_unit" in req.required_fields, needs_cap)
                self.assertIn("execution_rules", req.required_fields)

    def test_real_python_source_fields_not_author_checkbox(self):
        spec = json.loads((SOURCE / "audit/expanded-20261107/strategies/stateful_python.json").read_text())
        req = D.infer_requirement(spec, "2012-01-04", "2012-04-23")
        for name in ("current.suspended", "current.close", "current.low", "membership.status"):
            self.assertIn(name, req.required_fields)
        self.assertNotIn("history.close", req.required_fields)

    def test_point_in_time_mode_is_honest(self):
        requirement = D.infer_requirement(spec_fixture(), "2020-01-01", "2020-01-06")
        self.assertEqual(requirement.point_in_time_mode, "latest_exploration")
        with self.assertRaises(D.DataIntegrityError) as caught:
            D.infer_requirement(spec_fixture(), "2020-01-01", "2020-01-06",
                                point_in_time_mode="historical_as_of")
        self.assertEqual(caught.exception.code, "UNSUPPORTED")

    def test_dynamic_field_is_unsupported(self):
        source = 'def evaluate(context, parameters, state):\n    row=context["current"].get("S1")\n    name="close"\n    return {"candidates": [], "state": {}, "x": row.get(name)}\n'
        with self.assertRaises(D.DataIntegrityError) as caught:
            D.infer_python_fields(source)
        self.assertEqual(caught.exception.code, "UNSUPPORTED")

    def test_unknown_field_is_unsupported(self):
        with self.assertRaises(D.DataIntegrityError) as caught:
            D.StrategyDataRequirement("s", {"markets": ["SSE"]}, ("2020-01-01", "2020-01-02"), 2,
                                      "1d", ("current.finance",), "historical_as_of")
        self.assertEqual(caught.exception.code, "UNSUPPORTED")

    def test_minute_and_order_book_are_unsupported(self):
        for frequency in ("1m", "tick", "order_book"):
            with self.subTest(frequency=frequency), self.assertRaises(D.DataIntegrityError) as caught:
                D.StrategyDataRequirement("s", {"markets": ["SSE"]}, ("2020-01-01", "2020-01-02"), 2,
                                          frequency, (), "historical_as_of")
            self.assertEqual(caught.exception.code, "UNSUPPORTED")

    def test_bse_is_unsupported(self):
        with self.assertRaises(D.DataIntegrityError) as caught:
            D.StrategyDataRequirement("s", {"markets": ["BSE"]}, ("2020-01-01", "2020-01-02"), 2,
                                      "1d", (), "historical_as_of")
        self.assertEqual(caught.exception.code, "UNSUPPORTED")

    def test_runtime_undeclared_field_fails(self):
        req = D.StrategyDataRequirement("s", {"markets": ["SSE"]}, ("2020-01-01", "2020-01-02"), 2,
                                        "1d", ("current.close",), "historical_as_of")
        row = D.RequirementGuard(req).context({"current": {"S1": {"close": "10", "low": "9"}}})["current"]["S1"]
        self.assertEqual(row["close"], "10")
        with self.assertRaises(D.DataIntegrityError) as caught:
            _ = row["low"]
        self.assertEqual(caught.exception.code, "DATA_REQUIREMENT_MISSING")

    def test_runtime_alias_get_fails(self):
        req = D.StrategyDataRequirement("s", {"markets": ["SSE"]}, ("2020-01-01", "2020-01-02"), 2,
                                        "1d", ("current.close",), "historical_as_of")
        context = D.RequirementGuard(req).context({"current": {"S1": {"close": "10", "low": "9"}}})
        row = context["current"].get("S1")
        with self.assertRaises(D.DataIntegrityError):
            row.get("low")

    def test_guard_preserves_history_scalars_and_real_factor_result(self):
        from strategy_adapter import StrategyAdapter
        from lqw.v04_strategy import compute_factor

        with tempfile.TemporaryDirectory(dir=TEMP) as folder:
            panel = make_fixture(folder)
            spec = spec_fixture()
            requirement = D.infer_requirement(spec, "2020-01-01", "2020-01-06")
            adapter = StrategyAdapter(panel, spec)
            account = {"cash": "1000000", "lots": [], "pending_sells": {}}
            raw = adapter.context(3, account)
            guarded = D.RequirementGuard(requirement).context(raw)
            self.assertEqual(guarded["history"]["S1"][-1]["date"], "2020-01-06")
            self.assertEqual(guarded["history"]["S1"][-1]["close"], "1.0000")
            factor = {"kind": "ma_gap", "window": 2, "price_basis": "raw"}
            self.assertEqual(compute_factor(factor, guarded, ["S1"]),
                             compute_factor(factor, raw, ["S1"]))

    def test_daily_volume_is_not_opening_proof(self):
        self.assertNotIn("opening_0930_tradable", D.TOP_LEVEL)


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=TEMP)
        self.root = Path(self.temp.name)
        self.original = self.root / "original.pdf"
        self.original.write_bytes(b"original evidence bytes")
        self.values = dict(evidence_id="E1", source_type="issuer_announcement", original_url="https://example.invalid/doc",
            local_path=str(self.original), sha256=D.sha256(self.original), acquired_at="2026-11-08T06:18:58+00:00",
            published_at=None, earliest_visible_at="2012-05-31T00:00:00+08:00", security_ids=("S1",), event_ids=("E1",),
            proves=("implementation_announcement_date",), not_certified=("account_tax", "fractional_shares"))

    def tearDown(self):
        self.temp.cleanup()

    def test_real_hash_and_visibility(self):
        record = D.EvidenceRecord(**self.values)
        self.assertTrue(record.visible_as_of("2012-06-06T21:30:00+08:00"))
        self.assertFalse(record.visible_as_of("2012-05-30T21:30:00+08:00"))

    def test_future_announcement_cannot_be_used_early(self):
        record = D.EvidenceRecord(**self.values)
        self.assertFalse(record.visible_as_of("2012-05-01T00:00:00+08:00"))

    def test_tampered_original_fails(self):
        self.original.write_bytes(b"tampered")
        with self.assertRaises(D.DataIntegrityError) as caught:
            D.EvidenceRecord(**self.values)
        self.assertEqual(caught.exception.code, "EVIDENCE_HASH_MISMATCH")

    def test_missing_scope_fails(self):
        self.values["not_certified"] = ()
        with self.assertRaises(D.DataIntegrityError):
            D.EvidenceRecord(**self.values)

    def test_store_copies_and_never_overwrites(self):
        store = D.EvidenceStore(self.root / "store")
        stored = store.add(D.EvidenceRecord(**self.values))
        self.assertTrue(Path(stored.local_path).is_file())
        self.assertEqual(store.load_index()["E1"], stored)
        with self.assertRaises(FileExistsError):
            store.add(D.EvidenceRecord(**self.values))

    def test_failed_truncated_partial_and_empty_scans_differ(self):
        for scan in ({"failed": True, "events": []}, {"truncated": True, "complete_scan": True, "events": []},
                     {"partial": True, "complete_scan": True, "events": []}, {"permission_denied": True, "events": []}):
            self.assertEqual(D.scan_status(scan), D.QualityStatus.MISSING)
        self.assertEqual(D.scan_status({"complete_scan": True, "events": []}), D.QualityStatus.NOT_APPLICABLE)
        self.assertEqual(D.scan_status({"complete_scan": True, "events": [{"id": "E"}]}), D.QualityStatus.VERIFIED)

    def test_empty_unknown_response_is_not_no_event(self):
        self.assertEqual(D.scan_status({"events": []}), D.QualityStatus.MISSING)


class PlannerAndGateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=TEMP)
        self.root = Path(self.temp.name)
        self.panel = make_fixture(self.root)
        self.requirement = D.infer_requirement(spec_fixture(), "2020-01-01", "2020-01-06")

    def tearDown(self):
        self.temp.cleanup()

    def plan(self):
        return D.DataRequirementPlanner(self.panel).plan(self.requirement, actual_fills=[])

    def test_unbought_and_delisted_candidates_are_planned(self):
        plan = self.plan()
        self.assertEqual({x["security_id"] for x in plan.candidate_securities}, {"S1", "S2"})
        self.assertTrue(all(x["purchased_in_supplied_fills"] is False for x in plan.candidate_securities))
        s2 = next(x for x in plan.candidate_securities if x["security_id"] == "S2")
        self.assertEqual(s2["last_candidate_date"], "2020-01-03")

    def test_evidenced_exclusion_removes_only_inapplicable_dependencies(self):
        security = self.panel.securities[0]
        interval = {"start": "2019-01-01", "end_exclusive": "2021-01-01",
                    "status": "excluded", "reason": "predecessor ended before research",
                    "source_refs": ["original-identity-record"]}
        security["membership_intervals"] = [interval]
        self.panel.arrays["close"][self.panel.arrays["sid"] == 0] = 0
        plan = self.plan()
        self.assertEqual([r["security_id"] for r in plan.candidate_securities], ["S2"])
        self.assertEqual(plan.excluded_securities[0]["intervals"], [interval])
        self.assertTrue(D.DataQualityGate(self.panel).run(plan)["passed"])
        # A supplied holding must still undergo its account/data checks.
        held = D.DataRequirementPlanner(self.panel).plan(self.requirement, actual_fills=[{"security_id": "S1"}])
        self.assertIn("S1", [r["security_id"] for r in held.candidate_securities])
        self.assertFalse(D.DataQualityGate(self.panel).run(held)["passed"])

    def test_unproved_partial_or_future_exclusion_cannot_hide_bad_data(self):
        base = {"start": "2019-01-01", "end_exclusive": "2021-01-01", "status": "excluded",
                "reason": "excluded by original", "source_refs": ["original"]}
        cases = [[{**base, "source_refs": []}], [{**base, "end_exclusive": "2020-01-03"}],
                 [{**base, "known_at": "2020-01-07T00:00:00+08:00"}],
                 [base, {**base, "status": "known"}]]
        self.panel.arrays["close"][self.panel.arrays["sid"] == 0] = 0
        for intervals in cases:
            with self.subTest(intervals=intervals):
                self.panel.securities[0]["membership_intervals"] = intervals
                plan = self.plan()
                self.assertFalse(any(r["scope"] == "whole_window" for r in plan.excluded_securities))
                self.assertIn("S1", [r["security_id"] for r in plan.candidate_securities])
                self.assertFalse(D.DataQualityGate(self.panel).run(plan)["passed"])

    def test_delisting_effective_day_uses_exclusive_membership_boundary(self):
        security = self.panel.securities[1]
        security["membership_intervals"] = [
            {"start": "2019-01-01", "end_exclusive": "2020-01-03", "status": "known", "source_refs": ["original"]},
            {"start": "2020-01-03", "end_exclusive": "2021-01-01", "status": "excluded", "reason": "delisted", "source_refs": ["original"]}]
        row = (self.panel.arrays["sid"] == 1) & (self.panel.arrays["date"] >= 2)
        self.panel.arrays["close"][row] = 0
        self.panel.arrays["rule"][row] = -1
        plan = self.plan()
        candidate = next(r for r in plan.candidate_securities if r["security_id"] == "S2")
        self.assertEqual(candidate["last_candidate_date"], "2020-01-02")
        self.assertEqual(candidate["excluded_candidate_dates"], ["2020-01-03"])
        self.assertTrue(D.DataQualityGate(self.panel).run(plan)["passed"])

    def test_warmup_next_execution_and_no_order_days(self):
        plan = self.plan()
        self.assertEqual(plan.warmup["kind"], "effective_bars")
        self.assertEqual(plan.execution_pairs[-1]["status"], "NOT_APPLICABLE_TERMINAL")
        self.assertEqual(plan.execution_pairs[0]["execute_date"], "2020-01-02")
        self.assertEqual(plan.valuation_sessions, plan.signal_sessions)
        self.assertTrue(plan.daily_rights_check["every_session_including_no_order_days"])
        self.assertIn("pending_rights", plan.daily_rights_check["includes"])

    def test_clean_synthetic_gate_verified(self):
        report = D.DataQualityGate(self.panel).run(self.plan())
        self.assertEqual(report["status"], "VERIFIED", report["findings"])
        self.assertGreater(report["coverage"]["warmup_windows"], 0)
        self.assertGreater(report["coverage"]["current_bars_scanned"], 0)

    def test_null_is_not_zero(self):
        self.panel.arrays["close"][0] = 0
        report = D.DataQualityGate(self.panel).run(self.plan())
        self.assertEqual(report["status"], "MISSING")
        self.assertTrue(any(g["kind"] == "null_or_unknown_bar_field" for g in report["findings"]))

    def test_confirmed_halt_does_not_require_nonexistent_traded_fields(self):
        row = int(self.panel.day_slice(2)[0])
        self.panel.arrays["suspended"][row] = 1
        for name in ("open", "high", "low", "close"):
            self.panel.arrays[name][row] = 0
        self.panel.arrays["volume"][row] = -1
        report = D.DataQualityGate(self.panel).run(self.plan())
        self.assertTrue(report["passed"], report["findings"])
        self.assertGreater(report["coverage"]["halted_market_fields_not_applicable"], 0)
        # Removing the positive halt evidence must restore the price blockers.
        self.panel.arrays["suspended"][row] = -1
        report = D.DataQualityGate(self.panel).run(self.plan())
        self.assertFalse(report["passed"])
        self.assertTrue(any(g.get("field") == "current.suspended" or
                            any(s.get("field") == "current.suspended" for s in g["samples"])
                            for g in report["findings"]))

    def test_raw_strategy_does_not_require_unused_factors_or_market_cap(self):
        self.panel.arrays["adj_factor"][:] = np.nan
        self.panel.arrays["circ_mv"][:] = np.nan
        self.panel.arrays["circ_mv_unit"][:] = -1
        report = D.DataQualityGate(self.panel).run(self.plan())
        self.assertTrue(report["passed"], report["findings"])
        spec = spec_fixture()
        spec["universe"]["min_circ_mv_yuan"] = "1"
        self.requirement = D.infer_requirement(spec, "2020-01-01", "2020-01-06")
        self.assertFalse(D.DataQualityGate(self.panel).run(self.plan())["passed"])

    def test_zero_adjustment_factor_is_missing_for_adjusted_prices(self):
        spec = spec_fixture()
        spec["price_basis"] = "adjusted"
        self.requirement = D.infer_requirement(spec, "2020-01-01", "2020-01-06")
        self.panel.arrays["adj_factor"][0] = 0
        report = D.DataQualityGate(self.panel).run(self.plan())
        self.assertFalse(report["passed"])

    def test_rolling_missing_counts_are_date_based_even_if_storage_order_changes(self):
        self.panel.arrays["close"][0] = 0
        original = D.DataQualityGate(self.panel)
        original._bars(self.plan())
        # Disk row position is not market time. Shuffle every column together;
        # preflight must still use the same historical windows and diagnostics.
        permutation = np.arange(self.panel.rows)[::-1]
        self.panel.arrays = {key: value[permutation] for key, value in self.panel.arrays.items()}
        shuffled = D.DataQualityGate(self.panel)
        shuffled._bars(self.plan())
        self.assertEqual(dict(original.counters), dict(shuffled.counters))
        self.assertEqual(original.groups, shuffled.groups)

    def test_missing_corporate_terms_not_filled(self):
        event = distribution(bonus_ratio=None)
        (self.root / "corporate.json").write_text(json.dumps({"distributions": [event], "issues": [], "share_exchanges": []}))
        (self.root / "manifest.json").write_text(json.dumps({"files_sha256": {"corporate.json": D.sha256(self.root / "corporate.json")}}))
        report = D.DataQualityGate(self.panel).run(self.plan())
        self.assertTrue(any(g["kind"] == "corporate_terms_null" for g in report["findings"]))

    def test_duplicate_event_is_conflict(self):
        event = distribution()
        (self.root / "corporate.json").write_text(json.dumps({"distributions": [event, deepcopy(event)], "issues": [], "share_exchanges": []}))
        (self.root / "manifest.json").write_text(json.dumps({"files_sha256": {"corporate.json": D.sha256(self.root / "corporate.json")}}))
        report = D.DataQualityGate(self.panel).run(self.plan())
        self.assertEqual(report["status"], "CONFLICT")
        self.assertTrue(any(g["kind"] == "duplicate_event" for g in report["findings"]))

    def test_existing_engine_also_rejects_duplicate_event(self):
        import engine as E
        event = distribution()
        # Corporate reads the frozen file; use that real constructor rather than a parallel ledger.
        (self.root / "corporate.json").write_text(json.dumps({"distributions": [event, deepcopy(event)], "issues": [], "share_exchanges": []}))
        with self.assertRaisesRegex(ValueError, "重复"):
            E.Corporate(self.panel)

    def test_future_announcement_not_historically_visible(self):
        original = self.root / "future.pdf"
        original.write_bytes(b"future announcement")
        record = D.EvidenceRecord("SRC", "issuer", None, str(original), D.sha256(original),
            "2026-01-01T00:00:00+00:00", "2020-01-04T00:00:00+08:00", "2020-01-04T00:00:00+08:00",
            ("S1",), ("E1",), ("implementation_announcement_date",), ("account_receipt",))
        event = distribution(source_refs=["SRC"])
        (self.root / "corporate.json").write_text(json.dumps({"distributions": [event], "issues": [], "share_exchanges": []}))
        (self.root / "manifest.json").write_text(json.dumps({"files_sha256": {"corporate.json": D.sha256(self.root / "corporate.json")}}))
        report = D.DataQualityGate(self.panel, evidence_records={"SRC": record}).run(self.plan())
        self.assertTrue(any(g["kind"] == "historical_visibility_unproven" for g in report["findings"]))

    def test_account_unknown_blocks_fraction(self):
        gate = D.DataQualityGate(self.panel)
        self.assertTrue(gate.account_unknown(distribution(bonus_ratio="0.5"), [{"quantity": 3}]))

    def test_exchange_listing_proof_is_due_before_listing_not_registration(self):
        event = {"event_id": "X1", "security_id": "S1", "kind": "share_exchange",
                 "record_date": "2020-01-02", "entitlement_date": "2020-01-03",
                 "share_listing_date": "2020-01-07", "shares_per_old_share": "2",
                 "cash_per_old_share": "0", "reference_price": "1", "source_refs": ["TERMS", "LISTING"]}
        original = self.root / "exchange.txt"
        original.write_bytes(b"synthetic phased exchange evidence")
        def proof(identity, visible, claims):
            return D.EvidenceRecord(identity, "issuer", None, str(original), D.sha256(original),
                "2026-01-01T00:00:00+00:00", visible, visible,
                ("S1",), ("X1",), claims, ("synthetic_fixture",))
        terms = proof("TERMS", "2020-01-01T23:59:59+08:00",
                      ("record_date", "entitlement_date", "exchange_terms"))
        for visible, expected in (("2020-01-06T23:59:59+08:00", False),
                                  ("2020-01-07T10:00:00+08:00", True)):
            with self.subTest(visible=visible):
                gate = D.DataQualityGate(self.panel)
                gate._check_event_evidence(self.plan(), event, {
                    "TERMS": terms, "LISTING": proof("LISTING", visible, ("share_listing_date",))})
                self.assertEqual(any(g["kind"] == "historical_visibility_unproven"
                                     for g in gate.groups.values()), expected)
        gate = D.DataQualityGate(self.panel)
        gate._check_event_evidence(self.plan(), event, {
            "TERMS": proof("TERMS", "2020-01-06T00:00:00+08:00",
                           ("record_date", "entitlement_date", "exchange_terms")),
            "LISTING": proof("LISTING", "2020-01-06T23:59:59+08:00", ("share_listing_date",))})
        fields = {sample["field"] for group in gate.groups.values() for sample in group["samples"]}
        self.assertIn("shares_per_old_share", fields)
        self.assertNotIn("share_listing_date", fields)

    def test_account_ratio_and_price_ratio_never_mix(self):
        import corporate_model as C
        event = distribution(bonus_ratio="0.4", price_share_change_ratio="0.3983659")
        parsed = C.distribution(event, 0)
        self.assertEqual(str(parsed["bonus"]), "0.4")
        self.assertEqual(str(parsed["price_share_change"]), "0.3983659")
        self.assertNotEqual(parsed["bonus"], parsed["price_share_change"])
        self.assertFalse(D.assert_account_ratio_separate(event)["mixed"])

    def test_formal_requires_verified_and_same_binding(self):
        report = D.DataQualityGate(self.panel).run(self.plan())
        frozen = D.frozen_data_inventory(self.root)
        D.validate_formal_preflight(report, requirement=self.requirement, data_files=report["data_files"], current_data_files=frozen)
        blocked = deepcopy(report)
        blocked["passed"] = False
        blocked["status"] = "MISSING"
        blocked["binding_hash"] = D.preflight_binding(blocked)
        with self.assertRaises(D.DataIntegrityError) as caught:
            D.validate_formal_preflight(blocked, requirement=self.requirement, data_files=blocked["data_files"], current_data_files=frozen)
        self.assertEqual(caught.exception.code, "PREFLIGHT_NOT_VERIFIED")
        changed = dict(frozen)
        changed["corporate.json"] = "0" * 64
        with self.assertRaises(D.DataIntegrityError) as caught:
            D.validate_formal_preflight(report, requirement=self.requirement, data_files=report["data_files"], current_data_files=changed)
        self.assertEqual(caught.exception.code, "FROZEN_DATA_CHANGED")

    def test_planner_is_deterministic_and_compact(self):
        first, second = self.plan(), self.plan()
        self.assertEqual(first.plan_hash, second.plan_hash)
        self.assertEqual(first.statistics["expanded_field_day_rows_in_plan_json"], 0)

    def test_real_cache_minus_one_uses_engine_rule_resolver(self):
        from unittest.mock import patch
        calls = []

        class Resolver:
            def __init__(self, panel):
                self.panel = panel

            def preflight_shared_key(self, *args):
                return None

            def opening(self, day, sid, state):
                calls.append(("opening", day, sid, state))
                return {"rule": {"identity": "known"}}

            def signal(self, day, execute_date, sid, state):
                calls.append(("signal", day, execute_date, sid, state))
                return {"rule": {"identity": "known"}}

        self.panel.meta["evidence_kind"] = "real_test"
        self.panel.meta["historical_rule_catalog"] = {name: [] for name in
            ("entries", "sources", "risk_rules", "special_listing_rules", "delisting_rules")}
        self.panel.arrays["rule"][:] = -1
        self.panel.arrays["terms_rule"][:] = -1
        with patch("dataset_rules.RuleResolver", Resolver):
            report = D.DataQualityGate(self.panel).run(self.plan())
        self.assertFalse(any(g["kind"] in {"opening_rule_missing", "next_session_rule_missing"}
                             for g in report["findings"]))
        # Four S1 sessions and three S2 sessions through its delisting date;
        # a stored row after that boundary is not a new trading dependency.
        self.assertEqual(len([row for row in calls if row[0] == "opening"]), 7)
        self.assertEqual(len([row for row in calls if row[0] == "signal"]), 6)
        self.assertNotIn("2020-01-07", [row[1] for row in calls if row[0] == "signal"])
        self.assertEqual(report["coverage"]["rule_resolution_calls"], 13)

    def test_real_rule_resolution_error_is_conflict_not_pass(self):
        from unittest.mock import patch

        class Resolver:
            def __init__(self, panel):
                pass

            def preflight_shared_key(self, *args):
                return None

            def opening(self, day, sid, state):
                raise KeyError("broken dated rule")

        self.panel.meta["evidence_kind"] = "real_test"
        self.panel.meta["historical_rule_catalog"] = {name: [] for name in
            ("entries", "sources", "risk_rules", "special_listing_rules", "delisting_rules")}
        with patch("dataset_rules.RuleResolver", Resolver):
            report = D.DataQualityGate(self.panel).run(self.plan())
        self.assertEqual(report["status"], "CONFLICT")
        finding = next(row for row in report["findings"] if row["kind"] == "rule_resolution_error")
        self.assertIn("broken dated rule", finding["samples"][0]["details"])

    def test_synthetic_terminal_terms_are_not_required(self):
        end = self.panel.calendar.index(self.requirement.backtest_window[1])
        self.panel.arrays["terms_rule"][self.panel.arrays["date"] == end] = -1
        report = D.DataQualityGate(self.panel).run(self.plan())
        self.assertEqual(report["status"], "VERIFIED", report["findings"])

    def test_unbought_unknown_membership_blocks(self):
        self.panel.securities[1]["membership_status"] = "unknown"
        self.panel.securities[1]["source_refs"] = []
        report = D.DataQualityGate(self.panel).run(self.plan())
        self.assertEqual(report["status"], "MISSING")
        finding = next(row for row in report["findings"] if row["kind"] == "membership_history_unknown")
        self.assertEqual(finding["samples"][0]["security_id"], "S2")
        self.assertEqual(report["plan"]["candidate_securities"][1]["purchased_in_supplied_fills"], False)
        self.assertGreater(report["coverage"]["membership_sessions_scanned"], 0)

    def _event_report(self, records):
        event = distribution(source_refs=list(records))
        (self.root / "corporate.json").write_text(json.dumps({"distributions": [event], "issues": [], "share_exchanges": []}))
        (self.root / "manifest.json").write_text(json.dumps({"files_sha256": {"corporate.json": D.sha256(self.root / "corporate.json")}}))
        return D.DataQualityGate(self.panel, evidence_records=records).run(self.plan())

    def _event_evidence(self, proves, **changes):
        original = self.root / "terms.pdf"
        original.write_bytes(b"reviewed event terms")
        values = dict(evidence_id="TERMS", source_type="issuer_announcement", original_url=None,
            local_path=str(original), sha256=D.sha256(original), acquired_at="2026-01-01T00:00:00+00:00",
            published_at=None, earliest_visible_at="2020-01-01T23:59:59+08:00", security_ids=("S1",),
            event_ids=("E1",), proves=tuple(proves), not_certified=("account_actual_allocation",))
        values.update(changes)
        return D.EvidenceRecord(**values)

    def test_one_announcement_cannot_certify_unproved_terms(self):
        record = self._event_evidence(("implementation_announcement_date",))
        report = self._event_report({"TERMS": record})
        missing = next(row for row in report["findings"] if row["kind"] == "evidence_field_scope_missing")
        self.assertIn("bonus_ratio", missing["samples"][0]["field"])
        self.assertEqual(report["status"], "MISSING")

    def test_every_used_public_term_has_matching_visible_proof(self):
        record = self._event_evidence(("implementation_announcement_date", "bonus_ratio", "cash_gross_per_share",
                                       "record_date", "ex_date", "retained_ratio", "share_available_date"))
        report = self._event_report({"TERMS": record})
        self.assertEqual(report["status"], "VERIFIED", report["findings"])
        self.assertEqual(report["coverage"]["corporate_public_fields_verified"], 7)
        # The announcement only states a plan; it is not an account statement.
        self.assertIn("account_actual_allocation", record.not_certified)

    def test_wrong_security_evidence_is_not_used(self):
        record = self._event_evidence(("implementation_announcement_date", "bonus_ratio", "cash_gross_per_share",
                                       "record_date", "ex_date", "retained_ratio", "share_available_date"),
                                      security_ids=("OTHER",))
        report = self._event_report({"TERMS": record})
        self.assertEqual(report["status"], "CONFLICT")
        self.assertTrue(any(row["kind"] == "evidence_event_mismatch" for row in report["findings"]))

    def test_null_bonus_is_not_zero_in_account_gate(self):
        gate = D.DataQualityGate(self.panel)
        self.assertTrue(gate.account_unknown(distribution(bonus_ratio=None), [{"quantity": 100}]))
        self.assertEqual(gate.counters["MISSING"], 1)
        self.assertEqual(gate.counters["ACCOUNT_UNKNOWN"], 0)

    def test_simulation_dates_are_explicit_not_account_receipts(self):
        import corporate_model as C
        event = C.distribution(distribution(), 0)
        actual = C.settlement_terms(event, "jq", self.panel.calendar, {day: i for i, day in enumerate(self.panel.calendar)})
        self.assertEqual(actual["pay_date_source"], "joinquant_ex_date")
        self.assertEqual(actual["sellable_date_source"], "joinquant_ex_date")
        claims = D.DataQualityGate._required_event_claims(distribution(), "joinquant_fixed20")
        self.assertNotIn("pay_date", claims)
        self.assertNotIn("share_available_date", claims)


if __name__ == "__main__":
    unittest.main(verbosity=2)
