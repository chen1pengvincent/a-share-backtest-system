from copy import deepcopy
import json
from pathlib import Path
import sys

import numpy as np
import pytest

from lqw.research_fields import DAILY_BASIC_FIELDS, balance_timeline, daily_basic_values
from lqw.data_integrity import DataQualityGate, infer_requirement
from lqw.v04_strategy import evaluate_strategy, normalize_strategy, test_strategy as strategy_template
from lqw.contracts import ResearchBlocked
from lqw.v04_inputs import Dataset


def balance(period, announced, actual, assets, liabilities, report_type="1"):
    return {"end_date": period, "ann_date": announced, "f_ann_date": actual, "report_type": report_type,
            "total_assets": assets, "total_liab": liabilities}


def test_late_restatement_cannot_change_an_earlier_signal_or_displace_newer_period():
    rows = [balance("20181231", "20190430", "20190430", 100, 30, "5"),
            balance("20181231", "20190430", "20200618", 80, 40),
            balance("20190930", "20191031", "20191031", 120, 50)]
    timeline, notes = balance_timeline(rows)
    assert [(x["effective_date"], x["report_period"], x["total_assets"]) for x in timeline] == [
        ("20190430", "20181231", "100"), ("20191031", "20190930", "120")]
    assert notes["revisions_later_than_original_announcement"] == 1
    without_newer, _ = balance_timeline(rows[:2])
    assert [(x["effective_date"], x["total_assets"]) for x in without_newer] == [
        ("20190430", "100"), ("20200618", "80")]


def test_update_flag_does_not_resolve_unknown_publication_conflict():
    original = balance("20181231", "20190430", "20190430", 100, 30)
    timeline, _ = balance_timeline([dict(original, update_flag="0"), dict(original, update_flag="1")])
    assert timeline[0]["financial_observed"] and timeline[0]["total_assets"] == "100"
    changed = dict(original, total_assets=80, update_flag="1")
    timeline, notes = balance_timeline([original, changed])
    assert timeline[0]["financial_observed"] is False
    assert timeline[0]["total_assets"] is None
    assert notes["conflicting_versions"] == 1


def test_parent_report_and_missing_actual_publication_are_not_backdated():
    rows = [balance("20181231", "20190430", "20190430", 20, 10, "6"),
            balance("20181231", "20190430", None, 100, 30),
            balance("20181231", "20181201", "20181201", 100, 30)]
    timeline, notes = balance_timeline(rows)
    assert timeline == []
    assert notes["ignored_report_types"] == 1 and notes["invalid_dates"] == 2


def test_daily_units_and_provider_null_are_preserved_without_zero_filling():
    raw = {source: None for source, _ in DAILY_BASIC_FIELDS.values()}
    raw.update(total_mv=123.45, total_share=23.4567, pb=-0.4, turnover_rate=2.5)
    value = daily_basic_values(raw)
    assert value["total_mv"] == "1234500.00"
    assert value["total_share"] == "234567.0000"
    assert value["pb_ratio"] == "-0.4" and value["turnover_rate"] == "2.5"
    assert value["pe_ttm"] is None and value["daily_basic_observed"]
    del raw["pe_ttm"]
    assert not daily_basic_values(raw)["daily_basic_observed"]


def test_preflight_distinguishes_reported_null_from_missing_observation():
    columns = {"pe_ttm": np.array([np.nan, np.nan, 12.0]),
               "daily_basic_observed": np.array([1, 0, 1])}
    assert DataQualityGate._bad(columns, "pe_ttm").tolist() == [False, True, False]
    del columns["daily_basic_observed"]
    assert DataQualityGate._bad(columns, "pe_ttm").all()


def test_rotation_reads_all_declared_stocks_but_cannot_sell_other_versions_lots():
    from test_v04_adversarial import dataset
    source = dataset(("A", "B", "C"), count=3)
    for item in source["securities"]:
        item["code"] = item["security_id"] + ".SH"
    context = Dataset(source).context(source["calendar"][-1])
    context["securities"] = ["A", "B"]
    spec = strategy_template("momentum")
    spec.update(kind="python", source='''def evaluate(context, parameters, state):
    if context["phase"] == "new_opportunities":
        return {"candidates": [], "state": {}}
    assert context["securities"] == ["A", "B"]
    assert set(context["history"]) == {"A", "B"}
    assert [lot["lot_id"] for lot in context["lots"]] == ["owned"]
    return {"exits": [{"lot_id": parameters["sell"], "quantity": 100}], "state": {}}
''', parameters={"sell": "owned"})
    spec["universe"]["include_codes"] = ["A.SH", "B.SH"]
    spec["exit"]["max_hold_days"] = None
    spec = normalize_strategy(spec)
    owned = {"lot_id": "owned", "security_id": "A", "quantity": 100,
             "buy_date": source["calendar"][0], "fill_price": "10", "exit_version": spec["version"], "anchors": {}}
    other = dict(owned, lot_id="other", security_id="B", exit_version="other-version")
    result = evaluate_strategy(spec, context, lots=[owned, other])
    assert [x["lot_id"] for x in result["exits"]] == ["owned"]
    bad = deepcopy(spec)
    bad["parameters"]["sell"] = "other"
    bad = normalize_strategy(bad)
    owned["exit_version"] = bad["version"]
    with pytest.raises(ResearchBlocked, match="Python只能管理"):
        evaluate_strategy(bad, context, lots=[owned, other])


def test_new_case_requirements_and_original_dataset_projection_keep_fields():
    from test_v04_adversarial import dataset
    source = dataset(count=3)
    for row in source["bars"]:
        row.update(pb_ratio="2", pe_ttm=None, total_assets="100", total_liability="30",
                   daily_basic_observed=True, financial_observed=True)
    value = Dataset(source).context(source["calendar"][-1])["current"]["A"]
    assert value["pb_ratio"] == "2" and value["total_assets"] == "100"
    for field in ("pb_ratio", "total_assets", "total_liability", "pe_ttm", "total_mv"):
        spec = strategy_template("momentum")
        spec.update(kind="python", source='def evaluate(context, parameters, state):\n'
                    '    row=context["current"].get("A")\n'
                    f'    value=row.get("{field}") if row else None\n'
                    '    return {"candidates": [], "state": {"value": value}}\n')
        requirement = infer_requirement(spec, "2012-01-04", "2026-10-08")
        assert "current." + field in requirement.required_fields


def test_halted_holding_keeps_rotation_universe_and_real_suspension_flag(tmp_path):
    from test_data_integrity import make_fixture, spec_fixture
    from strategy_adapter import StrategyAdapter
    from lqw.data_integrity import RequirementGuard
    panel = make_fixture(tmp_path)
    halted = (panel.arrays['sid'] == 0) & (panel.arrays['date'] == 1)
    panel.arrays['suspended'][halted] = 1
    for field in ('open', 'high', 'low', 'close'):
        panel.arrays[field][halted] = 0
    spec = spec_fixture()
    spec.update(kind='python', source='''def evaluate(context, parameters, state):
    assert context['securities'] == ['S1', 'S2']
    assert context['current']['S1']['suspended'] is True
    assert float(context['current']['S1']['close']) == 1.0
    if context['phase'] == 'position_management':
        return {'exits': [], 'state': {}}
    return {'candidates': [{'security_id': sid, 'score': '1', 'target_weight': '0.1',
        'anchors': {'signal_date': context['date'], 'signal_low': '1', 'signal_close': '1'}}
        for sid in context['securities'] if not context['current'][sid]['suspended']], 'state': {}}
''')
    spec['exit']['max_hold_days'] = 1
    spec = normalize_strategy(spec)
    owned = {'lot_id': 'owned', 'security_id': 'S1', 'quantity': 100, 'cost': '100',
             'buy_date': panel.calendar[0], 'fill_price': '1', 'exit_version': spec['version'], 'anchors': {}}
    adapter = StrategyAdapter(panel, spec)
    adapter.requirement_guard = RequirementGuard(infer_requirement(spec, panel.calendar[0], panel.calendar[1]))
    candidates, trace, _, exits = adapter.evaluate(1, {'cash': '1000', 'lots': [owned], 'pending_sells': {}},
                                                  exit_policy='frozen_close', last_close={'S1': '1'})
    assert [item['security_id'] for item in candidates] == ['S2']
    assert trace['frozen_exit_prices'] == ['S1']
    assert any(item['lot_id'] == 'owned' and item['quantity'] == 100 for item in exits)
