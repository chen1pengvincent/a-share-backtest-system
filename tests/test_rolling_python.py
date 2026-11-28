"""Fixed trusted Python joins research without acquiring a fitting interface."""
from copy import deepcopy

import pytest

from lqw.contracts import ResearchBlocked
from lqw.engine import run_backtest
from lqw.rolling_pipeline import _freeze, run_rolling_research
from lqw.scheduled_models import segments
from lqw.strategies import history_requirement, normalize_python_strategy, strategy_universe
from tests.test_engine import snapshot, spec
from tests.test_factor_training import fitted_protocol
from tests.test_rolling_pipeline import fixture, protocol


SOURCE = '''class FixedStrategy:
    def __init__(self, parameters):
        self.weight = parameters["weight"]
        self.calls = 0
    def on_close(self, context):
        self.calls += 1
        if self.calls == 1:
            return TargetPortfolio({"A": self.weight})
        return TargetPortfolio(rebalance=False)
def create_strategy(parameters):
    return FixedStrategy(parameters)
'''


def python_strategy(**changes):
    return {"kind": "python", "source": SOURCE, "trusted_code_ack": True, "price_basis": "raw",
            "warmup": 1, "history_window": 1, "required_fields": ["close"], "availability": "after_publication",
            "universe": ["A"], "parameters": {"weight": ".8"}, **changes}


def test_static_paths_and_finite_parameter_grid_never_execute_source():
    dangerous = python_strategy(source="raise AssertionError('static path executed source')")
    settings = protocol()
    settings["candidates"] = [{"id": "fixed", "strategy": dangerous, "parameter_grid": {"parameters/weight": [".3", ".8"]}}]
    frozen, variants = _freeze(settings)
    assert [row["strategy"]["parameters"]["weight"] for row in variants] == [".3", ".8"]
    assert frozen["training_mode"] == "fixed_no_fit"
    assert normalize_python_strategy(dangerous, require_window=True)["source"] == dangerous["source"]
    assert strategy_universe(dangerous) == {"A"} and history_requirement(dangerous) == 1
    schedule = {"kind": "scheduled_models", "segments": [{"decision_from": "2016-01-04", "selected_through": "2015-12-31", "strategy": dangerous}]}
    assert segments(schedule)[0]["strategy"]["kind"] == "python"
    assert strategy_universe(schedule) == {"A"} and history_requirement(schedule) == 1


@pytest.mark.parametrize("change", [
    {"trusted_code_ack": False}, {"history_window": None}, {"warmup": 3, "history_window": 2},
    {"required_fields": ["future_profit"]}, {"fit": "unimplemented"}, {"parameters": {"weight": float("nan")}},
])
def test_undeclared_lifecycle_untrusted_or_unbounded_python_is_rejected(change):
    settings = protocol()
    settings["baseline"]["strategy"] = python_strategy(**change)
    with pytest.raises(ResearchBlocked):
        _freeze(settings)


def test_python_grid_cannot_rewrite_source_or_target_universe():
    for grid in ({"source": [SOURCE]}, {"universe": [["A"]]}, {"parameters/weight/nested": [".5"]}):
        settings = protocol()
        settings["candidates"] = [{"id": "fixed", "strategy": python_strategy(), "parameter_grid": grid}]
        with pytest.raises(ResearchBlocked):
            _freeze(settings)


def test_same_python_definition_carries_state_and_uses_its_own_warmup():
    dates = ["2017-12-27", "2017-12-28", "2017-12-29", "2018-01-02", "2018-01-03"]
    data = snapshot({"A": [10] * len(dates)}, days=dates)
    config = python_strategy(warmup=3, history_window=3)
    scheduled = {"kind": "scheduled_models", "segments": [
        {"decision_from": dates[0], "selected_through": dates[0], "strategy": deepcopy(config)},
        {"decision_from": dates[2], "selected_through": dates[2], "strategy": deepcopy(config)}]}
    direct, continuous = run_backtest(spec(strategy=config), data), run_backtest(spec(strategy=scheduled), data)
    for key in ("orders", "fills", "equity_curve", "metrics"):
        assert direct[key] == continuous[key], key
    assert all(not signal["rebalance"] for signal in continuous["signals"][:2])
    assert continuous["orders"][0]["decision_date"] == dates[2]
    assert continuous["signals"][2]["scheduled_model"]["model_changed"] is False
    assert continuous["signals"][2]["scheduled_model"]["instance_action"] == "retained"


def test_changed_python_definition_restarts_memory_with_actual_inherited_account():
    dates = ["2017-12-27", "2017-12-28", "2017-12-29", "2018-01-02", "2018-01-03"]
    source = '''class Rotate:
    def __init__(self, parameters):
        self.security = parameters["security"]
        self.calls = 0
    def on_close(self, context):
        self.calls += 1
        if self.security == "B" and context.date == "2017-12-29":
            assert self.calls == 1
            assert context.positions["A"] == 500
            assert context.cash == Decimal("5000")
            assert len(context.history("B")) == 1
            return TargetPortfolio({})
        if context.positions:
            return TargetPortfolio(rebalance=False)
        return TargetPortfolio({self.security: ".5"})
def create_strategy(parameters):
    return Rotate(parameters)
'''
    first = python_strategy(source=source, parameters={"security": "A"})
    second = python_strategy(source=source, parameters={"security": "B"}, universe=["B"])
    scheduled = {"kind": "scheduled_models", "segments": [
        {"decision_from": dates[0], "selected_through": dates[0], "strategy": first},
        {"decision_from": dates[2], "selected_through": dates[2], "strategy": second}]}
    result = run_backtest(spec(strategy=scheduled), snapshot({"A": [10] * 5, "B": [10] * 5}, days=dates))
    assert result["equity_curve"][2]["positions"] == {"A": 500}
    assert result["equity_curve"][3]["positions"] == {}
    assert result["equity_curve"][4]["positions"] == {"B": 500}
    assert result["signals"][2]["scheduled_model"]["instance_action"] == "created"


def test_python_variants_get_fresh_tuning_test_and_continuous_instances():
    settings = protocol()
    settings["candidates"] = [{"id": "fixed", "strategy": python_strategy(), "parameter_grid": {"parameters/weight": [".3", ".8"]}}]
    result = run_rolling_research(settings, fixture())
    assert result["status"] == "completed", result.get("reason")
    for attempt in result["attempts"]:
        if attempt["candidate_id"] != "fixed":
            continue
        account = attempt["result"]
        assert account["signals"][0]["rebalance"] is True
        assert account["signals"][0]["weights"]
        assert all(signal["rebalance"] is False for signal in account["signals"][1:])
    assert result["python_lifecycle"]["fit_interface"] is False
    assert result["budget"]["completed_fit_runs"] == 0


def test_fixed_python_coexists_with_actual_factor_training_without_receiving_fit():
    settings = fitted_protocol()
    settings["baseline"]["strategy"] = python_strategy()
    result = run_rolling_research(settings, fixture())
    assert result["status"] == "completed", result.get("reason")
    assert result["protocol"]["training_mode"] == "train_only"
    fits = [attempt for attempt in result["attempts"] if attempt.get("attempt_kind") == "factor_fit"]
    assert len(fits) == 2 and all(attempt["candidate_id"] == "momentum" for attempt in fits)
    assert result["python_lifecycle"]["training_code_executed"] is False
    python_tests = [attempt for attempt in result["attempts"] if attempt["candidate_id"] == "hold"]
    assert [attempt["phase"] for attempt in python_tests] == ["test", "continuous_test"]
    assert all(attempt["result"]["signals"][0]["rebalance"] for attempt in python_tests)
