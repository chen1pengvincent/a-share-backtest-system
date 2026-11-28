"""Preregistered objectives, risk closure and post-evaluation adoption semantics."""
from copy import deepcopy
from decimal import Decimal
from unittest.mock import patch

import pytest

from lqw.contracts import ResearchBlocked
from lqw.engine import calculate_metrics
from lqw.research_policy import assess_adoption, normalize_adoption_criteria
from lqw.rolling_pipeline import _freeze, run_rolling_research
from tests.test_rolling_pipeline import fixture, protocol


def shaped_account(settings, data):
    """Independent equity paths: high return/risk versus lower return/steadiness."""
    calendar = [day for day in data["calendar"] if settings["start_date"] <= day <= settings["end_date"]]
    config = settings["strategy"]
    if config["kind"] == "scheduled_models":
        config = config["segments"][0]["strategy"]
    if config.get("lookback") == 5:
        gain, wobble = Decimal(".40"), Decimal(".10")
    elif config.get("lookback") == 20:
        gain, wobble = Decimal(".15"), Decimal(".001")
    else:
        gain, wobble = Decimal(".05"), Decimal(".01")
    initial = Decimal(settings["initial_cash"])
    curve = [{"date": day, "equity": str(initial if not index else
        initial * (1 + gain * Decimal(index) / (len(calendar) - 1) + wobble * (-1 if index % 2 else 1)))}
        for index, day in enumerate(calendar)]
    return {"status": "completed", "accounting_validated": True, "assumptions": {"initial_cash": str(initial)},
            "equity_curve": curve, "metrics": calculate_metrics(curve, initial),
            "signals": [{"date": day, "weights": {"A": ".8"}, "rebalance": True} for day in calendar]}


@pytest.mark.parametrize("metric,winner", [("total_return", "ma/v001"), ("sharpe", "ma/v002"), ("max_drawdown", "ma/v002")])
def test_distinct_registered_objectives_choose_the_independent_expected_variant(metric, winner):
    settings = protocol()
    settings["selection"]["metric"] = metric
    with patch("lqw.rolling_pipeline.run_backtest", side_effect=shaped_account):
        result = run_rolling_research(settings, fixture())
    assert result["status"] == "completed", result.get("reason")
    choice = result["folds"][0]["selection"]["ma"]
    assert choice["selected_variant_id"] == winner
    scores = choice["scores"]
    assert Decimal(scores[0]["total_return"]) > Decimal(scores[1]["total_return"])
    assert choice["objective"]["direction"] == ("minimize" if metric == "max_drawdown" else "maximize")


def test_risk_gate_changes_qualification_without_dropping_any_tuning_variant():
    settings = protocol()
    settings["risk_constraints"] = {"max_drawdown_lte": ".01"}
    with patch("lqw.rolling_pipeline.run_backtest", side_effect=shaped_account):
        result = run_rolling_research(settings, fixture())
    assert result["status"] == "completed", result.get("reason")
    choice = result["folds"][0]["selection"]["ma"]
    assert choice["selected_variant_id"] == "ma/v002"
    assert [row["eligible"] for row in choice["scores"]] == [False, True]
    assert choice["scores"][0]["ineligible_reasons"] == ["max_drawdown_lte"]
    assert len([trial for trial in result["attempts"] if trial["phase"] == "tune"]) == 2


def test_all_ineligible_family_runs_all_tuning_then_stops_before_test_or_holm():
    settings = protocol()
    settings["candidates"].append({"id": "other", "strategy": {"kind": "moving_average", "lookback": 5, "weights": {"A": ".8"}},
                                    "parameter_grid": {"lookback": [5, 20]}})
    settings["risk_constraints"] = {"max_drawdown_lte": "0"}
    with patch("lqw.rolling_pipeline.run_backtest", side_effect=shaped_account), patch("lqw.rolling_pipeline.compare_returns") as statistics:
        result = run_rolling_research(settings, fixture())
    assert result["status"] == "blocked" and result["reason"] == "rolling_no_eligible_variant"
    assert result["candidate_family"] == ["ma", "other"]
    assert [trial["phase"] for trial in result["attempts"]] == ["tune"] * 4
    assert all(trial["status"] == "completed" for trial in result["attempts"])
    assert result["folds"][0]["ineligible_candidates"] == ["ma", "other"]
    statistics.assert_not_called()


@pytest.mark.parametrize("value", [None, float("nan"), float("inf"), True])
def test_unavailable_objective_never_falls_back_or_drops_a_variant(value):
    settings = protocol()
    settings["selection"]["metric"] = "sharpe"

    def missing(settings, data):
        account = shaped_account(settings, data)
        account["metrics"]["sharpe"] = value
        return account

    with patch("lqw.rolling_pipeline.run_backtest", side_effect=missing), patch("lqw.rolling_pipeline.compare_returns") as statistics:
        result = run_rolling_research(settings, fixture())
    assert result["status"] == "blocked"
    # NaN is also rejected by immutable result hashing before it can be scored.
    assert result["reason"] in {"research_metric_unavailable", "rolling_json"}
    assert result["candidate_family"] == ["ma"] and len(result["registered_variants"]) == 2
    statistics.assert_not_called()


def test_adoption_failure_keeps_full_statistical_family_and_is_not_selection():
    settings = protocol()
    settings["candidates"].append({"id": "other", "strategy": {"kind": "moving_average", "lookback": 20, "weights": {"A": ".8"}}, "parameter_grid": {}})
    settings["adoption_criteria"] = {"min_total_return": "100", "max_drawdown_lte": "0"}
    from lqw.research import compare_returns
    with patch("lqw.rolling_pipeline.run_backtest", side_effect=shaped_account), patch("lqw.rolling_pipeline.compare_returns", wraps=compare_returns) as statistics:
        result = run_rolling_research(settings, fixture())
    assert result["status"] == "completed", result.get("reason")
    assert result["folds"][0]["selection"]["ma"]["selected_variant_id"] == "ma/v001"
    assert list(statistics.call_args.args[2]) == ["ma", "other"]
    assert result["statistics"]["family_size"] == 2
    assessment = result["adoption_assessment"]
    assert assessment["account_mode"] == "continuous_capital" and assessment["status"] == "completed"
    assert all(row["status"] == "failed" and row["meets_criteria"] is False for row in assessment["candidates"])
    assert assessment["automatic_adoption"] is False and assessment["significance_used"] is False


@pytest.mark.parametrize("change", [
    {"selection": {"metric": "sharpe", "tie_break": "grid_order", "direction": "minimize"}},
    {"selection": {"metric": "win_rate", "tie_break": "grid_order"}},
    {"risk_constraints": {"unimplemented": "0"}},
    {"risk_constraints": {"max_drawdown_lte": "1.1"}},
    {"adoption_criteria": {"require_significance": True}},
    {"adoption_criteria": {"min_total_return": True}},
    {"adoption_criteria": {"min_total_return": "NaN"}},
])
def test_unknown_or_invalid_policy_fields_fail_before_any_account(change):
    settings = protocol()
    settings.update(change)
    with pytest.raises(ResearchBlocked):
        _freeze(settings)


def test_adoption_exact_increment_and_missing_are_not_false_or_pass():
    def account(terminal):
        curve = [{"date": "2024-01-02", "equity": str(terminal)}]
        return {"status": "completed", "accounting_validated": True, "assumptions": {"initial_cash": "100"},
                "equity_curve": curve, "metrics": calculate_metrics(curve, Decimal(100))}
    left, right = account(130), account(100)
    criteria = normalize_adoption_criteria({"min_incremental_total_return": ".3"})
    result = assess_adoption(criteria, left, right, account_mode="continuous_capital")
    assert result["meets_criteria"] is True and result["checks"][0]["actual"] == "0.3"
    assert assess_adoption(criteria, left, None, account_mode="continuous_capital")["meets_criteria"] is None
    assert assess_adoption({}, left, right, account_mode="continuous_capital")["status"] == "not_registered"


def test_future_test_changes_cannot_choose_another_risk_qualified_variant():
    settings = protocol()
    settings["selection"]["metric"] = "max_drawdown"
    settings["risk_constraints"] = {"max_drawdown_lte": "1"}
    settings["adoption_criteria"] = {"min_total_return": "0"}
    original, changed = fixture(), fixture()
    for row in changed["bars"]:
        if row["date"] >= "2016-01-01":
            row.update(open="77", close="77", high="78", low="76")
    first, second = run_rolling_research(settings, original), run_rolling_research(deepcopy(settings), changed)
    assert first["status"] == second["status"] == "completed"
    assert first["folds"][0]["selection"] == second["folds"][0]["selection"]
    assert first["folds"][0]["selection_sha256"] == second["folds"][0]["selection_sha256"]
