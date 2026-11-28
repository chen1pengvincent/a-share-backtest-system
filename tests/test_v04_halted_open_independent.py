"""Independent regressions for known halts without an opening trade price."""
from copy import deepcopy

import pytest

from lqw import v04_execution as execution
from lqw.store import Store
from test_v04_execution import (
    Clock, E, NEXT, T, account, buy, config, draft, lot, opening, sell,
)


@pytest.mark.parametrize("suspended,opening_blocked", [(True, True), (True, False), (False, True)])
def test_confirmed_halt_does_not_require_a_trade_price(suspended, opening_blocked):
    row = opening("A", open=None, close=None, suspended=suspended,
                  opening_blocked=opening_blocked)["A"]
    before = deepcopy(row)
    assert execution._execution_market({}, row, config()) == ("rejected", "opening_suspended", None)
    assert row == before


@pytest.mark.parametrize("row", [None, {}, {"open": None},
    {"open": None, "suspended": None, "opening_blocked": True},
    {"open": None, "suspended": False, "opening_blocked": False},
    {"open": "10", "suspended": None, "opening_blocked": True},
    {"open": None, "suspended": 1, "opening_blocked": True},
    {"open": "10", "suspended": "true", "opening_blocked": True},
    {"open": None, "suspended": False, "opening_blocked": 1}])
def test_missing_or_nonboolean_status_cannot_become_known_halt(row):
    status, _, calculation = execution._execution_market({}, row, config())
    assert status == "unknown" and calculation is None


@pytest.mark.parametrize("field", ["corporate_action_pending", "share_unit_changed"])
def test_unresolved_corporate_adjustment_precedes_confirmed_halt(field):
    row = opening("A", open=None, suspended=True, opening_blocked=True)["A"]
    row[field] = True
    assert execution._execution_market({}, row, config()) == (
        "unknown", "corporate_action_requires_verified_adjustment", None)


@pytest.mark.parametrize("date", [None, "not-a-date", NEXT])
def test_confirmed_halt_still_requires_the_requested_execution_date(tmp_path, date):
    store = Store(tmp_path)
    execution.publish_plan(store, draft(account(store), [buy()]), business_event_id="plan")
    result = execution.execute_open(store, "account", E,
        opening("A", date=date, open=None, suspended=True, opening_blocked=True),
        business_event_id="wrong-date")
    assert result["status"] == "partial_unknown" and not result["fills"]
    assert result["outcomes"][0]["reason"] == "opening_date_mismatch"


@pytest.mark.parametrize("key", ["known_at", "acquired_at", "validated_at"])
@pytest.mark.parametrize("bad_value", [None, E + "T10:00:00+08:00"])
def test_live_halt_requires_all_three_times_at_computation(tmp_path, key, bad_value):
    store = Store(tmp_path)
    execution.publish_plan(store, draft(account(store, live=True), [buy()]),
                           business_event_id="plan", _runtime=Clock())
    row = opening("A", open=None, suspended=True, opening_blocked=True,
        known_at=E+"T09:00:00+08:00", acquired_at=E+"T09:01:00+08:00",
        validated_at=E+"T09:02:00+08:00")["A"]
    row[key] = bad_value
    result = execution.execute_open(store, "account", E, {"A": row},
        business_event_id="unavailable", _runtime=Clock(E+"T09:30:00+08:00"))
    assert result["status"] == "partial_unknown" and not result["fills"]
    assert result["outcomes"][0]["reason"] == "opening_not_available_at_computation"


def test_live_verified_halt_closes_buy_without_filling_or_fabricating_price(tmp_path):
    store = Store(tmp_path)
    initial = account(store, live=True)
    execution.publish_plan(store, draft(initial, [buy()]), business_event_id="plan", _runtime=Clock())
    rows = opening("A", open=None, suspended=True, opening_blocked=True,
        known_at=E+"T09:00:00+08:00", acquired_at=E+"T09:01:00+08:00",
        validated_at=E+"T09:02:00+08:00")
    result = execution.execute_open(store, "account", E, rows, business_event_id="known-halt",
                                    _runtime=Clock(E+"T09:30:00+08:00"))
    assert result["status"] == "completed" and not result["fills"]
    assert result["outcomes"][0]["status"] == "rejected"
    assert result["account"]["cash"] == initial["cash"]
    assert result["account"]["lots"] == [] and result["account"]["active_plans"] == {}
    assert rows["A"]["open"] is None


def test_halted_sell_keeps_exact_lot_and_fills_once_after_reopening(tmp_path):
    store = Store(tmp_path)
    initial = account(store, lots=[lot(quantity=1000)])
    plan = execution.publish_plan(store, draft(initial, sells=[sell(quantity=1000)]),
                                  business_event_id="frozen-exit")
    order = plan["orders"][0]
    halted = execution.execute_open(store, "account", E,
        opening("A", open=None, close=None, suspended=True, opening_blocked=True),
        business_event_id="halt")
    assert halted["status"] == "completed" and halted["fills"] == []
    assert halted["outcomes"][0]["reason"] == "opening_suspended"
    assert halted["account"]["cash"] == initial["cash"]
    assert halted["account"]["lots"] == initial["lots"]
    pending = halted["account"]["pending_sells"][order["order_id"]]
    assert pending["lot_id"] == order["lot_id"] and pending["quantity"] == 1000
    assert pending["exit_version"] == order["exit_version"] and pending["last_attempt_status"] == "rejected"
    same_day = execution.execute_open(store, "account", E,
        opening("A", open=None, suspended=True), business_event_id="same-day-new-id")
    assert not same_day["fills"] and not same_day["outcomes"]
    settled = execution.execute_open(store, "account", NEXT, opening("A", date=NEXT),
                                     business_event_id="reopen")
    assert len(settled["fills"]) == 1
    filled = settled["fills"][0]
    assert (filled["order_id"], filled["lot_id"], filled["quantity"], filled["exit_version"]) == (
        order["order_id"], order["lot_id"], 1000, order["exit_version"])
    assert settled["account"]["cash"] == "19984.80"
    assert not settled["account"]["lots"] and not settled["account"]["pending_sells"]
    assert execution.execute_open(store, "account", NEXT, opening("A", date=NEXT),
                                  business_event_id="reopen") == settled
    assert execution.replay_account(store, "account")["account"] == settled["account"]
