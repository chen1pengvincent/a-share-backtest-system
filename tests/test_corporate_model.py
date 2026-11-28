"""Independent company-action cash, share and record-date counterexamples."""
from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "audit" / "rebuild"))
import corporate_model as C
import engine as E
import indicators as I
import synth
from lqw import v04_execution as execution
from lqw.store import Store

DAYS = ["2026-06-01", "2026-06-02", "2026-06-03", "2026-06-04", "2026-06-05"]
SID = "SYN_SSE_600001_19990101"


class FixtureRules:
    """Explicit test-only rule with a dated source; never used on real data."""
    def __init__(self, panel):
        self.rule = deepcopy(panel.meta["rules"][0])

    def signal(self, day, execute, sid, state):
        return self.opening(day, sid, state)

    def opening(self, day, sid, state):
        return {"status": "known", "rule": deepcopy(self.rule),
                "price_limits": {"limited": True, "up_ratio": ".1", "down_ratio": ".1"},
                "rule_evidence": {"effective_from": "2026-01-01", "effective_to": "2026-12-31",
                    "known_at": "2025-12-31T10:00:00+08:00", "source_refs": ["synthetic-dated-rule"]}}


@pytest.fixture(autouse=True)
def synthetic_rules(monkeypatch):
    monkeypatch.setattr(E, "RuleResolver", FixtureRules)


def lot(identity="original", quantity=1000, bought="2025-01-02"):
    return {"lot_id": identity, "security_id": SID, "quantity": quantity,
            "buy_date": bought, "sellable_date": bought, "fill_price": "10",
            "cost": str(quantity * 10), "strategy_version": "v1", "exit_version": "v1",
            "anchors": {"signal_low": "9", "buy_adj_factor": "1"}}


def event(**changes):
    return {"event_id": "distribution", "security_id": SID, "record_date": DAYS[1],
            "ex_date": DAYS[3], "pay_date": DAYS[4], "share_available_date": DAYS[4],
            "cash_gross_per_share": "1", "bonus_ratio": ".4", "kind": "distribution",
            "source": "original-provider-record", "source_refs": ["original-proof"], **changes}


def config():
    return {"model": "strict_b", "cash_policy": "shrink_before_publish", "commission_rate": "0.0001",
            "minimum_commission": "5", "slippage_bps": "0", "max_positions": 10,
            "max_buy_securities": 5, "max_single_weight": "1"}


def make_engine(tmp_path, *, mode="jq", lots=None, events=None):
    data = tmp_path / "data"
    data.mkdir()
    (data / "corporate.json").write_text(json.dumps({"distributions": events if events is not None else [event()], "issues": []}))
    panel = SimpleNamespace(root=str(data), securities=[{"security_id": SID}], calendar=DAYS)
    engine = E.Engine.__new__(E.Engine)
    engine.corporate_evidence_gaps = {}
    engine.panel, engine.index_of = panel, {day: index for index, day in enumerate(DAYS)}
    engine.corporate, engine.dividend_tax = E.Corporate(panel), mode
    engine.account_id = "company-action-test"
    engine.store = Store(tmp_path / "workspace")
    engine.initial_lots = deepcopy(lots if lots is not None else [lot()])
    execution.create_account(engine.store, account_id=engine.account_id, initial_cash="5000",
                             execution_config=config(), strategy_family_id="test", initial_lots=engine.initial_lots)
    return engine


def replace_holdings(engine, day, lots):
    with engine.store.freeze(), engine.store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        state = execution._account(db, engine.account_id)
        state["lots"] = deepcopy(lots)
        state["latest_balance_date"] = day
        return execution._append(db, state, "test_holdings", "holdings:" + day,
                                 {"date": day}, datetime.fromisoformat(day + "T10:00:00+08:00"))


def register(engine):
    engine._corporate_pass(DAYS[0], None)
    return engine._register_corporate_rights(DAYS[1], None)


@pytest.mark.parametrize("bought", ["2026-06-01", "2026-03-02", "2025-01-02", "2010-01-04"])
def test_jq_uses_fixed_twenty_percent_at_every_holding_duration(tmp_path, bought):
    engine = make_engine(tmp_path)
    assert engine._dividend_tax(DAYS[3], [lot(bought=bought)], Decimal(".36")) == Decimal("72.00")
    engine.dividend_tax = "none"
    assert engine._dividend_tax(DAYS[3], [lot(bought=bought)], Decimal(".36")) == 0


@pytest.mark.parametrize("gross,quantity,net", [(".362", 1000, "289.60"), (".236", 1000, "188.80"),
                                                (".36", 1000, "288.00"), (".48", 1000, "384.00"),
                                                (".0499", 59000, "2355.28"), (".9993", 5700, "4556.81")])
def test_jq_microexperiment_cash_values(tmp_path, gross, quantity, net):
    engine = make_engine(tmp_path, lots=[lot(quantity=quantity)], events=[event(cash_gross_per_share=gross, bonus_ratio="0")])
    register(engine)
    state, changes = engine._corporate_pass(DAYS[3], None)
    assert changes["cash"][0]["amount"] == net
    assert Decimal(state["cash"]) == Decimal(5000) + Decimal(net)
    assert state["receivables"]["distribution"]["remaining_amount"] == "0.00"


def test_jq_cash_and_bonus_immediately_available_and_holding_date_preserved(tmp_path):
    engine = make_engine(tmp_path)
    register(engine)
    state, changes = engine._corporate_pass(DAYS[3], None)
    bonus = next(item for item in state["lots"] if item["lot_id"] != "original")
    assert state["cash"] == "5800.00"
    assert bonus["quantity"] == 400
    assert bonus["buy_date"] == "2025-01-02"
    assert bonus["sellable_date"] == DAYS[3]
    assert bonus["corporate_parent_lot_id"] == "original"
    assert changes["bonus"][0]["profile"] == "joinquant_fixed20"
    assert changes["bonus"][0]["created_lots"][0]["parent_lot_id"] == "original"


def test_source_ratio_is_used_without_forcing_tushare_to_jq(tmp_path):
    engine = make_engine(tmp_path, lots=[lot(quantity=5700)], events=[event(bonus_ratio=".4")])
    register(engine)
    _, changes = engine._corporate_pass(DAYS[3], None)
    assert changes["bonus"][0]["shares"] == 2280
    assert changes["bonus"][0]["ratio"] == "0.4"
    assert changes["bonus"][0]["source_refs"] == ["original-proof"]


def test_fractional_source_ratio_requires_explicit_account_allocation(tmp_path):
    # 5700 × .3997 = 2278.29: neither issuer terms nor per-lot flooring
    # establish which account receives the integer shares.
    engine = make_engine(tmp_path, lots=[lot(quantity=5700)], events=[event(bonus_ratio=".3997")])
    register(engine)
    with pytest.raises(ValueError, match="缺少本账户实际分配记录"):
        engine._corporate_pass(DAYS[3], None)

    allocation = {"method": "explicit_account_allocation", "account_id": "company-action-test",
                  "record_quantity": 5700, "additional_shares": 2278,
                  "lot_allocations": {"original": 2278},
                  "source_refs": ["synthetic-account-allocation"],
                  "evidence_kind": "simulation_assumption"}
    (tmp_path / "explicit").mkdir()
    explicit = make_engine(tmp_path / "explicit", lots=[lot(quantity=5700)],
                           events=[event(bonus_ratio=".3997", fractional_allocation=allocation)])
    register(explicit)
    _, changes = explicit._corporate_pass(DAYS[3], None)
    assert changes["bonus"][0]["shares"] == 2278
    assert changes["bonus"][0]["ratio"] == "0.3997"
    assert changes["bonus"][0]["source_refs"] == ["original-proof", "synthetic-account-allocation"]
    assert changes["bonus"][0]["account_fractional_allocation"] == allocation


def test_gross_research_uses_declared_cash_and_share_dates(tmp_path):
    engine = make_engine(tmp_path, mode="none")
    register(engine)
    state, changes = engine._corporate_pass(DAYS[3], None)
    assert state["cash"] == "5000.00"
    assert state["receivables"]["distribution"]["remaining_amount"] == "1000.00"
    assert changes["bonus"][0]["sellable_date"] == DAYS[4]
    assert changes["bonus"][0]["sellable_date_source"] == "declared"
    state, changes = engine._corporate_pass(DAYS[4], None)
    assert state["cash"] == "6000.00" and changes["paid"][0]["amount"] == "1000.00"


def test_legacy_missing_dates_are_explicitly_labelled(tmp_path):
    engine = make_engine(tmp_path, mode="none", events=[event(pay_date=None, share_available_date=None)])
    register(engine)
    state, changes = engine._corporate_pass(DAYS[3], None)
    assert state["cash"] == "6000.00"
    assert changes["cash"][0]["pay_date_source"] == "legacy_ex_date"
    assert changes["bonus"][0]["sellable_date_source"] == "legacy_next_session"
    assert changes["bonus"][0]["sellable_date"] == DAYS[4]


def test_record_date_owner_keeps_entitlement_after_selling_and_new_buyer_cannot_claim_it(tmp_path):
    engine = make_engine(tmp_path)
    register(engine)
    replace_holdings(engine, DAYS[2], [lot("late-buyer", quantity=500, bought=DAYS[2])])
    state, changes = engine._corporate_pass(DAYS[3], None)
    assert changes["cash"][0]["quantity"] == 1000
    assert changes["cash"][0]["entitled_lots"][0]["lot_id"] == "original"
    assert state["cash"] == "5800.00"
    assert sum(item["quantity"] for item in state["lots"]) == 900
    assert changes["bonus"][0]["created_lots"][0]["parent_lot_id"] == "original"


def test_record_snapshot_includes_purchases_that_day(tmp_path):
    engine = make_engine(tmp_path, lots=[])
    engine._corporate_pass(DAYS[0], None)
    replace_holdings(engine, DAYS[1], [lot("record-day-buyer", quantity=1500, bought=DAYS[1])])
    engine._register_corporate_rights(DAYS[1], None)
    _, changes = engine._corporate_pass(DAYS[3], None)
    assert changes["cash"][0]["quantity"] == 1500


def test_empty_registration_prevents_later_buyers_from_receiving_earlier_rights(tmp_path):
    engine = make_engine(tmp_path, lots=[])
    register(engine)
    replace_holdings(engine, DAYS[2], [lot("late-buyer", bought=DAYS[2])])
    state, changes = engine._corporate_pass(DAYS[3], None)
    assert not changes["cash"] and not changes["bonus"] and state["cash"] == "5000.00"


def test_pre_start_registration_missing_for_seeded_holdings_fails(tmp_path):
    engine = make_engine(tmp_path)
    with pytest.raises(ValueError, match="缺少登记日持仓记录"):
        engine._corporate_pass(DAYS[3], None)


def test_fresh_empty_account_has_no_pre_start_entitlement(tmp_path):
    engine = make_engine(tmp_path, lots=[])
    state, changes = engine._corporate_pass(DAYS[3], None)
    assert not changes["cash"] and state["cash"] == "5000.00"


def test_missing_in_window_registration_fails_even_for_empty_account(tmp_path):
    engine = make_engine(tmp_path, lots=[])
    engine._corporate_pass(DAYS[0], None)
    with pytest.raises(ValueError, match="缺少登记日持仓记录"):
        engine._corporate_pass(DAYS[3], None)


def test_repeated_settlement_does_not_duplicate_cash_or_shares(tmp_path):
    engine = make_engine(tmp_path)
    register(engine)
    first, _ = engine._corporate_pass(DAYS[3], None)
    second, changes = engine._corporate_pass(DAYS[3], None)
    assert first == second
    assert not changes["bonus"] and not changes["cash"] and not changes["paid"]


def test_lot_cash_allocation_matches_total_even_with_fractional_cents(tmp_path):
    engine = make_engine(tmp_path, lots=[lot(str(i), quantity=1) for i in range(100)],
                         events=[event(cash_gross_per_share=".005", bonus_ratio="0")])
    register(engine)
    _, changes = engine._corporate_pass(DAYS[3], None)
    cash = changes["cash"][0]
    for key in ("gross", "tax", "amount"):
        assert sum(Decimal(row[key]) for row in cash["entitled_lots"]) == Decimal(cash[key])
        assert all(Decimal(row[key]) >= 0 for row in cash["entitled_lots"])


@pytest.mark.parametrize("changes,match", [({"security_id": "OTHER"}, "证券ID"),
                                           ({"cash_gross_per_share": "bad"}, "金额/比例"),
                                           ({"cash_gross_per_share": None}, "未知值不能当作0"),
                                           ({"bonus_ratio": "NaN"}, "金额/比例"),
                                           ({"bonus_ratio": "-0.4"}, "金额/比例"),
                                           ({"record_date": None}, "record_date")])
def test_loader_rejects_unmatched_identity_and_unusable_terms(tmp_path, changes, match):
    with pytest.raises(ValueError, match=match):
        make_engine(tmp_path, events=[event(**changes)])


def test_run_captures_record_close_before_ex_date(tmp_path):
    rule = {"identity": "test-rule", "buy_min": 100, "buy_step": 100, "sell_step": 100,
            "stamp_tax_sell": "0.001", "transfer_fee": "0.00002", "t_plus": 1,
            "price_tick": "0.01", "sell_odd_lot": True, "sell_min": 100}
    bars = [synth.bar(day, 10, 10, 10, 10, prev_close=10) for day in DAYS]
    root = synth.write_dataset(tmp_path / "data", DAYS, [synth.security(SID, "600001.SH")],
                               {SID: bars}, [rule], corporate={"distributions": [event()], "issues": []})
    panel = I.load(root)
    spec = json.loads((E.HERE / "strategy.json").read_text())
    version = E.normalize_strategy(spec)["version"]
    initial = lot(bought=DAYS[0])
    initial.update(strategy_version=version, exit_version=version)
    engine = E.Engine(panel, I.compute(panel), spec, out_dir=tmp_path / "out", workspace=tmp_path / "run",
                      initial_lots=[initial], cash="5000", dividend_tax="jq")
    engine.create()
    summary = engine.run(DAYS[0], DAYS[-1])
    corporate_cash = [item for row in summary["corporate_events"] for item in row.get("cash", [])]
    assert corporate_cash[0]["quantity"] == 1000
    assert corporate_cash[0]["amount"] == "800.00"


def market_engine(tmp_path, *, events=None, lots=None, bars=None, issues=None, fill_model="full"):
    rule = {"identity": "test-rule", "buy_min": 100, "buy_step": 100, "sell_step": 100,
            "stamp_tax_sell": "0.001", "transfer_fee": "0.00002", "t_plus": 1,
            "price_tick": "0.01", "sell_odd_lot": True, "sell_min": 100}
    bars = bars or [synth.bar(day, 10, 10, 10, 10, prev_close=10) for day in DAYS]
    security = synth.security(SID, "600001.SH", membership_intervals=[
        {"start": DAYS[0], "end_exclusive": "2026-06-08", "status": "known"}])
    root = synth.write_dataset(tmp_path / "data", DAYS, [security],
                               {SID: bars}, [rule], corporate={"distributions": events or [], "issues": issues or []})
    panel = I.load(root)
    spec = json.loads((E.HERE / "strategy.json").read_text())
    spec["execution"]["slippage_bps"] = "0"
    engine = E.Engine(panel, I.compute(panel), spec, out_dir=tmp_path / "out", workspace=tmp_path / "run",
                      initial_lots=lots or [], cash="100000", dividend_tax="jq", fill_model=fill_model,
                      participation=".1")
    engine.create()
    return engine


def publish(engine, signal_index, *, buy=False, sell=False):
    state = execution.get_account(engine.store, engine.account_id)
    day, following = DAYS[signal_index:signal_index + 2]
    market = engine.signal_market(signal_index, following, [SID])
    proposal = execution.freeze_plan(state, signal_date=day, execute_date=following,
        buys=[{"security_id": SID, "target_weight": ".1", "reason": "test"}] if buy else [],
        sells=[{"lot_id": "original", "quantity": 1000, "reason": "test"}] if sell else [],
        market_by_sid=market, strategy_version=engine.spec["version"], exit_version=engine.spec["version"],
        input_manifest=engine._manifest(day), mode=state["mode"], strategy_family_id=engine.spec["family_id"])
    return execution.publish_plan(engine.store, proposal, business_event_id="publish:" + day)


def ex_bars(*, share=True):
    bars = [synth.bar(day, 10, 10, 10, 10, prev_close=10) for day in DAYS]
    bars[2] = synth.bar(DAYS[2], "6.5", "6.5", "6.5", "6.5", prev_close="6.43",
                        corporate_action_pending=1, share_unit_changed=int(share))
    return bars


def test_known_ex_date_buy_is_sized_in_new_units_exactly_once(tmp_path):
    action = event(ex_date=DAYS[2], implementation_announcement_date=DAYS[0])
    engine = market_engine(tmp_path, events=[action], bars=ex_bars())
    register(engine)
    plan = publish(engine, 1, buy=True)
    order = plan["orders"][0]
    # 100000 * .1 / round((10 - 1) / 1.4, .01) = 1555 -> 1500.
    # Multiplying the old 1000-share target by 1.4 would incorrectly give 1400.
    assert order["quantity"] == 1500 and order["reference_price"] == "6.43"
    assert order["corporate_terms_already_adjusted"] is True
    state, changes = engine._corporate_pass(DAYS[2], None)
    effective = next(iter(state["active_plans"].values()))["orders"][0]
    assert effective["quantity"] == 1500 and effective["reference_price"] == "6.43"
    market = engine.opening_market(2, [SID])
    assert market[SID]["corporate_action_pending"] is False
    result = execution.execute_open(engine.store, engine.account_id, DAYS[2], market, business_event_id="ex-open")
    assert result["fills"][0]["quantity"] == 1500
    assert changes["order_adjustments"][0]["revision_id"] == engine.corporate.ex_date_events(DAYS[2])[0]["revision_id"]


@pytest.mark.parametrize("implementation", [None, DAYS[2]])
def test_proposal_or_future_announcement_cannot_pre_adjust_buy(tmp_path, implementation):
    action = event(ex_date=DAYS[2], announcement_date=DAYS[0], implementation_announcement_date=implementation)
    engine = market_engine(tmp_path, events=[action], bars=ex_bars())
    register(engine)
    plan = publish(engine, 1, buy=True)
    assert plan["orders"][0]["quantity"] == 1000
    assert not plan["orders"][0].get("frozen_corporate_revisions")
    state, changes = engine._corporate_pass(DAYS[2], None)
    effective = next(iter(state["active_plans"].values()))["orders"][0]
    assert effective["status"] == "cancelled"
    assert effective["execution_reason"] == "corporate_event_not_in_frozen_inputs"


def test_implementation_after_ex_date_is_rejected_instead_of_backdated(tmp_path):
    with pytest.raises(ValueError, match="实施公告日晚于除权日"):
        market_engine(tmp_path, events=[event(ex_date=DAYS[2], implementation_announcement_date=DAYS[3])])


def test_existing_sell_inherits_bonus_obligation_on_ex_date(tmp_path):
    engine = market_engine(tmp_path, events=[event(ex_date=DAYS[2])], lots=[lot()], bars=ex_bars())
    register(engine)
    publish(engine, 1, sell=True)
    state, changes = engine._corporate_pass(DAYS[2], None)
    orders = next(iter(state["active_plans"].values()))["orders"]
    assert sorted(order["quantity"] for order in orders) == [400, 1000]
    result = execution.execute_open(engine.store, engine.account_id, DAYS[2], engine.opening_market(2, [SID]),
                                    business_event_id="ex-open")
    assert sorted(fill["quantity"] for fill in result["fills"]) == [400, 1000]
    assert result["account"]["lots"] == []
    assert changes["cash"][0]["amount"] == "800.00"


def test_carried_sell_gets_bonus_child_and_still_waits_until_filled(tmp_path):
    bars = ex_bars()
    bars[1]["suspended"] = 1
    engine = market_engine(tmp_path, events=[event(ex_date=DAYS[2])], lots=[lot()], bars=bars)
    engine._corporate_pass(DAYS[0], None)
    publish(engine, 0, sell=True)
    rejected = execution.execute_open(engine.store, engine.account_id, DAYS[1], engine.opening_market(1, [SID]),
                                      business_event_id="halt-open")
    assert len(rejected["account"]["pending_sells"]) == 1
    engine._register_corporate_rights(DAYS[1], None)
    state, _ = engine._corporate_pass(DAYS[2], None)
    assert sorted(order["quantity"] for order in state["pending_sells"].values()) == [400, 1000]
    resumed = execution.execute_open(engine.store, engine.account_id, DAYS[2], engine.opening_market(2, [SID]),
                                     business_event_id="resume-open")
    assert len(resumed["fills"]) == 2 and not resumed["account"]["pending_sells"]


def test_cash_event_cannot_clear_unexplained_share_change(tmp_path):
    engine = market_engine(tmp_path, events=[event(ex_date=DAYS[2], bonus_ratio="0")], bars=ex_bars())
    register(engine)
    engine._corporate_pass(DAYS[2], None)
    assert engine.opening_market(2, [SID])[SID]["share_unit_changed"] is True


def test_complete_event_cannot_clear_another_unresolved_event(tmp_path):
    engine = market_engine(tmp_path, events=[event(ex_date=DAYS[2])], bars=ex_bars(),
        issues=[{"security_id": SID, "dates": {"ex_date": DAYS[2].replace("-", "")}}])
    register(engine)
    engine._corporate_pass(DAYS[2], None)
    assert engine.opening_market(2, [SID])[SID]["corporate_action_pending"] is True


def test_tomorrow_suspension_flags_and_rule_rows_do_not_change_frozen_input(tmp_path):
    engine = market_engine(tmp_path, events=[event(ex_date=DAYS[2], implementation_announcement_date=DAYS[0])])
    before = engine.signal_market(1, DAYS[2], [SID])
    row = engine._row(2, 0)
    for field in ("suspended", "corporate_action_pending", "share_unit_changed", "opening_blocked"):
        engine.panel.arrays[field][row] = 1
    engine.panel.arrays["rule"][row] = -1
    engine.panel.arrays["open"][row] = 999999
    assert engine.signal_market(1, DAYS[2], [SID]) == before


def test_run_preserves_exit_after_halt_even_when_signal_disappears(tmp_path, monkeypatch):
    bars = [synth.bar(day, 10, 10, 10, 10, prev_close=10) for day in DAYS]
    bars[1]["suspended"] = 1
    engine = market_engine(tmp_path, lots=[lot()], bars=bars)
    engine.funnel.candidates = lambda ordinal: ([], {})
    monkeypatch.setattr(E, "evaluate_exits", lambda spec, context, lots: (
        [], [{"lot_id": "original", "quantity": 1000, "reason": "one-day-only-exit"}]
        if context["date"] == DAYS[0] else []))
    summary = engine.run(DAYS[0], DAYS[-1], progress_every=0)
    trades = [json.loads(line) for line in (engine.out / "trades-run.jsonl").read_text().splitlines()]
    assert [(item["date"], item["quantity"]) for item in trades] == [(DAYS[2], 1000)]
    assert summary["fills"] == 1
    assert not execution.get_account(engine.store, engine.account_id)["pending_sells"]


@pytest.mark.parametrize("first_cap", [0, 100, 109])
def test_liquidity_cap_preserves_exact_unsold_remainder(tmp_path, monkeypatch, first_cap):
    bars = [synth.bar(day, 10, 10, 10, 10, prev_close=10) for day in DAYS]
    # volume is stored at 1e4 units. A 10% participation permits first_cap shares.
    bars[1]["volume"] = first_cap * 10 * 10000
    bars[2]["volume"] = 0
    engine = market_engine(tmp_path, lots=[lot()], bars=bars, fill_model="capped")
    engine.funnel.candidates = lambda ordinal: ([], {})
    monkeypatch.setattr(E, "evaluate_exits", lambda spec, context, lots: (
        [], [{"lot_id": "original", "quantity": 1000, "reason": "one-day-only-exit"}]
        if context["date"] == DAYS[0] else []))
    engine.run(DAYS[0], DAYS[-1], progress_every=0)
    trades = [json.loads(line) for line in (engine.out / "trades-run.jsonl").read_text().splitlines()]
    assert sum(item["quantity"] for item in trades) == 1000
    if first_cap:
        assert trades[0]["quantity"] == 100
    assert all(item["date"] != DAYS[2] for item in trades)
    assert trades[-1]["date"] == DAYS[3]
    assert not execution.get_account(engine.store, engine.account_id)["lots"]


def test_m6_detects_real_pending_deletion_without_relying_on_an_exception():
    import mutations
    result = mutations.m6_pending_sell_rollback()
    assert result["killed"] is True
    assert result["baseline"]["fills"] == [{"date": DAYS[2], "side": "sell", "quantity": 1000}]
    assert result["observed"]["fills"] == [] and result["observed"]["erased_obligations"] == 1


def test_long_halt_does_not_remove_effective_bars_needed_by_trend_exit(tmp_path):
    days = synth.trading_days(date(2026, 1, 2), 230)
    bars = [synth.bar(day, 10 if i < 200 else 5, 11, 4, 10 if i < 200 else 5,
                      prev_close=10, suspended=int(100 <= i < 200)) for i, day in enumerate(days)]
    rule = {"identity": "history-fixture-rule", "buy_min": 100, "buy_step": 100, "sell_step": 100,
            "stamp_tax_sell": ".001", "transfer_fee": "0", "t_plus": 1,
            "price_tick": ".01", "sell_odd_lot": True}
    root = synth.write_dataset(tmp_path / "long-halt", days, [synth.security(SID, "600001.SH")], {SID: bars}, [rule])
    engine = E.Engine.__new__(E.Engine)
    engine.panel, engine.exit_policy, engine._last_close = I.load(root), "frozen_close", {}
    spec = json.loads((E.HERE / "strategy.json").read_text())
    spec["exit"].update(stop_loss_multiple=None, take_profit_multiple=None, risk_exit=False,
                         max_hold_days=None, trend_exit=True)
    engine.spec = E.normalize_strategy(spec)
    context = engine.exit_context(219, [lot()])
    history = context["history"][SID]
    assert len(history) == 80 and history[0]["date"] == days[40]
    assert history[-1]["date"] == days[219]
    assert all(row["suspended"] is False for row in history)
    rows, exits = E.evaluate_exits(engine.spec, context, [lot()])
    assert "trend" in rows[0]["reasons"] and len(exits) == 1


def test_multi_security_fixture_preserves_separate_histories_and_day_access(tmp_path):
    days = synth.trading_days(date(2026, 1, 2), 80)
    other = "SYN_SSE_600002_19990101"
    prices = {SID: 10, other: 100}
    bars = {sid: [synth.bar(day, value, value + 1, value - 1, value, prev_close=value)
                  for day in days] for sid, value in prices.items()}
    rule = {"identity": "multi-security-fixture", "buy_min": 100, "buy_step": 100, "sell_step": 100,
            "stamp_tax_sell": ".001", "transfer_fee": "0", "t_plus": 1,
            "price_tick": ".01", "sell_odd_lot": True}
    root = synth.write_dataset(tmp_path / "two-securities", days,
        [synth.security(SID, "600001.SH"), synth.security(other, "600002.SH")], bars, [rule])
    engine = E.Engine.__new__(E.Engine)
    engine.panel, engine.exit_policy, engine._last_close = I.load(root), "legacy", {}
    lots = [lot(), dict(lot("other"), security_id=other)]
    context = engine.exit_context(79, lots)
    for sid, price in prices.items():
        assert len(context["history"][sid]) == 80
        assert {row["security_id"] for row in context["history"][sid]} == {sid}
        assert {Decimal(row["close"]) for row in context["history"][sid]} == {Decimal(price)}
    for ordinal in (0, 40, 79):
        rows = engine.panel.day_slice(ordinal)
        assert list(engine.panel.arrays["sid"][rows]) == [0, 1]
        assert list(engine.panel.arrays["date"][rows]) == [ordinal, ordinal]


@pytest.mark.parametrize('quantities,ratio,expected', [([1, 1], '.5', 1), ([1], '.5', 1), ([3333, 3334], '.2', 1333)])
def test_simulation_rounds_once_at_account_level(quantities, ratio, expected):
    holdings = [lot(str(i), quantity=q) for i, q in enumerate(quantities)]
    terms = {'event_id': 'split', 'bonus': Decimal(ratio)}
    a = C.simulated_distribution_allocation(terms, holdings, 'account', 'account_nearest')
    b = C.simulated_distribution_allocation(terms, list(reversed(holdings)), 'account', 'account_nearest')
    assert a == b
    assert a['additional_shares'] == expected
    assert sum(a['lot_allocations'].values()) == expected
    assert a['evidence_kind'] == 'simulation_assumption'
    allocated = C.distribution_allocation({**terms, 'fractional_allocation': a}, holdings, 'account')
    assert sum(x['bonus_quantity'] for x in allocated) == expected


def test_simulated_fractional_event_is_logged_and_not_repeated(tmp_path):
    e = make_engine(tmp_path, lots=[lot('a', quantity=3333), lot('b', quantity=3334)],
                    events=[event(bonus_ratio='.2', cash_gross_per_share='0')])
    e.fractional_shares = 'account_nearest'
    register(e)
    account, changes = e._corporate_pass(DAYS[3], None)
    assert sum(x['quantity'] for x in account['lots']) == 8000
    assert changes['bonus'][0]['account_fractional_allocation']['additional_shares'] == 1333
    _, again = e._corporate_pass(DAYS[3], None)
    assert not again['bonus']


def test_delisting_settlement_is_explicit_and_idempotent(tmp_path):
    e = make_engine(tmp_path, lots=[lot(quantity=5700)], events=[])
    e.panel.securities[0]['delist_date'] = DAYS[2]
    e._last_close = {SID: '4.20'}
    e._last_close_dates = {SID: DAYS[1]}
    e.delisting_policy = 'require_evidence'
    assert e._delisting_pass(DAYS[2]) == []
    assert execution.get_account(e.store, e.account_id)['lots']
    e.delisting_policy = 'last_close_cash'
    assert e._delisting_pass(DAYS[1]) == []
    changes = e._delisting_pass(DAYS[2])
    assert changes[0]['amount'] == '23940.00'
    assert changes[0]['evidence_kind'] == 'simulation_assumption'
    state = execution.get_account(e.store, e.account_id)
    assert state['cash'] == '28940.00' and not state['lots']
    assert e._delisting_pass(DAYS[2]) == []
    assert execution.get_account(e.store, e.account_id)['cash'] == '28940.00'


def test_delisting_cannot_invent_unobserved_settlement_price(tmp_path):
    e = make_engine(tmp_path, events=[])
    e.panel.securities[0]['delist_date'] = DAYS[2]
    e.delisting_policy = 'last_close_cash'
    e._last_close, e._last_close_dates = {}, {}
    with pytest.raises(ValueError, match='有效收盘价'):
        e._delisting_pass(DAYS[2])
    assert execution.get_account(e.store, e.account_id)['cash'] == '5000.00'


def test_opening_halted_mark_uses_only_prior_close_and_known_distribution(tmp_path):
    from test_v04_execution import rule
    e = make_engine(tmp_path)
    e._last_close = {SID: '10'}
    e._last_close_dates = {SID: DAYS[1]}
    market = {SID: {'suspended': True, 'rule': rule(), 'open': None, 'close': '999'}}
    assert e._opening_marks(DAYS[3], market)[SID] == '6.43'


def test_registered_successor_blocks_simulated_delisting_cash(tmp_path):
    e=make_engine(tmp_path, events=[])
    e.panel.securities[0]['delist_date']=DAYS[2]
    e.delisting_policy='last_close_cash'
    e.corporate.exchange_by_security[SID]=[{'share_listing_date':DAYS[4]}]
    assert SID in e._delisting_securities(DAYS[2])
    before=execution.get_account(e.store,e.account_id)
    assert e._delisting_pass(DAYS[2])==[]
    after=execution.get_account(e.store,e.account_id)
    assert before['cash']==after['cash'] and before['lots']==after['lots']
