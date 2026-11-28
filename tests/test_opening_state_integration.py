"""Real compiler and account exercise, using synthetic daily-price fixtures."""
from copy import deepcopy
import json
import pytest
from lqw.contracts import ResearchBlocked
from lqw.data import write_snapshot, read_snapshot, open_snapshot
from lqw.engine import run_backtest
from lqw.intraday_halts import OPENING_POLICY
from lqw.multiyear_contract import make_contract, BASE_CASH
from tests.component_compile import compile_component_inputs as compile_inputs
from tests.market_bundle_fixture import build, put, seal, receipt, CODE, SID, DAYS


def inputs(tmp_path):
    root = build(tmp_path / 'input')
    plan = json.loads((root / 'plan.json').read_bytes())
    plan['intraday_halt_policy'] = OPENING_POLICY
    plan['account']['max_participation'] = '1'
    plan['account']['initial_cash'] = plan['initial_state']['cash'] = '10000'
    put(root / 'plan.json', plan)
    manifest = json.loads((root / 'manifest.json').read_bytes())
    params = {'start_date': DAYS[0].replace('-', ''), 'end_date': DAYS[-1].replace('-', '')}
    receipt(root, 'suspend_d', params, [{'ts_code': CODE, 'trade_date': DAYS[2].replace('-', ''),
        'suspend_type': 'S', 'suspend_timing': '09:30-13:00'}], limit=5000, market=True)
    seal(root, manifest)
    data, report = compile_inputs(root)
    spec = {**deepcopy(plan['account']), 'strategy': deepcopy(plan['strategy']),
        'start_date': DAYS[1], 'end_date': DAYS[-1], 'decision_time': '21:30', 'cash_payment_timing': BASE_CASH}
    return data, report, spec


def test_complete_bar_retained_but_opening_order_rejected_without_fee(tmp_path):
    data, report, spec = inputs(tmp_path)
    row = next(r for r in data['bars'] if r['date'] == DAYS[2])
    assert row['suspended'] is False and row['opening_blocked'] is True
    assert row['open'] == row['close'] == '10' and row['volume'] == '10000'
    result = run_backtest(spec, data)
    assert result['orders'][0]['reason'] == 'opening_suspended'
    assert all(f['date'] != DAYS[2] for f in result['fills'])
    assert result['equity_curve'][1]['cash'] == '10000.00'
    assert result['fills'][0]['date'] == DAYS[3]
    checked = next(r for r in report['price_comparisons'] if r['date'] == DAYS[2])
    assert checked['opening_state']['opening_blocked'] is True
    assert checked['primary']['close'] == 10
    manifest = write_snapshot(tmp_path / 'snapshots', data)
    assert run_backtest(spec, read_snapshot(tmp_path / 'snapshots', manifest['id'])) == run_backtest(spec, open_snapshot(tmp_path / 'snapshots', manifest['id']))


@pytest.mark.parametrize('change', ['drop_flag', 'drop_records', 'false_flag', 'full_day', 'wrong_type', 'drop_plan'])
def test_engine_rejects_deleted_or_contradictory_opening_state(tmp_path, change):
    data, _, spec = inputs(tmp_path)
    row = next(r for r in data['bars'] if r['date'] == DAYS[2])
    if change == 'drop_flag': row.pop('opening_blocked')
    if change == 'drop_records': row.pop('opening_state_records')
    if change == 'false_flag': row['opening_blocked'] = False
    if change == 'full_day': row['suspended'] = True
    if change == 'wrong_type': row['opening_blocked'] = 1
    if change == 'drop_plan':
        plan = deepcopy(data['daily_research']['plan']); plan.pop('intraday_halt_policy')
        data['daily_research'] = make_contract(plan)
    with pytest.raises(ResearchBlocked) as error: run_backtest(spec, data)
    assert error.value.code == 'opening_halt_contract'
