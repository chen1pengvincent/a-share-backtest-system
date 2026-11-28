import copy
from pathlib import Path
import tempfile
import unittest

from lqw.contracts import ResearchBlocked
from lqw.data import open_snapshot, write_snapshot
from lqw.detail_store import DetailSink
from lqw.engine import run_backtest
from lqw.rolling_pipeline import run_rolling_research
from tests.test_engine import snapshot, spec
from tests.test_rolling_pipeline import fixture, protocol


class ContinuousModels(unittest.TestCase):
    dates = ["2017-12-27", "2017-12-28", "2017-12-29", "2018-01-02", "2018-01-03"]

    def settings(self):
        return spec(strategy={"kind": "scheduled_models", "segments": [
            {"decision_from": self.dates[0], "selected_through": self.dates[0], "strategy": {"kind": "constant_weight", "weights": {"A": ".5"}}},
            {"decision_from": self.dates[2], "selected_through": self.dates[2], "strategy": {"kind": "constant_weight", "weights": {"B": ".5"}}}]})

    def test_model_switch_freezes_at_previous_close_preserves_cash_and_costs(self):
        data = snapshot({"A": [10] * 5, "B": [10] * 5}, days=self.dates)
        result = run_backtest(self.settings(), data)
        boundary = [order for order in result["orders"] if order["decision_date"] == self.dates[2]]
        self.assertEqual([(row["security_id"], row["side"], row["execution_date"], row["status"]) for row in boundary],
                         [("A", "sell", self.dates[3], "filled"), ("B", "buy", self.dates[3], "filled")])
        self.assertEqual(result["equity_curve"][2]["positions"], {"A": 500})
        self.assertEqual(result["equity_curve"][3]["positions"], {"B": 500})
        self.assertEqual(result["equity_curve"][3]["cash"], "5000.00")
        self.assertEqual(result["closed_trades"][0]["entry_date"], self.dates[1])
        self.assertEqual(result["closed_trades"][0]["exit_date"], self.dates[3])
        settings = self.settings()
        settings.update(commission_rate="0.0003", minimum_commission="1", slippage_bps="10")
        priced = run_backtest(settings, data)
        self.assertGreater(float(priced["metrics"]["total_cost"]), 0)
        self.assertTrue(any(row["date"] == self.dates[3] for row in priced["fills"]))

    def test_future_model_only_changes_its_registered_decision_day_and_later(self):
        data = snapshot({"A": [10] * 5, "B": [10] * 5}, days=self.dates)
        before, changed = self.settings(), self.settings()
        changed["strategy"]["segments"][1]["strategy"]["weights"]["B"] = ".2"
        left, right = run_backtest(before, data), run_backtest(changed, data)
        self.assertEqual(left["signals"][:2], right["signals"][:2])
        self.assertEqual(left["orders"][0], right["orders"][0])
        changed["strategy"]["segments"][1]["selected_through"] = self.dates[3]
        with self.assertRaises(ResearchBlocked) as raised:
            run_backtest(changed, data)
        self.assertEqual(raised.exception.code, "model_schedule_future")

    def test_two_fold_rolling_continuous_baseline_equals_one_whole_account(self):
        data, settings = fixture(6), protocol()
        result = run_rolling_research(settings, data)
        self.assertEqual(result["status"], "completed", result.get("reason"))
        continuous = result["continuous_accounts"]
        self.assertTrue(continuous["year_boundary_cost_included"])
        self.assertEqual(continuous["initial_reset_count"], 1)
        actual = result["attempts"][continuous["runs"]["hold"]]["result"]
        expected = run_backtest({**settings["execution"], "strategy": settings["baseline"]["strategy"],
            "start_date": continuous["dates"][0], "end_date": continuous["dates"][-1]}, data)
        self.assertEqual(actual["equity_curve"], expected["equity_curve"])
        self.assertEqual(actual["orders"], expected["orders"])
        self.assertEqual(actual["metrics"], expected["metrics"])
        boundary = result["folds"][1]["account_dates"]["test"][0]
        self.assertNotEqual(next(row for row in actual["equity_curve"] if row["date"] == boundary)["equity"], "10000.00")

    def test_reader_artifacts_cover_every_rolling_trial_and_descriptions_match(self):
        data, settings = fixture(), protocol()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            manifest = write_snapshot(root, data)
            reader = open_snapshot(root, manifest["id"])
            from lqw.data import read_snapshot
            full = run_rolling_research(settings, read_snapshot(root, manifest["id"]))
            compact = run_rolling_research(settings, reader, detail_sink_factory=lambda attempt: DetailSink(root / "details", rows_per_file=100))
            self.assertEqual(compact["status"], "completed", compact.get("reason"))
            for key in ("budget", "descriptive", "statistics", "out_of_sample", "continuous_accounts"):
                self.assertEqual(full[key], compact[key], key)
            for attempt in compact["attempts"]:
                self.assertIn("detail_refs", attempt["result"])
                self.assertNotIn("fills", attempt["result"])
                self.assertNotIn("signals", attempt["result"])
