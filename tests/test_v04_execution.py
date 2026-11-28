"""Independent arithmetic and state-sequence counterexamples for strict B."""
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime
from decimal import Decimal
import multiprocessing
import sqlite3

import pytest

from lqw.contracts import ResearchBlocked
from lqw.store import Store
from lqw import v04_execution as execution

T, E, NEXT = "2026-10-22", "2026-10-23", "2026-10-26"


def config(**updates):
    return {"model": "strict_b", "cash_policy": "shrink_before_publish", "commission_rate": "0.0001",
            "minimum_commission": "5", "slippage_bps": "0", "max_positions": 10,
            "max_buy_securities": 5, "max_single_weight": "1", **updates}


def rule(**updates):
    return {"identity": "test-main-rule", "buy_min": 100, "buy_step": 100, "sell_step": 100,
            "stamp_tax_sell": "0.001", "transfer_fee": "0.00002", "t_plus": 1,
            "price_tick": "0.01", "sell_odd_lot": True, **updates}


def manifest(live=False):
    return {"id": "manual-fixture-v1", "evidence_type": "recorded" if live else "synthetic", "sources": [
        {"id": "fixture-original", "published_at": T + "T16:00:00+08:00", "acquired_at": T + "T20:00:00+08:00", "validated_at": T + "T21:00:00+08:00"}]}


def market(*sids):
    return {sid: {"close": "10", "upper_price": "11", "lower_price": "9", "reference_price": "10",
                  "known_at": T + "T16:00:00+08:00", "acquired_at": T + "T20:00:00+08:00", "validated_at": T + "T21:00:00+08:00",
                  "eligible": True, "rule": rule()} for sid in sids}


def opening(*sids, **updates):
    return {sid: {"date": E, "open": "10", "suspended": False, "limit_up": "11", "limit_down": "9",
                  "rule": rule(), "rule_evidence": {"effective_from": "2026-01-01", "effective_to": "2026-12-31", "known_at": "2025-12-31T10:00:00+08:00", "source_refs": ["fixture-dated-market-rule"]},
                  "sellable_date": NEXT, "adj_factor": "2", "adj_factor_known_at": E + "T16:00:00+08:00", **updates} for sid in sids}


def lot(identity="A-v1", sid="A", quantity=100, version="v1"):
    return {"lot_id": identity, "security_id": sid, "quantity": quantity, "buy_date": "2026-10-20", "sellable_date": "2026-10-21",
            "fill_price": "10", "cost": str(quantity * 10), "strategy_version": version, "exit_version": "exit-" + version,
            "anchors": {"signal_low": "9.8", "signal_close": "10", "signal_adj_factor": "2", "buy_adj_factor": "2"}}


def account(store, *, cash="10000", lots=None, live=False, settings=None, identity="account"):
    return execution.create_account(store, account_id=identity, initial_cash=cash,
        execution_config=settings or config(), strategy_family_id="family", initial_lots=lots,
        mode="live" if live else "historical_replay", evidence="recorded" if live else "synthetic")


def buy(sid="A", weight="0.5"):
    return {"security_id": sid, "target_weight": weight, "reason": "explicit-test-entry", "anchors": {"signal_low": "9.5", "signal_adj_factor": "2", "signal_close": "10"}}


def sell(identity="A-v1", quantity=100):
    return {"lot_id": identity, "quantity": quantity, "reason": "bound-version-exit"}


def draft(state, buys=None, sells=None, prices=None, **updates):
    return execution.freeze_plan(state, signal_date=T, execute_date=E, buys=[] if buys is None else buys,
        sells=[] if sells is None else sells, market_by_sid=market("A", "B") if prices is None else prices,
        strategy_version="v2", exit_version="exit-v2", input_manifest=manifest(state["mode"] == "live"), mode=state["mode"], **updates)


@pytest.mark.parametrize("side,price,expected", [
    ("buy", "20", "20.02"), ("buy", "60", "60.04"), ("buy", "260", "260.20"),
    ("sell", "20", "19.98"), ("sell", "100", "99.92"),
])
def test_nearest_tick_matches_native_half_even_observations(side, price, expected):
    # Five distinct half-tick cases observed in 6,120 retained native fills.
    order = {"side": side, "rule": rule(), "execute_date": E, "quantity": 100,
             "upper_price": "1000", "reserve": "1000000"}
    row = opening("A", open=price, limit_up="1000", limit_down="0.01")["A"]
    status, reason, fill = execution._execution_market(order, row,
        config(slippage_bps="7.5", price_rounding="nearest"))
    assert status == "filled" and reason is None
    assert fill["price"] == Decimal(expected)


class Clock(execution._Runtime):
    def __init__(self, value=T + "T22:59:59+08:00", crash=None):
        self.value = datetime.fromisoformat(value)
        self.crash = crash

    def now(self):
        return self.value

    def fault(self, phase):
        if phase == self.crash:
            raise RuntimeError("injected crash")


def test_independent_decimal_plan_and_fill(tmp_path):
    store = Store(tmp_path)
    prepared = draft(account(store), [buy()])
    order = prepared["orders"][0]
    # 500 shares at a maximum 11: 5500 + minimum commission 5 + transfer .11.
    assert order["quantity"] == 500
    assert order["reserve"] == "5505.11"
    plan = execution.publish_plan(store, prepared, business_event_id="publish")
    assert plan["status"] == "effective"
    result = execution.execute_open(store, "account", E, opening("A"), business_event_id="opening")
    assert result["account"]["cash"] == "4994.90"  # 10000 - 5000 - 5 - .10
    assert result["fills"][0]["quantity"] == 500
    held = result["account"]["lots"][0]
    assert held["fill_price"] == "10.00" and held["buy_date"] == E
    assert held["anchors"]["buy_adj_factor"] == "2"
    assert held["strategy_version"] == "v2" and held["exit_version"] == "exit-v2"
    assert execution.replay_account(store, "account")["account"] == result["account"]


@pytest.mark.parametrize("quantity", [350000, 350001])
def test_exit_target_splits_at_order_limit_and_keeps_all_rejected_shares(tmp_path, quantity):
    store = Store(tmp_path)
    state = account(store, lots=[lot(quantity=quantity)])
    prices = market("A")
    prices["A"]["rule"] = rule(max_order_quantity=300000)
    prepared = draft(state, sells=[sell(quantity=quantity)], prices=prices)
    assert [order["quantity"] for order in prepared["orders"]] == [300000, quantity - 300000]
    execution.publish_plan(store, prepared, business_event_id="split-exit")
    halted = opening("A", suspended=True, open=None, rule=rule(max_order_quantity=300000))
    rejected = execution.execute_open(store, "account", E, halted, business_event_id="halt")
    assert sum(order["quantity"] for order in rejected["account"]["pending_sells"].values()) == quantity
    resumed = opening("A", date=NEXT, rule=rule(max_order_quantity=300000))
    result = execution.execute_open(store, "account", NEXT, resumed, business_event_id="resume")
    assert sum(fill["quantity"] for fill in result["fills"]) == quantity
    assert len(result["fills"]) == 2
    assert not result["account"]["lots"] and not result["account"]["pending_sells"]
    expected_fees = sum(sum(Decimal(value) for value in fill["fees"].values()) for fill in result["fills"])
    assert Decimal(result["account"]["cash"]) == Decimal("10000") + quantity * 10 - expected_fees
    assert execution.replay_account(store, "account")["account"] == result["account"]


def test_pending_exit_repartitions_when_later_verified_maximum_shrinks(tmp_path):
    store = Store(tmp_path)
    state = account(store, lots=[lot(quantity=350000)])
    prices = market("A")
    prices["A"]["rule"] = rule(max_order_quantity=1000000)
    execution.publish_plan(store, draft(state, sells=[sell(quantity=350000)], prices=prices), business_event_id="large-exit")
    rejected = execution.execute_open(store, "account", E,
        opening("A", suspended=True, rule=rule(max_order_quantity=1000000)), business_event_id="halt")
    assert len(rejected["account"]["pending_sells"]) == 1
    resumed = opening("A", date=NEXT, rule=rule(max_order_quantity=300000))
    result = execution.execute_open(store, "account", NEXT, resumed, business_event_id="resumed")
    assert [fill["quantity"] for fill in result["fills"]] == [300000, 50000]
    assert len(result["order_splits"]) == 1
    assert not result["account"]["lots"] and not result["account"]["pending_sells"]
    assert execution.execute_open(store, "account", NEXT, resumed, business_event_id="resumed") == result
    assert execution.replay_account(store, "account")["account"] == result["account"]


def test_star_partial_exit_does_not_leave_a_subminimum_child():
    actual = execution._rule(rule(buy_min=200, buy_step=1, sell_step=1, sell_min=200, max_order_quantity=300000))
    assert actual.split_sell(300001, 400000) == [299801, 200]


@pytest.mark.parametrize("cash_policy,quantity", [("shrink_before_publish", 900), ("skip", 0)])
def test_explicit_cash_policy_and_frozen_quantity(tmp_path, cash_policy, quantity):
    store = Store(tmp_path)
    prepared = draft(account(store, settings=config(cash_policy=cash_policy)), [buy(weight="1")])
    assert sum(order["quantity"] for order in prepared["orders"]) == quantity
    if quantity:
        assert prepared["orders"][0]["desired_quantity"] == 1000
        assert prepared["orders"][0]["reserve"] == "9905.20"
    else:
        assert prepared["excluded"][0]["reason"] == "frozen_cash_insufficient"


def test_missing_policy_is_not_a_user_confirmed_default(tmp_path):
    missing = config(); del missing["cash_policy"]
    with pytest.raises(ResearchBlocked, match="隐含默认"):
        account(Store(tmp_path), settings=missing)


def test_republish_uses_server_account_not_forged_cash(tmp_path):
    store = Store(tmp_path)
    state = account(store)
    state["cash"] = "20000"
    prepared = draft(state, [buy(weight="1")])
    assert prepared["orders"][0]["quantity"] == 1800
    actual = execution.publish_plan(store, prepared, business_event_id="forged-cash")
    assert actual["orders"][0]["quantity"] == 900
    assert actual["baseline"]["cash"] == "10000.00"


def test_independent_plans_share_cash_and_same_baseline(tmp_path):
    store = Store(tmp_path)
    initial = account(store)
    first = execution.publish_plan(store, draft(initial, [buy("A", "0.6")]), business_event_id="one")
    second = execution.publish_plan(store, draft(initial, [buy("B", "0.6")]), business_event_id="two")
    assert [first["orders"][0]["quantity"], second["orders"][0]["quantity"]] == [600, 300]
    assert Decimal(first["reserved_cash"]) + Decimal(second["reserved_cash"]) == Decimal("9910.20")
    assert {k: v for k, v in first["baseline"].items() if k != "marks"} == {k: v for k, v in second["baseline"].items() if k != "marks"}
    assert first["baseline"]["marks"] == {"A": "10"}
    assert second["baseline"]["marks"] == {"A": "10", "B": "10"}


def _parallel_publish(root, prepared, event_id, ready, start, queue):
    try:
        store = Store(root)
        ready.put(event_id); start.wait(15)
        result = execution.publish_plan(store, prepared, business_event_id=event_id)
        queue.put({"reserve": result["reserved_cash"], "quantities": [o["quantity"] for o in result["orders"]]})
    except BaseException as exc:
        queue.put({"error": type(exc).__name__ + ":" + str(exc)})


def test_real_two_process_reservation_serialization(tmp_path):
    store = Store(tmp_path)
    initial = account(store)
    ctx = multiprocessing.get_context("spawn")
    ready, queue, start = ctx.Queue(), ctx.Queue(), ctx.Event()
    workers = [ctx.Process(target=_parallel_publish, args=(str(tmp_path), draft(initial, [buy(sid, "0.6")]), sid, ready, start, queue)) for sid in ("A", "B")]
    for process in workers:
        process.start()
    for _ in workers:
        ready.get(timeout=15)
    start.set()
    results = [queue.get(timeout=20) for _ in workers]
    for process in workers:
        process.join(20)
        if process.is_alive():
            process.kill(); process.join()
        assert process.exitcode == 0
    assert all("error" not in row for row in results), results
    assert sorted(row["quantities"][0] for row in results) == [300, 600]
    assert sum(Decimal(row["reserve"]) for row in results) == Decimal("9910.20")


def test_idempotency_across_task_retry_and_conflicting_payload(tmp_path):
    store = Store(tmp_path)
    state = account(store)
    prepared = draft(state, [buy()])
    one = execution.publish_plan(store, prepared, business_event_id="stable-business-id")
    two = execution.publish_plan(Store(tmp_path), prepared, business_event_id="stable-business-id")
    assert one["plan_id"] == two["plan_id"]
    assert len(store.documents("v04_plan")) == 1
    with pytest.raises(ResearchBlocked) as error:
        execution.publish_plan(store, draft(state, [buy(weight="0.6")]), business_event_id="stable-business-id")
    assert error.value.code == "v04_idempotency_conflict"


def test_maximum_positions_ignores_planned_sales_but_allows_counted_additions(tmp_path):
    store = Store(tmp_path)
    holdings = [lot(str(i), sid=str(i), quantity=100) for i in range(10)]
    state = account(store, lots=holdings, settings=config(max_single_weight="0.1"))
    prepared = draft(state, [buy("new", "0.1"), buy("0", "0.1")], [sell("1")], market(*[str(i) for i in range(10)], "new"))
    assert next(row for row in prepared["excluded"] if row["security_id"] == "new")["reason"] == "position_slots_full"
    assert [(row["side"], row["security_id"], row["quantity"]) for row in prepared["orders"]] == [("sell", "1", 100), ("buy", "0", 100)]


def test_additions_count_daily_buy_stock_limit_and_aggregate_weight(tmp_path):
    store = Store(tmp_path)
    state = account(store, lots=[lot()], settings=config(max_buy_securities=1, max_single_weight="0.3"))
    plan = execution.publish_plan(store, draft(state, [buy("A", "0.2")]), business_event_id="one")
    state = execution.get_account(store, "account")
    blocked = draft(state, [buy("B", "0.2"), buy("A", "0.4")])
    assert not blocked["orders"]
    assert {row["reason"] for row in blocked["excluded"]} == {"buy_security_limit", "single_security_weight_limit"}
    addition = execution.publish_plan(store, draft(state, [buy("A", "0.3")]), business_event_id="two")
    assert plan["orders"][0]["quantity"] + addition["orders"][0]["quantity"] + 100 == 300


def test_same_stock_exit_priority_across_independent_submissions(tmp_path):
    store = Store(tmp_path)
    state = account(store, lots=[lot()])
    first = execution.publish_plan(store, draft(state, [buy("A", "0.2")]), business_event_id="buy")
    second = execution.publish_plan(store, draft(state, [], [sell()]), business_event_id="sell")
    assert second["cancel_buy_order_ids"] == [first["orders"][0]["order_id"]]
    result = execution.execute_open(store, "account", E, opening("A"), business_event_id="open")
    assert [fill["side"] for fill in result["fills"]] == ["sell"]
    assert not result["account"]["lots"]


def test_five_frozen_buys_failure_does_not_promote_sixth(tmp_path):
    store = Store(tmp_path)
    state = account(store, cash="100000", settings=config(max_single_weight="0.1"))
    prepared = draft(state, [buy(str(i), "0.1") for i in range(6)], prices=market(*map(str, range(6))))
    plan = execution.publish_plan(store, prepared, business_event_id="five")
    assert len(plan["orders"]) == 5 and plan["excluded"][0]["security_id"] == "5"
    rows = opening(*map(str, range(6))); rows["0"]["suspended"] = True
    result = execution.execute_open(store, "account", E, rows, business_event_id="open")
    assert len(result["fills"]) == 4
    assert {row["security_id"] for row in result["fills"]} == {"1", "2", "3", "4"}


def test_future_open_does_not_change_fixed_plan_and_price_conditions_apply(tmp_path):
    store = Store(tmp_path)
    rows = market("A"); rows["A"].update(buy_open_min="9.31", buy_open_max="10.35")
    state = account(store)
    prepared = draft(state, [buy()], prices=rows)
    before = deepcopy(prepared)
    execution.publish_plan(store, prepared, business_event_id="plan")
    result = execution.execute_open(store, "account", E, opening("A", open="10.36"), business_event_id="open")
    assert prepared == before
    assert not result["fills"] and result["outcomes"][0]["reason"] == "above_frozen_open_max"
    assert result["account"]["cash"] == "10000.00"


def test_gap_never_resizes_or_uses_sale_proceeds(tmp_path):
    store = Store(tmp_path)
    state = account(store, cash="1000", lots=[lot(quantity=1000)])
    prepared = draft(state, [buy("B", "0.5")], [sell(quantity=1000)])
    assert not [order for order in prepared["orders"] if order["side"] == "buy"]
    execution.publish_plan(store, prepared, business_event_id="plan")
    result = execution.execute_open(store, "account", E, opening("A", "B"), business_event_id="open")
    assert [row["side"] for row in result["fills"]] == ["sell"]
    assert result["account"]["cash"] == "10984.80"


@pytest.mark.parametrize("at,valid", [("22:59:59", True), ("23:00:00", True), ("23:00:00.000001", False)])
def test_live_exact_publication_boundary_for_buys_and_sells(tmp_path, at, valid):
    store = Store(tmp_path)
    state = account(store, live=True, lots=[lot()])
    prepared = draft(state, [buy("B", "0.5")], [sell()])
    clock = Clock(T + "T" + at + "+08:00")
    if valid:
        result = execution.publish_plan(store, prepared, business_event_id="boundary", _runtime=clock)
        assert result["status"] == "effective"
        assert result["commit_proof"]["submitted_at_upper_bound"] == clock.value.isoformat()
    else:
        with pytest.raises(ResearchBlocked) as error:
            execution.publish_plan(store, prepared, business_event_id="boundary", _runtime=clock)
        assert error.value.code == "v04_publication_late"
        assert not store.documents("v04_plan")


def test_sqlite_commit_delay_past_deadline_cannot_publish(tmp_path, monkeypatch):
    store = Store(tmp_path)
    prepared = draft(account(store, live=True), [buy()])
    clock = Clock()
    original = sqlite3.connect
    class DelayedCommit(sqlite3.Connection):
        staged = False
        def execute(self, sql, parameters=()):
            if sql.startswith("INSERT INTO documents") and len(parameters) > 1 and parameters[1] == "v04_plan":
                self.staged = True
            return super().execute(sql, parameters)
        def __exit__(self, *args):
            if self.staged:
                clock.value = datetime.fromisoformat(T + "T23:00:00.000001+08:00")
            return super().__exit__(*args)
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: original(*a, factory=DelayedCommit, **kw))
    result = execution.publish_plan(store, prepared, business_event_id="cross-commit", _runtime=clock)
    assert result["status"] == "expired_unproved"
    assert not execution.get_account(store, "account")["active_plans"]


def test_waiting_for_publication_lock_rechecks_wall_clock(tmp_path, monkeypatch):
    store = Store(tmp_path)
    prepared = draft(account(store, live=True), [buy()])
    clock = Clock()
    original = store.freeze
    @contextmanager
    def delayed_lock():
        with original():
            clock.value = datetime.fromisoformat(T + "T23:00:01+08:00")
            yield
    monkeypatch.setattr(store, "freeze", delayed_lock)
    with pytest.raises(ResearchBlocked) as error:
        execution.publish_plan(store, prepared, business_event_id="lock-delay", _runtime=clock)
    assert error.value.code == "v04_publication_late"


@pytest.mark.parametrize("phase,plans", [("before_plan_commit", 0), ("after_plan_commit", 1), ("before_proof_commit", 1)])
def test_crash_boundary_and_recovery_do_not_backfill_submission(tmp_path, phase, plans):
    store = Store(tmp_path)
    prepared = draft(account(store, live=True), [buy()])
    with pytest.raises(RuntimeError, match="injected"):
        execution.publish_plan(store, prepared, business_event_id="crash", _runtime=Clock(crash=phase))
    assert len(store.documents("v04_plan")) == plans
    if plans:
        assert next(iter(execution.get_account(store, "account")["active_plans"].values()))["status"] == "waiting_commit_proof"
        recovered = execution.recover_publications(Store(tmp_path), "account", _runtime=Clock(T + "T23:00:01+08:00"))
        assert recovered[0]["status"] == "expired_unproved"
        retry = execution.publish_plan(store, prepared, business_event_id="crash", _runtime=Clock())
        assert retry["status"] == "expired_unproved"


def test_recovery_before_deadline_uses_recovery_as_conservative_upper_bound(tmp_path):
    store = Store(tmp_path)
    prepared = draft(account(store, live=True), [buy()])
    with pytest.raises(RuntimeError):
        execution.publish_plan(store, prepared, business_event_id="crash", _runtime=Clock(crash="after_plan_commit"))
    result = execution.recover_publications(store, "account", _runtime=Clock(T + "T23:00:00+08:00"))
    assert result[0]["status"] == "effective"
    assert result[0]["commit_proof"]["submitted_at_upper_bound"] == T + "T23:00:00+08:00"


def test_failed_new_sell_publication_does_not_cancel_old_valid_buy(tmp_path):
    store = Store(tmp_path)
    state = account(store, live=True, lots=[lot()])
    first = execution.publish_plan(store, draft(state, [buy("A", "0.2")]), business_event_id="buy", _runtime=Clock())
    clock = Clock()
    def expire_after_commit(phase):
        if phase == "after_plan_commit":
            clock.value = datetime.fromisoformat(T + "T23:00:01+08:00")
    clock.fault = expire_after_commit
    later = execution.publish_plan(store, draft(execution.get_account(store, "account"), [], [sell()]), business_event_id="late-sell", _runtime=clock)
    assert later["status"] == "expired_unproved"
    assert execution.get_account(store, "account")["active_plans"][first["plan_id"]]["orders"][0]["status"] == "pending"


def test_clock_rollback_fails_closed(tmp_path):
    store = Store(tmp_path)
    prepared = draft(account(store, live=True), [buy()])
    clock = Clock()
    def rollback(phase):
        if phase == "after_plan_commit":
            clock.value = datetime.fromisoformat(T + "T22:59:58+08:00")
    clock.fault = rollback
    result = execution.publish_plan(store, prepared, business_event_id="rollback", _runtime=clock)
    assert result["status"] == "clock_unverified"


def test_historical_business_time_does_not_depend_on_current_clock(tmp_path):
    one, two = Store(tmp_path / "day"), Store(tmp_path / "night")
    plans = []
    for store, hour in ((one, "12:00:00"), (two, "23:59:59")):
        prepared = draft(account(store), [buy()])
        plans.append(execution.publish_plan(store, prepared, business_event_id="same", _runtime=Clock("2030-01-01T" + hour + "+08:00")))
    # Calculation timestamps and plan ids differ; the frozen trading decision does not.
    columns = ("quantity", "reserve", "security_id", "upper_price", "target_equity")
    assert [{k: p["orders"][0][k] for k in columns} for p in plans][0] == [{k: p["orders"][0][k] for k in columns} for p in plans][1]
    assert all(p["commit_proof"]["submission_kind"] == "historical_replay" for p in plans)


def test_live_manifest_freezes_publication_acquisition_and_validation(tmp_path):
    state = account(Store(tmp_path), live=True)
    for key in ("published_at", "acquired_at", "validated_at"):
        info = manifest(True); info["sources"][0][key] = T + "T21:30:00.000001+08:00"
        with pytest.raises(ResearchBlocked):
            execution.freeze_plan(state, signal_date=T, execute_date=E, buys=[buy()], sells=[], market_by_sid=market("A"),
                strategy_version="v2", exit_version="exit-v2", input_manifest=info, mode="live")


def test_mode_and_family_cannot_be_changed_by_a_plan(tmp_path):
    store = Store(tmp_path)
    state = account(store)
    with pytest.raises(ResearchBlocked):
        execution.freeze_plan(state, signal_date=T, execute_date=E, buys=[], sells=[], market_by_sid={},
            strategy_version="v2", exit_version="exit-v2", input_manifest=manifest(), mode="live")
    with pytest.raises(ResearchBlocked):
        draft(state, strategy_family_id="other-family")


def test_missing_factor_is_not_replaced_with_one(tmp_path):
    store = Store(tmp_path)
    execution.publish_plan(store, draft(account(store), [buy()]), business_event_id="plan")
    rows = opening("A"); del rows["A"]["adj_factor"]
    result = execution.execute_open(store, "account", E, rows, business_event_id="open")
    assert result["account"]["lots"][0]["anchors"]["buy_adj_factor"] is None


def test_missing_opening_data_remain_unknown_and_retry_without_double_fills(tmp_path):
    store = Store(tmp_path)
    execution.publish_plan(store, draft(account(store), [buy("A", "0.4"), buy("B", "0.4")]), business_event_id="plan")
    first = execution.execute_open(store, "account", E, opening("A"), business_event_id="partial")
    assert first["status"] == "partial_unknown" and len(first["fills"]) == 1
    second = execution.execute_open(store, "account", E, opening("A", "B"), business_event_id="completion")
    assert [fill["security_id"] for fill in second["fills"]] == ["B"]
    repeat = execution.execute_open(store, "account", E, opening("A", "B"), business_event_id="completion")
    assert repeat == second
    assert first["fills"][0]["fill_id"] != second["fills"][0]["fill_id"]
    assert all(row["fill_id"].startswith("v04-fill-") for row in first["fills"] + second["fills"])
    assert len(execution.get_account(store, "account")["lots"]) == 2


def test_pending_sell_remains_bound_and_duplicate_lot_exit_is_deduplicated(tmp_path):
    store = Store(tmp_path)
    state = account(store, lots=[lot(quantity=1000), lot("A-v2", quantity=500, version="v2")])
    execution.publish_plan(store, draft(state, [], [sell(quantity=1000)]), business_event_id="old-exit")
    rejected = execution.execute_open(store, "account", E, opening("A", suspended=True), business_event_id="halt")
    assert len(rejected["account"]["pending_sells"]) == 1
    state = rejected["account"]
    rows = market("A")
    for row in rows.values():
        row["known_at"] = E + "T16:00:00+08:00"
    newer = execution.freeze_plan(state, signal_date=E, execute_date=NEXT, buys=[], sells=[sell(quantity=1000), sell("A-v2", 500)], market_by_sid=rows,
        strategy_version="v3", exit_version="exit-v3", input_manifest=manifest(), mode="historical_replay")
    assert [(o["lot_id"], o["quantity"], o["exit_version"]) for o in newer["orders"]] == [("A-v2", 500, "exit-v2")]
    execution.publish_plan(store, newer, business_event_id="new-exit")
    prices = opening("A", date=NEXT)
    result = execution.execute_open(store, "account", NEXT, prices, business_event_id="both-exits")
    assert sorted((row["lot_id"], row["quantity"], row["exit_version"]) for row in result["fills"]) == [("A-v1", 1000, "exit-v1"), ("A-v2", 500, "exit-v2")]
    assert not result["account"]["lots"] and not result["account"]["pending_sells"]


def test_correction_cancels_only_affected_pending_instruction(tmp_path):
    store = Store(tmp_path)
    state = account(store, lots=[lot(), lot("B-v1", "B")])
    plan = execution.publish_plan(store, draft(state, [], [sell(), sell("B-v1")]), business_event_id="exits")
    execution.execute_open(store, "account", E, opening("A", "B", suspended=True), business_event_id="halt")
    execution.invalidate_orders(store, "account", [plan["orders"][0]["order_id"]], business_event_id="fix", reason="verified source error", evidence={"source": "correction-original"})
    result = execution.execute_open(store, "account", NEXT, opening("A", "B", date=NEXT), business_event_id="retry")
    assert [fill["security_id"] for fill in result["fills"]] == ["B"]
    assert [held["security_id"] for held in result["account"]["lots"]] == ["A"]


def test_execution_crash_rolls_back_cash_lots_and_receipt(tmp_path):
    store = Store(tmp_path)
    execution.publish_plan(store, draft(account(store), [buy()]), business_event_id="plan")
    before = execution.get_account(store, "account")
    with pytest.raises(RuntimeError):
        execution.execute_open(store, "account", E, opening("A"), business_event_id="open", _runtime=Clock(crash="before_execution_commit"))
    assert execution.get_account(store, "account") == before
    result = execution.execute_open(store, "account", E, opening("A"), business_event_id="open")
    assert len(result["fills"]) == 1


def test_dividend_is_idempotent_across_business_ids_and_does_not_expand_reserve(tmp_path):
    store = Store(tmp_path)
    state = account(store)
    plan = execution.publish_plan(store, draft(state, [buy(weight="1")]), business_event_id="plan")
    event = {"kind": "cash_dividend", "cash_received": True, "payment_source": "received-cash-record", "event_id": "dividend-1", "date": E, "security_id": "OLD", "source_refs": ["original-dividend"],
             "entitlement_source": "registered-10000-shares", "entitlement_quantity": 10000, "cash_per_share": "1"}
    first = execution.record_account_event(store, "account", event, business_event_id="pay")
    second = execution.record_account_event(store, "account", event, business_event_id="different-task")
    assert first["account"]["cash"] == second["account"]["cash"] == "20000.00"
    assert execution.get_account(store, "account")["active_plans"][plan["plan_id"]]["orders"][0]["quantity"] == 900


def test_corporate_split_preserves_versions_and_refuses_unresolved_plans(tmp_path):
    store = Store(tmp_path)
    state = account(store, lots=[lot()])
    event = {"kind": "split", "event_id": "split-1", "date": E, "security_id": "A", "source_refs": ["split-original"],
             "ratio": "2", "sellable_date": NEXT, "lot_ids": ["A-v1"]}
    result = execution.record_account_event(store, "account", event, business_event_id="split")
    held = result["account"]["lots"][0]
    assert held["quantity"] == 200 and held["cost"] == "1000" and held["exit_version"] == "exit-v1"
    assert held["sellable_date"] == NEXT
    # A second account with an outstanding order cannot guess mechanical changes.
    second = Store(tmp_path / "second")
    base = account(second, lots=[lot()])
    execution.publish_plan(second, draft(base, [], [sell()]), business_event_id="exit")
    with pytest.raises(ResearchBlocked) as error:
        execution.record_account_event(second, "account", event, business_event_id="split")
    assert error.value.code == "v04_corporate_pending_order"


def test_split_then_partial_exits_release_current_batch_cost_exactly(tmp_path):
    store = Store(tmp_path); account(store, lots=[lot(quantity=300)])
    adjusted = execution.record_account_event(store, "account", {"kind": "split", "event_id": "split-cost",
        "date": T, "security_id": "A", "source_refs": ["split-original"], "ratio": "2", "sellable_date": T,
        "lot_ids": ["A-v1"]}, business_event_id="split")
    execution.publish_plan(store, draft(adjusted["account"], [], [sell(quantity=100)]), business_event_id="exit-one")
    first = execution.execute_open(store, "account", E, opening("A"), business_event_id="open-one")
    fill = first["fills"][0]
    assert fill["cost_basis_released"] == "500.00" and fill["realized_price_pnl"] == "493.98"
    assert fill["buy_date"] == "2026-10-20"
    assert first["account"]["lots"][0]["cost"] == "2500.00" and first["account"]["lots"][0]["quantity"] == 500
    prepared = execution.freeze_plan(first["account"], signal_date=E, execute_date=NEXT, buys=[], sells=[sell(quantity=500)],
        market_by_sid=market("A"), strategy_version="v2", exit_version="exit-v2", input_manifest=manifest())
    execution.publish_plan(store, prepared, business_event_id="exit-rest")
    last = execution.execute_open(store, "account", NEXT, opening("A", date=NEXT), business_event_id="open-rest")
    assert last["fills"][0]["cost_basis_released"] == "2500.00" and last["fills"][0]["realized_price_pnl"] == "2489.90"
    assert last["account"]["lots"] == []
    with store.connect() as db:
        assert execution.validate_execution_documents(db)["status"] == "verified"


def test_pending_sell_crossing_20230828_tax_change_uses_dated_market_rule_and_original_commission(tmp_path):
    store = Store(tmp_path)
    held = lot(); held.update(buy_date="2023-08-22", sellable_date="2023-08-23")
    initial = account(store, lots=[held])
    prices = market("A"); prices["A"].update(known_at="2023-08-24T16:00:00+08:00", acquired_at="2023-08-24T16:00:01+08:00", validated_at="2023-08-24T16:00:02+08:00")
    original = execution.freeze_plan(initial, signal_date="2023-08-24", execute_date="2023-08-25", buys=[], sells=[sell()],
        market_by_sid=prices, strategy_version="v2", exit_version="exit-v2", input_manifest={"id": "tax-cut-fixture", "evidence_type": "synthetic", "sources": []})
    execution.publish_plan(store, original, business_event_id="exit")
    execution.execute_open(store, "account", "2023-08-25", opening("A", date="2023-08-25", suspended=True), business_event_id="halt")
    execution.configure_account(store, "account", config(minimum_commission="50"), business_event_id="new-commission", effective_date="2023-08-25")
    evidence = {"effective_from": "2023-08-28", "effective_to": None, "known_at": "2023-08-27T23:59:59.999999+08:00",
        "known_at_basis": "conservative_end_of_documented_publication_day_for_synthetic_test",
        "source_refs": ["evidence/real-pilot-20261011/public-sources/stamp-tax-2023.html"]}
    changed = rule(identity="stamp-tax-2023-reduction", stamp_tax_sell="0.0005")
    result = execution.execute_open(store, "account", "2023-08-28", opening("A", date="2023-08-28", rule=changed, rule_evidence=evidence), business_event_id="resume")
    fill = result["fills"][0]
    assert fill["fees"] == {"commission": "5.00", "transfer_fee": "0.02", "stamp_tax": "0.50"}
    assert fill["execution_rule"]["stamp_tax_sell"] == "0.0005" and fill["rule_evidence"] == evidence
    assert fill["cost_basis_released"] == "1000.00" and fill["realized_price_pnl"] == "-5.52"
    assert result["account"]["cash"] == "10994.48"
    with store.connect() as db:
        assert execution.validate_execution_documents(db)["status"] == "verified"


@pytest.mark.parametrize("corruption,reason", [
    ("missing", "execution_rule_change_evidence_missing"),
    ("future_effective", "execution_rule_not_verified_for_date"),
    ("late_publication", "execution_rule_not_verified_for_date"),
    ("quantity", "execution_quantity_or_trading_unit_changed_requires_adjustment"),
])
def test_market_rule_change_requires_dated_evidence_and_never_rewrites_frozen_quantity(tmp_path, corruption, reason):
    store = Store(tmp_path); initial = account(store, lots=[lot()])
    execution.publish_plan(store, draft(initial, [], [sell()]), business_event_id="exit")
    changed = rule(identity="new-rule", stamp_tax_sell="0.0005")
    evidence = {"effective_from": E, "effective_to": None, "known_at": T + "T22:00:00+08:00", "source_refs": ["dated-original"]}
    if corruption == "missing":
        evidence = None
    elif corruption == "future_effective":
        evidence["effective_from"] = NEXT
    elif corruption == "late_publication":
        evidence["known_at"] = E + "T09:30:00.000001+08:00"
    else:
        changed["sell_step"] = 200
    result = execution.execute_open(store, "account", E, opening("A", rule=changed, rule_evidence=evidence), business_event_id="attempt")
    assert result["status"] == "partial_unknown" and result["fills"] == []
    assert result["outcomes"][0]["reason"] == reason
    assert next(iter(result["account"]["pending_sells"].values()))["quantity"] == 100


def test_restore_from_documents_without_meta_index_and_detect_broken_history(tmp_path):
    store = Store(tmp_path / "original")
    execution.publish_plan(store, draft(account(store), [buy()]), business_event_id="plan")
    result = execution.execute_open(store, "account", E, opening("A"), business_event_id="open")
    target = Store(tmp_path / "restored")
    with store.connect() as source, target.connect() as destination:
        destination.executemany("INSERT INTO documents VALUES(?,?,?,?,?)", source.execute("SELECT * FROM documents").fetchall())
    assert execution.get_account(target, "account") == result["account"]
    assert execution.replay_account(target, "account")["account"] == result["account"]
    with target.connect() as db:
        ids = [row[0] for row in db.execute("SELECT id FROM documents WHERE kind='v04_account_event' ORDER BY id")]
        db.execute("DELETE FROM documents WHERE id=?", (ids[1],))
    with pytest.raises(ResearchBlocked) as error:
        execution.replay_account(target, "account")
    assert error.value.code == "v04_event_chain"


def test_live_publication_cannot_precede_frozen_input_time(tmp_path):
    store = Store(tmp_path)
    prepared = draft(account(store, live=True), [buy()])
    for now in ("2026-10-21T12:00:00+08:00", T + "T21:29:59.999999+08:00"):
        with pytest.raises(ResearchBlocked) as error:
            execution.publish_plan(store, prepared, business_event_id=now, _runtime=Clock(now))
        assert error.value.code == "v04_publication_early"
    assert execution.publish_plan(store, prepared, business_event_id="valid", _runtime=Clock(T + "T21:30:00+08:00"))["status"] == "effective"


def test_future_execution_dates_cannot_reserve_same_cash_twice(tmp_path):
    store = Store(tmp_path)
    execution.publish_plan(store, draft(account(store), [buy(weight="1")]), business_event_id="first")
    state = execution.get_account(store, "account")
    with pytest.raises(ResearchBlocked) as error:
        execution.freeze_plan(state, signal_date=E, execute_date=NEXT, buys=[buy("B", "1")], sells=[],
            market_by_sid=market("B"), strategy_version="v2", exit_version="exit-v2", input_manifest=manifest())
    assert error.value.code == "v04_outstanding_execution_date"


def test_unknown_exit_proposal_does_not_cancel_prior_valid_buy(tmp_path):
    store = Store(tmp_path)
    state = account(store, lots=[lot()])
    first = execution.publish_plan(store, draft(state, [buy()]), business_event_id="buy")
    rows = market("A"); rows["A"].pop("rule")
    second = execution.publish_plan(store, draft(state, [buy()], [sell()], prices=rows), business_event_id="unresolved-exit")
    assert second["cancel_buy_order_ids"] == []
    assert second["orders"] == []
    assert second["excluded"][0]["status"] == "unknown"
    active = execution.get_account(store, "account")["active_plans"][first["plan_id"]]
    assert active["orders"][0]["status"] == "pending"


def test_same_frozen_security_price_cannot_change_between_publications(tmp_path):
    store = Store(tmp_path)
    state = account(store)
    execution.publish_plan(store, draft(state, [buy(weight="0.4")]), business_event_id="first")
    rows = market("A"); rows["A"]["close"] = "5"
    with pytest.raises(ResearchBlocked) as error:
        execution.publish_plan(store, draft(state, [buy(weight="1")], prices=rows), business_event_id="changed")
    assert error.value.code == "v04_baseline_price_conflict"
    snapshot = execution.get_account(store, "account")
    execution.freeze_plan(snapshot, signal_date=T, execute_date=E, buys=[buy("B", "0.4")], sells=[],
        market_by_sid=market("B"), strategy_version="v2", exit_version="exit-v2", input_manifest=manifest())
    assert snapshot["frozen_days"][E]["marks"] == {"A": "10"}


def test_future_cash_or_holdings_cannot_enter_past_frozen_baseline(tmp_path):
    store = Store(tmp_path)
    state = account(store)
    event = {"kind": "cash_dividend", "cash_received": True, "payment_source": "received-cash-record", "event_id": "future-dividend", "date": E, "security_id": "A", "source_refs": ["source"],
             "entitlement_source": "register", "entitlement_quantity": 100, "cash_per_share": "1"}
    execution.record_account_event(store, "account", event, business_event_id="pay")
    with pytest.raises(ResearchBlocked) as error:
        execution.publish_plan(store, draft(state, [buy()]), business_event_id="past")
    assert error.value.code == "v04_balance_from_future"
    future_lot = lot(); future_lot.update(buy_date=E, sellable_date=NEXT)
    state = account(Store(tmp_path / "future-lot"), lots=[future_lot])
    with pytest.raises(ResearchBlocked) as error:
        draft(state, [buy()])
    assert error.value.code == "v04_holding_from_future"


def test_live_open_requires_data_available_at_computation(tmp_path):
    store = Store(tmp_path)
    execution.publish_plan(store, draft(account(store, live=True), [buy()]), business_event_id="plan", _runtime=Clock())
    prices = opening("A", known_at=E + "T16:00:00+08:00", acquired_at=E + "T16:01:00+08:00", validated_at=E + "T16:02:00+08:00")
    result = execution.execute_open(store, "account", E, prices, business_event_id="before", _runtime=Clock(E + "T09:30:00+08:00"))
    assert result["status"] == "partial_unknown" and result["fills"] == []
    result = execution.execute_open(store, "account", E, prices, business_event_id="after", _runtime=Clock(E + "T17:00:00+08:00"))
    assert len(result["fills"]) == 1
    assert result["real_time_execution_claimed"] is False


def test_configuration_change_keeps_old_pending_sell_costs_and_new_order_costs(tmp_path):
    store = Store(tmp_path)
    state = account(store, lots=[lot()])
    execution.publish_plan(store, draft(state, [], [sell()]), business_event_id="exit")
    execution.execute_open(store, "account", E, opening("A", suspended=True), business_event_id="halt")
    updated = execution.configure_account(store, "account", config(minimum_commission="50"), business_event_id="v3-config", effective_date=E)
    assert next(iter(updated["account"]["pending_sells"].values()))["execution_config"]["minimum_commission"] == "5.00"
    prepared = execution.freeze_plan(updated["account"], signal_date=E, execute_date=NEXT, buys=[buy("B", "0.5")], sells=[],
        market_by_sid=market("A", "B"), strategy_version="v3", exit_version="exit-v3", input_manifest=manifest())
    plan = execution.publish_plan(store, prepared, business_event_id="new-entry")
    assert plan["execution_config"]["minimum_commission"] == "50.00"
    settled = execution.execute_open(store, "account", NEXT, opening("A", "B", date=NEXT, sellable_date="2026-10-27"), business_event_id="both")
    assert [fill["fees"]["commission"] for fill in settled["fills"]] == ["5.00", "50.00"]
    with store.connect() as db:
        assert execution.validate_execution_documents(db)["status"] == "verified"


def test_configuration_change_rejects_pending_reservation_and_retroactive_use(tmp_path):
    store = Store(tmp_path)
    state = account(store)
    execution.publish_plan(store, draft(state, [buy()]), business_event_id="entry")
    with pytest.raises(ResearchBlocked) as error:
        execution.configure_account(store, "account", config(minimum_commission="50"), business_event_id="change", effective_date=T)
    assert error.value.code == "v04_configuration_reserved"
    other = Store(tmp_path / "other")
    account(other)
    execution.configure_account(other, "account", config(minimum_commission="50"), business_event_id="change", effective_date=E)
    with pytest.raises(ResearchBlocked) as error:
        draft(execution.get_account(other, "account"), [buy()])
    assert error.value.code == "v04_configuration_from_future"


def test_dividend_entitlement_and_payment_are_separate_idempotent_movements(tmp_path):
    store = Store(tmp_path)
    account(store, cash="0", lots=[lot()])
    entitlement = {"kind": "cash_dividend_entitlement", "event_id": "entitlement-1", "date": T,
        "security_id": "A", "source_refs": ["register"], "entitlement_source": "registered-100-shares", "entitlement_quantity": 100, "cash_per_share": "1"}
    confirmed = execution.record_account_event(store, "account", entitlement, business_event_id="confirm")
    assert confirmed["account"]["cash"] == "0.00"
    assert confirmed["account"]["receivables"]["entitlement-1"]["remaining_amount"] == "100.00"
    repeated = execution.record_account_event(store, "account", entitlement, business_event_id="confirm-other-task")
    assert repeated["account"] == confirmed["account"]
    prepared = draft(confirmed["account"], [buy("B", "1")])
    assert prepared["baseline"]["equity"] == "1100.00" and prepared["orders"] == []
    assert prepared["excluded"][0]["reason"] == "cash_below_legal_minimum"
    payment = {"kind": "cash_dividend_payment", "event_id": "payment-1", "date": E,
        "security_id": "A", "source_refs": ["payment-original"], "entitlement_event_id": "entitlement-1", "amount": "100", "payment_source": "bank-credit"}
    paid = execution.record_account_event(store, "account", payment, business_event_id="pay")
    assert paid["account"]["cash"] == "100.00"
    assert paid["account"]["receivables"]["entitlement-1"]["remaining_amount"] == "0.00"
    assert execution.record_account_event(store, "account", payment, business_event_id="pay-other-task")["account"] == paid["account"]
    with pytest.raises(ResearchBlocked):
        execution.record_account_event(store, "account", {**payment, "event_id": "second-payment"}, business_event_id="overpay")
    with store.connect() as db:
        assert execution.validate_execution_documents(db)["status"] == "verified"


def test_unpaid_dividend_cannot_be_claimed_as_available_cash(tmp_path):
    store = Store(tmp_path)
    account(store)
    event = {"kind": "cash_dividend", "event_id": "unpaid", "date": E, "security_id": "A", "source_refs": ["notice"],
        "entitlement_source": "register", "entitlement_quantity": 100, "cash_per_share": "1"}
    with pytest.raises(ResearchBlocked) as error:
        execution.record_account_event(store, "account", event, business_event_id="fake-cash")
    assert error.value.code == "v04_dividend_payment_evidence"


@pytest.mark.parametrize("corruption", ["missing_plan", "changed_cash", "changed_version"])
def test_migration_rejects_broken_execution_references_and_rehashed_balances(tmp_path, corruption):
    import hashlib
    import json
    from lqw.store import canonical
    store = Store(tmp_path)
    plan = execution.publish_plan(store, draft(account(store), [buy()]), business_event_id="entry")
    result = execution.execute_open(store, "account", E, opening("A"), business_event_id="open")
    with store.connect() as db:
        assert execution.validate_execution_documents(db)["plans"] == 1
        if corruption == "missing_plan":
            db.execute("DELETE FROM documents WHERE id=?", (plan["plan_id"],))
        else:
            event_id = result["event_id"]
            event = json.loads(db.execute("SELECT payload FROM documents WHERE id=?", (event_id,)).fetchone()[0])
            if corruption == "changed_cash":
                event["state"]["cash"] = "9999999.00"
            else:
                event["state"]["lots"][0]["exit_version"] = "unrelated-new-version"
            raw = canonical(event)
            db.execute("UPDATE documents SET payload=?,payload_sha256=? WHERE id=?", (raw, hashlib.sha256(raw.encode()).hexdigest(), event_id))
    with store.connect() as db, pytest.raises(ResearchBlocked):
        execution.validate_execution_documents(db)


def saved_versions(store, *, other_family=False):
    from lqw.v04_service import save_strategy
    from lqw.v04_strategy import test_strategy
    first = test_strategy("momentum"); first.update(family_id="family", name="original")
    second = deepcopy(first); second.update(name="new", family_id="other-family" if other_family else "family")
    second["exit"]["max_hold_days"] = 10
    return save_strategy(store, first)["version"], save_strategy(store, second)["version"]


def test_explicit_lot_migration_preserves_prior_history_and_unselected_shares(tmp_path):
    store = Store(tmp_path)
    before_version, after_version = saved_versions(store)
    held = [lot("selected", version=before_version), lot("unselected", version=before_version)]
    for item in held:
        item["exit_version"] = before_version
    initial = account(store, lots=held)
    result = execution.migrate_lots(store, "account", ["selected"], after_version, after_version,
        business_event_id="explicit-migration", effective_date=T, reason="用户明确选择迁移这一批",
        evidence={"confirmation": "specific-lot-review"})
    migrated, unchanged = result["account"]["lots"]
    assert migrated["strategy_version"] == migrated["exit_version"] == after_version
    assert migrated["quantity"] == 100 and migrated["cost"] == "1000"
    assert migrated["binding_history"][0]["from_exit_version"] == before_version
    assert unchanged == held[1]
    assert store.get_document(initial["last_event_id"])["state"] == initial
    repeat = execution.migrate_lots(store, "account", ["selected"], after_version, after_version,
        business_event_id="explicit-migration", effective_date=T, reason="用户明确选择迁移这一批",
        evidence={"confirmation": "specific-lot-review"})
    assert repeat == result
    with store.connect() as db:
        assert execution.validate_execution_documents(db)["status"] == "verified"


def test_lot_migration_cannot_override_valid_pending_exit_or_other_family(tmp_path):
    store = Store(tmp_path)
    old, new = saved_versions(store)
    held = lot(version=old); held["exit_version"] = old
    state = account(store, lots=[held])
    execution.publish_plan(store, draft(state, [], [sell()]), business_event_id="exit")
    with pytest.raises(ResearchBlocked) as error:
        execution.migrate_lots(store, "account", ["A-v1"], new, new, business_event_id="migration", effective_date=T,
            reason="explicit", evidence={"review": "versions"})
    assert error.value.code == "v04_migration_pending_order"
    other = Store(tmp_path / "other")
    old, new = saved_versions(other, other_family=True)
    held = lot(version=old); held["exit_version"] = old
    account(other, lots=[held])
    with pytest.raises(ResearchBlocked) as error:
        execution.migrate_lots(other, "account", ["A-v1"], new, new, business_event_id="migration", effective_date=T,
            reason="explicit", evidence={"review": "versions"})
    assert error.value.code == "v04_migration_family"


def test_future_buy_factor_anchor_is_unknown_even_during_later_historical_replay(tmp_path):
    store = Store(tmp_path)
    execution.publish_plan(store, draft(account(store), [buy()]), business_event_id="entry")
    prices = opening("A"); prices["A"].pop("adj_factor_known_at")
    prices["A"].update(adj_known_at="2026-11-02T16:00:00+08:00", adj_factor="999")
    result = execution.execute_open(store, "account", E, prices, business_event_id="open")
    anchors = result["account"]["lots"][0]["anchors"]
    assert anchors["buy_adj_factor"] is None and anchors["buy_adj_factor_known_at"] == "2026-11-02T16:00:00+08:00"


def test_later_cash_event_cannot_be_used_to_settle_an_earlier_open(tmp_path):
    store = Store(tmp_path)
    execution.publish_plan(store, draft(account(store), [buy()]), business_event_id="entry")
    event = {"kind": "cash_dividend", "cash_received": True, "payment_source": "receipt", "event_id": "future-pay", "date": NEXT,
        "security_id": "OLD", "source_refs": ["source"], "entitlement_source": "register", "entitlement_quantity": 100, "cash_per_share": "1"}
    execution.record_account_event(store, "account", event, business_event_id="pay")
    with pytest.raises(ResearchBlocked) as error:
        execution.execute_open(store, "account", E, opening("A"), business_event_id="old-open")
    assert error.value.code == "v04_execution_future_balance"


def reconciliation_request(state, **updates):
    return {"business_event_id": "explicit-reviewed-correction", "expected": execution.reconciliation_baseline(state),
            "adjustments": {"cash_delta": "25.00", "receivables": [], "lots": []}, "effective_date": E,
            "affected_event_ids": [state["last_event_id"]], "reason": "原始记账录入与复核原件不一致",
            "evidence": {"source_refs": ["fixture-original-statement"], "independent_review": {
                "reviewer": "independent-fixture-reviewer", "reference": "review-v1", "conclusion": "逐项对照后确认明确差额"}}, **updates}


@pytest.mark.parametrize("problem", [None, "late", "backdated_bound", "wrong_original", "validation_before_receipt"])
def test_observed_provider_response_is_usable_without_invented_publication(problem):
    source = {"id": "raw-original-sha", "published_at": None, "publication_time_status": "unknown",
        "acquired_at": T + "T20:00:00+08:00", "validated_at": T + "T20:01:00+08:00",
        "availability_evidence": {"kind": "observed_provider_response", "available_no_later_than": T + "T20:00:00+08:00", "source_ref": "raw-original-sha"}}
    if problem == "late":
        source["acquired_at"] = source["validated_at"] = source["availability_evidence"]["available_no_later_than"] = T + "T21:30:01+08:00"
    elif problem == "backdated_bound": source["availability_evidence"]["available_no_later_than"] = T + "T15:00:00+08:00"
    elif problem == "wrong_original": source["availability_evidence"]["source_ref"] = "another-original"
    elif problem == "validation_before_receipt": source["validated_at"] = T + "T19:00:00+08:00"
    value = {"id": "observed-version", "evidence_type": "recorded", "sources": [source]}
    if problem:
        with pytest.raises(ResearchBlocked): execution._input_contract(value, T, "live")
    else:
        assert execution._input_contract(value, T, "live") is False
        assert source["published_at"] is None


def test_reviewed_reconciliation_exact_deltas_keeps_original_fills_and_versions(tmp_path):
    store = Store(tmp_path)
    execution.publish_plan(store, draft(account(store), [buy()]), business_event_id="entry")
    opened = execution.execute_open(store, "account", E, opening("A"), business_event_id="open")
    before_fill_event = store.get_document(opened["event_id"])
    entitlement = execution.record_account_event(store, "account", {"kind": "cash_dividend_entitlement", "event_id": "right",
        "date": E, "security_id": "A", "source_refs": ["fixture-original"], "entitlement_source": "fixture-register",
        "entitlement_quantity": 500, "cash_per_share": "0.20"}, business_event_id="right")
    before = entitlement["account"]; held = before["lots"][0]
    request = reconciliation_request(before, adjustments={"cash_delta": "25.00", "receivables": [
        {"entitlement_event_id": "right", "original_amount_delta": "-20.00", "remaining_amount_delta": "-20.00"}],
        "lots": [{"lot_id": held["lot_id"], "quantity_delta": -100, "cost_delta": "-1000.00"}]})
    result = execution.reconcile_account(store, "account", **request)
    after = result["account"]
    # 5000 purchase + commission 5 + transfer .10 gives cash 4994.90.
    # Explicit correction alone: cash +25, shares 500-100, cost 5005.10-1000.
    assert after["cash"] == "5019.90" and after["lots"][0]["quantity"] == 400
    assert after["lots"][0]["cost"] == "4005.10"
    assert after["receivables"]["right"]["remaining_amount"] == "80.00"
    assert after["receivables"]["right"]["original_amount"] == "80.00"
    assert {key: value for key, value in held.items() if key not in {"quantity", "cost"}} == {
        key: value for key, value in after["lots"][0].items() if key not in {"quantity", "cost"}}
    assert after["active_plans"] == before["active_plans"] and after["pending_sells"] == before["pending_sells"]
    assert after["last_execute_date"] == before["last_execute_date"]
    assert store.get_document(opened["event_id"]) == before_fill_event
    assert execution.reconcile_account(store, "account", **request) == result
    assert execution.replay_account(store, "account")["account"] == after
    with store.connect() as db:
        assert execution.validate_execution_documents(db)["status"] == "verified"
    with pytest.raises(ResearchBlocked) as error:
        execution.freeze_plan(after, signal_date=E, execute_date=NEXT, buys=[], sells=[], market_by_sid=market("A"),
            strategy_version="v2", exit_version="exit-v2", input_manifest=manifest(), mode="historical_replay")
    assert error.value.code == "v04_reconciliation_freeze_date"


@pytest.mark.parametrize("corruption,code", [
    ("stale", "v04_reconciliation_stale"), ("cash_negative", "v04_reconciliation_negative"),
    ("shares_negative", "v04_reconciliation_negative"), ("cost_negative", "v04_reconciliation_negative"),
    ("zero_shares_nonzero_cost", "v04_reconciliation_negative"), ("new_lot", "v04_reconciliation_lot"),
    ("new_receivable", "v04_reconciliation_receivable"), ("version_injection", "v04_reconciliation_lot"),
    ("review_missing", "v04_reconciliation_review"), ("fractional_money", "v04_reconciliation_precision"),
    ("other_account_event", "v04_reconciliation_events"), ("empty", "v04_reconciliation_empty")])
def test_reconciliation_rejects_unreviewed_or_impossible_adjustments_without_writes(tmp_path, corruption, code):
    store = Store(tmp_path)
    state = account(store, lots=[lot()]); other = account(store, identity="other")
    request = reconciliation_request(state)
    if corruption == "stale":
        request["expected"]["revision"] += 1
    elif corruption == "cash_negative":
        request["adjustments"]["cash_delta"] = "-10000.01"
    elif corruption in {"shares_negative", "cost_negative", "zero_shares_nonzero_cost", "new_lot", "version_injection"}:
        change = {"lot_id": "A-v1", "quantity_delta": 0, "cost_delta": "0"}
        if corruption == "shares_negative": change["quantity_delta"] = -101
        elif corruption == "cost_negative": change["cost_delta"] = "-1000.01"
        elif corruption == "zero_shares_nonzero_cost": change["quantity_delta"] = -100
        elif corruption == "new_lot": change["lot_id"] = "missing-lot"
        else: change["exit_version"] = "future-version"
        request["adjustments"]["lots"] = [change]
    elif corruption == "new_receivable":
        request["adjustments"]["receivables"] = [{"entitlement_event_id": "missing-right", "original_amount_delta": "100", "remaining_amount_delta": "100"}]
    elif corruption == "review_missing":
        request["evidence"]["independent_review"] = {"confirmed": True}
    elif corruption == "fractional_money": request["adjustments"]["cash_delta"] = "0.005"
    elif corruption == "other_account_event": request["affected_event_ids"] = [other["last_event_id"]]
    else: request["adjustments"]["cash_delta"] = "0"
    before = len(store.documents("v04_account_event"))
    with pytest.raises(ResearchBlocked) as error:
        execution.reconcile_account(store, "account", **request)
    assert error.value.code == code
    assert execution.get_account(store, "account") == state
    assert len(store.documents("v04_account_event")) == before


def test_reconciliation_pending_duplicate_business_and_crash_guards(tmp_path):
    store = Store(tmp_path)
    state = account(store)
    execution.publish_plan(store, draft(state, [buy()]), business_event_id="entry")
    with pytest.raises(ResearchBlocked) as error:
        execution.reconcile_account(store, "account", **reconciliation_request(execution.get_account(store, "account")))
    assert error.value.code == "v04_reconciliation_pending"
    execution.execute_open(store, "account", E, opening("A"), business_event_id="open")
    prior = execution.get_account(store, "account"); request = reconciliation_request(prior)
    with pytest.raises(RuntimeError, match="injected crash"):
        execution.reconcile_account(store, "account", **request, _runtime=Clock(crash="before_reconciliation_commit"))
    assert execution.get_account(store, "account") == prior
    corrected = execution.reconcile_account(store, "account", **request)
    with pytest.raises(ResearchBlocked) as error:
        execution.reconcile_account(store, "account", **{**request, "business_event_id": "different-task-same-stale-balance"})
    assert error.value.code == "v04_reconciliation_stale"
    changed = deepcopy(request); changed["adjustments"]["cash_delta"] = "50"
    with pytest.raises(ResearchBlocked) as error:
        execution.reconcile_account(store, "account", **changed)
    assert error.value.code == "v04_idempotency_conflict"
    assert execution.get_account(store, "account") == corrected["account"]


def test_explicit_zero_share_and_zero_cost_correction_removes_only_existing_lot(tmp_path):
    store = Store(tmp_path)
    state = account(store, lots=[lot("remove"), lot("keep")])
    request = reconciliation_request(state, adjustments={"cash_delta": "0", "receivables": [],
        "lots": [{"lot_id": "remove", "quantity_delta": -100, "cost_delta": "-1000"}]})
    result = execution.reconcile_account(store, "account", **request)
    assert result["account"]["lots"] == [lot("keep")]
    assert store.get_document(state["last_event_id"])["state"]["lots"] == state["lots"]
    with store.connect() as db:
        assert execution.validate_execution_documents(db)["status"] == "verified"


@pytest.mark.parametrize('ceiling,expected', [(1000, 'filled'), (300, 'unknown')])
def test_new_order_ceiling_checks_frozen_buy_without_resizing(tmp_path, ceiling, expected):
    store = Store(tmp_path)
    initial = account(store)
    prices = market('A'); prices['A']['rule'] = rule(max_order_quantity=1000000)
    prepared = draft(initial, [buy()], prices=prices)
    quantity = prepared['orders'][0]['quantity']
    assert quantity == 500
    execution.publish_plan(store, prepared, business_event_id='plan')
    actual = opening('A', rule=rule(identity='dated-new-ceiling', max_order_quantity=ceiling),
        rule_evidence={'effective_from': E, 'effective_to': None, 'known_at': T+'T22:00:00+08:00',
                       'source_refs': ['dated-original']})
    result = execution.execute_open(store, 'account', E, actual, business_event_id='open')
    assert result['outcomes'][0]['status'] == expected
    if expected == 'filled':
        assert result['fills'][0]['quantity'] == quantity
        assert result['fills'][0]['execution_rule']['max_order_quantity'] == ceiling
    else:
        assert result['fills'] == []
        assert result['outcomes'][0]['reason'] == 'execution_order_exceeds_maximum'
        assert result['account']['cash'] == initial['cash']
    assert execution.replay_account(store, 'account')['account'] == result['account']
