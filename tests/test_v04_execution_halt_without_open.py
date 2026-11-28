"""A known halt has no opening print; it must not interrupt a whole account."""
from types import MethodType, SimpleNamespace

import pytest

from lqw import v04_execution as execution
from lqw.store import Store
from lqw.v04_inputs import Dataset
from lqw.v04_service import opening_market
from test_v04_execution import Clock, E, NEXT, account, buy, draft, lot, opening, sell


@pytest.mark.parametrize("state", [
    {"suspended": True, "opening_blocked": True},
    {"suspended": True},
    {"suspended": False, "opening_blocked": True},
])
def test_known_halt_without_an_opening_price_is_known_no_fill(state):
    row = {"date": E, "open": None, **state}
    assert execution._execution_market({}, row, {}) == ("rejected", "opening_suspended", None)


@pytest.mark.parametrize("row", [
    None, {}, {"open": None, "suspended": False},
    {"open": None, "suspended": None, "opening_blocked": True},
    {"open": None, "suspended": 1, "opening_blocked": True},
    {"open": "10", "suspended": "true", "opening_blocked": True},
])
def test_missing_or_unknown_market_state_cannot_be_reclassified_as_known_halt(row):
    assert execution._execution_market({}, row, {})[0] == "unknown"


@pytest.mark.parametrize("state", [None, -1, "unknown"])
def test_traded_bar_does_not_establish_0930_tradability(state):
    row = opening("A", suspended=False, opening_blocked=state)["A"]
    assert execution._execution_market({}, row, {}) == ("unknown", "opening_suspension_time_unknown", None)


def test_unknown_opening_state_stops_account_execution_without_filling(tmp_path):
    store = Store(tmp_path)
    initial = account(store)
    execution.publish_plan(store, draft(initial, [buy()]), business_event_id="plan")
    result = execution.execute_open(store, "account", E,
        opening("A", suspended=False, opening_blocked=None), business_event_id="unknown-opening")
    assert result["status"] == "partial_unknown" and result["fills"] == []
    assert result["account"]["cash"] == initial["cash"]
    assert result["outcomes"][0]["reason"] == "opening_suspension_time_unknown"


@pytest.mark.parametrize("field", ["corporate_action_pending", "share_unit_changed"])
def test_halt_without_price_does_not_clear_a_pending_corporate_adjustment(field):
    row = {"date": E, "open": None, "suspended": True, "opening_blocked": True, field: True}
    assert execution._execution_market({}, row, {}) == (
        "unknown", "corporate_action_requires_verified_adjustment", None)


def test_historical_opening_projection_preserves_halt_with_no_provider_price():
    row = {"security_id": "A", "date": E, "open": None, "close": None,
           "suspended": True, "opening_blocked": True, "published_at": None,
           "acquired_at": "2026-10-25T10:00:00+08:00", "validated_at": "2026-10-25T11:00:00+08:00",
           "source_ref": "original-daily", "availability_evidence": {
               "kind": "observed_provider_response", "source_ref": "original-daily",
               "available_no_later_than": "2026-10-25T10:00:00+08:00"}}
    dataset = SimpleNamespace(data={}, evidence="latest_series", calendar=[E, NEXT],
                              securities={"A": {}}, day_versions=lambda day: {"A": [row]})
    dataset._visible_fields = MethodType(Dataset._visible_fields, dataset)
    projected = opening_market(dataset, E)["A"]
    assert projected["suspended"] is True and projected["open"] is None
    assert execution._execution_market({}, projected, {}) == ("rejected", "opening_suspended", None)


@pytest.mark.parametrize("side", ["buy", "sell"])
def test_halt_without_price_keeps_cash_and_only_sells_wait_for_resumption(tmp_path, side):
    store = Store(tmp_path)
    initial = account(store, lots=[lot(quantity=1000)] if side == "sell" else [])
    prepared = draft(initial, [buy()] if side == "buy" else [],
                     [sell(quantity=1000)] if side == "sell" else [])
    execution.publish_plan(store, prepared, business_event_id="plan")
    frozen_order = next(iter(execution.get_account(store, "account")["active_plans"].values()))["orders"][0]
    halted = execution.execute_open(store, "account", E,
        opening("A", open=None, suspended=True, opening_blocked=True), business_event_id="halt")
    assert halted["status"] == "completed" and halted["fills"] == []
    assert halted["outcomes"][0]["status"] == "rejected"
    assert halted["outcomes"][0]["reason"] == "opening_suspended"
    assert halted["account"]["cash"] == initial["cash"]
    assert halted["account"]["lots"] == initial["lots"]
    assert len(halted["account"]["pending_sells"]) == (1 if side == "sell" else 0)
    resumed_market = opening("A", date=NEXT)
    resumed = execution.execute_open(store, "account", NEXT, resumed_market, business_event_id="resume")
    if side == "sell":
        assert [(r["order_id"], r["quantity"], r["exit_version"]) for r in resumed["fills"]] == [
            (frozen_order["order_id"], 1000, frozen_order["exit_version"])]
        assert resumed["account"]["lots"] == [] and resumed["account"]["pending_sells"] == {}
        assert resumed["account"]["cash"] == "19984.80"
    else:
        assert resumed["fills"] == [] and resumed["account"]["cash"] == initial["cash"]
    assert execution.execute_open(store, "account", NEXT, resumed_market, business_event_id="resume") == resumed
    assert execution.execute_open(store, "account", NEXT, resumed_market, business_event_id="same-day-again")["fills"] == []


def test_no_price_halt_with_wrong_date_remains_unknown(tmp_path):
    store = Store(tmp_path)
    execution.publish_plan(store, draft(account(store, lots=[lot()]), [], [sell()]), business_event_id="plan")
    result = execution.execute_open(store, "account", E,
        opening("A", date=NEXT, open=None, suspended=True), business_event_id="wrong-date")
    assert result["status"] == "partial_unknown" and result["fills"] == []
    assert result["outcomes"][0]["reason"] == "opening_date_mismatch"


@pytest.mark.parametrize("field", ["known_at", "acquired_at", "validated_at"])
@pytest.mark.parametrize("value", [None, E + "T10:00:00+08:00"])
def test_live_no_price_halt_still_requires_available_evidence(tmp_path, field, value):
    store = Store(tmp_path)
    execution.publish_plan(store, draft(account(store, live=True, lots=[lot()]), [], [sell()]),
                           business_event_id="plan", _runtime=Clock())
    rows = opening("A", open=None, suspended=True, known_at=E + "T09:30:00+08:00",
                   acquired_at=E + "T09:30:00+08:00", validated_at=E + "T09:30:00+08:00")
    rows["A"][field] = value
    result = execution.execute_open(store, "account", E, rows, business_event_id="unavailable-halt",
                                    _runtime=Clock(E + "T09:31:00+08:00"))
    assert result["status"] == "partial_unknown" and result["fills"] == []
    assert result["outcomes"][0]["reason"] == "opening_not_available_at_computation"
