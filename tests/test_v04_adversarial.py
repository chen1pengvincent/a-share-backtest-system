"""Independent v0.4 counterexamples; expected values do not call product math.

These synthetic checks are not evidence of real-market coverage or live use.
The acceptance matrix remains the complete scope, even when this suite passes.
"""
from copy import deepcopy
from datetime import date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pytest

from lqw.contracts import ResearchBlocked
from lqw.v04_inputs import Dataset, circ_mv_yuan
from lqw import v04_strategy as strategy_module
from lqw import v04_research as research_module


def dates(count, *, start=date(2026, 1, 1)):
    """Synthetic calendar: every listed day is explicitly a model session."""
    return [(start + timedelta(days=index)).isoformat() for index in range(count)]


def bar(sid, day, close="10", **changes):
    value = {"security_id": sid, "date": day, "open": str(close), "high": str(close),
             "low": str(close), "close": str(close), "volume": "1000", "amount": "10000",
             "adj_factor": "1", "suspended": False, "st": False, "delisting": False,
             "circ_mv": "500000", "circ_mv_unit": "wan_yuan"}
    value.update(changes)
    return value


def dataset(sids=("A",), count=3, *, evidence="synthetic"):
    calendar = dates(count)
    return {"evidence_kind": evidence, "calendar": calendar,
            "securities": [{"security_id": sid, "market": "SSE", "board": "MAIN",
                            "list_date": calendar[0], "membership_status": "known"} for sid in sids],
            "bars": [bar(sid, day, str(10 + index)) for sid in sids for index, day in enumerate(calendar)]}


def momentum():
    value = strategy_module.test_strategy("momentum")
    value["entry"]["window"] = 2
    value["exit"]["max_hold_days"] = None
    return value


def field_layer(uses, **rules):
    return {"factor": {"kind": "field", "field": "volume", "window": 1, "price_basis": "raw"},
            "uses": uses, **rules}


def independent_kdj(rows):
    """Small rational-number oracle, no product imports or Decimal recurrence."""
    highs = [Fraction(str(row["high"])) for row in rows]
    lows = [Fraction(str(row["low"])) for row in rows]
    closes = [Fraction(str(row["close"])) for row in rows]
    k = d = Fraction(50)
    j = None
    rsv = Fraction(50)
    for index, close in enumerate(closes[8:], start=8):
        low, high = min(lows[max(index - 8, 0):index + 1]), max(highs[max(index - 8, 0):index + 1])
        if high > low:
            rsv = 100 * (close - low) / (high - low)
        k = (rsv + 2 * k) / 3
        d = (k + 2 * d) / 3
        j = 3 * k - 2 * d
    return j


def assert_tf(actual, expected):
    actual, expected = Decimal(str(actual)), Decimal(expected.numerator) / Decimal(expected.denominator)
    assert abs(actual - expected) <= Decimal("1e-10") + Decimal("1e-8") * abs(expected)


@pytest.mark.parametrize("yi,wan,yuan,qualifies", [
    ("49.99", "499900", "4999000000", False),
    ("50", "500000", "5000000000", True),
    ("50.01", "500100", "5001000000", True),
])
def test_ac01_units_have_independent_exact_money_expectations(yi, wan, yuan, qualifies):
    for value, unit in [(yi, "yi_yuan"), (wan, "wan_yuan"), (yuan, "yuan")]:
        actual = circ_mv_yuan(value, unit)
        assert actual == Decimal(yuan)
        assert (actual >= Decimal("5000000000")) is qualifies


def test_ac02_and_ac05_unknown_membership_stays_in_denominator():
    value = dataset(("A", "B"), 2)
    value["securities"][0]["delist_date"] = "2026-02-01"
    value["securities"][1]["membership_status"] = "unknown"
    source = Dataset(value)
    assert source.membership("A", "2026-01-01")["status"] == "included"
    result = source.coverage(value["calendar"])
    assert result["expected"] == 4
    assert result["covered"] == 2
    assert result["counts"]["unknown_membership"] == 2
    assert not result["complete"]


def test_ac03_revision_order_uses_instants_not_timestamp_text():
    value = dataset(count=1, evidence="recorded")
    day = value["calendar"][0]
    old = bar("A", day, "10", revision="first", published_at=day + "T21:00:00+08:00",
              acquired_at=day + "T21:00:01+08:00", validated_at=day + "T21:00:02+08:00")
    revised = bar("A", day, "11", revision="revision", published_at=day + "T13:15:00Z",
                  acquired_at=day + "T21:15:01+08:00", validated_at=day + "T21:15:02+08:00")
    value["bars"] = [old, revised]
    assert Dataset(value).at("A", day, formal=True)["close"] == "11"


def test_ac03_conflicting_revisions_with_same_instant_cannot_be_selected_by_text():
    value = dataset(count=1, evidence="recorded")
    day = value["calendar"][0]
    common = {"acquired_at": day + "T21:15:01+08:00", "validated_at": day + "T21:15:02+08:00"}
    value["bars"] = [bar("A", day, "10", revision="a", published_at=day + "T21:15:00+08:00", **common),
                     bar("A", day, "11", revision="b", published_at=day + "T13:15:00Z", **common)]
    with pytest.raises(ResearchBlocked):
        Dataset(value).at("A", day, formal=True)


@pytest.mark.parametrize("field", ["published_at", "acquired_at", "validated_at"])
def test_ac03_each_late_dependency_is_outside_frozen_input(field):
    value = dataset(count=1, evidence="recorded")
    day = value["calendar"][0]
    value["bars"][0].update({key: day + "T21:29:00+08:00" for key in ("published_at", "acquired_at", "validated_at")})
    value["bars"][0][field] = day + "T21:30:01+08:00"
    assert Dataset(value).at("A", day, formal=True) is None


@pytest.mark.parametrize("time_field,value_field,value", [("adj_known_at", "adj_factor", "2"), ("state_known_at", "st", True)])
def test_ac03_late_field_cannot_ride_an_earlier_price_record(time_field, value_field, value):
    source = dataset(count=1, evidence="recorded")
    day = source["calendar"][0]
    source["bars"][0].update({key: day + "T21:00:00+08:00" for key in ("published_at", "acquired_at", "validated_at")})
    source["bars"][0].update({time_field: day + "T21:31:00+08:00", value_field: value})
    actual = Dataset(source).at("A", day, formal=True)
    assert actual is None or actual.get(value_field) is None


@pytest.mark.parametrize("count,expected_status,expected_bbi,expected_ma", [
    (59, "warmup", None, None), (60, "known", "54.875", "30.5"), (80, "known", "74.875", "50.5"),
])
def test_bbi_59_60_80_effective_bars_have_hand_calculated_means(count, expected_status, expected_bbi, expected_ma):
    rows = [bar("A", day, str(index + 1), high=str(index + 2), low=str(max(index, 0.5)))
            for index, day in enumerate(dates(count))]
    actual = strategy_module.bbi_indicators(rows, rows[-1]["date"])
    assert actual["status"] == expected_status
    assert actual["valid_bars"] == count
    if expected_bbi is not None:
        assert Decimal(actual["bbi"]) == Decimal(expected_bbi)
        assert Decimal(actual["ma60"]) == Decimal(expected_ma)
        assert_tf(actual["j"], independent_kdj(rows))


def test_bbi_window_is_last_80_effective_bars_not_last_80_dates():
    calendar = dates(101)
    rows = [bar("A", calendar[0], "1000000", high="1000001", low="999999")]
    for index in range(1, 101):
        effective_index = index if index <= 40 else index - 20
        rows.append(bar("A", calendar[index], str(max(effective_index, 1)),
                        high=str(max(effective_index, 1) + 1), low=str(max(effective_index - 1, 0.5)),
                        suspended=40 < index <= 60))
    actual = strategy_module.bbi_indicators(rows, calendar[-1])
    assert actual["valid_bars"] == 80
    assert Decimal(actual["bbi"]) == Decimal("74.875")
    assert Decimal(actual["ma60"]) == Decimal("50.5")


def test_bbi_constant_range_seeds_neutral_and_negative_j_is_not_clipped():
    calendar = dates(80)
    constant = [bar("A", day, "5") for day in calendar]
    result = strategy_module.bbi_indicators(constant, calendar[-1])
    assert Decimal(result["j"]) == 50 and result["status"] == "known"
    descending_end = [bar("A", day, "10" if index < 77 else "1", high="11", low="1")
                      for index, day in enumerate(calendar)]
    expected = independent_kdj(descending_end)
    assert expected < -13
    actual = strategy_module.bbi_indicators(descending_end, calendar[-1])
    assert_tf(actual["j"], expected)
    assert Decimal(actual["j"]) < -13


@pytest.mark.parametrize("bbi,ma,j,hit", [("2", "1", "-13", False), ("2", "1", "-13.0000000001", True),
                                         ("1", "1", "-14", False), ("1.0000000001", "1", "-14", True)])
def test_bbi_entry_threshold_equality_is_exact_decision(monkeypatch, bbi, ma, j, hit):
    source = dataset(count=60)
    context = Dataset(source).context(source["calendar"][-1])
    monkeypatch.setattr(strategy_module, "bbi_indicators", lambda *_args, **_kwargs:
                        {"status": "known", "bbi": bbi, "ma60": ma, "j": j, "reason": None})
    actual = strategy_module.evaluate_strategy(strategy_module.test_strategy("bbi_pullback"), context)
    assert bool(actual["base_hits"]) is hit


def test_ac10_display_only_does_not_change_candidate_order_or_targets():
    source = dataset(("A", "B", "C"))
    for row in source["bars"]:
        row["volume"] = {"A": "3", "B": "1", "C": "2"}[row["security_id"]]
    context = Dataset(source).context(source["calendar"][-1])
    baseline = strategy_module.evaluate_strategy(momentum(), context)
    variant = momentum()
    variant["factor_layers"] = [field_layer(["display"])]
    actual = strategy_module.evaluate_strategy(variant, context)
    project = lambda result: [(row["security_id"], row["target_weight"], row["anchors"]) for row in result["candidates"]]
    assert project(actual) == project(baseline)
    assert actual["base_order"] == baseline["base_order"] == ["A", "B", "C"]
    assert actual["exits"] == baseline["exits"] == []


def test_ac11_ranking_changes_priority_only_with_ties_stable():
    source = dataset(("A", "B", "C"))
    for row in source["bars"]:
        row["volume"] = {"A": "3", "B": "1", "C": "2"}[row["security_id"]]
    context = Dataset(source).context(source["calendar"][-1])
    variant = momentum()
    variant["factor_layers"] = [field_layer(["rank"], direction="descending")]
    actual = strategy_module.evaluate_strategy(variant, context)
    assert actual["base_order"] == ["A", "B", "C"]
    assert [row["security_id"] for row in actual["candidates"]] == ["A", "C", "B"]
    assert {row["target_weight"] for row in actual["candidates"]} == {"0.2"}


@pytest.mark.parametrize("unknown,passed", [(False, 20), (True, 19)])
def test_ac12_all_30_hits_survive_filter_trace_with_unknown_separate(unknown, passed):
    ids = tuple(f"S{index:02}" for index in range(30))
    source = dataset(ids)
    for row in source["bars"]:
        row["volume"] = "0" if row["security_id"] < "S10" else "1"
        if unknown and row["security_id"] == "S10":
            row["volume"] = None
    variant = momentum()
    variant["factor_layers"] = [field_layer(["filter"], filter={"operator": ">", "threshold": "0"})]
    actual = strategy_module.evaluate_strategy(variant, Dataset(source).context(source["calendar"][-1]))
    traces = actual["layer_results"][0]["rows"]
    assert len(actual["base_hits"]) == len(traces) == 30
    assert len(actual["candidates"]) == passed
    assert sum(row["filter_status"] == "excluded" for row in traces) == 10
    assert sum(row["filter_status"] == "unknown" for row in traces) == int(unknown)


def test_p0_03_close_only_factor_does_not_require_unused_high_low():
    source = dataset(count=3)
    for row in source["bars"]:
        row["high"] = row["low"] = None
    context = Dataset(source).context(source["calendar"][-1])
    actual = strategy_module.compute_factor({"kind": "momentum", "window": 2, "price_basis": "raw"}, context)
    assert actual["A"]["status"] == "known"
    assert Decimal(actual["A"]["value"]) == Decimal("0.2")


def test_p0_03_current_field_factor_does_not_depend_on_older_history_gap():
    source = dataset(count=5)
    source["bars"] = [row for row in source["bars"] if row["date"] != source["calendar"][1]]
    context = Dataset(source).context(source["calendar"][-1])
    assert context["history_gaps"]["A"] == [source["calendar"][1]]
    actual = strategy_module.compute_factor({"kind": "field", "field": "close", "window": 1, "price_basis": "raw"}, context)
    assert actual["A"]["status"] == "known"
    assert Decimal(actual["A"]["value"]) == Decimal("14")


def test_ac14_macro_denial_runs_old_bound_exit_without_scanning(monkeypatch):
    source = dataset(count=63)
    source["bars"][-1]["adj_factor"] = None
    context = Dataset(source).context(source["calendar"][-1])
    old = strategy_module.normalize_strategy(strategy_module.test_strategy("bbi_pullback"))
    new = momentum()
    lot = {"lot_id": "V1-lot", "security_id": "A", "quantity": 1000, "buy_date": source["calendar"][0],
           "buy_price": "10", "exit_version": old["version"], "anchors": {}}
    def forbidden_scan(*_args, **_kwargs):
        raise AssertionError("宏观不允许时实际调用了新增机会扫描")
    monkeypatch.setattr(strategy_module, "_entry", forbidden_scan)
    actual = strategy_module.evaluate_strategy(new, context, lots=[lot], exit_definitions={old["version"]: old},
                                               macro={"mode": "linked", "status": "deny", "date": context["date"], "rule_version": "M1"})
    assert actual["scan_started"] is False
    assert actual["base_hits"] == actual["candidates"] == []
    assert actual["exits"] == [{"lot_id": "V1-lot", "quantity": 1000, "reason": "time"}]
    assert "stop_loss_anchor_missing" in actual["exit_checks"][0]["unknown"]


@pytest.mark.parametrize("low,close,expected", [("9.80", "10.99", []), ("9.7999999999", "10.99", ["stop_loss"]),
                                               ("9.80", "11.00", ["take_profit"])])
def test_bbi_exit_thresholds_do_not_borrow_numeric_tolerance(low, close, expected):
    source = dataset(count=1)
    source["bars"] = [bar("A", source["calendar"][0], close, low=low)]
    context = Dataset(source).context(source["calendar"][-1])
    spec = strategy_module.test_strategy("bbi_pullback")
    spec["exit"].update(trend_exit=False, max_hold_days=None, risk_exit=False)
    lot = {"lot_id": "L", "security_id": "A", "quantity": 100, "buy_price": "10",
           "buy_date": context["date"], "anchors": {"signal_low": "10", "signal_adj_factor": "1", "buy_adj_factor": "1"}}
    rows, proposals = strategy_module.evaluate_exits(strategy_module.normalize_strategy(spec), context, [lot])
    assert rows[0]["reasons"] == expected
    assert len(proposals) == bool(expected)


def test_bbi_63rd_session_paused_waits_but_resume_counts_suspended_sessions():
    source = dataset(count=64)
    source["bars"][62]["suspended"] = True
    parsed = Dataset(source)
    spec = strategy_module.test_strategy("bbi_pullback")
    spec["exit"].update(stop_loss_multiple=None, take_profit_multiple=None, trend_exit=False, risk_exit=False)
    spec = strategy_module.normalize_strategy(spec)
    lot = {"lot_id": "L", "security_id": "A", "quantity": 100, "buy_date": source["calendar"][0]}
    rows, proposals = strategy_module.evaluate_exits(spec, parsed.context(source["calendar"][62]), [lot])
    assert rows[0]["paused"] is True and proposals == []
    rows, proposals = strategy_module.evaluate_exits(spec, parsed.context(source["calendar"][63]), [lot])
    assert rows[0]["reasons"] == ["time"]
    assert proposals == [{"lot_id": "L", "quantity": 100, "reason": "time"}]


def research_registration(source, *, scope="declared_subset"):
    return {"question": "原价一日动量是否与次日收益同向", "hypothesis": "正向关系待验证",
            "control": "相同股票和日期的原始标签", "seen_history": "合成资料无投资结论",
            "selection_process": "预先指定夹具不搜索", "conclusion_policy": "保留无效和反例",
            "start_date": source["calendar"][1], "end_date": source["calendar"][1],
            "scope": scope, "groups": 3,
            "label": {"horizon": 1, "as_of": source["calendar"][-1], "definition": "next_open_raw_close"}}


def test_ac15_rank_ic_uses_exact_order_before_float_correlation():
    # These are three distinct Decimal values, although all round to float(1).
    rows = [{"date": "2026-01-02", "security_id": sid, "factor_status": "known",
             "factor_value": value, "label_status": "mature", "label_value": ret}
            for sid, value, ret in [("A", "1", "0.1"), ("B", "1.00000000000000001", "0.2"),
                                    ("C", "1.00000000000000002", "0.3")]]
    actual = research_module.diagnostics(rows, groups=3)
    assert actual["daily"][0]["status"] == "calculated"
    assert actual["daily"][0]["rank_ic"] == pytest.approx(1)
    assert actual["daily"][0]["high_minus_low"] == "0.2"


def test_p0_03_complete_factor_study_requires_its_fields_not_all_ohlc():
    source = dataset(("A", "B", "C"), count=4)
    for row in source["bars"]:
        row["high"] = row["low"] = None
    actual = research_module.factor_study(source, {"kind": "momentum", "window": 1, "price_basis": "raw"},
                                         research_registration(source))
    assert all(row["factor_status"] == "known" and row["label_status"] == "mature" for row in actual["rows"])
    assert actual["status"] == "completed"
    assert actual["coverage"]["complete"] is True


def test_ac05_empty_scope_evidence_cannot_prove_full_shanghai_shenzhen():
    source = dataset(("A", "B", "C"), count=4)
    source["full_shsz_membership_evidence"] = {}
    actual = research_module.factor_study(source, {"kind": "momentum", "window": 1, "price_basis": "raw"},
                                         research_registration(source, scope="declared_full_shsz"))
    assert actual["full_declared_scope_complete"] is False
    assert actual["scope_evidence_missing"] is True


def test_ac22_live_plan_cannot_be_published_before_its_input_exists(tmp_path):
    from lqw import v04_execution as execution
    from lqw.store import Store

    class BeforeInputs(execution._Runtime):
        def now(self):
            return datetime.fromisoformat("2026-01-01T12:00:00+08:00")

    store = Store(tmp_path)
    config = {"model": "strict_b", "cash_policy": "skip", "commission_rate": "0", "minimum_commission": "0",
              "slippage_bps": "0", "max_positions": 10, "max_buy_securities": 5, "max_single_weight": "1"}
    account = execution.create_account(store, account_id="no-future-input", initial_cash="10000", execution_config=config,
                                       strategy_family_id="counterexample", mode="live", evidence="recorded")
    rule = {"identity": "explicit-fixture-rule", "buy_min": 100, "buy_step": 100, "sell_step": 100,
            "stamp_tax_sell": "0", "transfer_fee": "0", "t_plus": 1, "price_tick": "0.01", "sell_odd_lot": True}
    times = {"published_at": "2026-01-02T16:00:00+08:00", "acquired_at": "2026-01-02T20:00:00+08:00",
             "validated_at": "2026-01-02T21:00:00+08:00"}
    draft = execution.freeze_plan(account, signal_date="2026-01-02", execute_date="2026-01-05", buys=[
        {"security_id": "A", "target_weight": "0.1", "reason": "fixture"}], sells=[],
        market_by_sid={"A": {"close": "10", "upper_price": "11", "rule": rule, "eligible": True,
                              "known_at": times["published_at"], **times}}, strategy_version="v1", exit_version="v1",
        input_manifest={"id": "future-record", "evidence_type": "recorded", "sources": [{"id": "source", **times}]}, mode="live")
    with pytest.raises(ResearchBlocked):
        execution.publish_plan(store, draft, business_event_id="future-publication", _runtime=BeforeInputs())


def service_fixture(count=5):
    source = dataset(count=count, evidence="recorded")
    rule = {"identity": "explicit-fixture-rule", "buy_min": 100, "buy_step": 100, "sell_step": 100,
            "stamp_tax_sell": "0", "transfer_fee": "0", "t_plus": 1, "price_tick": "0.01", "sell_odd_lot": True}
    for index, row in enumerate(source["bars"]):
        day = row["date"]
        times = {"known_at": day + "T16:00:00+08:00", "acquired_at": day + "T20:00:00+08:00", "validated_at": day + "T21:00:00+08:00"}
        row.update(rule=rule, published_at=times["known_at"], **times)
        row["rule_evidence"] = {"effective_from": source["calendar"][0], "effective_to": source["calendar"][-1],
                                "known_at": source["calendar"][0] + "T08:00:00+08:00",
                                "source_refs": ["explicit-synthetic-rule-for-adversarial-test"]}
        row.update(limit_up="20", limit_down="1")
        if index + 1 < len(source["calendar"]):
            row["next_session"] = {"execute_date": source["calendar"][index+1], "reference_price": row["close"],
                                    "upper_price": "20", "lower_price": "1", "rule": rule, **times}
    return source


def service_account(store, spec, source, *, lots=None):
    from lqw import v04_service as service
    from lqw import v04_execution as execution
    spec = strategy_module.normalize_strategy(spec)
    service.save_strategy(store, spec)
    execution.create_account(store, account_id="integration-audit", initial_cash="10000", initial_lots=lots,
        execution_config=strategy_module.execution_configuration(spec), strategy_family_id=spec["family_id"],
        evidence="recorded", mode="historical_replay")
    return spec


def test_ac14_stale_macro_allow_cannot_add_risk_via_position_management(tmp_path):
    from lqw import v04_service as service
    from lqw.store import Store
    source, spec = service_fixture(), momentum()
    spec["portfolio"].update(add_to_existing=True, max_single_weight="0.6")
    spec["factor_layers"] = [field_layer(["position"], position={"intercept": "0.5", "slope": "0", "min": "0", "max": "0.6", "rebalance_existing": True})]
    spec = strategy_module.normalize_strategy(spec)
    lot = {"lot_id": "prior-lot", "security_id": "A", "quantity": 100, "buy_date": source["calendar"][0],
           "sellable_date": source["calendar"][1], "fill_price": "10", "strategy_version": spec["version"], "exit_version": spec["version"], "anchors": {}}
    store = Store(tmp_path)
    service_account(store, spec, source, lots=[lot])
    day = source["calendar"][2]
    actual = service.prepare_day(store, Dataset(source), spec, "integration-audit", day,
        macro={"mode": "linked", "status": "allow", "date": source["calendar"][1], "rule_version": "yesterday-only"})
    assert actual["evaluation"]["scan_started"] is False
    assert not [order for order in actual["draft"]["orders"] if order["side"] == "buy"]


def test_ac03_later_open_revision_cannot_rewrite_historical_execution(tmp_path):
    from lqw import v04_service as service
    from lqw import v04_execution as execution
    from lqw.store import Store
    source, spec = service_fixture(), momentum()
    spec["execution"]["slippage_bps"] = "0"
    store = Store(tmp_path)
    spec = service_account(store, spec, source)
    day, execute_date = source["calendar"][2:4]
    prepared = service.prepare_day(store, Dataset(source), spec, "integration-audit", day)
    assert len(prepared["draft"]["orders"]) == 1
    execution.publish_plan(store, prepared["draft"], business_event_id="original-frozen-plan")
    # A correction published the day after E must not erase E's recorded open.
    revised = deepcopy(source["bars"][3])
    revised.update(revision="future-correction", open="100", high="100", close="100", low="100",
                   published_at=source["calendar"][4] + "T16:00:00+08:00",
                   acquired_at=source["calendar"][4] + "T20:00:00+08:00", validated_at=source["calendar"][4] + "T21:00:00+08:00")
    source["bars"].append(revised)
    actual = service.execute_day(store, Dataset(source), "integration-audit", execute_date, event_id="opening")
    assert len(actual["fills"]) == 1
    assert actual["fills"][0]["open_price"] == "13"


def test_ac26_real_python_old_exit_version_keeps_its_lots_and_state():
    source = dataset(("A", "B"), count=3)
    context = Dataset(source).context(source["calendar"][-1])
    old = momentum()
    old.update(kind="python", source='''def evaluate(context, parameters, state):
    assert context["phase"] == "position_management"
    assert context["securities"] == ["A", "B"]
    assert set(context["history"]) == {"A", "B"}
    assert [lot["lot_id"] for lot in context["lots"]] == ["old-lot"]
    return {"exits": [{"lot_id": "old-lot", "quantity": 100, "reason": "old-custom-exit"}],
            "state": {"counter": state.get("counter", 0) + 1}}
''')
    old = strategy_module.normalize_strategy(old)
    new = momentum()
    new.update(kind="python", source='''def evaluate(context, parameters, state):
    raise AssertionError("新代码不能在宏观禁止时扫描或接管旧仓")
''')
    new = strategy_module.normalize_strategy(new)
    lot = {"lot_id": "old-lot", "security_id": "A", "quantity": 100, "buy_date": source["calendar"][0],
           "fill_price": "10", "strategy_version": old["version"], "exit_version": old["version"], "anchors": {}}
    actual = strategy_module.evaluate_strategy(new, context, lots=[lot], exit_definitions={old["version"]: old},
        macro={"mode": "linked", "status": "deny", "date": context["date"], "rule_version": "denied"},
        state={"entry_by_version": {new["version"]: {"new_counter": 8}}, "exit_by_version": {old["version"]: {"counter": 2}}})
    assert actual["scan_started"] is False
    assert actual["exits"] == [{"lot_id": "old-lot", "quantity": 100, "reason": "old-custom-exit"}]
    assert actual["state"] == {"entry_by_version": {new["version"]: {"new_counter": 8}}, "exit_by_version": {old["version"]: {"counter": 3}}}


def test_ac29_backtest_recovers_after_committed_day_without_restarting_ledger(tmp_path):
    from lqw import v04_service as service
    from lqw.store import Store
    source, spec = service_fixture(), momentum()
    study = research_registration(source)
    study.update(start_date=source["calendar"][2], end_date=source["calendar"][4])
    store = Store(tmp_path / "resumed")
    count = 0
    def cancel_after_two_days():
        nonlocal count
        count += 1
        return count == 3
    with pytest.raises(ResearchBlocked) as interrupted:
        service.backtest(store, Dataset(source), spec, study, account_id="recover-same-account", initial_cash="10000", cancelled=cancel_after_two_days)
    assert interrupted.value.code == "cancelled"
    resumed = service.backtest(store, Dataset(source), spec, study, account_id="recover-same-account", initial_cash="10000")
    fresh = service.backtest(Store(tmp_path / "uninterrupted"), Dataset(source), spec, study, account_id="recover-same-account", initial_cash="10000")
    assert resumed["economic_account"] == fresh["economic_account"]
    assert resumed["metrics"] == fresh["metrics"]
    assert resumed["equity_curve"] == fresh["equity_curve"]
    # Independent cash oracle: 100 * rounded(13 * 1.0015) + min commission 5
    # = 1307 debit; end cash 8693 plus 100 shares * final close 14 = 10093.
    assert resumed["account"]["cash"] == "8693.00"
    assert resumed["metrics"]["ending_equity"] == "10093.00"
    assert resumed["metrics"]["net_return"] == "0.0093"
    assert resumed["metrics"]["total_fees"] == "5.00"


def test_ac03_python_context_cannot_see_later_delisting_metadata_or_next_session_terms():
    source = service_fixture()
    day, later = source["calendar"][2:4]
    source["securities"][0].update(delist_date="2026-03-01", delist_known_at="2026-02-25T16:00:00+08:00")
    terms = source["bars"][2]["next_session"]
    terms.update(known_at=later + "T16:00:00+08:00", published_at=later + "T16:00:00+08:00",
                 acquired_at=later + "T20:00:00+08:00", validated_at=later + "T21:00:00+08:00", reference_price="999")
    context = Dataset(source).context(day, formal=True)
    assert context["security_metadata"]["A"].get("delist_date") is None
    assert not context["current"]["A"].get("next_session")
    assert not context["history"]["A"][-1].get("next_session")


@pytest.fixture
def v04_api_client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from lqw.app import create_app
    from lqw.security import SessionGuard, Keychain
    from lqw.store import Store
    monkeypatch.setattr(Keychain, "status", lambda _: {"configured": False, "status": "audit-no-credentials"})
    store, guard = Store(tmp_path / "api-audit"), SessionGuard("127.0.0.1:8765")
    with TestClient(create_app(store, guard, environment={"synthetic": True}), base_url=guard.origin) as client:
        assert client.get("/api/v1/v04/state").status_code == 403
        session = client.post("/api/v1/session", json={"nonce": guard.bootstrap_nonce}, headers={"Origin": guard.origin})
        assert session.status_code == 200
        client.headers.update({"Origin": guard.origin, "X-CSRF-Token": session.json()["csrf"]})
        yield client, store


def test_ac07_ac30_api_manual_python_factor_worker_and_complete_31_row_export(v04_api_client):
    import csv
    import io
    from lqw.worker import execute_task
    client, store = v04_api_client
    templates = client.get("/api/v1/v04/templates").json()
    source = dataset(tuple(f"S{i:02}" for i in range(31)), count=3)
    uploaded = client.post("/api/v1/v04/datasets", json={"dataset": source})
    assert uploaded.status_code == 200, uploaded.text
    repeated = client.post("/api/v1/v04/datasets", json={"dataset": source})
    assert repeated.json()["id"] == uploaded.json()["id"]
    queued = client.post("/api/v1/v04/research", json={"type": "factor", "dataset_id": uploaded.json()["id"],
                         "factor": templates["python_factor"], "study": research_registration(source)})
    assert queued.status_code == 200, queued.text
    task = store.claim("independent-audit")
    assert task["id"] == queued.json()["id"]
    execute_task(store, task["id"])
    finished = store.task(task["id"])
    assert finished["status"] == "succeeded", finished
    record = client.get("/api/v1/v04/runs/" + finished["result"]["id"]).json()
    assert record["result"]["status"] == "completed"
    assert len(record["result"]["rows"]) == 31
    assert all(row["factor_value"] == "11" for row in record["result"]["rows"])
    exported = client.get("/api/v1/v04/runs/" + record["id"] + "/export", params={"table": "rows", "status": "known"})
    assert exported.status_code == 200 and exported.headers["x-export-row-count"] == "31"
    rows = list(csv.DictReader(io.StringIO(exported.text.lstrip("\ufeff"))))
    assert len(rows) == 31
    assert {row["security_id"] for row in rows} == {f"S{i:02}" for i in range(31)}


def test_ac07_api_duplicate_keys_and_cross_origin_do_not_create_outputs(v04_api_client):
    client, store = v04_api_client
    assert client.post("/api/v1/v04/strategies", content='{"definition": {}, "definition": {}}',
                       headers={"Content-Type": "application/json"}).status_code == 400
    assert client.post("/api/v1/v04/datasets", json={"dataset": dataset()}, headers={"Origin": "https://example.invalid"}).status_code == 403
    assert store.tasks() == []
    assert list(store.iter_documents("v04_strategy")) == []
    assert list(store.iter_documents("v04_dataset")) == []


def test_ac25_api_worker_receipt_failure_retries_original_committed_daily(v04_api_client, monkeypatch):
    from lqw.worker import execute_task
    from lqw import v04_execution as execution
    client, store = v04_api_client
    source = service_fixture()
    uploaded = client.post("/api/v1/v04/datasets", json={"dataset": source}).json()
    saved = client.post("/api/v1/v04/strategies", json={"definition": momentum()}).json()
    created = client.post("/api/v1/v04/accounts", json={"strategy_id": saved["id"], "account_id": "daily-receipt-audit", "initial_cash": "10000", "mode": "historical_replay"})
    assert created.status_code == 200, created.text
    body = {"account_id": "daily-receipt-audit", "dataset_id": uploaded["id"], "date": source["calendar"][2]}
    queued = client.post("/api/v1/v04/daily", json=body).json()
    assert client.post("/api/v1/v04/daily", json=body).json()["id"] == queued["id"]
    original = store.publish_result
    tripped = False
    def fail_once(task_id, *args, **kwargs):
        nonlocal tripped
        if task_id == queued["id"] and not tripped:
            tripped = True
            raise RuntimeError("synthetic interruption after durable daily publication")
        return original(task_id, *args, **kwargs)
    monkeypatch.setattr(store, "publish_result", fail_once)
    task = store.claim("independent-audit")
    execute_task(store, task["id"])
    assert store.task(task["id"])["status"] == "failed"
    before = execution.get_account(store, body["account_id"])
    assert len(before["active_plans"]) == 1
    retried = client.post("/api/v1/tasks/" + task["id"] + "/retry", json={})
    assert retried.status_code == 200, retried.text
    task2 = store.claim("independent-audit-retry")
    execute_task(store, task2["id"])
    assert store.task(task2["id"])["status"] == "succeeded", store.task(task2["id"])
    assert execution.get_account(store, body["account_id"]) == before
    assert len(list(store.iter_documents("v04_daily"))) == 1
    assert len(list(store.iter_documents("v04_plan"))) == 1


def test_ac27_entitlement_and_payment_preserve_equity_but_not_available_cash(tmp_path):
    from lqw import v04_execution as execution
    from lqw import v04_service as service
    from lqw.store import Store
    source = service_fixture()
    day, paid_day = source["calendar"][2:4]
    for row in source["bars"]:
        if row["date"] in {day, paid_day}:
            row.update(open="9", high="9", low="9", close="9")
    spec = strategy_module.normalize_strategy(momentum())
    lot = {"lot_id": "ex-dividend-lot", "security_id": "A", "quantity": 100, "buy_date": source["calendar"][0],
           "sellable_date": source["calendar"][1], "fill_price": "10", "strategy_version": spec["version"], "exit_version": spec["version"], "anchors": {}}
    store = Store(tmp_path)
    execution.create_account(store, account_id="dividend-audit", initial_cash="0", initial_lots=[lot], execution_config=strategy_module.execution_configuration(spec),
                             strategy_family_id=spec["family_id"], evidence="recorded", mode="historical_replay")
    entitlement = {"kind": "cash_dividend_entitlement", "event_id": "entitlement", "date": day, "security_id": "A", "source_refs": ["fixture-register"],
                   "entitlement_source": "fixture-100-shares", "entitlement_quantity": 100, "cash_per_share": "1"}
    confirmed = execution.record_account_event(store, "dividend-audit", entitlement, business_event_id="confirm")["account"]
    assert confirmed["cash"] == "0.00"
    assert confirmed["receivables"]["entitlement"]["remaining_amount"] == "100.00"
    assert service.valuation(confirmed, Dataset(source).context(day))["equity"] == "1000.00"
    payment = {"kind": "cash_dividend_payment", "event_id": "payment", "date": paid_day, "security_id": "A", "source_refs": ["fixture-payment"],
               "entitlement_event_id": "entitlement", "amount": "100", "payment_source": "fixture-credit"}
    paid = execution.record_account_event(store, "dividend-audit", payment, business_event_id="pay")["account"]
    assert paid["cash"] == "100.00"
    assert paid["receivables"]["entitlement"]["remaining_amount"] == "0.00"
    assert service.valuation(paid, Dataset(source).context(paid_day))["equity"] == "1000.00"


def test_ac24_late_acquisition_of_original_open_can_record_later_simulation(tmp_path):
    from lqw import v04_service as service
    from lqw import v04_execution as execution
    from lqw.store import Store
    source, spec = service_fixture(), momentum()
    spec["execution"]["slippage_bps"] = "0"
    store = Store(tmp_path)
    spec = service_account(store, spec, source)
    signal_day, opening_day, acquired_day = source["calendar"][2:5]
    prepared = service.prepare_day(store, Dataset(source), spec, "integration-audit", signal_day)
    execution.publish_plan(store, prepared["draft"], business_event_id="before-open")
    source["bars"][3].update(acquired_at=acquired_day + "T20:00:00+08:00", validated_at=acquired_day + "T21:00:00+08:00")
    actual = service.execute_day(store, Dataset(source), "integration-audit", opening_day, event_id="computed-later")
    assert len(actual["fills"]) == 1
    assert actual["fills"][0]["open_price"] == "13"
    assert actual["simulation_time"] == opening_day + "T09:30:00+08:00"
    assert actual["real_time_execution_claimed"] is False


def test_ac26_api_activate_pause_rollback_keeps_old_batch_exit_ownership(v04_api_client):
    from lqw import v04_execution as execution
    from lqw.worker import execute_task
    client, store = v04_api_client
    source = service_fixture(count=7)
    v1, v2 = momentum(), momentum()
    v1["exit"]["max_hold_days"] = 2
    v1["portfolio"]["max_single_weight"] = "0.6"
    v2["exit"]["max_hold_days"] = 100
    v2["portfolio"].update(target_weight="0.5", max_single_weight="0.6", add_to_existing=True)
    old = client.post("/api/v1/v04/strategies", json={"definition": v1}).json()
    new = client.post("/api/v1/v04/strategies", json={"definition": v2}).json()
    data = client.post("/api/v1/v04/datasets", json={"dataset": source}).json()
    created = client.post("/api/v1/v04/accounts", json={"strategy_id": old["id"], "account_id": "version-lifecycle", "initial_cash": "10000", "mode": "historical_replay"})
    assert created.status_code == 200, created.text
    def run(endpoint, day):
        response = client.post("/api/v1/v04/" + endpoint, json={"account_id": "version-lifecycle", "dataset_id": data["id"], "date": day})
        assert response.status_code == 200, response.text
        task = store.claim("version-lifecycle-audit")
        assert task["id"] == response.json()["id"]
        execute_task(store, task["id"])
        finished = store.task(task["id"])
        assert finished["status"] == "succeeded", finished
        return store.get_document(finished["result"]["id"])
    def activation(action, day, strategy_id=None):
        body = {"action": action, "effective_date": day, "reason": "独立版本批次验收"}
        if strategy_id:
            body["strategy_id"] = strategy_id
        response = client.post("/api/v1/v04/accounts/version-lifecycle/activation", json=body)
        assert response.status_code == 200, response.text
        assert response.json()["existing_lots_rebound"] is False
        return response.json()
    days = source["calendar"]
    run("daily", days[2]); run("execute", days[3])
    first = execution.get_account(store, "version-lifecycle")["lots"]
    assert len(first) == 1 and first[0]["quantity"] == 100 and first[0]["exit_version"] == old["version"]
    old_lot_id = first[0]["lot_id"]
    activation("activate", days[3], new["id"])
    run("daily", days[3]); run("execute", days[4])
    second = execution.get_account(store, "version-lifecycle")["lots"]
    assert {(lot["exit_version"], lot["quantity"]) for lot in second} == {(old["version"], 100), (new["version"], 200)}
    activation("pause", days[4])
    paused = run("daily", days[4])
    assert paused["evaluation"]["scan_started"] is False
    assert paused["evaluation"]["candidates"] == []
    orders = paused["draft"]["orders"]
    assert [(o["side"], o["lot_id"], o["quantity"], o["exit_version"]) for o in orders] == [("sell", old_lot_id, 100, old["version"])]
    run("execute", days[5])
    held = execution.get_account(store, "version-lifecycle")["lots"]
    assert len(held) == 1 and held[0]["quantity"] == 200 and held[0]["exit_version"] == new["version"]
    rolled = activation("rollback", days[5], old["id"])
    assert rolled["previous_strategy_id"] == new["id"]
    assert execution.get_account(store, "version-lifecycle")["lots"] == held
    # Restore the API-produced plans, activations and both strategy versions to
    # a new location, then independently compare exact account/event results.
    from lqw.migration import export_workspace, import_workspace
    from lqw import v04_service as service
    from lqw.store import Store
    import zipfile
    before = execution.replay_account(store, "version-lifecycle")
    store.set_meta("credential_tushare", "INDEPENDENT_FAKE_CREDENTIAL_MUST_NOT_EXPORT")
    archive = export_workspace(store)
    with zipfile.ZipFile(archive["path"]) as package:
        assert b"INDEPENDENT_FAKE_CREDENTIAL_MUST_NOT_EXPORT" not in package.read("workspace.sqlite3")
    restored = import_workspace(archive["path"], store.root.parent / "independent-restored")
    target = Store(restored["path"])
    assert execution.replay_account(target, "version-lifecycle") == before
    assert service.load_dataset(target, data["id"]).identity == data["dataset_sha256"]
    assert service.active_version(target, "version-lifecycle", days[5])["strategy_id"] == old["id"]


def test_ac03_future_buy_adjustment_anchor_cannot_trigger_an_earlier_exit(tmp_path):
    from lqw import v04_execution as execution
    from lqw import v04_service as service
    from lqw.store import Store
    source, spec = service_fixture(), momentum()
    spec["price_basis"] = "adjusted"
    spec["exit"].update(take_profit_multiple="1.10", risk_exit=False)
    source["bars"][3].update(adj_factor="2", adj_known_at="2026-02-01T16:00:00+08:00")
    source["bars"][4].update(open="100", high="100", low="100", close="100")
    store = Store(tmp_path)
    spec = service_account(store, spec, source)
    signal_day, opening_day, check_day = source["calendar"][2:5]
    prepared = service.prepare_day(store, Dataset(source), spec, "integration-audit", signal_day)
    execution.publish_plan(store, prepared["draft"], business_event_id="buy-before-anchor-known")
    traded = service.execute_day(store, Dataset(source), "integration-audit", opening_day, event_id="opening")
    assert len(traded["fills"]) == 1  # Missing adjustment does not alter raw execution.
    lots = traded["account"]["lots"]
    checks, exits = strategy_module.evaluate_exits(spec, Dataset(source).context(check_day), lots)
    assert exits == []
    assert checks[0]["status"] == "unknown"
    assert any("take_profit" in reason for reason in checks[0]["unknown"])


def test_ac23_old_pending_sell_keeps_frozen_fee_and_slippage_after_version_config_change(tmp_path):
    from lqw import v04_execution as execution
    from lqw import v04_service as service
    from lqw.store import Store
    source, spec = service_fixture(), momentum()
    spec["execution"].update(slippage_bps="0", minimum_commission="5")
    spec["exit"]["max_hold_days"] = 2
    spec = strategy_module.normalize_strategy(spec)
    old_lot = {"lot_id": "pending-old-version", "security_id": "A", "quantity": 100, "buy_date": source["calendar"][0],
               "sellable_date": source["calendar"][1], "fill_price": "10", "strategy_version": spec["version"], "exit_version": spec["version"], "anchors": {}}
    source["bars"][3]["suspended"] = True
    store = Store(tmp_path)
    spec = service_account(store, spec, source, lots=[old_lot])
    signal_day, blocked_day, resume_day = source["calendar"][2:5]
    prepared = service.prepare_day(store, Dataset(source), spec, "integration-audit", signal_day)
    execution.publish_plan(store, prepared["draft"], business_event_id="old-exit")
    first = service.execute_day(store, Dataset(source), "integration-audit", blocked_day, event_id="suspended")
    assert first["fills"] == [] and len(first["account"]["pending_sells"]) == 1
    new_config = strategy_module.execution_configuration(spec)
    new_config.update(minimum_commission="50", slippage_bps="100")
    execution.configure_account(store, "integration-audit", new_config, business_event_id="new-config", effective_date=blocked_day)
    resumed = service.execute_day(store, Dataset(source), "integration-audit", resume_day, event_id="resumed")
    assert len(resumed["fills"]) == 1
    fill = resumed["fills"][0]
    assert fill["fill_price"] == "14.00"
    assert fill["fees"]["commission"] == "5.00"
    assert resumed["account"]["cash"] == "11395.00"  # 10000 + 100 * 14 - 5
    assert resumed["account"]["lots"] == [] and resumed["account"]["pending_sells"] == {}


def test_ac02_future_listing_is_outside_historical_denominator_without_exposing_its_date():
    source = dataset(("A", "FUTURE_IPO"), count=3)
    source["securities"][1]["list_date"] = "2026-02-01"
    source["bars"] = [row for row in source["bars"] if row["security_id"] != "FUTURE_IPO"]
    parsed = Dataset(source)
    day = source["calendar"][0]
    assert parsed.membership("FUTURE_IPO", day)["status"] == "excluded"
    assert parsed.coverage([day])["expected"] == 1
    assert parsed.context(day)["security_metadata"]["FUTURE_IPO"].get("list_date") is None



def test_ac26_python_entry_state_isolated_across_versions_and_rollback():
    data = dataset(("A",), count=3)
    context = Dataset(data).context(data["calendar"][-1])
    code = '''def evaluate(context, parameters, state):
    assert context["phase"] == "new_opportunities"
    assert state.get("owner", parameters["owner"]) == parameters["owner"]
    assert "legacy_sentinel" not in state
    return {"candidates": [], "state": {"owner": parameters["owner"], "counter": state.get("counter", 0) + 1}}
'''
    first, second = momentum(), momentum()
    first.update(kind="python", source=code, parameters={"owner": "V1"})
    second.update(kind="python", source=code, parameters={"owner": "V2"})
    first = strategy_module.normalize_strategy(first)
    second = strategy_module.normalize_strategy(second)
    state = {"entry": {"legacy_sentinel": 999},
             "entry_by_version": {first["version"]: {"owner": "V1", "counter": 5}}}
    one = strategy_module.evaluate_strategy(first, context, state=state)
    two = strategy_module.evaluate_strategy(second, context, state=one["state"])
    rollback = strategy_module.evaluate_strategy(first, context, state=two["state"])
    assert one["state"]["entry_by_version"] == {first["version"]: {"owner": "V1", "counter": 6}}
    assert two["state"]["entry_by_version"] == {
        first["version"]: {"owner": "V1", "counter": 6}, second["version"]: {"owner": "V2", "counter": 1}}
    assert rollback["state"]["entry_by_version"] == {
        first["version"]: {"owner": "V1", "counter": 7}, second["version"]: {"owner": "V2", "counter": 1}}


def test_ac30_metrics_use_same_initial_to_close_periods_for_sharpe_and_annualization():
    from lqw.v04_reports import metrics
    actual = metrics([{"date": "2026-01-01", "equity": "110"}, {"date": "2026-01-02", "equity": "99"}],
                     [], "100", {"max_drawdown": "0.1", "total_fees": "0", "ending_equity": "99"})
    # Two actual periods: +10%, -10%. Arithmetic mean and Sharpe are zero;
    # annualized compound return uses those same two periods.
    assert actual["return_period_count"] == 2
    assert abs(actual["sharpe"]) < 1e-12
    assert actual["annualized_return"] == pytest.approx(0.99 ** 126 - 1)


def test_ac30_metrics_use_released_ledger_cost_after_share_conversion():
    from lqw.v04_reports import metrics
    curves = [{"date": "2026-01-01", "equity": "1000"}, {"date": "2026-01-02", "equity": "1000"},
              {"date": "2026-01-03", "equity": "1085"}]
    fills = [
        {"side": "buy", "lot_id": "original-100-shares", "order_id": "buy", "quantity": 100,
         "notional": "1000", "fees": {"commission": "5"}, "date": "2026-01-01"},
        # A 2-for-1 conversion means 40/200 shares release 201, not 402.
        {"side": "sell", "lot_id": "original-100-shares", "order_id": "sell1", "quantity": 40,
         "notional": "220", "fees": {"commission": "5"}, "date": "2026-01-02", "buy_date": "2026-01-01",
         "cost_basis_released": "201", "realized_price_pnl": "14"},
        {"side": "sell", "lot_id": "original-100-shares", "order_id": "sell2", "quantity": 160,
         "notional": "880", "fees": {"commission": "5"}, "date": "2026-01-03", "buy_date": "2026-01-01",
         "cost_basis_released": "804", "realized_price_pnl": "71"}]
    actual = metrics(curves, fills, "1000", {"max_drawdown": "0", "total_fees": "15", "ending_equity": "1085"})
    assert [Decimal(r["net_price_pnl"]) for r in actual["realized_trade_details"]] == [Decimal(14), Decimal(71)]
    assert actual["realized_trade_unknown"] == []
    assert actual["realized_win_rate"] == 1
    assert actual["average_holding_sessions"] == 1.5


def test_ac30_metrics_do_not_guess_legacy_cost_after_share_conversion():
    from lqw.v04_reports import metrics
    fills = [
        {"side": "buy", "lot_id": "converted", "order_id": "buy", "quantity": 100, "notional": "1000",
         "fees": {"commission": "5"}, "date": "2026-01-01"},
        {"side": "sell", "lot_id": "converted", "order_id": "sell", "quantity": 200, "notional": "1000",
         "fees": {"commission": "5"}, "date": "2026-01-02"}]
    actual = metrics([{"date": "2026-01-01", "equity": "995"}, {"date": "2026-01-02", "equity": "990"}],
                     fills, "1000", {"max_drawdown": "0.01", "total_fees": "10", "ending_equity": "990"})
    assert actual["realized_win_rate"] is None
    assert actual["realized_trade_details"] == []
    assert actual["realized_trade_unknown"][0]["order_id"] == "sell"


def schedule_audit_fixture(store, *, source=None):
    from lqw import v04_execution as execution, v04_service as service, v04_scheduler as scheduler
    from lqw.store import digest
    from unittest.mock import patch
    source = deepcopy(source or service_fixture())
    day = source["calendar"][2]
    source.update(source_family="independent-fixture-source", calendar_coverage={"verified": True,
        "exchanges": ["SSE", "SZSE"], "start_date": source["calendar"][0], "end_date": source["calendar"][-1],
        "source": "explicit-synthetic-calendar-for-adversarial-test"})
    spec = service.save_strategy(store, momentum())
    execution.create_account(store, account_id="schedule-audit", initial_cash="10000",
        execution_config=strategy_module.execution_configuration(spec["definition"]),
        strategy_family_id=spec["definition"]["family_id"], mode="live", evidence="recorded")
    store.add_document("v04_account_binding", {"account_id": "schedule-audit", "strategy_id": spec["id"], "mode": "live"},
                       "v04-binding-" + digest("schedule-audit"))
    with patch("lqw.store.utcnow", return_value=day + "T20:00:00+08:00"):
        saved = service.save_dataset(store, source)
    scheduler.configure_schedule(store, "schedule-audit", {"enabled": True, "source_family": source["source_family"],
        "reason": "isolated clock fixture", "start_date": day}, now=datetime.fromisoformat(day + "T21:00:00+08:00"))
    return day, saved


def test_ac29_schedule_missing_input_still_reports_missed_deadline(tmp_path):
    from lqw import v04_scheduler as scheduler
    from lqw.store import Store
    from types import SimpleNamespace
    store = Store(tmp_path)
    source = service_fixture()
    source["evidence_kind"] = "latest_series"
    day, _ = schedule_audit_fixture(store, source=source)
    fake_notify = lambda *args, **kwargs: SimpleNamespace(returncode=0)
    scheduler.tick(store, now=datetime.fromisoformat(day + "T21:30:00+08:00"), notification_runner=fake_notify)
    scheduler.tick(store, now=datetime.fromisoformat(day + "T23:00:01+08:00"), notification_runner=fake_notify)
    assert store.tasks() == []
    assert any(row["code"] == "publication_deadline_missed" for row in store.documents("v04_schedule_alert"))


def test_ac07_schedule_one_unrelated_missing_field_does_not_block_all_management(tmp_path):
    from lqw import v04_scheduler as scheduler
    from lqw.store import Store
    from types import SimpleNamespace
    store = Store(tmp_path)
    source = service_fixture()
    source["securities"].append({**source["securities"][0], "security_id": "B"})
    for original in list(source["bars"]):
        copied = {**deepcopy(original), "security_id": "B"}
        if copied["date"] == source["calendar"][2]:
            copied["st"] = None
        source["bars"].append(copied)
    day, saved = schedule_audit_fixture(store, source=source)
    actual = scheduler.tick(store, now=datetime.fromisoformat(day + "T21:30:00+08:00"),
                            notification_runner=lambda *args, **kwargs: SimpleNamespace(returncode=0))
    tasks = [store.task(identity) for identity in actual["enqueued"]]
    assert len(tasks) == 1
    assert tasks[0]["kind"] == "v04_daily" and tasks[0]["payload"]["dataset_id"] == saved["id"]


def test_ac29_slow_os_notification_does_not_hold_publication_lock_or_claim_delivery(tmp_path, monkeypatch):
    import fcntl
    import json
    import os
    from pathlib import Path
    import plistlib
    from types import SimpleNamespace
    from lqw import v04_scheduler as scheduler, native_notifications as native
    from lqw.store import Store
    store = Store(tmp_path)
    source = service_fixture()
    source["evidence_kind"] = "latest_series"
    day, _ = schedule_audit_fixture(store, source=source)
    helper = tmp_path / native.APP_NAME
    binary = helper / "Contents/MacOS" / native.EXECUTABLE
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"synthetic-notification-helper"); binary.chmod(0o700)
    (helper / "Contents/Info.plist").write_bytes(plistlib.dumps({
        "CFBundleIdentifier": native.BUNDLE_ID, "CFBundleExecutable": native.EXECUTABLE}))
    monkeypatch.setattr(native, "helper_candidates", lambda: [helper])
    monkeypatch.setattr(native.sys, "platform", "darwin")
    calls = []
    requests = []

    def notification(args, **kwargs):
        # A second independent file description must obtain the actual OS lock
        # while the notification process runs, so a slow OS cannot delay COMMIT.
        fd = os.open(store.root / ".publish.lock", os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            calls.append(list(args))
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
        if args[0] == "/usr/bin/codesign":
            assert args == ["/usr/bin/codesign", "--verify", "--strict", str(helper)]
            return SimpleNamespace(returncode=0)
        assert args[0] == "/usr/bin/open" and args[args.index("-a") + 1] == str(helper)
        request = json.loads(Path(args[args.index("--request") + 1]).read_text())
        requests.append(request)
        report = {key: request[key] for key in ("schema_version", "action", "request_id", "request_nonce")}
        report.update(bundle_id=native.BUNDLE_ID, authorization="authorized", alert_setting="enabled",
            sound_setting="enabled", notification_center_setting="enabled", alert_style="banner",
            request_accepted=True, delivery_confirmed=False, status="request_accepted_delivery_unknown")
        response = Path(args[args.index("--response") + 1])
        response.write_text(json.dumps(report)); response.chmod(0o600)
        return SimpleNamespace(returncode=0)

    now = datetime.fromisoformat(day + "T21:30:00+08:00")
    scheduler.tick(store, now=now, notification_runner=notification)
    scheduler.tick(store, now=now, notification_runner=notification)
    assert [call[0] for call in calls] == ["/usr/bin/codesign", "/usr/bin/open"]
    assert len([call for call in calls if call[0] == "/usr/bin/open"]) == len(requests) == 1
    assert len(store.documents("v04_notification_dispatch")) == 1
    attempts = store.documents("v04_notification_attempt")
    assert len(attempts) == 1
    assert attempts[0]["delivery_confirmed"] is False
    assert attempts[0]["status"] == "request_accepted_delivery_unknown"
    assert attempts[0]["notification_error"] is None
    assert attempts[0]["native_notification"]["request_nonce"] == requests[0]["request_nonce"]
    assert attempts[0]["native_notification"]["request_id"] == requests[0]["request_id"]
    assert attempts[0]["native_notification"]["delivery_confirmed"] is False


def test_ac14_bound_macro_unknown_ignores_forged_allow_but_preserves_old_exit(tmp_path):
    from lqw import v04_execution as execution, v04_service as service, v04_macro_gate as macro
    from lqw.store import Store, digest
    store = Store(tmp_path)
    source, spec = service_fixture(), momentum()
    spec["exit"].update(max_hold_days=2, risk_exit=False)
    spec = strategy_module.normalize_strategy(spec)
    saved = service.save_strategy(store, spec)
    rule = macro.save_rule(store, {"name": "独立宏观阻断夹具", "conditions": [
        {"series_id": "required-pmi", "operator": "gte", "threshold": "50", "expected_unit": "index"}],
        "combination": "all", "max_age_days": 60, "reason": "显式人工定义的合成条件"})
    lot = {"lot_id": "old-lot", "security_id": "A", "quantity": 100, "buy_date": source["calendar"][0],
           "sellable_date": source["calendar"][1], "fill_price": "10", "strategy_version": spec["version"],
           "exit_version": spec["version"], "anchors": {}}
    execution.create_account(store, account_id="linked-independent-audit", initial_cash="10000", initial_lots=[lot],
        execution_config=strategy_module.execution_configuration(spec), strategy_family_id=spec["family_id"],
        mode="historical_replay", evidence="synthetic")
    store.add_document("v04_account_binding", {"account_id": "linked-independent-audit", "strategy_id": saved["id"],
        "mode": "historical_replay", "micro_mode": "linked", "macro_rule_id": rule["id"]},
        "v04-binding-" + digest("linked-independent-audit"))
    saved_data = service.save_dataset(store, source)
    day = source["calendar"][2]
    result = service.daily(store, {"account_id": "linked-independent-audit", "dataset_id": saved_data["id"], "date": day,
        "macro": {"mode": "linked", "status": "allow", "date": day, "rule_version": "forged-client-allow"}})
    decision = store.get_document(result["macro_decision_id"])
    assert decision["status"] == "unknown" and decision["rule_id"] == rule["id"]
    assert result["evaluation"]["scan_started"] is False
    assert result["draft"]["request"]["buys"] == []
    assert result["draft"]["request"]["sells"] == [{"lot_id": "old-lot", "quantity": 100, "reason": "time"}]


def test_ac28_correction_can_record_research_error_without_an_open_order(tmp_path):
    from lqw import v04_service as service
    from lqw.store import Store
    store = Store(tmp_path)
    source, spec = service_fixture(), momentum()
    saved = service.save_strategy(store, spec)
    service.create_strategy_account(store, saved["id"], "correction-no-order", "10000")
    corrected = service.record_correction(store, {"account_id": "correction-no-order", "order_ids": [],
        "affected_ids": [saved["id"]], "reason": "发现策略中的确定错误，尚未产生订单",
        "evidence": {"reference": "independent-fixed-example", "expected": "不采用错误规则"},
        "differences": [{"field": "entry.threshold", "original": "0", "corrected": "0.1"}]})
    assert corrected["id"] in service.pending_review(store, saved["id"])
    assert corrected["new_publication_authorized"] is False


def test_ac28_raw_original_reference_reaches_dataset_plan_and_account_record(tmp_path):
    from lqw import v04_service as service, v04_execution as execution
    from lqw.store import Store
    store = Store(tmp_path)
    original = store.add_document("independent_source_original", {"body_sha256": "a" * 64}, "raw-original-audit")
    source = service_fixture()
    source["source_manifest"] = [{"id": original["id"], "source_refs": [original["id"]]}]
    for row in source["bars"]:
        row["source_ref"] = original["id"]
    saved_data = service.save_dataset(store, source)
    spec = service_account(store, momentum(), source)
    prepared = service.prepare_day(store, Dataset(source), spec, "integration-audit", source["calendar"][2])
    publication = execution.publish_plan(store, prepared["draft"], business_event_id="original-dependency")
    actual = service.impact_analysis(store, [original["id"]])
    affected = set(actual["affected_ids"])
    assert saved_data["id"] in affected
    assert publication["plan_id"] in affected
    assert any(row["kind"] == "v04_account_event" for row in actual["records"])


@pytest.mark.parametrize("interrupted", [False, "before_cancel", "after_cancel"])
def test_ac28_bad_old_exit_version_is_blocked_without_cancelling_unrelated_lot(tmp_path, monkeypatch, interrupted):
    from lqw import v04_service as service, v04_execution as execution
    from lqw.store import Store, digest
    store = Store(tmp_path)
    source = service_fixture()
    old = momentum(); old["exit"].update(max_hold_days=2, risk_exit=False)
    current = deepcopy(old); current["entry"]["threshold"] = "0.1"
    old, current = strategy_module.normalize_strategy(old), strategy_module.normalize_strategy(current)
    saved_old, saved_current = service.save_strategy(store, old), service.save_strategy(store, current)
    lots = [{"lot_id": identity, "security_id": "A", "quantity": 100, "buy_date": source["calendar"][0],
             "sellable_date": source["calendar"][1], "fill_price": "10", "strategy_version": spec["version"],
             "exit_version": spec["version"], "anchors": {}}
            for identity, spec in [("defective-v1-lot", old), ("omitted-defective-v1-lot", old), ("unrelated-v2-lot", current)]]
    execution.create_account(store, account_id="mixed-exit-correction", initial_cash="10000", initial_lots=lots,
        execution_config=strategy_module.execution_configuration(current), strategy_family_id=current["family_id"],
        mode="historical_replay", evidence="synthetic")
    store.add_document("v04_account_binding", {"account_id": "mixed-exit-correction", "strategy_id": saved_current["id"],
        "mode": "historical_replay", "micro_mode": "independent"}, "v04-binding-" + digest("mixed-exit-correction"))
    saved_data = service.save_dataset(store, source)
    initial = service.daily(store, {"account_id": "mixed-exit-correction", "dataset_id": saved_data["id"], "date": source["calendar"][2]})
    published_orders = [row for plan in execution.get_account(store, "mixed-exit-correction")["active_plans"].values()
                        for row in plan["orders"]]
    bad_order = next(row for row in published_orders if row.get("lot_id") == "defective-v1-lot")
    good_order = next(row for row in published_orders if row.get("lot_id") == "unrelated-v2-lot")
    correction = {"account_id": "mixed-exit-correction", "order_ids": [bad_order["order_id"]],
        "affected_ids": [saved_old["id"]], "reason": "V1退出实现存在确定错误，V2经独立核算不受影响",
        "evidence": {"scope": "entire_old_strategy_version", "reference": "independent-old-exit-example"},
        "differences": [{"field": "exit.max_hold_days", "original": 2, "corrected": 20}]}
    if interrupted:
        original_cancel = execution.invalidate_orders
        def crash(*args, **kwargs):
            if interrupted == "after_cancel":
                original_cancel(*args, **kwargs)
            raise OSError("independent injected crash after error fact but before cancellation")
        with monkeypatch.context() as patcher:
            patcher.setattr(execution, "invalidate_orders", crash)
            with pytest.raises(OSError):
                service.record_correction(store, correction)
        assert len(store.documents("v04_correction")) == 1
        assert store.documents("v04_correction_applied") == []
        store = Store(tmp_path)  # Recovery uses persisted facts after reopening.
    else:
        service.record_correction(store, correction)
        account = execution.get_account(store, "mixed-exit-correction")
        remaining = [row for plan in account["active_plans"].values() for row in plan["orders"]]
        assert next(row for row in remaining if row["order_id"] == bad_order["order_id"])["status"] == "invalidated"
        assert next(row for row in remaining if row.get("lot_id") == "omitted-defective-v1-lot")["status"] == "invalidated"
        assert next(row for row in remaining if row["order_id"] == good_order["order_id"])["status"] == "pending"
    opening = service.execute_day(store, Dataset(source), "mixed-exit-correction", source["calendar"][3], event_id="unrelated-old-exit")
    assert [row["lot_id"] for row in opening["fills"]] == ["unrelated-v2-lot"]
    later = service.daily(store, {"account_id": "mixed-exit-correction", "dataset_id": saved_data["id"], "date": source["calendar"][3]})
    assert not [row for row in later["evaluation"]["exits"] if row["lot_id"] in {"defective-v1-lot", "omitted-defective-v1-lot"}]
    assert len(store.documents("v04_correction_applied")) == 1
    assert len([row for row in store.documents("v04_account_event") if row["event_type"] == "orders_invalidated"]) == 1


def test_ac28_macro_error_cancels_dependent_buy_and_preserves_independent_sell(tmp_path):
    from lqw import v04_service as service, v04_execution as execution, v04_macro_gate as macro
    from lqw.store import Store, digest
    store = Store(tmp_path)
    source = service_fixture()
    source["securities"].append({**deepcopy(source["securities"][0]), "security_id": "B"})
    source["bars"].extend([{**deepcopy(row), "security_id": "B"} for row in list(source["bars"])])
    spec = momentum(); spec["exit"].update(max_hold_days=2, risk_exit=False)
    spec = strategy_module.normalize_strategy(spec)
    saved = service.save_strategy(store, spec)
    rule = macro.save_rule(store, {"name": "合成宏观有错的放行例", "conditions": [
        {"series_id": "test-pmi", "operator": "gte", "threshold": "50", "expected_unit": "index"}],
        "combination": "all", "max_age_days": 60, "reason": "人工预先固定宏观条件"})
    original = macro.save_source(store, {"name": "合成原件", "observations": [{"series": "test-pmi", "period": "2025-12",
        "value": "51", "unit": "index", "published_at": "2025-12-31T16:00:00+08:00", "acquired_at": "2026-01-01T20:00:00+08:00",
        "source_url": "https://example.test/independent-macro", "source_text": "合成原值51，随后核对发现转录错误，正确值49",
        "evidence_kind": "reconstructed", "revision": "initial"}]})
    lot = {"lot_id": "macro-independent-old-lot", "security_id": "B", "quantity": 100, "buy_date": source["calendar"][0],
           "sellable_date": source["calendar"][1], "fill_price": "10", "strategy_version": spec["version"], "exit_version": spec["version"], "anchors": {}}
    execution.create_account(store, account_id="macro-error", initial_cash="10000", initial_lots=[lot],
        execution_config=strategy_module.execution_configuration(spec), strategy_family_id=spec["family_id"], mode="historical_replay", evidence="synthetic")
    store.add_document("v04_account_binding", {"account_id": "macro-error", "strategy_id": saved["id"], "mode": "historical_replay",
        "micro_mode": "linked", "macro_rule_id": rule["id"]}, "v04-binding-" + digest("macro-error"))
    saved_data = service.save_dataset(store, source)
    signal = source["calendar"][2]
    initial = service.daily(store, {"account_id": "macro-error", "dataset_id": saved_data["id"], "date": signal, "macro_source_id": original["id"]})
    assert store.get_document(initial["macro_decision_id"])["status"] == "allow"
    service.record_correction(store, {"account_id": "macro-error", "order_ids": [], "affected_ids": [original["id"]],
        "reason": "宏观资料转录值确定错误，已有放行不可继续采用", "evidence": {"original_value": "51", "verified_value": "49"},
        "differences": [{"field": "observations.0.value", "original": "51", "corrected": "49"}]})
    orders = [row for plan in execution.get_account(store, "macro-error")["active_plans"].values() for row in plan["orders"]]
    assert [row["status"] for row in orders if row["side"] == "buy"] == ["invalidated"]
    assert [row["status"] for row in orders if row["side"] == "sell"] == ["pending"]
    opened = service.execute_day(store, Dataset(source), "macro-error", source["calendar"][3], event_id="macro-error-opening")
    assert [row["side"] for row in opened["fills"]] == ["sell"]
    later = service.daily(store, {"account_id": "macro-error", "dataset_id": saved_data["id"], "date": source["calendar"][3], "macro_source_id": original["id"]})
    assert later["evaluation"]["scan_started"] is False
    assert later["draft"]["request"]["buys"] == []


def test_ac30_month_segments_and_both_benchmark_kinds_share_the_same_initial_boundary():
    from lqw.v04_reports import metrics
    dates = ["2026-01-30", "2026-02-02", "2026-02-03"]
    curves = [{"date": day, "equity": value} for day,value in zip(dates, ["110", "99", "118.8"])]
    benchmarks = {"CSI300": [
        {"kind": kind, "version": kind + "-original", "source_refs": ["independent-explicit-index-fixture"],
         "rows": [{"date": day, "close": value} for day,value in zip(["2026-01-29", *dates], values)]}
        for kind,values in [("price_index", ["100", "110", "99", "99"]), ("total_return", ["100", "110", "105", "108"])]]}
    actual = metrics(curves, [], "100", {"ending_equity": "118.8", "total_fees": "0", "max_drawdown": "0.1"},
                     benchmarks=benchmarks, benchmark_base_date="2026-01-29")
    january, february = actual["monthly_account"]["segments"]
    assert Decimal(january["net_return"]) == Decimal("0.1")
    assert Decimal(february["beginning_equity"]) == Decimal("110")
    assert Decimal(february["net_return"]) == Decimal("0.08")
    assert Decimal(february["max_drawdown"]) == Decimal("0.1")
    concentration = actual["return_concentration"]["account_daily_profit"]
    assert Decimal(concentration["positive_pnl_total"]) == Decimal("29.8")
    assert concentration["top_1_share"] == pytest.approx(float(Fraction(99, 149)))
    assert concentration["herfindahl"] == pytest.approx(float(Fraction(50, 149) ** 2 + Fraction(99, 149) ** 2))
    indexes = {row["kind"]: row for row in actual["benchmark_comparisons"]}
    assert Decimal(indexes["price_index"]["net_return"]) == Decimal("-0.01")
    assert Decimal(indexes["price_index"]["excess_return"]) == Decimal("0.198")
    assert Decimal(indexes["total_return"]["net_return"]) == Decimal("0.08")
    assert Decimal(indexes["total_return"]["excess_return"]) == Decimal("0.108")
    assert actual["benchmark_status"]["CSI_ALL"]["status"] == "missing"


def test_ac30_extreme_short_sample_annualization_does_not_destroy_known_account_report():
    from lqw.v04_reports import metrics
    actual = metrics([{"date": "2026-01-01", "equity": "10"}, {"date": "2026-01-02", "equity": "1000"}],
                     [], "1", {"ending_equity": "1000", "total_fees": "0", "max_drawdown": "0"})
    assert actual["annualized_return"] is None
    assert actual["monthly_account"]["segments"][0]["net_return"] == "999"


def test_ac28_scoped_wrong_close_preserves_other_security_time_exit_and_original(tmp_path):
    from lqw import v04_service as service, v04_execution as execution
    from lqw.store import Store, digest
    store = Store(tmp_path)
    source = service_fixture()
    for sid in ("B", "C"):
        source["securities"].append({**deepcopy(source["securities"][0]), "security_id": sid})
        source["bars"].extend([{**deepcopy(row), "security_id": sid} for row in list(source["bars"]) if row["security_id"] == "A"])
    old = momentum(); old["exit"].update(max_hold_days=2, risk_exit=False)
    current = deepcopy(old); current["exit"]["max_hold_days"] = 4
    old, current = strategy_module.normalize_strategy(old), strategy_module.normalize_strategy(current)
    service.save_strategy(store, old); saved = service.save_strategy(store, current)
    lots = [{"lot_id": "independent-" + sid, "security_id": sid, "quantity": 100, "buy_date": source["calendar"][0],
             "sellable_date": source["calendar"][1], "fill_price": "10", "strategy_version": spec["version"],
             "exit_version": spec["version"], "anchors": {}} for sid,spec in [("B", old), ("C", current)]]
    execution.create_account(store, account_id="scoped-data-error", initial_cash="10000", initial_lots=lots,
        execution_config=strategy_module.execution_configuration(current), strategy_family_id=current["family_id"], mode="historical_replay", evidence="synthetic")
    store.add_document("v04_account_binding", {"account_id": "scoped-data-error", "strategy_id": saved["id"], "mode": "historical_replay", "micro_mode": "independent"},
        "v04-binding-" + digest("scoped-data-error"))
    saved_data = service.save_dataset(store, source)
    original_bytes = (store.root / saved_data["data_file"]).read_bytes()
    signal = source["calendar"][2]
    service.daily(store, {"account_id": "scoped-data-error", "dataset_id": saved_data["id"], "date": signal})
    service.record_correction(store, {"account_id": "scoped-data-error", "order_ids": [], "affected_ids": [saved_data["id"]],
        "scope": {"security_ids": ["A"], "dates": [signal], "fields": ["close"]},
        "reason": "A当日收盘转录错误，仅影响明确字段；B/C的日历和旧批次未出错",
        "evidence": {"source": "independent-A-close-check", "other_fields_verified": True},
        "differences": [{"security_id": "A", "date": signal, "field": "close", "original": "12", "corrected": "9"}]})
    orders = [row for plan in execution.get_account(store, "scoped-data-error")["active_plans"].values() for row in plan["orders"]]
    assert [row["status"] for row in orders if row["side"] == "buy"] == ["invalidated"]
    assert [(row["security_id"], row["status"]) for row in orders if row["side"] == "sell"] == [("B", "pending")]
    opening = service.execute_day(store, service.load_dataset(store, saved_data["id"]), "scoped-data-error", source["calendar"][3], event_id="unaffected-B-exit")
    assert [(row["security_id"], row["side"]) for row in opening["fills"]] == [("B", "sell")]
    later = service.daily(store, {"account_id": "scoped-data-error", "dataset_id": saved_data["id"], "date": source["calendar"][3]})
    assert [row["lot_id"] for row in later["evaluation"]["exits"]] == ["independent-C"]
    assert not [row for row in later["draft"]["request"]["buys"] if row["security_id"] == "A"]
    assert (store.root / saved_data["data_file"]).read_bytes() == original_bytes


def test_ac28_execution_cannot_use_open_view_read_before_a_concurrent_confirmed_error(tmp_path, monkeypatch):
    import threading
    from lqw import v04_service as service, v04_execution as execution
    from lqw.store import Store
    store = Store(tmp_path)
    source = service_fixture()
    saved_data = service.save_dataset(store, source)
    spec = service_account(store, momentum(), source)
    signal, opening_day = source["calendar"][2:4]
    prepared = service.prepare_day(store, Dataset(source), spec, "integration-audit", signal)
    execution.publish_plan(store, prepared["draft"], business_event_id="before-execution-data-error")
    read_done, correction_done = threading.Event(), threading.Event()
    interleaving, failures = [], []
    original_review = service._reviewed_dataset

    def reviewed(owner, data):
        result = original_review(owner, data)
        if not read_done.is_set():
            read_done.set()
            # If the data view and execution share the publication lock, the
            # correction must wait until this execution finishes. If they do
            # not, this deliberately confirms the error between read and use.
            interleaving.append(correction_done.wait(0.5))
        return result

    def correct():
        try:
            assert read_done.wait(2)
            service.record_correction(Store(tmp_path), {"account_id": "integration-audit", "order_ids": [],
                "affected_ids": [saved_data["id"]], "scope": {"security_ids": ["A"], "dates": [opening_day], "fields": ["open"]},
                "reason": "开盘资料在执行读取后、记账前确认错误", "evidence": {"source": "independent-concurrent-open-check"},
                "differences": [{"security_id": "A", "date": opening_day, "field": "open", "original": "13", "corrected": "14"}]})
            correction_done.set()
        except Exception as error:
            failures.append(error)

    monkeypatch.setattr(service, "_reviewed_dataset", reviewed)
    thread = threading.Thread(target=correct)
    thread.start()
    try:
        actual = service.execute_day(store, Dataset(source), "integration-audit", opening_day, event_id="concurrent-open")
    finally:
        thread.join(3)
    assert not thread.is_alive() and not failures
    assert correction_done.is_set()
    if interleaving == [True]:
        assert actual["fills"] == []  # The error was already a durable fact.
        assert actual["account"]["cash"] == "10000.00"


def exercise_reviewed_balance_fix(v04_api_client):
    from lqw import v04_service as service, v04_execution as execution
    client, store = v04_api_client
    source = service_fixture(count=8)
    days = source["calendar"]
    saved_data = service.save_dataset(store, source)
    old = service.save_strategy(store, momentum())
    changed = momentum(); changed["exit"]["max_hold_days"] = 100
    new = service.save_strategy(store, changed)
    service.create_strategy_account(store, old["id"], "balance-review", "10000")
    service.daily(store, {"account_id": "balance-review", "dataset_id": saved_data["id"], "date": days[2]})
    opened = service.execute_day(store, Dataset(source), "balance-review", days[3], event_id="before-reviewed-fix")
    original = deepcopy(store.get_document(opened["event_id"]))
    before = execution.get_account(store, "balance-review")
    assert before["cash"] == "8693.00" and before["lots"][0]["quantity"] == 100
    lot = before["lots"][0]
    request = {"expected": execution.reconciliation_baseline(before), "effective_date": days[3],
        "adjustments": {"cash_delta": "25.00", "receivables": [], "lots": [
            {"lot_id": lot["lot_id"], "quantity_delta": 20, "cost_delta": "-5.00"}]},
        "affected_event_ids": [opened["event_id"]], "reason": "原件核对确认现金、股份和成本三项差额",
        "evidence": {"source_refs": ["independent-confirmed-correction-fixture"], "independent_review": {
            "reviewer": "independent-auditor", "reference": "frozen-review-1", "conclusion": "差额25元、20股、成本减少5元"}}}
    endpoint = "/api/v1/v04/accounts/balance-review/reconcile"
    denied = client.post(endpoint, json=request)
    assert denied.status_code >= 400 and execution.get_account(store, "balance-review") == before
    service.activate_version(store, "balance-review", {"action": "pause", "effective_date": days[3], "reason": "先暂停再复核"})
    service.activate_version(store, "balance-review", {"action": "activate", "strategy_id": old["id"],
        "effective_date": days[5], "reason": "在发现错误以前预约的恢复，不能成为修账后授权"})
    response = client.post(endpoint, json=request)
    assert response.status_code == 200, response.text
    actual = response.json()
    assert actual["account"]["cash"] == "8718.00"
    held = actual["account"]["lots"][0]
    assert held["quantity"] == 120 and Decimal(held["cost"]) == Decimal("1302.00")
    assert held["strategy_version"] == held["exit_version"] == old["version"]
    assert store.get_document(opened["event_id"]) == original
    assert service.active_version(store, "balance-review", days[5])["paused"] is True
    assert client.post(endpoint, json=request).json() == actual
    stale = client.post(endpoint, json={**request, "reason": "换一个请求身份不能重复加25元"})
    assert stale.status_code >= 400
    assert execution.get_account(store, "balance-review") == actual["account"]
    same_day = client.post("/api/v1/v04/accounts/balance-review/activation", json={"action": "activate", "strategy_id": new["id"],
        "effective_date": days[3], "reason": "同日不得重新生成计划"})
    assert same_day.status_code >= 400
    service.activate_version(store, "balance-review", {"action": "activate", "strategy_id": new["id"],
        "effective_date": days[4], "reason": "独立复核完成后明确从下一日恢复"})
    selection = service.active_version(store, "balance-review", days[5])
    assert selection["paused"] is False and selection["strategy_id"] == new["id"]
    assert execution.get_account(store, "balance-review")["lots"] == [held]
    return store.root


def test_ac28_api_reviewed_balance_fix_stays_paused_until_new_explicit_activation(v04_api_client):
    exercise_reviewed_balance_fix(v04_api_client)


def test_ac28_archived_audit_confirms_reviewed_balance(v04_api_client):
    import runpy
    archive = Path(__file__).resolve().parents[1] / "evidence/v04"
    if not archive.is_dir():
        pytest.skip("精简交接包未附历史归档 evidence/v04")
    independent = runpy.run_path(str(archive / "audit_account_balances.py"))
    balance_audit = independent["audit"](exercise_reviewed_balance_fix(v04_api_client))
    assert balance_audit["errors"] == []


def test_ac03_observed_field_without_its_validation_cannot_enter_formal_signal():
    source = service_fixture(count=1)
    row = source["bars"][0]
    row["source_ref"] = "independent-daily-original"
    acquired = row["date"] + "T21:20:00+08:00"
    # This field came from a later response than the row's 21:00 validation.
    # The daily response's old validation cannot validate this new original.
    row["field_times"] = {"adj_factor": {"acquired_at": acquired,
        "availability_evidence": {"kind": "observed_provider_response", "available_no_later_than": acquired,
                                  "source_ref": "independent-adjustment-unvalidated"}}}
    try:
        actual = Dataset(source).context(row["date"], formal=True)["current"]["A"]
    except ResearchBlocked:
        return  # Rejecting malformed provenance also fails this input closed.
    assert actual["adj_factor"] is None


def test_ac03_frozen_manifest_preserves_distinct_field_original_and_observed_time():
    from lqw.v04_inputs import input_manifest
    source = service_fixture(count=1)
    row = source["bars"][0]
    row["source_ref"] = "independent-daily-original"
    acquired = row["date"] + "T21:20:00+08:00"
    row["field_times"] = {"adj_factor": {"acquired_at": acquired, "validated_at": row["date"] + "T21:21:00+08:00",
        "availability_evidence": {"kind": "observed_provider_response", "available_no_later_than": acquired,
                                  "source_ref": "independent-adjustment-original"}}}
    context = Dataset(source).context(row["date"], formal=True)
    assert context["current"]["A"]["adj_factor"] == "1"
    originals = {item["id"]: item for item in input_manifest(context)["sources"]}
    assert "independent-adjustment-original" in originals
    assert originals["independent-adjustment-original"]["acquired_at"] == acquired
    assert originals["independent-adjustment-original"]["availability_evidence"]["source_ref"] == "independent-adjustment-original"


class IndependentRefreshProvider:
    """Local wire-level fixture; no live data, credentials, or product decoder."""
    def __init__(self, transform=None):
        self.transform = transform
        self.calls = []

    def factory(self, *, raw_sink, field_contract):
        self.sink, self.fields = raw_sink, field_contract
        return self

    def close(self):
        pass

    def request(self, api, params, *, limit):
        import hashlib
        import json
        self.calls.append((api, deepcopy(params)))
        codes = ["600001.SH", "600002.SH"]
        rows = []
        if api == "trade_cal":
            first, last = (datetime.strptime(params[key], "%Y%m%d").date() for key in ("start_date", "end_date"))
            for offset in range((last - first).days + 1):
                day = first + timedelta(days=offset)
                rows.append({"exchange": params["exchange"], "cal_date": day.strftime("%Y%m%d"),
                             "is_open": int(day.weekday() < 5), "pretrade_date": None})
        elif api in {"daily", "adj_factor"}:
            if "trade_date" in params:
                days = [params["trade_date"]]
            else:
                first, last = (datetime.strptime(params[key], "%Y%m%d").date() for key in ("start_date", "end_date"))
                days = [(first + timedelta(days=i)).strftime("%Y%m%d") for i in range((last-first).days+1)
                        if (first + timedelta(days=i)).weekday() < 5]
            for day in days:
                for code in ([params["ts_code"]] if "ts_code" in params else codes):
                    rows.append({"ts_code": code, "trade_date": day, "open": "10", "high": "11", "low": "9",
                                 "close": "10", "pre_close": "10", "vol": "1.23", "amount": "4.56", "adj_factor": "2"})
        elif api == "stock_basic" and params["list_status"] == "L":
            rows = [{"ts_code": code, "symbol": code[:6], "name": "独立合成夹具", "market": "主板", "exchange": "SSE",
                     "list_status": "L", "list_date": "20200101", "delist_date": None} for code in codes]
        elif api == "daily_basic":
            rows = [{"ts_code": code, "trade_date": params["trade_date"], "close": "10", "circ_mv": "500000"} for code in codes]
        elif api == "stk_limit":
            rows = [{"ts_code": code, "trade_date": params["trade_date"], "pre_close": "10", "up_limit": "11", "down_limit": "9"} for code in codes]
        value = {"code": 0, "data": {"fields": self.fields[api].split(","),
                                      "items": [[row.get(key) for key in self.fields[api].split(",")] for row in rows]}}
        if self.transform:
            self.transform(api, params, value)
        raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        self.sink(raw, {"api": api, "params": params, "limit": limit, "fields": self.fields[api], "http_status": 200})
        return {"accepted": True, "rows": [dict(zip(value["data"]["fields"], row)) for row in value["data"]["items"]],
                "response_sha256": hashlib.sha256(raw).hexdigest(), "at_limit": False}


def independent_refresh_config(store):
    from lqw import v04_ingestion as ingestion, v04_service as service
    source = service_fixture()
    source["securities"].append({**source["securities"][0], "security_id": "B"})
    proof = {"known_at": "2026-10-20T12:00:00+08:00", "acquired_at": "2026-10-20T12:00:01+08:00",
             "validated_at": "2026-10-20T12:00:02+08:00", "source_refs": ["independent-explicit-contract-fixture"]}
    source["refresh_contracts"] = {sid: [{"effective_from": "2026-10-20", "effective_to": "2026-10-30",
        "rule": source["bars"][0]["rule"], "rule_evidence": proof,
        "price_limits": {"up_ratio": "0.1", "down_ratio": "0.1", "rounding": "ROUND_HALF_UP"},
        "corporate_coverage": {**proof, "start_date": "2026-10-20", "end_date": "2026-10-30", "events": []}}] for sid in ("A", "B")}
    seed = service.save_dataset(store, source)
    return ingestion.save_update_config(store, {"name": "独立采集边界夹具", "source_family": "independent-wire-fixture",
        "seed_dataset_id": seed["id"], "security_map": {"A": "600001.SH", "B": "600002.SH"},
        "history_sessions": 3, "max_requests": 30, "refresh_time": "20:00"})


def independent_refresh_run(store, config, provider, clock=None):
    from unittest.mock import patch
    from lqw import v04_ingestion as ingestion
    clock = clock or (lambda: datetime.fromisoformat("2026-10-22T20:00:00+08:00"))
    with patch("lqw.store.utcnow", return_value="2026-10-22T20:00:00+08:00"):
        return ingestion.run_update(store, config["id"], "2026-10-22", _client_factory=provider.factory, _now=clock)


def test_ac01_refresh_units_and_partial_scope_remain_explicit(tmp_path):
    from lqw import v04_service as service
    from lqw.store import Store
    def remove_b_basic(api, params, value):
        if api == "daily_basic":
            value["data"]["items"] = [row for row in value["data"]["items"] if row[0] != "600002.SH"]
    store = Store(tmp_path); config = independent_refresh_config(store)
    result = independent_refresh_run(store, config, IndependentRefreshProvider(remove_b_basic))
    assert result["status"] == "partial" and result["formal_signal_eligible"] is False
    actual = service.load_dataset(store, result["dataset_id"])
    assert set(actual.securities) == {"A", "B"}
    assert result["coverage"]["expected_securities"] == 2
    for sid in ("A", "B"):
        row = actual.at(sid, "2026-10-22", formal=True)
        assert Decimal(row["volume"]) == Decimal("123")
        assert Decimal(row["amount"]) == Decimal("4560")
    assert actual.at("A", "2026-10-22", formal=True)["circ_mv"] == "500000"
    assert actual.at("B", "2026-10-22", formal=True).get("circ_mv") is None


@pytest.mark.parametrize("announcement_field", ["ann_date", "imp_ann_date"])
def test_ac03_refresh_new_corporate_event_invalidates_only_affected_future_terms(tmp_path, announcement_field):
    from lqw import v04_service as service
    from lqw.store import Store
    def new_event(api, params, value):
        if api == "dividend" and params.get(announcement_field) == "20261022":
            event = {"ts_code": "600001.SH", "ann_date": "20261022", "imp_ann_date": "20261022",
                     "end_date": "20260630", "ex_date": "20261023",
                     "div_proc": "实施", "stk_div": "0.2", "cash_div_tax": "0"}
            value["data"]["items"] = [[event.get(key) for key in value["data"]["fields"]]]
    store = Store(tmp_path); config = independent_refresh_config(store)
    result = independent_refresh_run(store, config, IndependentRefreshProvider(new_event))
    actual = service.load_dataset(store, result["dataset_id"])
    assert result["status"] == "partial"
    assert "next_session" not in actual.at("A", "2026-10-22", formal=True)
    assert actual.at("B", "2026-10-22", formal=True)["next_session"]["reference_price"] == "10"


def test_ac03_refresh_unavailable_corporate_scan_cannot_supply_old_future_terms(tmp_path):
    from lqw import v04_service as service
    from lqw.store import Store
    def failed_scan(api, params, value):
        if api == "dividend":
            value["has_more"] = True  # Incomplete source may contain an unseen action.
    store = Store(tmp_path); config = independent_refresh_config(store)
    result = independent_refresh_run(store, config, IndependentRefreshProvider(failed_scan))
    assert result["status"] == "partial"
    actual = service.load_dataset(store, result["dataset_id"])
    for sid in ("A", "B"):
        assert "next_session" not in actual.at(sid, "2026-10-22", formal=True)


def test_ac03_refresh_clock_rollback_during_request_cannot_validate_response(tmp_path):
    from lqw.store import Store
    store = Store(tmp_path); config = independent_refresh_config(store)
    call_count = 0
    def clock():
        nonlocal call_count
        call_count += 1
        # start 20:00, first request reservation 20:00, then raw receipt 19:59.
        return datetime.fromisoformat("2026-10-22T" + ("19:59:00" if call_count == 3 else "20:00:00") + "+08:00")
    result = independent_refresh_run(store, config, IndependentRefreshProvider(), clock=clock)
    receipts = store.documents("v04_update_receipt")
    calendar_receipt = next(row for row in receipts if row["request"]["api"] == "trade_cal")
    assert calendar_receipt["accepted"] is False
    assert result["formal_signal_eligible"] is False


def test_ac30_comparison_discloses_python_source_parameters_and_price_basis_changes(tmp_path):
    from lqw import v04_service as service
    from lqw.store import Store
    store = Store(tmp_path)
    source = service_fixture()
    base = momentum()
    base.update(kind="python", price_basis="raw", parameters={"threshold": "0"},
                source="def evaluate(context, parameters, state):\n    return {'candidates': [], 'state': state}\n")
    changed = deepcopy(base)
    changed.update(price_basis="adjusted", parameters={"threshold": "1"}, source=base["source"] + "# Registered implementation revision\n")
    specs = [service.save_strategy(store, item)["definition"] for item in (base, changed)]
    result = service.compare(store, Dataset(source), specs, research_registration(source),
                             prefix="independent-comparison-dimensions", initial_cash="10000")
    changed_dimensions = set(result["attribution"][0]["changed_dimensions"])
    assert {"source", "parameters", "price_basis"} <= changed_dimensions
    assert result["attribution"][0]["factor_only_comparison"] is False


def test_ac29_schedule_does_not_load_all_historical_datasets_under_publication_lock(tmp_path, monkeypatch):
    import fcntl
    import os
    from types import SimpleNamespace
    from unittest.mock import patch
    from lqw import v04_scheduler as scheduler, v04_service as service
    from lqw.store import Store
    store = Store(tmp_path)
    day, first = schedule_audit_fixture(store)
    base = service.load_dataset(store, first["id"]).data
    latest = first
    for index in range(1, 8):
        with patch("lqw.store.utcnow", return_value=day + f"T20:{index:02}:00+08:00"):
            latest = service.save_dataset(store, {**base, "name": f"independent historical snapshot {index}"})
    original_load, loaded, lock_available = service.load_dataset, [], []
    def observed_load(owner, identity):
        loaded.append(identity)
        fd = os.open(store.root / ".publish.lock", os.O_RDWR)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                lock_available.append(True)
                fcntl.flock(fd, fcntl.LOCK_UN)
            except BlockingIOError:
                lock_available.append(False)
        finally:
            os.close(fd)
        return original_load(owner, identity)
    monkeypatch.setattr(service, "load_dataset", observed_load)
    result = scheduler.tick(store, now=datetime.fromisoformat(day + "T21:30:00+08:00"),
                            notification_runner=lambda *args, **kwargs: SimpleNamespace(returncode=0))
    tasks = [store.task(identity) for identity in result["enqueued"]]
    assert len(tasks) == 1 and tasks[0]["payload"]["dataset_id"] == latest["id"]
    assert all(lock_available), "Large original reads must leave the real publication lock available"
    assert len(loaded) <= 1, "One business day must not load every historical market snapshot"


def test_ac15_uncertainty_does_not_join_over_missing_business_dates():
    calendar = dates(43)
    # Omitted dates still exist in the business calendar. Combining these three
    # short runs would fabricate enough consecutive observations for an interval.
    daily = [{"date": day, "rank_ic": 0.5 if index < 20 else -0.5}
             for index, day in enumerate(calendar) if index not in (14, 29)]
    result = research_module.date_block_uncertainty(daily, date_order=calendar, label_horizon=1)
    assert result["segment_lengths"] == [14, 14, 13]
    assert result["selected_dates"] == calendar[:14]
    assert result["observed_dates"] == 43 and result["valid_dates"] == 41
    assert result["status"] == "insufficient_dates" and result["interval"] is None
    assert result["independent_sample_count"] is None
    assert result["independent_samples_claimed"] is False


def test_ac15_uncertainty_constant_series_and_overlap_have_independent_limits():
    calendar = dates(40)
    daily = [{"date": day, "rank_ic": 0.25} for day in calendar]
    result = research_module.date_block_uncertainty(daily, date_order=calendar, label_horizon=1)
    # Every possible resample of this series has exactly the same mean.
    assert result["status"] == "estimated"
    assert result["mean_on_selected_dates"] == 0.25
    assert result["interval"] == {"lower": 0.25, "upper": 0.25}
    assert result["standard_error"] == 0
    longer = research_module.date_block_uncertainty(daily, date_order=calendar, label_horizon=9)
    assert longer["minimum_dates"] == 45 and longer["block_length_sessions"] == 9
    assert longer["status"] == "insufficient_dates" and longer["interval"] is None
    for kwargs in ({"label_horizon": 1}, {"date_order": calendar}, {"date_order": calendar, "label_horizon": True}):
        unknown = research_module.date_block_uncertainty(daily, **kwargs)
        assert unknown["status"] == "missing_dependence_inputs" and unknown["interval"] is None


def test_ac15_many_stocks_on_one_date_do_not_create_many_independent_dates():
    calendar = dates(1)
    rows = [{"date": calendar[0], "security_id": str(index), "factor_status": "known",
             "factor_value": str(index), "label_status": "mature", "label_value": str(index)}
            for index in range(1000)]
    result = research_module.diagnostics(rows, date_order=calendar, label_horizon=1)["date_dependence"]
    assert result["valid_dates"] == 1 and result["selected_dates"] == calendar
    assert result["status"] == "insufficient_dates" and result["interval"] is None


def test_ac16_attempt_ledger_retains_older_tasks_and_rejects_retry_cycles(tmp_path):
    import json
    from lqw import v04_service as service
    from lqw.store import Store
    store = Store(tmp_path)
    payload = {"type": "factor", "dataset_id": "independent-dataset",
               "factor": {"kind": "field", "field": "close"},
               "study": {"question": "independent repeated question"}}
    originals = [store.enqueue("v04_research", payload) for _ in range(501)]
    root_id = originals[0]["id"]
    store.update_task(root_id, status="failed")
    store.update_task(originals[-1]["id"], status="cancelled")
    retry = store.enqueue("v04_research", {**payload, "technical_retry_of": root_id, "root_task_id": root_id})
    child = store.enqueue("v04_research", {**payload, "technical_retry_of": retry["id"], "root_task_id": root_id})
    store.update_task(retry["id"], status="failed")
    store.update_task(child["id"], status="running")
    store.enqueue("v04_research", {**payload, "replay_of": "saved-result", "offline_only": True})
    fake = store.enqueue("v04_research", {**payload, "initial_cash": "10001",
                         "technical_retry_of": root_id, "root_task_id": root_id})
    cycles = [store.enqueue("v04_research", payload) for _ in range(3)]
    # A corrupt retry link must never reduce the persisted search count.
    parents = (cycles[0]["id"], cycles[2]["id"], cycles[1]["id"])
    with store.connect() as db:
        for item, parent in zip(cycles, parents):
            db.execute("UPDATE tasks SET payload=? WHERE id=?",
                       (json.dumps({**payload, "technical_retry_of": parent}), item["id"]))
    assert len(store.tasks()) == 500
    result = service.research_attempts(store, current_task_id=child["id"])
    assert result["technical_task_count"] == 508
    assert result["logical_run_count"] == 506
    assert result["search_attempt_count"] == result["same_question_attempt_count"] == 505
    assert result["technical_retry_count"] == 2 and result["offline_reproduction_count"] == 1
    assert result["unique_request_configuration_count"] == 2
    assert set(result["invalid_retry_links"]) == {fake["id"], *(item["id"] for item in cycles)}
    root = next(entry for entry in result["attempts"] if entry["root_task_id"] == root_id)
    assert {item["task_id"] for item in root["technical_runs"]} == {root_id, retry["id"], child["id"]}
    assert {item["status"] for entry in result["attempts"] for item in entry["technical_runs"]} >= {"failed", "cancelled", "running"}


def test_ac30_daily_api_exports_all_candidates_and_keeps_frozen_trace(v04_api_client):
    import csv
    import io
    from lqw.worker import execute_task
    client, store = v04_api_client
    source = service_fixture()
    original_security, original_bars = deepcopy(source["securities"][0]), deepcopy(source["bars"])
    sids = [f"S{index:02}" for index in range(31)]
    source["securities"] = [{**original_security, "security_id": sid} for sid in sids]
    source["bars"] = [{**row, "security_id": sid} for sid in sids for row in original_bars]
    uploaded = client.post("/api/v1/v04/datasets", json={"dataset": source}).json()
    saved = client.post("/api/v1/v04/strategies", json={"definition": momentum()}).json()
    def run(path, body):
        queued = client.post(path, json=body)
        assert queued.status_code == 200, queued.text
        task = store.claim("independent-daily-trace")
        assert task["id"] == queued.json()["id"]
        execute_task(store, task["id"])
        completed = store.task(task["id"])
        assert completed["status"] == "succeeded", completed
        return store.get_document(completed["result"]["id"])
    daily_records, openings = [], []
    for account in ("trace-account", "other-account"):
        created = client.post("/api/v1/v04/accounts", json={"strategy_id": saved["id"], "account_id": account,
                              "initial_cash": "1000000", "mode": "historical_replay"})
        assert created.status_code == 200, created.text
        daily_records.append(run("/api/v1/v04/daily", {"account_id": account, "dataset_id": uploaded["id"], "date": source["calendar"][2]}))
        openings.append(run("/api/v1/v04/execute", {"account_id": account, "dataset_id": uploaded["id"], "date": source["calendar"][3]}))
    original = daily_records[0]
    assert openings[0]["fills"] and openings[1]["fills"]
    base_url = "/api/v1/v04/daily/" + original["id"]
    response = client.get(base_url)
    assert response.status_code == 200, response.text
    view = response.json()
    assert len(view["trace"]["tables"]["base_hits"]) == 31
    assert {row["order_id"] for row in view["trace"]["tables"]["fills"]} == {row["order_id"] for row in openings[0]["fills"]}
    assert not {row["order_id"] for row in view["trace"]["tables"]["fills"]} & {row["order_id"] for row in openings[1]["fills"]}
    exported = client.get(base_url + "/export", params={"table": "base_hits"})
    assert exported.status_code == 200 and exported.headers["x-export-row-count"] == "31"
    rows = list(csv.DictReader(io.StringIO(exported.text.lstrip("\ufeff"))))
    assert {row["security_id"] for row in rows} == set(sids)
    assert {row["daily_id"] for row in rows} == {original["id"]}
    assert {row["dataset_id"] for row in rows} == {uploaded["id"]}
    filtered = client.get(base_url + "/export", params={"table": "base_hits", "security_id": "S30"})
    assert filtered.status_code == 200 and filtered.headers["x-export-row-count"] == "1"
    chart_before = client.get(base_url + "/chart", params={"security_id": "S00"}).json()
    changed = deepcopy(source)
    for row in changed["bars"]:
        row.update(open="900", high="900", low="900", close="900")
    changed["name"] = "Later dataset must not replace the fixed daily chart"
    later = client.post("/api/v1/v04/datasets", json={"dataset": changed})
    assert later.status_code == 200 and later.json()["id"] != uploaded["id"]
    chart_after = client.get(base_url + "/chart", params={"security_id": "S00"}).json()
    assert chart_after == chart_before and chart_after["dataset_id"] == uploaded["id"]
    assert chart_after["rows"][3]["raw_open"] == "13"
    assert store.get_document(original["id"]) == original
    complete = client.get(base_url + "/export", params={"table": "all"}).json()
    assert len(complete["trace"]["tables"]["base_hits"]) == 31
