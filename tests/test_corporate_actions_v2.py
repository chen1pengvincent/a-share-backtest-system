import copy
from pathlib import Path
import tempfile
import unittest

from lqw.contracts import ResearchBlocked
from lqw.corporate_actions import VERSION, terms_hash
from lqw.detail_store import DetailSink
from lqw.engine import run_backtest
from tests.test_engine import DAYS, bar, snapshot, spec


def stage(day, terms=None, known=None):
    terms = terms or {}
    return {"date": day, "known_at": known or day + "T08:00:00+08:00", "source_refs": ["explicit-synthetic-contract"],
            "terms": terms, "terms_sha256": terms_hash(terms)}


def event(kind, sid="A", **stages):
    return {"schema_version": VERSION, "id": kind + sid, "kind": kind, "security_id": sid, "stages": stages}


class CorporateV2(unittest.TestCase):
    def assert_blocked(self, data, settings, reason):
        with self.assertRaises(ResearchBlocked) as raised:
            run_backtest(settings, data)
        self.assertEqual(raised.exception.code, reason)

    def distribution(self, terms=None, **changes):
        result = event("distribution", registration=stage(DAYS[1]),
            entitlement=stage(DAYS[2], terms or {"retained_ratio": "2", "bonus_ratio": "1", "cash_per_old_share": ".01"}),
            cash_payment=stage(DAYS[4]), share_listing=stage(DAYS[4]))
        result.update(changes)
        return result

    def rights(self):
        return event("rights_issue", registration=stage(DAYS[1]),
            subscription=stage(DAYS[2], {"shares_per_old_share": ".5", "subscription_price": "5"}),
            entitlement=stage(DAYS[3]), share_listing=stage(DAYS[4]))

    def exchange(self):
        return event("share_exchange", registration=stage(DAYS[1]),
            entitlement=stage(DAYS[2], {"target_security_id": "B", "shares_per_old_share": "2", "cash_per_old_share": "1", "reference_price": "5"}),
            share_listing=stage(DAYS[3]), cash_payment=stage(DAYS[4]))

    def test_joint_distribution_uses_one_old_share_basis_and_delayed_listing(self):
        data = snapshot({"A": [10, 10, "3.33", "3.33", "3.33"]})
        data["corporate_actions"] = [self.distribution()]
        result = run_backtest(spec({DAYS[0]: {"A": "1"}, DAYS[2]: {}, DAYS[3]: {}}, initial_cash="1000"), data)
        self.assertEqual(result["equity_curve"][2]["positions"], {"A": 300})
        self.assertEqual(result["equity_curve"][2]["receivables"], "1.00")
        self.assertEqual(result["orders"][1]["reason"], "not_sellable")
        self.assertEqual(result["orders"][2]["status"], "filled")
        self.assertEqual(result["equity_curve"][-1]["equity"], "1000.00")
        self.assertEqual(result["closed_trades"][0]["pnl"], "0.00")

    def test_future_payment_publication_not_required_early_but_late_phase_blocks(self):
        data = snapshot()
        action = event("distribution", registration=stage(DAYS[1]),
            entitlement=stage(DAYS[2], {"retained_ratio": "1", "bonus_ratio": "0", "cash_per_old_share": ".1"}),
            cash_payment=stage(DAYS[4], known=DAYS[4] + "T10:00:00+08:00"))
        data["corporate_actions"] = [action]
        early = run_backtest(spec(end_date=DAYS[3]), data)
        self.assertEqual(early["equity_curve"][-1]["receivables"], "100.00")
        self.assert_blocked(data, spec(), "late_corporate_stage")
        action["stages"]["cash_payment"]["known_at"] = DAYS[4] + "T08:00:00+08:00"
        self.assertEqual(run_backtest(spec(), data)["equity_curve"][-1]["receivables"], "0")

    def test_unknown_fractional_shares_block_and_explicit_allocation_is_quantity_bound(self):
        data = snapshot()
        terms = {"retained_ratio": "1", "bonus_ratio": ".333", "cash_per_old_share": "0"}
        action = event("distribution", registration=stage(DAYS[1]), entitlement=stage(DAYS[2], terms), share_listing=stage(DAYS[3]))
        data["corporate_actions"] = [action]
        settings = spec(initial_cash="1000")
        self.assert_blocked(data, settings, "fractional_shares")
        allocation = {"method": "explicit_account_allocation", "record_quantity": 100, "retained_shares": 100,
                      "additional_shares": 34, "cash_compensation": "0"}
        terms["fractional_allocation"] = allocation
        action["stages"]["entitlement"] = stage(DAYS[2], terms)
        result = run_backtest(settings, data)
        self.assertEqual(result["equity_curve"][2]["positions"], {"A": 134})
        self.assert_blocked(data, spec(initial_cash="2000"), "fractional_account_mismatch")
        allocation["additional_shares"] = 30
        action["stages"]["entitlement"] = stage(DAYS[2], terms)
        self.assert_blocked(data, settings, "fractional_allocation")

    def test_rights_cash_asset_cost_listing_and_explicit_decline(self):
        data = snapshot({"A": [10, 10, 10, "8.33", "8.33"]})
        data["corporate_actions"] = [self.rights()]
        settings = spec({DAYS[0]: {"A": ".4"}}, initial_cash="3000", corporate_action_policy={"rights_issue": "subscribe_all_or_block"})
        result = run_backtest(settings, data)
        self.assertEqual(result["equity_curve"][2]["cash"], "1750.00")
        self.assertEqual(result["equity_curve"][2]["receivables"], "250.00")
        self.assertEqual(result["equity_curve"][2]["equity"], "3000.00")
        self.assertEqual(result["equity_curve"][3]["positions"], {"A": 150})
        self.assertEqual(result["open_trades"][0]["buy_cost"], "1250.00")
        declined = run_backtest({**settings, "corporate_action_policy": {"rights_issue": "decline"}}, data)
        self.assertEqual(declined["equity_curve"][-1]["positions"], {"A": 100})
        self.assertEqual(declined["equity_curve"][-1]["cash"], "2000.00")
        settings.pop("corporate_action_policy")
        self.assert_blocked(data, settings, "rights_election_required")

    def test_rights_never_borrows_pending_sale_proceeds(self):
        data = snapshot()
        data["corporate_actions"] = [self.rights()]
        settings = spec({DAYS[0]: {"A": "1"}, DAYS[1]: {}}, initial_cash="1000", corporate_action_policy={"rights_issue": "subscribe_all_or_block"})
        self.assert_blocked(data, settings, "rights_cash_insufficient")

    def test_opening_corporate_cash_can_fund_rights_independent_of_event_order(self):
        data = snapshot({"A": [10, 10, 10, "8.33", "8.33"], "B": [10, 10, "7.5", "7.5", "7.5"]})
        dividend = event("distribution", sid="B", registration=stage(DAYS[1]),
            entitlement=stage(DAYS[2], {"retained_ratio": "1", "bonus_ratio": "0", "cash_per_old_share": "2.5"}), cash_payment=stage(DAYS[2]))
        rights = self.rights()
        rights["id"], dividend["id"] = "a-rights", "z-payment"
        data["corporate_actions"] = [rights, dividend]
        settings = spec({DAYS[0]: {"A": ".5", "B": ".5"}}, initial_cash="2000", corporate_action_policy={"rights_issue": "subscribe_all_or_block"})
        first = run_backtest(settings, data)
        data["corporate_actions"].reverse()
        second = run_backtest(settings, data)
        self.assertEqual(first["equity_curve"], second["equity_curve"])
        self.assertEqual(first["equity_curve"][2]["cash"], "0.00")
        self.assertEqual(first["equity_curve"][3]["positions"]["A"], 150)

    def test_exchange_through_delisting_pending_asset_and_cost_carry(self):
        data = snapshot({"A": [10] * 5, "B": [5, 5, 5, 6, 6]})
        data["securities"][0]["delist_date"] = DAYS[2]
        data["securities"][1]["list_date"] = DAYS[3]
        data["bars"] = [row for row in data["bars"] if (row["security_id"] == "A" and row["date"] < DAYS[2]) or (row["security_id"] == "B" and row["date"] >= DAYS[3])]
        data["corporate_actions"] = [self.exchange()]
        settings = spec({DAYS[0]: {"A": ".5"}, DAYS[3]: {"B": "0"}}, initial_cash="2000")
        result = run_backtest(settings, data)
        self.assertEqual(result["equity_curve"][2]["positions"], {})
        self.assertEqual(result["equity_curve"][2]["receivables"], "1100.00")
        self.assertEqual(result["equity_curve"][2]["equity"], "2100.00")
        self.assertEqual(result["equity_curve"][3]["positions"], {"B": 200})
        self.assertEqual(result["equity_curve"][-1]["equity"], "2300.00")
        self.assertEqual(result["closed_trades"][0]["pnl"], "300.00")
        self.assertEqual(result["closed_trades"][0]["security_chain"], ["A", "B"])

    def test_exchange_merges_existing_target_cycle_without_losing_cash_flows(self):
        data = snapshot({"A": [10] * 5, "B": [5] * 5})
        data["securities"][0]["delist_date"] = DAYS[2]
        data["bars"] = [row for row in data["bars"] if row["security_id"] != "A" or row["date"] < DAYS[2]]
        data["corporate_actions"] = [self.exchange()]
        settings = spec({DAYS[0]: {"A": ".5", "B": ".25"}, DAYS[3]: {}}, initial_cash="2000")
        full = run_backtest(settings, data)
        self.assertEqual(full["equity_curve"][3]["positions"], {"B": 300})
        self.assertEqual(len(full["closed_trades"]), 1)
        self.assertEqual(full["closed_trades"][0]["buy_cost"], "1500.00")
        self.assertEqual(full["closed_trades"][0]["pnl"], "100.00")
        with tempfile.TemporaryDirectory() as directory:
            sink = DetailSink(Path(directory).resolve())
            compact = run_backtest(settings, data, detail_sink=sink)
            self.assertEqual(full["closed_trades"], list(sink.iter_rows("closed_trades")))
            self.assertEqual(full["metrics"], compact["metrics"])

    def test_forged_or_missing_stage_fails_before_a_badge_can_authorize_it(self):
        for modification, reason in ((lambda row: row["stages"]["entitlement"].update(terms_sha256="0" * 64), "corporate_terms_hash"),
                                     (lambda row: row["stages"]["registration"].update(source_refs=[]), "corporate_stage_evidence"),
                                     (lambda row: row["stages"]["registration"].update(known_at=DAYS[2] + "T08:00:00+08:00"), "late_corporate_stage")):
            with self.subTest(reason=reason):
                data = snapshot()
                data["corporate_actions"] = [self.distribution()]
                modification(data["corporate_actions"][0])
                self.assert_blocked(data, spec(initial_cash="1000"), reason)
