import copy
import unittest

from lqw.contracts import ResearchBlocked
from lqw.engine import run_backtest
from lqw.macro_overlay import run_macro_comparison, visible_regime
from test_engine import DAYS, snapshot, spec


def regime(identifier="loose-1", label="loose", day=DAYS[0], published=None, **extra):
    known = published or day + "T08:00:00+08:00"
    return {"id": identifier, "label": label, "start_at": day + "T00:00:00+08:00", "published_at": known,
            "recorded_at": known, "confirmed_at": known, "source": "synthetic-policy-evidence", **extra}


def macro(rows=None, kind="recorded"):
    return {"name": "合成周期", "label_kind": kind, "regimes": rows or [regime()]}


def policy(labels=None):
    labels = labels or ["loose"]
    return {"selection": "latest_visible_start", "no_visible_regime": "base",
            "strategy_by_label": {label: {"kind": "buy_hold", "weights": {"B": "1"}} for label in labels},
            "exposure_by_label": {label: "0.5" for label in labels}}


def overlay(mode="both", version=None, table=None):
    return {"kind": "macro_overlay", "mode": mode, "base_strategy": {"kind": "buy_hold", "weights": {"A": "1"}},
            "macro_version": version or macro(), "policy": table or policy()}


class MacroOverlayTests(unittest.TestCase):
    def test_four_groups_are_four_real_accounts_with_independent_values(self):
        data = snapshot({"A": [10, 10, 20, 20, 20], "B": [10, 10, 10, 15, 15]})
        settings = spec(strategy={"kind": "buy_hold", "weights": {"A": "1"}})
        result = run_macro_comparison(settings, data, macro(), policy())
        expected = {"baseline": "20000.00", "factor_switch": "15000.00", "exposure_only": "15000.00", "both": "12500.00"}
        self.assertEqual(set(result["runs"]), set(expected))
        for key, ending in expected.items():
            run = result["runs"][key]
            self.assertEqual(run["equity_curve"][-1]["equity"], ending)
            contribution = sum(row["contribution_to_initial_equity"] for row in result["cycle_contributions"][key])
            self.assertAlmostEqual(contribution, run["metrics"]["total_return"])
        self.assertEqual(result["observed_cycle_count"], 1)
        self.assertFalse(result["statistical_independence_verified"])

    def test_constant_exposure_does_not_shrink_holdings_each_day(self):
        data = snapshot({"A": [10] * 5, "B": [10] * 5})
        result = run_backtest(spec(strategy=overlay("exposure_only")), data)
        self.assertEqual(len(result["fills"]), 1)
        self.assertEqual(result["fills"][0]["quantity"], 500)
        self.assertEqual([row["positions"].get("A", 0) for row in result["equity_curve"]], [0, 500, 500, 500, 500])

    def test_late_published_regime_does_not_change_earlier_signals(self):
        data = snapshot({"A": [10] * 5, "B": [10] * 5})
        late = macro([regime(day=DAYS[0], published=DAYS[2] + "T16:00:00+08:00")])
        result = run_backtest(spec(strategy=overlay("both", late), decision_time="15:00"), data)
        decisions = [row["macro"] for row in result["signals"]]
        self.assertEqual([row["regime_id"] for row in decisions[:3]], [None, None, None])
        evening = run_backtest(spec(strategy=overlay("both", late), decision_time="21:30"), data)
        self.assertEqual(evening["signals"][2]["macro"]["regime_id"], "loose-1")
        self.assertEqual(decisions[3]["regime_id"], "loose-1")
        self.assertEqual(result["fills"][0]["security_id"], "A")

    def test_future_endpoint_cannot_change_past_selection_or_orders(self):
        data = snapshot({"A": [10] * 5, "B": [10] * 5})
        version = macro([regime(end_at="2025-01-01T00:00:00+08:00", end_published_at="2025-01-01T16:00:00+08:00")])
        original = run_backtest(spec(strategy=overlay("both", version)), data)
        version["regimes"][0]["end_at"] = DAYS[1] + "T00:00:00+08:00"
        # The changed endpoint still was not published until 2025.
        changed = run_backtest(spec(strategy=overlay("both", version)), data)
        self.assertEqual(original["signals"], changed["signals"])
        self.assertEqual(original["orders"], changed["orders"])
        self.assertEqual(original["fills"], changed["fills"])

    def test_future_regime_rule_cannot_change_past_signal(self):
        data = snapshot({"A": [10] * 5, "B": [10] * 5})
        version = macro([regime(), regime("tight-1", "tight", "2025-01-01")])
        table = policy(["loose", "tight"])
        original = run_backtest(spec(strategy=overlay("both", version, table)), data)
        table["exposure_by_label"]["tight"] = "0"
        table["strategy_by_label"]["tight"] = {"kind": "buy_hold", "weights": {"A": "1"}}
        changed = run_backtest(spec(strategy=overlay("both", version, table)), data)
        self.assertEqual(original["signals"], changed["signals"])
        self.assertEqual(original["fills"], changed["fills"])

    def test_retrospective_label_cannot_enter_account_research(self):
        data = snapshot({"A": [10] * 5, "B": [10] * 5})
        with self.assertRaises(ResearchBlocked) as caught:
            run_macro_comparison(spec(strategy={"kind": "buy_hold", "weights": {"A": "1"}}), data, macro(kind="retrospective"), policy())
        self.assertEqual(caught.exception.code, "retrospective_macro")

    def test_exact_start_conflict_blocks_instead_of_arbitrary_pick(self):
        with self.assertRaises(ResearchBlocked) as caught:
            visible_regime(macro([regime(), regime("tight-1", "tight")]), DAYS[1])
        self.assertEqual(caught.exception.code, "macro_conflicting_regimes")

    def test_known_end_activates_explicit_cash_fallback(self):
        data = snapshot({"A": [10] * 5, "B": [10] * 5})
        version = macro([regime(end_at=DAYS[2] + "T09:00:00+08:00", end_published_at=DAYS[2] + "T08:00:00+08:00")])
        table = policy()
        table["no_visible_regime"] = "cash"
        result = run_backtest(spec(strategy=overlay("both", version, table)), data)
        self.assertEqual(result["signals"][2]["macro"]["fallback"], "cash")
        self.assertEqual(result["fills"][-1]["side"], "sell")
        self.assertEqual(result["fills"][-1]["date"], DAYS[3])

    def test_missing_table_entry_or_leverage_blocks(self):
        data = snapshot({"A": [10] * 5, "B": [10] * 5})
        table = policy()
        table["exposure_by_label"] = {}
        with self.assertRaises(ResearchBlocked):
            run_backtest(spec(strategy=overlay(table=table)), data)
        table = policy()
        table["exposure_by_label"]["loose"] = "1.01"
        with self.assertRaises(ResearchBlocked):
            run_backtest(spec(strategy=overlay(table=table)), data)

    def test_rotation_retries_after_sale_cash_becomes_available_next_day(self):
        data = snapshot({"A": [10] * 5, "B": [10] * 5})
        version = macro([regime(day=DAYS[1])])
        table = policy()
        table["exposure_by_label"]["loose"] = "1"
        result = run_backtest(spec(strategy=overlay("factor_switch", version, table)), data)
        fills = [(row["date"], row["security_id"], row["side"]) for row in result["fills"]]
        self.assertEqual(fills, [(DAYS[1], "A", "buy"), (DAYS[2], "A", "sell"), (DAYS[3], "B", "buy")])
        self.assertEqual(result["orders"][2]["reason"], "frozen_budget_insufficient")

    def test_history_window_of_all_factor_variants_is_respected(self):
        data = snapshot({"A": [10, 11, 12, 13, 14], "B": [10, 11, 12, 13, 14]})
        table = policy()
        table["strategy_by_label"]["loose"] = {"kind": "moving_average", "weights": {"B": ".5"}, "lookback": 3}
        result = run_backtest(spec(strategy=overlay("factor_switch", table=table)), data)
        self.assertEqual(result["orders"][0]["decision_date"], DAYS[2])
        self.assertEqual(result["assumptions"]["history_window"], 3)

    def test_future_variant_history_window_cannot_leak_into_current_python_strategy(self):
        data = snapshot({"A": [10, 11, 12, 13, 14], "B": [10, 11, 12, 13, 14]})
        version = macro([regime(), regime("tight-1", "tight", "2025-01-01")])
        table = policy(["loose", "tight"])
        table["strategy_by_label"]["loose"] = {
            "kind": "python", "trusted_code_ack": True, "price_basis": "raw", "warmup": 2,
            "history_window": 2, "required_fields": ["close"], "availability": "after_publication", "universe": ["B"],
            "source": 'class S:\n def on_close(self,c):\n  assert len(c.history("B")) == 2\n  return TargetPortfolio({"B":".5"})\ndef create_strategy(p):\n return S()'
        }
        original = run_backtest(spec(strategy=overlay("factor_switch", version, table)), data)
        table["strategy_by_label"]["tight"] = {"kind": "moving_average", "lookback": 50, "weights": {"B": ".5"}}
        changed = run_backtest(spec(strategy=overlay("factor_switch", version, table)), data)
        self.assertEqual(original["signals"], changed["signals"])
        self.assertEqual(original["fills"], changed["fills"])

    def test_last_close_only_cycle_does_not_inflate_account_cycle_count(self):
        data = snapshot({"A": [10] * 5, "B": [10] * 5})
        version = macro([regime(day=DAYS[-1])])
        result = run_macro_comparison(spec(strategy={"kind": "buy_hold", "weights": {"A": "1"}}), data, version, policy())
        self.assertEqual(result["observed_cycle_count"], 0)


if __name__ == "__main__":
    unittest.main()
