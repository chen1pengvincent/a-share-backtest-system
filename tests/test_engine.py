"""Independent arithmetic and adversarial cases. All market rules below are mock rules."""
import copy
import json
import unittest
from decimal import Decimal

from lqw.contracts import ResearchBlocked, TargetPortfolio, checked_target
from lqw.engine import calculate_metrics, run_backtest


DAYS = ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05", "2024-01-08"]


def snapshot(prices=None, days=None):
    prices = prices or {"A": [10] * 5}
    days = days or DAYS[:len(next(iter(prices.values())))]
    result = {"id": "synthetic-fixture", "evidence": "synthetic", "price_basis": "raw", "volume_unit": "shares",
              "calendar": days, "quality": {"complete": True, "issues": []}, "corporate_actions": [],
              "securities": [{"security_id": sid, "code": "SYNTHETIC-" + sid, "board": "mock", "list_date": days[0]} for sid in prices],
              "rules": [{"id": "mock-1", "effective_from": "2012-01-01", "board": "mock", "buy_min": 100,
                         "buy_step": 100, "sell_step": 100, "stamp_tax_sell": "0", "transfer_fee": "0",
                         "t_plus": 1, "price_tick": "0.01", "sell_odd_lot": True}],
              "benchmark_kind": "synthetic_price_index", "benchmark": [{"date": d, "close": "100"} for d in days], "bars": []}
    for sid, values in prices.items():
        for d, value in zip(days, values):
            value = Decimal(str(value))
            result["bars"].append({"date": d, "security_id": sid, "open": str(value), "close": str(value),
                                   "high": str(value + 1), "low": str(max(Decimal("0.01"), value - 1)),
                                   "volume": "1000000", "suspended": False, "limit_up": None, "limit_down": None})
    return result


def spec(targets=None, **values):
    result = {"initial_cash": "10000", "commission_rate": "0", "minimum_commission": "0", "slippage_bps": "0",
              "max_participation": "1", "strategy": {"kind": "targets", "targets": targets or {DAYS[0]: {"A": "1"}}}}
    result.update(values)
    return result


def bar(data, day, sid="A"):
    return next(row for row in data["bars"] if row["date"] == day and row["security_id"] == sid)


class EngineTests(unittest.TestCase):
    def assert_blocked(self, data, settings=None, code=None):
        with self.assertRaises(ResearchBlocked) as raised:
            run_backtest(settings or spec(), data)
        if code:
            self.assertEqual(raised.exception.code, code)

    def test_gap_rejects_entire_frozen_order(self):
        data = snapshot()
        bar(data, DAYS[1])["open"] = "10.01"
        result = run_backtest(spec(), data)
        self.assertEqual(result["orders"][0]["quantity"], 1000)
        self.assertEqual(result["orders"][0]["budget"], "10000.00")
        self.assertEqual(result["orders"][0]["reason"], "frozen_budget_insufficient")
        self.assertEqual(result["fills"], [])
        self.assertEqual(result["equity_curve"][-1]["cash"], "10000.00")

    def test_same_batch_sale_proceeds_cannot_fund_purchase(self):
        data = snapshot({"A": [10] * 5, "B": [10] * 5})
        settings = spec({DAYS[0]: {"A": ".5"}, DAYS[1]: {"weights": {"A": "0", "B": "1"}, "priority": ["A", "B"]}}, initial_cash="2000")
        result = run_backtest(settings, data)
        self.assertEqual([(f["security_id"], f["side"], f["quantity"]) for f in result["fills"]], [("A", "buy", 100), ("A", "sell", 100)])
        rejected = result["orders"][-1]
        self.assertEqual(rejected["security_id"], "B")
        self.assertEqual(rejected["quantity"], 200)
        self.assertEqual(rejected["reason"], "frozen_budget_insufficient")
        self.assertEqual(result["equity_curve"][-1]["cash"], "2000.00")

    def test_future_intraday_fields_do_not_change_open_execution(self):
        original = snapshot()
        changed = copy.deepcopy(original)
        bar(changed, DAYS[1]).update(high="99999", low="0.01", close="1234", volume="1")
        first, second = run_backtest(spec(), original), run_backtest(spec(), changed)
        self.assertEqual(first["fills"], second["fills"])
        self.assertEqual(first["orders"], second["orders"])
        self.assertEqual(first["signals"][0], second["signals"][0])

    def test_volume_cap_uses_decision_day(self):
        data = snapshot()
        bar(data, DAYS[0])["volume"] = "100"
        result = run_backtest(spec(), data)
        self.assertEqual(result["orders"][0]["reason"], "prior_day_volume_cap")
        self.assertEqual(result["fills"], [])

    def test_dividend_receivable_prevents_false_ex_date_loss(self):
        data = snapshot({"A": [10, 10, 9, 9, 9]})
        data["corporate_actions"] = [{"kind": "cash_dividend", "security_id": "A", "record_date": DAYS[1],
                                      "ex_date": DAYS[2], "pay_date": DAYS[3], "amount_per_share": "1"}]
        result = run_backtest(spec(initial_cash="1000"), data)
        ex, paid = result["equity_curve"][2:4]
        self.assertEqual(ex["market_value"], "900.00")
        self.assertEqual(ex["receivables"], "100.00")
        self.assertEqual(ex["equity"], "1000.00")
        self.assertEqual(paid["cash"], "100.00")
        self.assertEqual(paid["receivables"], "0")
        self.assertEqual(paid["equity"], "1000.00")

    def test_independent_fee_arithmetic(self):
        data = snapshot({"A": [10, 10, 11, 11, 11]})
        data["rules"][0].update(stamp_tax_sell="0.001", transfer_fee="0.00001")
        settings = spec({DAYS[0]: {"A": ".6"}, DAYS[1]: {"A": "0"}}, initial_cash="2000", commission_rate="0.0003", minimum_commission="5")
        result = run_backtest(settings, data)
        buy, sell = result["fills"]
        self.assertEqual(buy["fees"], {"commission": "5.00", "transfer_fee": "0.01", "stamp_tax": "0.00"})
        self.assertEqual(sell["fees"], {"commission": "5.00", "transfer_fee": "0.01", "stamp_tax": "1.10"})
        self.assertEqual(result["closed_trades"][0]["buy_cost"], "1005.01")
        self.assertEqual(result["closed_trades"][0]["sell_proceeds"], "1093.89")
        self.assertEqual(result["closed_trades"][0]["pnl"], "88.88")
        self.assertEqual(result["equity_curve"][-1]["cash"], "2088.88")

    def test_t_plus_is_effective_rule_and_counts_trading_days(self):
        data = snapshot()
        data["rules"][0]["t_plus"] = 2
        settings = spec({DAYS[0]: {"A": "1"}, DAYS[1]: {"A": "0"}, DAYS[2]: {"A": "0"}})
        result = run_backtest(settings, data)
        self.assertEqual(result["orders"][1]["reason"], "not_sellable")
        self.assertEqual(result["fills"][-1]["date"], DAYS[3])
        self.assertEqual(result["fills"][-1]["side"], "sell")

    def test_bonus_shares_recognized_before_becoming_sellable(self):
        data = snapshot({"A": [10, 10, 5, 5, 5]})
        data["corporate_actions"] = [{"kind": "bonus_shares", "security_id": "A", "record_date": DAYS[1],
                                      "ex_date": DAYS[2], "tradable_date": DAYS[4], "ratio": "1"}]
        settings = spec({DAYS[0]: {"A": "1"}, DAYS[2]: {"A": "0"}, DAYS[3]: {"A": "0"}}, initial_cash="1000")
        result = run_backtest(settings, data)
        ex = result["equity_curve"][2]
        self.assertEqual(ex["positions"], {"A": 200})
        self.assertEqual(ex["equity"], "1000.00")
        self.assertEqual(result["orders"][1]["reason"], "not_sellable")
        self.assertEqual(result["fills"][-1]["quantity"], 200)
        self.assertEqual(result["fills"][-1]["date"], DAYS[4])

    def test_share_change_cancels_crossing_order_instead_of_guessing(self):
        data = snapshot({"A": [10, 10, 5, 5, 5]})
        data["corporate_actions"] = [{"kind": "split", "security_id": "A", "ex_date": DAYS[2], "tradable_date": DAYS[2], "ratio": "2"}]
        result = run_backtest(spec({DAYS[0]: {"A": "1"}, DAYS[1]: {"A": "0"}}, initial_cash="1000"), data)
        self.assertEqual(result["orders"][1]["reason"], "share_unit_changed_replan")
        self.assertEqual(result["equity_curve"][2]["positions"], {"A": 200})
        self.assertEqual(result["equity_curve"][2]["equity"], "1000.00")

    def test_unknown_company_event_and_fractional_shares_block(self):
        data = snapshot()
        data["corporate_actions"] = [{"kind": "rights_issue", "security_id": "A", "ex_date": DAYS[2]}]
        self.assert_blocked(data, code="unsupported_corporate_action")
        data["corporate_actions"] = [{"kind": "bonus_shares", "security_id": "A", "record_date": DAYS[1], "ex_date": DAYS[2], "tradable_date": DAYS[3], "ratio": "0.0001"}]
        self.assert_blocked(data, code="fractional_shares")

    def test_missing_bar_is_not_suspension(self):
        data = snapshot()
        data["bars"] = [r for r in data["bars"] if r["date"] != DAYS[2]]
        self.assert_blocked(data, code="missing_bar")

    def test_explicit_suspension_rejects_order(self):
        data = snapshot()
        bar(data, DAYS[1]).update(suspended=True, open=None, high=None, low=None, close=None, volume=None)
        result = run_backtest(spec(), data)
        self.assertEqual(result["orders"][0]["reason"], "suspended")

    def test_limit_no_queue_evidence(self):
        data = snapshot()
        bar(data, DAYS[1])["limit_up"] = "10"
        result = run_backtest(spec(), data)
        self.assertEqual(result["orders"][0]["reason"], "limit_up_no_queue_evidence")

    def test_real_and_adjusted_inputs_cannot_bypass_quality_gate(self):
        for evidence, expected in (("real_unverified", "real_unverified"), ("verified", "unverified_contracts")):
            data = snapshot()
            data["evidence"] = evidence
            self.assert_blocked(data, code=expected)
        data = snapshot()
        data["price_basis"] = "adjusted"
        self.assert_blocked(data, code="adjusted_prices")

    def test_historical_rule_overlap_and_missing_rule_block(self):
        data = snapshot()
        data["rules"].append(copy.deepcopy(data["rules"][0]))
        self.assert_blocked(data, code="ambiguous_rules")
        data = snapshot()
        data["rules"][0]["effective_from"] = DAYS[1]
        self.assert_blocked(data, code="ambiguous_rules")

    def test_historical_fee_change_applies_on_execution_day(self):
        data = snapshot()
        first = data["rules"][0]
        first["effective_to"] = DAYS[1]
        second = copy.deepcopy(first)
        second.update(id="mock-2", effective_from=DAYS[2], effective_to=None, stamp_tax_sell="0.001")
        data["rules"].append(second)
        result = run_backtest(spec({DAYS[0]: {"A": "1"}, DAYS[1]: {"A": "0"}}), data)
        self.assertEqual(result["fills"][-1]["fees"]["stamp_tax"], "10.00")
        self.assertEqual(result["fills"][-1]["rule_id"], "mock-2")

    def test_invalid_numbers_and_weights_are_rejected(self):
        for value in ("NaN", "Infinity", "-1"):
            self.assert_blocked(snapshot(), spec(initial_cash=value))
        for weights in ({"A": "1.1"}, {"A": "-0.1"}):
            with self.assertRaises(ResearchBlocked):
                TargetPortfolio(weights)

    def test_metrics_independently_recomputed(self):
        curve = [{"date": str(i), "equity": str(v), "benchmark_nav": b} for i, (v, b) in enumerate(((90, 1), (108, 1.02), (97.2, 1.05)))]
        result = calculate_metrics(curve, "100")
        self.assertAlmostEqual(result["total_return"], -.028)
        self.assertAlmostEqual(result["annualized_return"], -.9079621947603768)
        self.assertAlmostEqual(result["max_drawdown"], .1)
        self.assertAlmostEqual(result["volatility"], 2.7495454169735045)
        self.assertAlmostEqual(result["sharpe"], 0)
        self.assertAlmostEqual(result["excess_return"], -.0742857142857144)
        self.assertIsNone(result["win_rate"])

    def test_no_trade_no_volatility_and_missing_benchmark_have_reasons(self):
        data = snapshot()
        data["benchmark"] = []
        settings = spec({DAYS[0]: {"A": "0"}})
        metrics = run_backtest(settings, data)["metrics"]
        self.assertEqual(metrics["total_return"], 0)
        for key in ("win_rate", "sharpe", "excess_return", "rejection_ratio"):
            self.assertIsNone(metrics[key])
            self.assertIn(key, metrics["unavailable"])

    def test_python_context_has_no_future_rows_and_warmup_is_enforced(self):
        source = '''
class UserStrategy:
    def on_close(self, context):
        assert all(row["date"] <= context.date for row in context.history("A"))
        assert len(context.history("A")) >= 2
        return TargetPortfolio({"A": "0.5"})
def create_strategy(parameters):
    return UserStrategy()
'''
        config = {"kind": "python", "source": source, "trusted_code_ack": True, "price_basis": "raw", "warmup": 2,
                  "required_fields": ["close"], "availability": "after_publication", "universe": ["A"]}
        result = run_backtest(spec(strategy=config), snapshot())
        self.assertEqual(result["signals"][0]["reason"], "declared_warmup_incomplete")
        self.assertEqual(result["orders"][0]["decision_date"], DAYS[1])
        config["trusted_code_ack"] = False
        self.assert_blocked(snapshot(), spec(strategy=config), "trusted_code_required")

    def test_late_published_close_cannot_drive_signal(self):
        data = snapshot()
        bar(data, DAYS[0])["known_at"] = DAYS[1] + "T16:00:00+08:00"
        self.assert_blocked(data, code="decision_price_unavailable")

    def test_input_is_unchanged_and_run_is_repeatable(self):
        data, settings = snapshot(), spec()
        original = json.dumps([data, settings], sort_keys=True)
        first, second = run_backtest(settings, data), run_backtest(settings, data)
        self.assertEqual(first, second)
        self.assertEqual(original, json.dumps([data, settings], sort_keys=True))
        self.assertTrue(first["accounting_validated"])
        json.dumps(first, allow_nan=False)

    def test_continuous_period_and_independent_period_are_distinct(self):
        dates = ["2014-12-29", "2014-12-30", "2014-12-31", "2015-01-05", "2015-01-06"]
        data = snapshot({"A": [10, 10, 10, 20, 20]}, dates)
        settings = spec(strategy={"kind": "buy_hold", "weights": {"A": "1"}})
        result = run_backtest(settings, data)
        continuous = result["periods"]["continuous"][1]
        independent = result["periods"]["independent"][1]
        self.assertEqual(continuous["mode"], "continuous_account")
        self.assertEqual(independent["mode"], "independent_reset")
        self.assertAlmostEqual(continuous["metrics"]["total_return"], 1)
        self.assertAlmostEqual(independent["metrics"]["total_return"], 0)

    def test_zero_and_double_slippage_reexecute_account(self):
        data = snapshot()
        result = run_backtest(spec(slippage_bps="10"), data)
        sensitivity = {x["label"]: x for x in result["slippage_sensitivity"]}
        self.assertEqual(sensitivity["zero"]["slippage_bps"], "0")
        self.assertEqual(sensitivity["double"]["slippage_bps"], "20")
        self.assertGreaterEqual(sensitivity["zero"]["metrics"]["total_return"], sensitivity["double"]["metrics"]["total_return"])

    def test_maximum_drawdown_includes_initial_equity(self):
        metrics = calculate_metrics([{"equity": "90"}, {"equity": "95"}], "100")
        self.assertAlmostEqual(metrics["max_drawdown"], .1)
        self.assertEqual(metrics["drawdown_duration_days"], 2)

    def test_board_specific_minimum_and_increment(self):
        data = snapshot()
        data["rules"][0].update(buy_min=200, buy_step=1)
        result = run_backtest(spec(initial_cash="2500"), data)
        self.assertEqual(result["fills"][0]["quantity"], 250)
        self.assertEqual(result["equity_curve"][-1]["cash"], "0.00")

    def test_full_odd_lot_sell_is_not_silently_stranded(self):
        data = snapshot({"A": [10, 10, 10, 10, 10]})
        data["rules"][0].update(buy_min=100, buy_step=1, sell_step=100)
        result = run_backtest(spec({DAYS[0]: {"A": "1"}, DAYS[1]: {"A": "0"}}, initial_cash="1010"), data)
        self.assertEqual([f["quantity"] for f in result["fills"]], [101, 101])
        self.assertEqual(result["equity_curve"][-1]["positions"], {})

    def test_suspended_corporate_action_needs_ex_reference_price(self):
        data = snapshot({"A": [10, 10, 9, 9, 9]})
        bar(data, DAYS[2]).update(suspended=True, open=None, high=None, low=None, close=None, volume=None)
        action = {"kind": "cash_dividend", "security_id": "A", "record_date": DAYS[1], "ex_date": DAYS[2], "pay_date": DAYS[3], "amount_per_share": "1"}
        data["corporate_actions"] = [action]
        self.assert_blocked(data, spec(initial_cash="1000"), "corporate_valuation")
        action["reference_price"] = "9"
        result = run_backtest(spec(initial_cash="1000"), data)
        self.assertEqual(result["equity_curve"][2]["equity"], "1000.00")

    def test_entitlement_survives_sell_between_record_and_payment(self):
        data = snapshot({"A": [10, 10, 9, 9, 9]})
        data["corporate_actions"] = [{"kind": "cash_dividend", "security_id": "A", "record_date": DAYS[1], "ex_date": DAYS[2], "pay_date": DAYS[4], "amount_per_share": "1"}]
        result = run_backtest(spec({DAYS[0]: {"A": "1"}, DAYS[1]: {"A": "0"}}, initial_cash="1000"), data)
        self.assertEqual(result["equity_curve"][2]["positions"], {})
        self.assertEqual(result["equity_curve"][2]["cash"], "900.00")
        self.assertEqual(result["equity_curve"][2]["receivables"], "100.00")
        self.assertEqual(result["closed_trades"][0]["pnl"], "0.00")
        self.assertEqual(result["equity_curve"][-1]["cash"], "1000.00")

    def test_delisted_holding_requires_settlement_contract(self):
        data = snapshot()
        data["securities"][0]["delist_date"] = DAYS[3]
        data["bars"] = [r for r in data["bars"] if r["date"] < DAYS[3]]
        self.assert_blocked(data, code="delisting_settlement")

    def test_future_prices_do_not_change_past_ma_signals(self):
        data = snapshot({"A": [10, 11, 12, 13, 14]})
        settings = spec(strategy={"kind": "moving_average", "weights": {"A": ".5"}, "lookback": 2})
        original = run_backtest(settings, data)
        bar(data, DAYS[4]).update(open="500", high="600", low="1", close="2", volume="1")
        modified = run_backtest(settings, data)
        self.assertEqual(original["signals"][:4], modified["signals"][:4])
        self.assertEqual([f for f in original["fills"] if f["date"] < DAYS[4]], [f for f in modified["fills"] if f["date"] < DAYS[4]])

    def test_incomplete_late_future_action_outside_interval_cannot_change_past(self):
        data = snapshot()
        settings = spec(end_date=DAYS[2])
        original = run_backtest(settings, data)
        data["corporate_actions"] = [{"kind": "unimplemented_future_event", "security_id": "A", "ex_date": DAYS[4]}]
        modified = run_backtest(settings, data)
        self.assertEqual(original["fills"], modified["fills"])
        self.assertEqual(original["signals"], modified["signals"])

    def test_real_open_outside_daily_price_limit_blocks(self):
        data = snapshot()
        bar(data, DAYS[1])["limit_up"] = "9"
        self.assert_blocked(data, code="open_outside_limits")

    def test_unknown_configuration_is_not_silently_ignored(self):
        self.assert_blocked(snapshot(), spec(slippage_bp="0"), "unknown_execution_parameter")
        self.assert_blocked(snapshot(), spec(strategy={"kind": "buy_hold", "weights": {"A": "1"}, "macro_factor": "ignored"}), "unknown_strategy_parameter")

    def test_partial_sales_cost_basis_and_cycle_profit_are_exact(self):
        data = snapshot({"A": [10, 10, 11, 9, 9]})
        data["rules"][0].update(stamp_tax_sell="0.001", transfer_fee="0.00001")
        settings = spec({DAYS[0]: {"A": ".625"}, DAYS[1]: {"A": ".3"}, DAYS[2]: {"A": "0"}},
                        initial_cash="20000", commission_rate="0.0003", minimum_commission="5")
        result = run_backtest(settings, data)
        self.assertEqual([f["quantity"] for f in result["fills"]], [1200, 600, 600])
        self.assertEqual(result["closed_trades"][0]["buy_cost"], "12005.12")
        self.assertEqual(result["closed_trades"][0]["sell_proceeds"], "11977.88")
        self.assertEqual(result["closed_trades"][0]["pnl"], "-27.24")
        self.assertEqual(result["equity_curve"][-1]["cash"], "19972.76")

    def test_misspelled_strategy_output_is_not_silent_liquidation(self):
        for bad in ({"weight": {"A": "1"}}, {}, {"weights": {"A": "1"}, "stoploss": ".1"}):
            with self.assertRaises(ResearchBlocked) as raised:
                checked_target(bad)
            self.assertEqual(raised.exception.code, "strategy_return")
        self.assertFalse(checked_target({"rebalance": False}).rebalance)
        self.assertEqual(dict(checked_target({"weights": {}}).weights), {})

    def test_verified_snapshot_cannot_replace_missing_publication_time_with_badge(self):
        data = snapshot()
        data["evidence"] = "verified"
        data["quality"]["validated_contracts"] = ["identity", "calendar", "raw_prices", "corporate_actions", "historical_rules", "point_in_time"]
        data["rules"][0].update(state="normal", source="independent-test-rule", source_refs=["independent-test-rule"], known_at="2011-12-31T08:00:00+08:00")
        data["benchmark_kind"] = "price_index"
        for row in data["bars"]:
            row.update(state="normal", price_limit_status="unrestricted", opening_state_known_at=row["date"] + "T08:00:00+08:00", price_limits_known_at=row["date"] + "T08:00:00+08:00")
        self.assert_blocked(data, code="unknown_publication_time")
        for row in data["bars"]:
            row["known_at"] = row["date"] + "T15:00:00"
        self.assert_blocked(data, code="unknown_publication_time")
        for row in data["bars"]:
            row["known_at"] += "+08:00"
        self.assertEqual(run_backtest(spec(), data)["status"], "completed")
        for field in ("opening_state_known_at", "price_limits_known_at"):
            with self.subTest(field=field):
                changed = copy.deepcopy(data)
                changed["bars"][0].pop(field)
                self.assert_blocked(changed, code="opening_evidence_missing")
                changed["bars"][0][field] = DAYS[0] + "T10:00:00+08:00"
                self.assert_blocked(changed, code="opening_evidence_late")
        changed = copy.deepcopy(data)
        changed["rules"][0]["known_at"] = DAYS[0] + "T10:00:00+08:00"
        self.assert_blocked(changed, code="late_rule_publication")

    def test_compound_same_day_share_actions_block_in_both_orders(self):
        data = snapshot({"A": [10, 10, 5, 5, 5]})
        first = {"id": "split-1", "kind": "split", "security_id": "A", "ex_date": DAYS[2], "tradable_date": DAYS[2], "ratio": "2"}
        second = {"id": "bonus-1", "kind": "bonus_shares", "security_id": "A", "record_date": DAYS[1], "ex_date": DAYS[2], "tradable_date": DAYS[2], "ratio": "1"}
        for order in ([first, second], [second, first]):
            data["corporate_actions"] = order
            self.assert_blocked(data, spec(initial_cash="1000"), "compound_share_actions")


if __name__ == "__main__":
    unittest.main()
