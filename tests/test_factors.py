"""Independent values, unknown logic, publication time and train/test attacks."""
from copy import deepcopy
from decimal import Decimal
from types import MappingProxyType
import unittest

from lqw.contracts import FactorValue, ResearchBlocked
from lqw.engine import Snapshot, iter_market_contexts, run_backtest
from lqw.factors import (FactorPipeline, MarketContext, checked_factor_values, digest, evaluate_condition,
                         fit_factor_rules, load_factor, normalize_factor_strategy)
from tests.test_engine import DAYS, bar, snapshot, spec


def rule(*, kind="field", **extra):
    factor = {"id": "f", "kind": kind}
    factor.update({"field": "close"} if kind == "field" else {"lookback": 2})
    output = {"kind": "factor_rules", "weights": {"A": ".8"}, "factors": [factor],
              "condition": {"factor": "f", "op": ">", "threshold": "0"}, "invalid_policy": "cash"}
    output.update(extra)
    return output


def contexts(prices, *, start=0, end=None):
    data = snapshot({"A": prices})
    view = Snapshot(data)
    config = rule()
    return list(iter_market_contexts(view, data["calendar"][start:end], config))


def training():
    return {"start_date": DAYS[0], "end_date": DAYS[3], "snapshot_sha256": "s" * 64, "decision_time": "21:30"}


class Factors(unittest.TestCase):
    def test_builtin_values_are_independent_arithmetic(self):
        rows = tuple(MappingProxyType({"date": day, "security_id": "A", "close": Decimal(price), "volume": Decimal(volume)})
                     for day, price, volume in zip(DAYS, ["10", "11", "12", "9", "18"], ["2", "4", "8", "16", "32"]))
        context = MarketContext(DAYS[-1], ("A",), _history=MappingProxyType({"A": rows}))
        expected = {"moving_average_gap": Decimal(18) / Decimal("13.5") - 1,
                    "momentum": Decimal(".5"), "volume_ratio": Decimal(32) / Decimal(12),
                    "field": Decimal(18)}
        for kind, value in expected.items():
            with self.subTest(kind=kind):
                definition = rule(kind=kind)["factors"][0]
                result = load_factor(definition).compute(context, ["A"])["A"]
                self.assertTrue(result.valid)
                self.assertAlmostEqual(result.value, value, places=25)
        result = load_factor({"id": "v", "kind": "volatility", "lookback": 2}).compute(context, ["A"])["A"]
        # Last two returns are -1/4 and 1. Their sample stdev is sqrt(25/32).
        self.assertAlmostEqual(result.value, (Decimal(25) / 32).sqrt(), places=25)

    def test_not_unknown_does_not_turn_into_buy_condition(self):
        condition = {"not": {"factor": "f", "op": ">", "threshold": "0"}}
        unknown = {"f": {"A": FactorValue(None, False, "missing")}}
        self.assertIsNone(evaluate_condition(condition, unknown, "A"))
        config = rule(kind="momentum", condition=condition)
        result = run_backtest(spec(strategy=config), snapshot())
        self.assertEqual(result["signals"][0]["weights"], {"A": "0"})
        self.assertEqual(result["signals"][0]["factors"]["invalid_conditions"], 1)

    def test_three_valued_all_any(self):
        unknown = {"factor": "u", "op": ">", "threshold": "0"}
        yes = {"factor": "y", "op": ">", "threshold": "0"}
        no = {"factor": "n", "op": ">", "threshold": "0"}
        values = {"u": {"A": FactorValue(None, False, "missing")}, "y": {"A": FactorValue(1, True)}, "n": {"A": FactorValue(-1, True)}}
        self.assertTrue(evaluate_condition({"any": [unknown, yes]}, values, "A"))
        self.assertFalse(evaluate_condition({"all": [unknown, no]}, values, "A"))
        self.assertIsNone(evaluate_condition({"all": [unknown, yes]}, values, "A"))
        self.assertIsNone(evaluate_condition({"any": [unknown, no]}, values, "A"))

    def test_bad_factor_outputs_block(self):
        cases = [{}, {"A": 1}, {"A": {"value": None, "valid": False}},
                 {"A": {"value": 1, "valid": "yes"}}, {"A": {"value": float("nan"), "valid": True}},
                 {"A": FactorValue(1, True), "B": FactorValue(1, True)}]
        for value in cases:
            with self.subTest(value=value), self.assertRaises(ResearchBlocked):
                checked_factor_values(value, ["A"])

    def test_python_factor_gets_only_declared_fields_window_and_market_context(self):
        source = '''class F:
 def compute(self, context, securities):
  assert not hasattr(context, "cash") and not hasattr(context, "positions")
  assert not hasattr(context, "snapshot")
  for sid in securities:
   assert len(context.history(sid)) <= 2
   assert all(set(r) == {"date", "security_id", "close"} for r in context.history(sid))
   assert all(r["date"] <= context.date for r in context.history(sid))
  return {sid: FactorValue(1, True) for sid in securities}
def create_factor(parameters):
 return F()
'''
        config = rule(factors=[{"id": "f", "kind": "python", "source": source, "trusted_code_ack": True,
                                "warmup": 1, "history_window": 2, "required_fields": ["close"]},
                               {"id": "long", "kind": "moving_average_gap", "lookback": 5}])
        result = run_backtest(spec(strategy=config), snapshot())
        self.assertTrue(result["accounting_validated"])
        self.assertTrue(result["fills"])

    def test_python_factor_cannot_mutate_public_row(self):
        config = rule(factors=[{"id": "f", "kind": "python", "trusted_code_ack": True, "warmup": 1,
                                "history_window": 1, "required_fields": ["close"],
                                "source": 'class F:\n def compute(self,c,s):\n  c.history(s[0])[0]["close"] = 1\ndef create_factor(p):\n return F()'}])
        data, original = snapshot(), snapshot()
        with self.assertRaises(ResearchBlocked) as error:
            run_backtest(spec(strategy=config), data)
        self.assertEqual(error.exception.code, "factor_compute")
        self.assertEqual(data, original)

    def test_untrusted_python_factor_is_not_executed(self):
        config = rule(factors=[{"id": "f", "kind": "python", "source": "raise AssertionError('executed')",
                                "warmup": 1, "history_window": 1, "required_fields": ["close"]}])
        with self.assertRaises(ResearchBlocked) as error:
            normalize_factor_strategy(config)
        self.assertEqual(error.exception.code, "trusted_code_required")

    def test_fit_normalization_and_quantile_use_training_values_only(self):
        config = rule(condition={"factor": "f", "op": ">", "threshold": {"train_quantile": ".5"}},
                      preprocessing={"f": {"missing": "train_median", "standardize": "train_zscore"}})
        fitted = fit_factor_rules(config, contexts([1, 2, 3, 4, 100], end=4), training=training())
        parameters = fitted["fitted_state"]["features"]["f"]
        self.assertEqual(parameters["mean"], "2.5")
        self.assertEqual(parameters["median"], "2.5")
        self.assertAlmostEqual(float(parameters["scale"]), (1.25 ** .5), places=14)
        self.assertEqual(float(parameters["quantiles"]["0.5"]), 0)
        applied = FactorPipeline(fitted).values(contexts([1, 2, 3, 4, 100], start=4)[0], ["A"])["f"]["A"]
        self.assertTrue(applied.valid)
        self.assertGreater(applied.value, 80)
        changed = fit_factor_rules(config, contexts([1, 2, 3, 4, 99999], end=4), training=training())
        self.assertEqual(changed, fitted)
        self.assertNotIn("fitted_state", config)

    def test_no_implicit_fitting_in_backtest(self):
        config = rule(preprocessing={"f": {"standardize": "train_zscore"}})
        with self.assertRaises(ResearchBlocked) as error:
            run_backtest(spec(strategy=config), snapshot())
        self.assertEqual(error.exception.code, "factor_fit_required")

    def test_fitted_state_cannot_apply_inside_training_or_at_other_clock(self):
        config = rule(preprocessing={"f": {"standardize": "train_zscore"}})
        fitted = fit_factor_rules(config, contexts([1, 2, 3, 4, 5], end=4), training=training())
        pipeline = FactorPipeline(fitted)
        with self.assertRaises(ResearchBlocked) as error:
            pipeline.values(contexts([1, 2, 3, 4, 5])[0], ["A"])
        self.assertEqual(error.exception.code, "factor_fit_lookahead")
        context = contexts([1, 2, 3, 4, 5], start=4)[0]
        other_clock = MarketContext(context.date, context.securities, "15:00", context._history)
        with self.assertRaises(ResearchBlocked) as error:
            pipeline.values(other_clock, ["A"])
        self.assertEqual(error.exception.code, "factor_fit_clock")

    def test_fitted_identity_and_definition_are_checked(self):
        config = rule(preprocessing={"f": {"standardize": "train_zscore"}})
        fitted = fit_factor_rules(config, contexts([1, 2, 3, 4, 5], end=4), training=training())
        changed = deepcopy(fitted)
        changed["fitted_state"]["features"]["f"]["mean"] = "999"
        with self.assertRaises(ResearchBlocked):
            FactorPipeline(changed)

    def test_self_signed_fit_is_recomputed_from_snapshot_before_account(self):
        data = snapshot({"A": [1, 2, 3, 4, 5]})
        view = Snapshot(data)
        config = rule(preprocessing={"f": {"standardize": "train_zscore"}})
        fitted = fit_factor_rules(config, iter_market_contexts(view, DAYS[:4], config), training={**training(), "snapshot_sha256": view.input_hash})
        actual = run_backtest(spec(strategy=fitted, start_date=DAYS[4]), data)
        self.assertTrue(actual["accounting_validated"])
        forged = deepcopy(fitted)
        state = forged["fitted_state"]
        state["features"]["f"]["mean"] = "9999"
        state["model_sha256"] = digest({"definition_sha256": state["definition_sha256"], "features": state["features"]})
        state["sha256"] = digest({key: value for key, value in state.items() if key != "sha256"})
        # The attack deliberately recomputes all self-signed hashes.
        with self.assertRaises(ResearchBlocked) as error:
            run_backtest(spec(strategy=forged, start_date=DAYS[4]), data)
        self.assertEqual(error.exception.code, "factor_fit_recompute")
        changed = deepcopy(data)
        changed["bars"][-1]["close"] = "6"
        with self.assertRaises(ResearchBlocked) as error:
            run_backtest(spec(strategy=fitted, start_date=DAYS[4]), changed)
        self.assertEqual(error.exception.code, "factor_fit_snapshot")
        changed = deepcopy(fitted)
        changed["condition"]["threshold"] = "999"
        with self.assertRaises(ResearchBlocked):
            FactorPipeline(changed)

    def test_training_rejects_out_of_range_duplicate_or_reversed_contexts(self):
        config = rule(preprocessing={"f": {"standardize": "train_zscore"}})
        rows = contexts([1, 2, 3, 4, 5])
        for invalid in (rows, [rows[0], rows[0]], [rows[1], rows[0]]):
            with self.subTest(invalid=invalid), self.assertRaises(ResearchBlocked) as error:
                fit_factor_rules(config, invalid, training=training())
            self.assertEqual(error.exception.code, "factor_training_boundary")

    def test_degenerate_training_cannot_create_a_standardized_signal(self):
        config = rule(preprocessing={"f": {"standardize": "train_zscore"}})
        with self.assertRaises(ResearchBlocked) as error:
            fit_factor_rules(config, contexts([1, 1, 1, 1, 1], end=4), training=training())
        self.assertEqual(error.exception.code, "factor_training_scale")

    def test_trained_imputation_is_explicit_and_fixed(self):
        config = rule(preprocessing={"f": {"missing": "train_median"}})
        fitted = fit_factor_rules(config, contexts([1, 2, 3, 4, 5], end=4), training=training())
        missing = MarketContext(DAYS[4], ("A",), _history=MappingProxyType({"A": ()}))
        value = FactorPipeline(fitted).values(missing, ["A"])["f"]["A"]
        self.assertEqual(value.value, Decimal("2.5"))
        self.assertTrue(value.valid)

    def test_future_price_changes_cannot_alter_past_factor_signals(self):
        data, changed = snapshot({"A": [10, 11, 12, 13, 14]}), snapshot({"A": [10, 11, 12, 13, 100]})
        config = rule(kind="momentum")
        left, right = run_backtest(spec(strategy=config), data), run_backtest(spec(strategy=config), changed)
        self.assertEqual(left["signals"][:-1], right["signals"][:-1])
        self.assertEqual(left["fills"][:-1], right["fills"][:-1])

    def test_evening_publication_is_available_only_after_explicit_clock(self):
        data = snapshot()
        for row in data["bars"]:
            row["known_at"] = row["date"] + "T16:00:00+08:00"
        afternoon = run_backtest(spec(strategy=rule(), decision_time="15:00"), data)
        evening = run_backtest(spec(strategy=rule()), data)
        self.assertEqual(afternoon["fills"], [])
        self.assertTrue(evening["fills"])
        self.assertEqual(evening["assumptions"]["decision_time"], "21:30")
        for clock in ("14:59", "24:00", "21:30:00", "no", 2130):
            with self.subTest(clock=clock), self.assertRaises(ResearchBlocked):
                run_backtest(spec(strategy=rule(), decision_time=clock), data)

    def test_invalid_policy_block_is_distinct_from_cash(self):
        with self.assertRaises(ResearchBlocked) as error:
            run_backtest(spec(strategy=rule(kind="momentum", invalid_policy="block")), snapshot())
        self.assertEqual(error.exception.code, "factor_invalid")


if __name__ == "__main__":
    unittest.main()
