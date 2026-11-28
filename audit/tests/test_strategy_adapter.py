"""Trading regressions for the generic daily-strategy entry point."""
from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest
from datetime import date
from decimal import Decimal

import numpy as np

REBUILD = pathlib.Path(__file__).resolve().parents[1] / "rebuild"
sys.path.insert(0, str(REBUILD))
import engine as E
import indicators as I
import synth
from strategy_adapter import StrategyAdapter
from lqw.v04_strategy import normalize_strategy, test_strategy as strategy_fixture

SID = "CN_A_SH_600001_20000104"
OTHER = "CN_A_SH_600002_20000104"
RULE = {"identity": "test-rule", "buy_min": 100, "buy_step": 100,
        "sell_min": 100, "sell_step": 100, "sell_odd_lot": True,
        "max_order_quantity": 1000000, "price_tick": "0.01", "t_plus": 1,
        "stamp_tax_sell": "0", "transfer_fee": "0", "transfer_basis": "notional",
        "transfer_minimum": "0"}


def spec_for(kind="momentum"):
    spec = strategy_fixture(kind)
    spec["entry"] = {"window": 2, "threshold": "0"}
    spec["exit"].update(stop_loss_multiple=None, take_profit_multiple=None,
                        max_hold_days=None, trend_exit=False, risk_exit=False)
    spec["execution"].update(commission_rate="0", minimum_commission="0", slippage_bps="0")
    return spec


def panel_at(path, prices, *, second=None, factors=None):
    days = synth.trading_days(date(2024, 1, 2), len(prices))
    securities = [synth.security(SID, "600001.SH", membership_status="known")]
    sequences = {SID: prices}
    if second is not None:
        securities.append(synth.security(OTHER, "600002.SH", membership_status="known"))
        sequences[OTHER] = second
    rows = {}
    for sid, sequence in sequences.items():
        bars = []
        previous = sequence[0]
        for index, (day, price) in enumerate(zip(days, sequence)):
            close = Decimal(str(price))
            row = synth.bar(day, price, price, price, price, prev_close=previous,
                            circ_mv=float("nan"), adj=factors[index] if factors else 1)
            row.update(has_terms=1, reference_price=synth.px(close),
                       upper_price=synth.px(close * Decimal("1.1")),
                       lower_price=synth.px(close * Decimal("0.9")), terms_rule=0)
            bars.append(row)
            previous = price
        rows[sid] = bars
    synth.write_dataset(path, days, securities, rows, [RULE])
    return I.load(path)


def account_for(spec, *, lots=None, cash="100000"):
    return {"cash": cash, "lots": lots or [], "pending_sells": {}, "receivables": {}}


def held_lot(spec, quantity=1000, lot_id="held"):
    version = normalize_strategy(spec)["version"]
    return {"lot_id": lot_id, "security_id": SID, "quantity": quantity,
            "cost": str(quantity * 10), "fill_price": "10", "buy_date": "2023-12-28",
            "sellable_date": "2023-12-29", "strategy_version": version,
            "exit_version": version, "anchors": {"signal_low": "10", "signal_adj_factor": "1"}}


class StrategyAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def run_engine(self, panel, spec, tag):
        engine = E.Engine(panel, None, spec, out_dir=self.root / "out", cash="100000",
                          workspace=self.root / tag, tag=tag)
        engine.create().run(panel.calendar[0], panel.calendar[-1], progress_every=0)
        path = self.root / "out" / f"trades-{tag}.jsonl"
        return engine, [json.loads(line) for line in path.read_text().splitlines()]

    def test_momentum_controls_next_open_without_bbi_or_cap_filter(self):
        panel = panel_at(self.root / "data", [10, 10.2, 10.4, 10.5, 10.6])
        engine, trades = self.run_engine(panel, spec_for(), "momentum")
        self.assertIsNone(engine.funnel)
        self.assertEqual(len(trades), 1)
        self.assertEqual((trades[0]["date"], trades[0]["side"]), (panel.calendar[3], "buy"))
        self.assertEqual(Decimal(trades[0]["fill_price"]), Decimal("10.5"))
        self.assertEqual(trades[0]["quantity"], 1900)

    def test_bbi_fast_path_respects_disabled_additions_after_price_falls(self):
        panel = panel_at(self.root / "data", [10, 9.5, 9, 8.5, 8])
        panel.arrays["circ_mv"][:] = 1e10
        panel.securities[0]["list_date"] = panel.calendar[0]
        spec = strategy_fixture("bbi_pullback")
        spec["portfolio"].update(target_weight="0.2", max_single_weight="0.3")
        spec["exit"].update(stop_loss_multiple=None, take_profit_multiple=None,
                            max_hold_days=None, trend_exit=False, risk_exit=False)
        spec["buy_conditions"].update(gap_guard="0.8", open_gain_fraction="1")
        spec["execution"].update(commission_rate="0", minimum_commission="0", slippage_bps="0")
        # Persistent entry signals isolate the portfolio rule from indicator math.
        table = {"status": np.full(panel.rows, I.STATUS_KNOWN),
                 "bbi": np.full(panel.rows, 11.0), "ma60": np.full(panel.rows, 10.0),
                 "j": np.full(panel.rows, -20.0), "valid_bars": np.full(panel.rows, 80)}
        for allow_additions in (False, True):
            spec["portfolio"]["add_to_existing"] = allow_additions
            tag = "bbi-add-" + str(allow_additions)
            engine = E.Engine(panel, table, spec, out_dir=self.root / "out", cash="100000",
                              workspace=self.root / tag, tag=tag)
            engine.create().run(panel.calendar[0], panel.calendar[-2], progress_every=0)
            trades = [json.loads(line) for line in (self.root / "out" / f"trades-{tag}.jsonl").read_text().splitlines()]
            if allow_additions:
                self.assertGreater(len(trades), 1)
            else:
                self.assertEqual(len(trades), 1)
                self.assertEqual(trades[0]["quantity"], 2000)

    def test_ma_threshold_and_include_codes_change_actual_trades(self):
        panel = panel_at(self.root / "data", [10, 10.2, 10.4, 10.5], second=[10, 10.3, 10.6, 10.8])
        spec = spec_for("price_above_ma")
        spec["universe"]["include_codes"] = ["600001.SH"]
        _, trades = self.run_engine(panel, spec, "ma-hit")
        self.assertEqual([(row["security_id"], row["date"]) for row in trades], [(SID, panel.calendar[2])])
        spec["entry"]["threshold"] = "1"
        _, trades = self.run_engine(panel, spec, "ma-miss")
        self.assertEqual(trades, [])

    def test_python_state_and_exit_proposals_control_real_trades(self):
        panel = panel_at(self.root / "data", [10] * 5)
        spec = spec_for("python")
        spec["source"] = '''def evaluate(context, parameters, state):
    count = state.get("calls", 0) + 1
    if context["phase"] == "position_management":
        return {"exits": [{"lot_id": lot["lot_id"], "quantity": lot["quantity"]} for lot in context["lots"]], "state": {"calls": count}}
    picks = [{"security_id": context["securities"][0], "target_weight": "0.2", "score": "1"}] if count == 1 else []
    return {"candidates": picks, "state": {"calls": count}}
'''
        engine, trades = self.run_engine(panel, spec, "python")
        self.assertEqual([(row["date"], row["side"]) for row in trades],
                         [(panel.calendar[1], "buy"), (panel.calendar[2], "sell")])
        state = engine.strategy_adapter.state
        version = engine.spec["version"]
        self.assertEqual(state["entry_by_version"][version]["calls"], 4)
        self.assertEqual(state["exit_by_version"][version]["calls"], 1)

    def test_future_bars_and_metadata_are_not_strategy_inputs(self):
        panel = panel_at(self.root / "data", [10, 10.2, 10.4, 10.5, 10.6])
        panel.securities[0]["delist_date"] = panel.calendar[-1]
        spec = spec_for()
        first = StrategyAdapter(panel, spec)
        account = account_for(spec)
        context = first.context(2, account)
        baseline = first.evaluate(2, account)[0]
        self.assertNotIn("delist_date", context["security_metadata"][SID])
        self.assertEqual(context["calendar_through_date"], panel.calendar[:3])
        self.assertTrue(all(row["date"] <= panel.calendar[2] for row in context["history"][SID]))
        self.assertNotIn("panel", context)
        future = panel.arrays["date"] > 2
        for field in ("open", "high", "low", "close", "adj_factor", "circ_mv"):
            panel.arrays[field][future] = 999999
        panel.securities[0]["delist_date"] = "2040-01-01"
        self.assertEqual(StrategyAdapter(panel, spec).evaluate(2, account)[0], baseline)
        context["cash"] = "0"
        self.assertEqual(account["cash"], "100000")

    def test_adjustment_uses_the_current_day_anchor(self):
        panel = panel_at(self.root / "data", [20, 20, 10, 10], factors=[1, 1, 2, 2])
        spec = spec_for()
        spec["entry"]["threshold"] = "-0.1"
        raw = StrategyAdapter(panel, spec).evaluate(2, account_for(spec))[0]
        spec["price_basis"] = "adjusted"
        adjusted = StrategyAdapter(panel, spec).evaluate(2, account_for(spec))[0]
        self.assertEqual(raw, [])
        self.assertEqual([row["security_id"] for row in adjusted], [SID])
        self.assertEqual(Decimal(adjusted[0]["base_score"]), 0)

    def test_factor_filter_and_position_weights_reach_order_sizing(self):
        panel = panel_at(self.root / "data", [10, 10.2, 10.4, 10.5, 10.6])
        spec = spec_for()
        spec["factor_layers"] = [{"factor": {"kind": "field", "field": "close", "window": 1, "price_basis": "raw"},
                                 "uses": ["filter", "position"],
                                 "filter": {"operator": ">", "threshold": "10.3"},
                                 "position": {"intercept": "0.1", "slope": "0", "min": "0", "max": "0.3", "rebalance_existing": False}}]
        _, trades = self.run_engine(panel, spec, "factor-sized")
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["quantity"], 900)
        spec["factor_layers"][0]["filter"]["threshold"] = "99"
        _, trades = self.run_engine(panel, spec, "factor-filtered")
        self.assertEqual(trades, [])

    def test_factor_management_handles_holdings_outside_entry_hits(self):
        panel = panel_at(self.root / "data", [10] * 4)
        spec = spec_for()
        spec["entry"]["threshold"] = "99"
        spec["factor_layers"] = [{"factor": {"kind": "field", "field": "close", "window": 1, "price_basis": "raw"},
                                 "uses": ["position"],
                                 "position": {"intercept": "0.05", "slope": "0", "min": "0", "max": "0.3", "rebalance_existing": True}}]
        adapter = StrategyAdapter(panel, spec)
        buys, trace, _, sells = adapter.evaluate(2, account_for(spec, lots=[held_lot(spec)]))
        self.assertEqual(buys, [])
        self.assertEqual(sells[0]["quantity"], 450)
        self.assertEqual(trace["position_management"][0]["status"], "reduction_proposed")
        spec["portfolio"]["add_to_existing"] = True
        spec["factor_layers"][0]["position"]["intercept"] = "0.2"
        buys, _, _, sells = StrategyAdapter(panel, spec).evaluate(2, account_for(spec, lots=[held_lot(spec)]))
        self.assertEqual(sells, [])
        self.assertEqual(buys[0]["security_id"], SID)
        self.assertEqual(Decimal(buys[0]["target_weight"]), Decimal("0.2"))

    def test_position_rebalance_cannot_bypass_multiple_lot_allocation(self):
        panel = panel_at(self.root / "data", [10, 10.2, 10.4, 10.5])
        spec = spec_for()
        spec["factor_layers"] = [{"factor": {"kind": "field", "field": "close", "window": 1, "price_basis": "raw"},
                                 "uses": ["position"],
                                 "position": {"intercept": "0.2", "slope": "0", "min": "0", "max": "0.3", "rebalance_existing": True}}]
        lots = [held_lot(spec, 100, "one"), held_lot(spec, 100, "two")]
        buys, trace, _, sells = StrategyAdapter(panel, spec).evaluate(2, account_for(spec, lots=lots))
        self.assertEqual((buys, sells), ([], []))
        self.assertEqual([row["status"] for row in trace["position_management"]], ["unknown", "unknown"])

    def test_frozen_exit_price_does_not_allow_entry_into_a_halted_stock(self):
        panel = panel_at(self.root / "data", [10, 10.2, 10.4, 10.5])
        panel.arrays["suspended"][2] = 1
        for field in ("open", "high", "low", "close"):
            panel.arrays[field][2] = 0
        spec = spec_for()
        spec["exit"]["max_hold_days"] = 2
        spec["portfolio"]["add_to_existing"] = True
        account = account_for(spec, lots=[held_lot(spec)])
        adapter = StrategyAdapter(panel, spec)
        buys, trace, _, sells = adapter.evaluate(2, account, exit_policy="frozen_close", last_close={SID: "10.2"})
        self.assertEqual(buys, [])
        self.assertEqual(sells[0]["quantity"], 1000)
        self.assertEqual(trace["frozen_exit_prices"], [SID])
        self.assertEqual(StrategyAdapter(panel, spec).evaluate(2, account, exit_policy="legacy")[3], [])


if __name__ == "__main__":
    unittest.main()
