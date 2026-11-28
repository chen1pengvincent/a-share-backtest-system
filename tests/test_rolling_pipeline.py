"""Rolling leakage, complete-family, reset-account and finite-budget counterexamples."""
from copy import deepcopy
from decimal import Decimal
from unittest.mock import patch
import unittest

from lqw.contracts import ResearchBlocked
from lqw.engine import Snapshot, run_backtest
from lqw.rolling_pipeline import _compile_strategy, _correlation, _descriptive, _strategy, generate_factor_family, run_rolling_research
from tests.test_engine import snapshot, spec
from tests.test_research import days


def fixture(years=5):
    calendar = days("2012-01-01", f"{2011 + years}-12-31")
    # Alternating slow trends and daily oscillations exercise both entry and exit.
    prices = [str(Decimal("10") + Decimal(index % 91) / 100 + Decimal((index // 91) % 2) / 2) for index in range(len(calendar))]
    return snapshot({"A": prices}, days=calendar)


def protocol():
    return {"family_id": "rolling-test", "baseline": {"id": "hold", "strategy": {"kind": "buy_hold", "weights": {"A": ".8"}}},
            "candidates": [{"id": "ma", "strategy": {"kind": "moving_average", "weights": {"A": ".8"}, "lookback": 5},
                            "parameter_grid": {"lookback": [5, 20]}}],
            "execution": {"initial_cash": "10000", "commission_rate": "0.0003", "minimum_commission": "1", "slippage_bps": "0", "max_participation": "1"},
            "training_mode": "fixed_no_fit", "selection": {"metric": "total_return", "tie_break": "grid_order"},
            "label_horizons": [1, 3, 5, 7, 10],
            "budget": {"max_candidates": 10, "max_parameter_variants": 30, "max_account_runs": 200},
            "statistics": {"bootstrap_samples": 99, "time_series_assumptions_confirmed": True}}


def fake_account(settings, data):
    calendar = [day for day in data["calendar"] if settings["start_date"] <= day <= settings["end_date"]]
    lookback = settings["strategy"].get("lookback", 1)
    prices = {row["date"]: row["close"] for row in data["bars"]}
    initial = Decimal(settings["initial_cash"])
    curve = [{"date": day, "equity": str(initial + Decimal(prices[day]) * index / lookback)} for index, day in enumerate(calendar)]
    return {"status": "completed", "accounting_validated": True, "assumptions": {"initial_cash": str(initial)},
            "equity_curve": curve, "signals": [{"date": day, "rebalance": True, "weights": {"A": ".8"}} for day in calendar],
            "metrics": {"total_return": float(Decimal(curve[-1]["equity"]) / initial - 1), "total_cost": "0"}}


class RollingPipeline(unittest.TestCase):
    def test_real_two_fold_end_to_end_keeps_purged_account_dates(self):
        data, settings = fixture(6), protocol()
        original_data, original_settings = deepcopy(data), deepcopy(settings)
        result = run_rolling_research(settings, data)
        self.assertEqual(result["status"], "completed", result.get("reason"))
        self.assertEqual([fold["test_year"] for fold in result["folds"]], [2016, 2017])
        self.assertEqual(result["candidate_family"], ["ma"])
        self.assertEqual(len(result["registered_variants"]), 2)
        self.assertEqual(result["budget"]["completed_primary_runs"], 10)
        self.assertEqual(result["budget"]["completed_account_runs"], 40)
        self.assertEqual(result["budget"]["planned_account_runs"], 40)
        self.assertEqual(len(result["attempts"]), 10)
        dates = result["out_of_sample"]["dates"]
        self.assertEqual(dates, days("2016-01-01", "2017-12-31"))
        self.assertEqual(len(dates), len(set(dates)))
        self.assertFalse(result["out_of_sample"]["continuous_tradable_account"])
        for fold in result["folds"]:
            self.assertFalse(fold["training"]["fit_performed"])
            for horizon in (1, 3, 5, 7, 10):
                partitions = fold["label_partitions"][str(horizon)]
                for phase in ("train", "tune", "test"):
                    self.assertEqual(len(partitions[phase]["purged_anchors"]), horizon)
                    self.assertTrue(set(partitions[phase]["purged_anchors"]) <= set(fold["account_dates"][phase]))
            current = [a for a in result["attempts"] if a["test_year"] == fold["test_year"]]
            self.assertEqual([a["phase"] for a in current], ["tune", "tune", "test", "test"])
            for index in fold["test_runs"].values():
                account = result["attempts"][index]["result"]
                self.assertEqual(account["equity_curve"][0]["equity"], "10000.00")
                self.assertEqual(account["equity_curve"][-1]["date"], fold["account_dates"]["test"][-1])
                self.assertEqual(account["assumptions"]["initial_cash"], "10000.00")
                self.assertTrue(account["accounting_validated"])
            self.assertEqual(fold["label_reports"]["test"]["summary"][-1]["immature"], 10)
        self.assertEqual(result["statistics"]["observations"], len(dates))
        self.assertEqual(result["statistics"]["family_size"], 1)
        self.assertEqual(result["descriptive"]["observations"], len(dates))
        self.assertEqual(len(result["descriptive"]["pairwise_comparisons"]), 1)
        self.assertEqual(result["descriptive"]["pairwise_comparisons"][0]["signal_overlap"]["left_count"], len(dates))
        self.assertEqual(settings, original_settings)
        self.assertEqual(data, original_data)

    def test_future_test_prices_cannot_change_tune_winner_or_freeze(self):
        data, changed = fixture(), fixture()
        for row in changed["bars"]:
            if row["date"] >= "2016-01-01":
                row.update(open="77", close="77", high="78", low="76")
        with patch("lqw.rolling_pipeline.run_backtest", side_effect=fake_account):
            before, after = run_rolling_research(protocol(), data), run_rolling_research(protocol(), changed)
        self.assertEqual(before["status"], after["status"])
        self.assertEqual(before["folds"][0]["selection"], after["folds"][0]["selection"])
        self.assertEqual(before["folds"][0]["selection_sha256"], after["folds"][0]["selection_sha256"])
        self.assertNotEqual(before["out_of_sample"], after["out_of_sample"])

    def test_all_tune_trials_finish_before_any_test_account(self):
        settings = protocol()
        settings["candidates"].append({"id": "other", "strategy": {"kind": "moving_average", "weights": {"A": ".5"}, "lookback": 10}, "parameter_grid": {"lookback": [10, 30]}})
        with patch("lqw.rolling_pipeline.run_backtest", side_effect=fake_account):
            result = run_rolling_research(settings, fixture())
        self.assertEqual([a["phase"] for a in result["attempts"]], ["tune"] * 4 + ["test"] * 3 + ["continuous_test"] * 3)
        self.assertEqual(result["candidate_family"], ["ma", "other"])
        self.assertEqual(result["statistics"]["family_size"], 2)

    def test_budget_stops_before_first_account_and_does_not_trim(self):
        settings = protocol()
        settings["budget"]["max_account_runs"] = 15
        with patch("lqw.rolling_pipeline.run_backtest") as account:
            result = run_rolling_research(settings, fixture())
        self.assertEqual(result["reason"], "rolling_budget_exceeded")
        self.assertEqual(result["budget"]["planned_account_runs"], 24)
        self.assertEqual(result["attempts"], [])
        account.assert_not_called()
        for budget in ("max_candidates", "max_parameter_variants"):
            changed = protocol()
            changed["budget"][budget] = 1
            if budget == "max_candidates":
                changed["candidates"].append({**deepcopy(changed["candidates"][0]), "id": "second"})
            result = run_rolling_research(changed, fixture())
            self.assertEqual(result["reason"], "rolling_budget_exceeded")
            self.assertEqual(result["attempts"], [])

    def test_failed_variant_blocks_family_and_preserves_previous_attempt(self):
        count = 0
        def failing(settings, data):
            nonlocal count
            count += 1
            if count == 2:
                raise ResearchBlocked("missing_bar", "not retained")
            return fake_account(settings, data)
        with patch("lqw.rolling_pipeline.run_backtest", side_effect=failing):
            result = run_rolling_research(protocol(), fixture())
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["reason"], "missing_bar")
        self.assertNotIn("not retained", result["message"])
        self.assertEqual([a["status"] for a in result["attempts"]], ["completed", "blocked"])
        self.assertEqual(len(result["registered_variants"]), 2)
        self.assertNotIn("statistics", result)

    def test_exact_tie_uses_registered_order(self):
        def tied(settings, data):
            value = fake_account(settings, data)
            value["equity_curve"][-1]["equity"] = "11000"
            return value
        settings = protocol()
        settings["candidates"][0]["parameter_grid"]["lookback"] = [20, 5]
        with patch("lqw.rolling_pipeline.run_backtest", side_effect=tied):
            result = run_rolling_research(settings, fixture())
        self.assertEqual(result["folds"][0]["selection"]["ma"]["strategy"]["lookback"], 20)

    def test_no_five_year_fold_is_blocked(self):
        result = run_rolling_research(protocol(), fixture(4))
        self.assertEqual(result["reason"], "rolling_insufficient_years")
        self.assertEqual(result["attempts"], [])

    def test_no_fit_unknown_fields_duplicates_and_invalid_types_fail_closed(self):
        examples = []
        changed = protocol(); changed["training_mode"] = "fit"; examples.append(changed)
        changed = protocol(); changed["future_feature"] = True; examples.append(changed)
        changed = protocol(); changed["candidates"][0]["strategy"]["kind"] = "python"; examples.append(changed)
        changed = protocol(); changed["candidates"][0]["strategy"]["kind"] = []; examples.append(changed)
        changed = protocol(); changed["statistics"]["candidate_family"] = ["other"]; examples.append(changed)
        changed = protocol(); changed["statistics"]["min_observations"] = 12; examples.append(changed)
        changed = protocol(); changed["statistics"]["time_series_assumptions_confirmed"] = 1; examples.append(changed)
        changed = protocol(); changed["candidates"][0]["parameter_grid"]["lookback"] = [5, 5]; examples.append(changed)
        changed = protocol(); changed["candidates"][0]["id"] = "hold"; examples.append(changed)
        changed = protocol(); changed["execution"]["start_date"] = "2012-01-01"; examples.append(changed)
        changed = protocol(); changed["budget"]["max_candidates"] = True; examples.append(changed)
        changed = protocol(); changed["candidates"][0]["parameter_grid"]["lookback"] = [True]; examples.append(changed)
        changed = protocol(); changed["ablation_edges"] = [{"from_candidate": "absent", "to_candidate": "ma", "added_factor": "ma", "comparison": "addition_or_removal_ablation"}]; examples.append(changed)
        with patch("lqw.rolling_pipeline.run_backtest") as account:
            for settings in examples:
                with self.subTest(settings=settings):
                    self.assertEqual(run_rolling_research(settings, fixture())["status"], "blocked")
            account.assert_not_called()

    def test_unconfirmed_assumption_blocks_statistics_not_oos_record(self):
        settings = protocol()
        settings["statistics"]["time_series_assumptions_confirmed"] = False
        with patch("lqw.rolling_pipeline.run_backtest", side_effect=fake_account):
            result = run_rolling_research(settings, fixture())
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["statistics"]["reason"], "TIME_SERIES_ASSUMPTIONS_NOT_CONFIRMED")
        self.assertFalse(result["significance_available"])
        self.assertEqual(len(result["attempts"]), 6)

    def test_missing_training_bar_and_missing_result_day_are_not_silently_dropped(self):
        data = fixture()
        data["bars"] = data["bars"][1:]
        with patch("lqw.rolling_pipeline.run_backtest") as account:
            result = run_rolling_research(protocol(), data)
        self.assertEqual(result["reason"], "missing_bar")
        account.assert_not_called()
        def missing(settings, data):
            value = fake_account(settings, data)
            value["equity_curve"].pop()
            return value
        with patch("lqw.rolling_pipeline.run_backtest", side_effect=missing):
            result = run_rolling_research(protocol(), fixture())
        self.assertEqual(result["reason"], "rolling_account_dates")
        self.assertNotIn("statistics", result)

    def test_cancel_after_final_account_does_not_publish_complete_research(self):
        calls = 0
        def run(settings, data):
            nonlocal calls
            calls += 1
            return fake_account(settings, data)
        with patch("lqw.rolling_pipeline.run_backtest", side_effect=run):
            result = run_rolling_research(protocol(), fixture(), cancelled=lambda: calls >= 4)
        self.assertEqual(result["reason"], "rolling_cancelled")
        self.assertEqual(len(result["attempts"]), 4)
        self.assertTrue(all(a["status"] == "completed" for a in result["attempts"]))
        self.assertNotIn("statistics", result)

    def test_attempt_callback_records_start_and_completion_and_cannot_mutate_result(self):
        events = []
        def record(event):
            events.append(deepcopy(event))
            event["phase"] = "mutation"
            if "result" in event:
                event["result"]["equity_curve"].clear()
        with patch("lqw.rolling_pipeline.run_backtest", side_effect=fake_account):
            result = run_rolling_research(protocol(), fixture(), on_attempt=record)
        self.assertEqual(result["status"], "completed")
        self.assertEqual([event["status"] for event in events], ["running", "completed"] * 6)
        self.assertEqual([event["attempt_index"] for event in events], [0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5])
        self.assertTrue(all(event["protocol_sha256"] == result["protocol_sha256"] for event in events))
        self.assertTrue(all(event["snapshot_sha256"] == result["snapshot_sha256"] for event in events))
        self.assertTrue(all(attempt["phase"] != "mutation" for attempt in result["attempts"]))
        self.assertTrue(all(attempt["result"]["equity_curve"] for attempt in result["attempts"]))

    def test_callback_saves_blocked_and_unexpected_failure_without_raw_exception(self):
        for exception, expected in [(ResearchBlocked("test_block", "private-text"), "blocked"), (RuntimeError("private-text"), "failed")]:
            events = []
            with self.subTest(expected=expected), patch("lqw.rolling_pipeline.run_backtest", side_effect=exception):
                result = run_rolling_research(protocol(), fixture(), on_attempt=events.append)
            self.assertEqual([event["status"] for event in events], ["running", expected])
            self.assertEqual(result["status"], "blocked")
            self.assertNotIn("statistics", result)
            self.assertNotIn("private-text", str(result))

    def test_callback_storage_failure_never_continues_or_retries_silently(self):
        for fail_on, expected_account_calls in [(1, 0), (2, 1)]:
            events = []
            def record(event):
                events.append(event)
                if len(events) == fail_on:
                    raise OSError("private-storage-path")
            with self.subTest(fail_on=fail_on), patch("lqw.rolling_pipeline.run_backtest", side_effect=fake_account) as account:
                result = run_rolling_research(protocol(), fixture(), on_attempt=record)
            self.assertEqual(account.call_count, expected_account_calls)
            self.assertEqual(len(events), fail_on)
            self.assertEqual(result["reason"], "rolling_attempt_persistence")
            self.assertNotIn("statistics", result)
            self.assertNotIn("private-storage-path", str(result))

    def test_abrupt_interrupt_leaves_start_event_before_account_work(self):
        events = []
        with patch("lqw.rolling_pipeline.run_backtest", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            run_rolling_research(protocol(), fixture(), on_attempt=events.append)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["status"], "running")
        self.assertNotIn("result", events[0])


class FactorFamily(unittest.TestCase):
    def test_generated_family_runs_every_single_and_pair_in_rolling_accounts(self):
        family = generate_factor_family(family_id="ma-pairs", weights={"A": ".8"}, factors=[
            {"id": "fast", "kind": "moving_average", "lookback": 5},
            {"id": "slow", "kind": "moving_average", "lookback": 20}])
        settings = protocol()
        settings.update({key: family[key] for key in ("family_id", "baseline", "candidates", "ablation_edges")})
        result = run_rolling_research(settings, fixture())
        self.assertEqual(result["status"], "completed", result.get("reason"))
        self.assertEqual(result["candidate_family"], ["candidate-1", "candidate-2", "candidate-1-2"])
        self.assertEqual(len(result["attempts"]), 11)
        self.assertTrue(all(a["result"]["accounting_validated"] for a in result["attempts"]))
        pair = next(a for a in result["attempts"] if a["candidate_id"] == "candidate-1-2" and a["phase"] == "test")
        self.assertEqual(pair["strategy"]["kind"], "moving_average_all")
        self.assertEqual(pair["result"]["manifest"]["spec"]["strategy"]["kind"], "moving_average_all")
        self.assertEqual(pair["result"]["equity_curve"][-1]["date"], result["out_of_sample"]["dates"][-1])
        self.assertEqual(len(result["descriptive"]["ablation_comparisons"]), 4)
        self.assertTrue(all(row["p_value_available"] is False for row in result["descriptive"]["ablation_comparisons"]))

    def test_claimed_ablation_cannot_hide_changed_weights_or_parameter_search(self):
        family = generate_factor_family(family_id="ma-pairs", weights={"A": ".8"}, factors=[
            {"id": "fast", "kind": "moving_average", "lookback": 5}])
        for mutation in ("weight", "grid", "rebalance"):
            settings = protocol()
            settings.update({key: deepcopy(family[key]) for key in ("family_id", "baseline", "candidates", "ablation_edges")})
            if mutation == "weight":
                settings["candidates"][0]["strategy"]["weights"]["A"] = ".5"
            elif mutation == "grid":
                settings["candidates"][0]["parameter_grid"] = {"lookback": [5, 20]}
            else:
                settings["baseline"]["strategy"]["kind"] = "buy_hold"
            with self.subTest(mutation=mutation):
                result = run_rolling_research(settings, fixture())
                self.assertEqual(result["reason"], "rolling_ablation_contract")
                self.assertIn("每日再平衡", result["message"])
                self.assertEqual(result["attempts"], [])

    def test_generator_enumerates_full_family_and_removal_edges(self):
        factors = [{"id": "fast", "kind": "moving_average", "lookback": 5},
                   {"id": "medium", "kind": "moving_average", "lookback": 20},
                   {"id": "slow", "kind": "moving_average", "lookback": 60}]
        result = generate_factor_family(family_id="all-ma", weights={"A": ".8"}, factors=factors)
        self.assertEqual(result["candidate_count"], 6)
        self.assertEqual(result["baseline"]["strategy"]["kind"], "constant_weight")
        self.assertEqual(len(result["ablation_edges"]), 9)
        self.assertEqual(result, generate_factor_family(family_id="all-ma", weights={"A": ".8"}, factors=factors))
        self.assertEqual(result["candidates"][-1]["strategy"]["lookbacks"], [20, 60])
        with self.assertRaises(ResearchBlocked):
            generate_factor_family(family_id="bad", weights={"A": 1}, factors=[{"id": "pe", "kind": "valuation", "lookback": 5}])
        with self.assertRaises(ResearchBlocked):
            generate_factor_family(family_id="bad", weights={"A": 1}, factors=[factors[0], {**factors[1], "lookback": 5}])

    def test_combination_uses_current_published_history_only(self):
        data = snapshot({"A": [10, 9, 11, 10, 12]})
        config = _strategy({"kind": "moving_average_all", "weights": {"A": ".8"}, "lookbacks": [2, 3]})
        compiled = _compile_strategy(config, Snapshot(data), data["calendar"])
        self.assertEqual(compiled["kind"], "moving_average_all")
        account = run_backtest(spec(strategy=compiled), data)
        self.assertEqual([signal["weights"]["A"] for signal in account["signals"]], ["0", "0", "0.8", "0", "0.8"])
        changed = deepcopy(data)
        changed["bars"][-1].update(open="999", close="999", high="1000", low="998")
        other = run_backtest(spec(strategy=compiled), changed)
        self.assertEqual(account["signals"][:-1], other["signals"][:-1])
        data["bars"][2]["known_at"] = "2024-01-08T15:00:00+08:00"
        withheld = run_backtest(spec(strategy=compiled), data)
        self.assertEqual(withheld["signals"][2]["weights"]["A"], "0")
        self.assertTrue(account["accounting_validated"])

    def test_constant_baseline_and_always_positive_ma_share_rebalancing(self):
        data = snapshot({"A": ["10", "10.01", "10.02", "10.03", "10.04"]})
        dates = data["calendar"][1:]
        fixed = _strategy({"kind": "constant_weight", "weights": {"A": ".8"}})
        ma = _strategy({"kind": "moving_average", "weights": {"A": ".8"}, "lookback": 2})
        settings = spec(start_date=dates[0], end_date=dates[-1])
        baseline = run_backtest({**settings, "strategy": _compile_strategy(fixed, Snapshot(data), dates)}, data)
        candidate = run_backtest({**settings, "strategy": ma}, data)
        self.assertTrue(baseline["fills"])
        self.assertTrue(all(row["rebalance"] for row in baseline["signals"]))
        for key in ("signals", "orders", "fills", "equity_curve", "ledger"):
            self.assertEqual(baseline[key], candidate[key])
        hold = run_backtest({**settings, "strategy": {"kind": "buy_hold", "weights": {"A": ".8"}}}, data)
        self.assertFalse(hold["signals"][-1]["rebalance"])


class DescriptiveComparisons(unittest.TestCase):
    def test_target_carryforward_reset_jaccard_and_ablation_arithmetic(self):
        settings = {"baseline": {"id": "a"}, "candidates": [{"id": "b"}], "ablation_edges": [
            {"from_candidate": "a", "to_candidate": "b", "added_factor": "ma", "comparison": "addition_or_removal_ablation"}]}
        dates = ["2016-01-04", "2016-01-05", "2017-01-03", "2017-01-04"]
        attempts, folds = [], []
        for year in range(2):
            selected = dates[year * 2:year * 2 + 2]
            fold = {"account_dates": {"test": selected}, "test_runs": {}}
            for name in ("a", "b"):
                weights = [{"A": "1"}, {}] if name == "a" else ([{"A": "1"}, {}] if year == 0 else [{"B": "1"}, {}])
                rebalances = ([True, False] if year == 0 else [False, False]) if name == "a" else ([True, True] if year == 0 else [True, False])
                curve = [{"date": selected[0], "equity": "110"}, {"date": selected[1], "equity": "100" if name == "a" else "105"}]
                value = {"assumptions": {"initial_cash": "100"}, "equity_curve": curve, "metrics": {"total_cost": "2" if name == "a" else "3"},
                         "signals": [{"date": day, "weights": weights[i], "rebalance": rebalances[i]} for i, day in enumerate(selected)]}
                fold["test_runs"][name] = len(attempts)
                attempts.append({"result": value})
            folds.append(fold)
        series = [{"date": day, "return": value} for day, value in zip(dates, [.1, 100 / 110 - 1, .1, 100 / 110 - 1])]
        candidate = [{"date": day, "return": value} for day, value in zip(dates, [.1, 105 / 110 - 1, .1, 105 / 110 - 1])]
        result = _descriptive(settings, folds, attempts, series, {"b": candidate})
        pair = result["pairwise_comparisons"][0]
        self.assertAlmostEqual(pair["return_pearson_correlation"], 1)
        self.assertEqual(pair["observations"], 4)
        self.assertEqual(pair["signal_overlap"], {"left_count": 2, "right_count": 3, "intersection_count": 1,
                                                 "union_count": 4, "jaccard": .25, "unavailable_reason": None})
        edge = result["ablation_comparisons"][0]
        self.assertAlmostEqual(edge["total_return_difference"], .1025)
        self.assertAlmostEqual(edge["max_drawdown_difference"], -.05 / 1.1)
        self.assertEqual(edge["total_cost_difference"], "2")
        self.assertFalse(edge["p_value_available"])

    def test_degenerate_correlation_is_null_and_scale_does_not_overflow(self):
        self.assertEqual(_correlation([0, 0, 0], [1, 2, 3]), (None, "zero_return_variance"))
        self.assertEqual(_correlation([1, 1, 1], [1, 2, 3]), (None, "zero_return_variance"))
        self.assertEqual(_correlation([1], [2]), (None, "fewer_than_two_observations"))
        value, reason = _correlation([1e308, 5e307, 2e307], [1e308, 5e307, 2e307])
        self.assertAlmostEqual(value, 1)
        self.assertIsNone(reason)


if __name__ == "__main__":
    unittest.main()
