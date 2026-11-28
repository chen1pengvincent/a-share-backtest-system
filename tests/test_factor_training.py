"""Whole 3/1/1 fits: future contamination, purge, complete trials and ablation."""
from copy import deepcopy
from unittest.mock import patch
import unittest

from lqw.contracts import ResearchBlocked
from lqw.factors import fit_factor_rules
from lqw.rolling_pipeline import generate_factor_family, run_rolling_research
from tests.test_factors import rule
from tests.test_rolling_pipeline import fixture, protocol


def fitted_protocol():
    result = protocol()
    result["training_mode"] = "train_only"
    result["candidates"] = [{"id": "momentum", "strategy": rule(kind="momentum",
        condition={"factor": "f", "op": ">", "threshold": {"train_quantile": ".5"}},
        preprocessing={"f": {"missing": "train_median", "standardize": "train_zscore"}}),
        "parameter_grid": {"factor/f/lookback": [5, 20]}}]
    return result


class FactorTraining(unittest.TestCase):
    def test_real_training_purges_all_registered_labels_then_freezes_for_tune_and_test(self):
        events = []
        result = run_rolling_research(fitted_protocol(), fixture(), on_attempt=events.append)
        self.assertEqual(result["status"], "completed", result.get("reason"))
        self.assertEqual([attempt["phase"] for attempt in result["attempts"]], ["train", "train", "tune", "tune", "test", "test", "continuous_test", "continuous_test"])
        self.assertEqual(result["budget"]["completed_fit_runs"], 2)
        self.assertEqual(result["budget"]["completed_primary_runs"], 6)
        self.assertEqual(len(events), 16)
        self.assertTrue(all(events[index]["status"] == "running" and events[index + 1]["status"] == "completed" for index in range(0, len(events), 2)))
        fold = result["folds"][0]
        self.assertTrue(fold["training"]["fit_performed"])
        purged = fold["label_partitions"]["10"]["train"]["purged_anchors"]
        self.assertFalse(set(fold["training"]["retained_anchors"]) & set(purged))
        fits = {attempt["variant_id"]: attempt["result"]["fitted_strategy"] for attempt in result["attempts"] if attempt["phase"] == "train"}
        for attempt in result["attempts"]:
            if attempt["phase"] == "tune" or (attempt["phase"] == "test" and attempt["candidate_id"] == "momentum"):
                self.assertEqual(attempt["strategy"], fits[attempt["variant_id"]])
                self.assertTrue(attempt["result"]["accounting_validated"])
                self.assertEqual(attempt["strategy"]["fitted_state"]["training"]["purged_dates"], purged)
        self.assertEqual(fold["account_dates"]["test"][-1], result["out_of_sample"]["dates"][-1])

    def test_future_test_prices_change_source_identity_but_not_learned_model_or_selection(self):
        original, changed = fixture(), fixture()
        for row in changed["bars"]:
            if row["date"] >= "2016-01-01":
                row.update(open="200", close="200", high="201", low="199")
        first = run_rolling_research(fitted_protocol(), original)
        second = run_rolling_research(fitted_protocol(), changed)
        self.assertEqual(first["status"], "completed", first.get("reason"))
        self.assertEqual(second["status"], "completed", second.get("reason"))
        self.assertNotEqual(first["snapshot_sha256"], second["snapshot_sha256"])
        for left, right in zip(first["folds"][0]["training"]["fits"], second["folds"][0]["training"]["fits"]):
            self.assertEqual(left["model_sha256"], right["model_sha256"])
            self.assertEqual(left["training_input_sha256"], right["training_input_sha256"])
            self.assertNotEqual(left["artifact_sha256"], right["artifact_sha256"])
        left, right = first["folds"][0]["selection"]["momentum"], second["folds"][0]["selection"]["momentum"]
        self.assertEqual(left["selected_variant_id"], right["selected_variant_id"])
        self.assertEqual(left["scores"], right["scores"])

    def test_tuning_values_cannot_refit_training_parameters(self):
        original, changed = fixture(), fixture()
        for row in changed["bars"]:
            if "2015-01-01" <= row["date"] < "2016-01-01":
                row.update(open="150", close="150", high="151", low="149")
        first, second = run_rolling_research(fitted_protocol(), original), run_rolling_research(fitted_protocol(), changed)
        self.assertEqual(first["status"], "completed", first.get("reason"))
        self.assertEqual(second["status"], "completed", second.get("reason"))
        self.assertEqual([row["model_sha256"] for row in first["folds"][0]["training"]["fits"]],
                         [row["model_sha256"] for row in second["folds"][0]["training"]["fits"]])

    def test_failed_fit_keeps_attempt_and_never_tests_a_smaller_family(self):
        real_fit, count = fit_factor_rules, 0
        def fail_second(*args, **kwargs):
            nonlocal count
            count += 1
            if count == 2:
                raise ResearchBlocked("independent_fit_failure", "private error")
            return real_fit(*args, **kwargs)
        with patch("lqw.rolling_pipeline.fit_factor_rules", side_effect=fail_second), patch("lqw.rolling_pipeline.run_backtest") as account:
            result = run_rolling_research(fitted_protocol(), fixture())
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["reason"], "independent_fit_failure")
        self.assertEqual([attempt["status"] for attempt in result["attempts"]], ["completed", "blocked"])
        self.assertEqual([attempt["phase"] for attempt in result["attempts"]], ["train", "train"])
        self.assertNotIn("private error", result["message"])
        account.assert_not_called()

    def test_external_state_mode_mismatch_and_bad_grid_block_before_work(self):
        cases = []
        value = fitted_protocol(); value["training_mode"] = "fixed_no_fit"; cases.append(value)
        value = protocol(); value["training_mode"] = "train_only"; cases.append(value)
        value = fitted_protocol(); value["candidates"][0]["strategy"]["fitted_state"] = {}; cases.append(value)
        value = fitted_protocol(); value["candidates"][0]["parameter_grid"] = {"factor/absent/lookback": [5]}; cases.append(value)
        value = fitted_protocol(); value["candidates"][0]["parameter_grid"] = {"factor/f/threshold": [5]}; cases.append(value)
        with patch("lqw.rolling_pipeline.run_backtest") as account, patch("lqw.rolling_pipeline.fit_factor_rules") as fit:
            for value in cases:
                with self.subTest(protocol=value):
                    result = run_rolling_research(value, fixture())
                    self.assertEqual(result["status"], "blocked")
                    self.assertEqual(result["attempts"], [])
            account.assert_not_called()
            fit.assert_not_called()

    def test_general_family_preserves_all_singles_pairs_and_exact_ablation(self):
        family = generate_factor_family(family_id="general", weights={"A": ".8"}, factors=[
            {"id": "mom", "kind": "momentum", "lookback": 5},
            {"id": "ma", "kind": "moving_average_gap", "lookback": 20, "threshold": {"train_quantile": ".5"},
             "preprocessing": {"standardize": "train_zscore"}}])
        self.assertEqual(family["candidate_count"], 3)
        self.assertEqual(family["training_mode"], "train_only")
        self.assertEqual(len(family["ablation_edges"]), 4)
        settings = protocol()
        settings.update({key: family[key] for key in ("family_id", "baseline", "candidates", "ablation_edges", "training_mode")})
        result = run_rolling_research(settings, fixture())
        self.assertEqual(result["status"], "completed", result.get("reason"))
        self.assertEqual(result["candidate_family"], ["candidate-1", "candidate-2", "candidate-1-2"])
        self.assertEqual(len(result["descriptive"]["ablation_comparisons"]), 4)
        changed = deepcopy(settings)
        changed["candidates"][-1]["strategy"]["condition"]["all"][0]["threshold"] = "999"
        invalid = run_rolling_research(changed, fixture())
        self.assertEqual(invalid["reason"], "rolling_ablation_contract")
        self.assertEqual(invalid["attempts"], [])


if __name__ == "__main__":
    unittest.main()
