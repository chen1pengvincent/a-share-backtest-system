"""Synthetic arithmetic only; no real issuer or investor evidence."""
from copy import deepcopy
import json
import pytest
from lqw.contracts import ResearchBlocked
from lqw.conversion_claim import checked_metadata, ROLE
from lqw.corporate_actions import terms_hash
from lqw.data import canonical, write_snapshot, open_snapshot, read_snapshot
from lqw.detail_store import DetailSink
from lqw.engine import run_backtest
from tests.component_compile import compile_component_inputs as compile_inputs
from lqw.multiyear_contract import make_contract, BASE_CASH
from lqw.share_exchange_inputs import sha
from tests.market_bundle_fixture import DAYS, SID, put, seal
from tests.share_bundle_fixture import bundle, TARGET


def inputs(tmp_path, claim=True):
    data, report = compile_inputs(bundle(tmp_path / 'input', claim=claim))
    plan = data['daily_research']['plan']
    spec = {**deepcopy(plan['account']), 'strategy': deepcopy(plan['strategy']),
        'start_date': DAYS[1], 'end_date': DAYS[-1], 'decision_time': '21:30', 'cash_payment_timing': BASE_CASH}
    return data, report, spec


def test_complete_compiler_and_account_keep_claim_separate_until_delivery(tmp_path):
    data, report, spec = inputs(tmp_path)
    result = run_backtest(spec, data)
    assert report['share_exchange_sources'][0]['initial_market_reference']['date'] == DAYS[2]
    assert result['fills'][0]['quantity'] == 900
    recognition, delivered = result['equity_curve'][-2:]
    assert recognition['positions'] == {} and recognition['receivables'] == '9000.00'
    assert recognition['cash'] == '995.00' and recognition['equity'] == '9995.00'
    assert delivered['positions'] == {TARGET: 900} and delivered['receivables'] == '0'
    assert delivered['equity'] == '9995.00'
    row = next(r for r in result['ledger'] if r['kind'] == 'conversion_claim_valuation')
    assert row['sellable'] == 0 and row['carried_cost'] == '9005.00'
    assert row['actual_registration_date'] is None
    last = [r for r in result['ledger'] if r['kind'] == 'close'][-1]
    assert last['sellable'] == {TARGET: 900}
    assert result['open_trades'][0]['buy_cost'] == '9005.00'
    assert all(not (f['security_id'] == TARGET and f['side'] == 'buy') for f in result['fills'])


def test_streaming_and_seven_detail_tables_are_exact(tmp_path):
    data, _, spec = inputs(tmp_path)
    manifest = write_snapshot(tmp_path / 'snapshots', data)
    reader = open_snapshot(tmp_path / 'snapshots', manifest['id'])
    full = run_backtest(spec, read_snapshot(tmp_path / 'snapshots', manifest['id']))
    assert run_backtest(spec, reader) == full
    sink = DetailSink(tmp_path / 'details', rows_per_file=2)
    compact = run_backtest(spec, reader, detail_sink=sink)
    for key in ('orders', 'fills', 'ledger', 'signals', 'equity_curve', 'closed_trades', 'open_trades'):
        assert list(sink.iter_rows(key)) == full[key]
    assert compact['metrics'] == full['metrics']


@pytest.mark.parametrize('change', ['price', 'stale', 'late', 'event_role', 'plan_role'])
def test_engine_and_streaming_reject_forged_or_downgraded_references(tmp_path, change):
    data, _, spec = inputs(tmp_path)
    event = data['corporate_actions'][0]
    plan = deepcopy(data['daily_research']['plan'])
    metadata = event['transition_claim']
    if change == 'price':
        metadata['valuation']['initial_price'] = '13.83'
        terms = event['stages']['entitlement']['terms']; terms['reference_price'] = '13.83'
        event['stages']['entitlement']['terms_sha256'] = terms_hash(terms)
        plan['share_exchange_transition_claims'][event['id']] = deepcopy(metadata)
    if change == 'stale':
        metadata['valuation']['initial_price_date'] = DAYS[1]
        plan['share_exchange_transition_claims'][event['id']] = deepcopy(metadata)
    if change == 'late':
        next(r for r in data['bars'] if r['security_id'] == TARGET and r['date'] == DAYS[2])['known_at'] = DAYS[3] + 'T10:00:00+08:00'
    if change == 'event_role': event.pop('transition_claim')
    if change == 'plan_role':
        plan.pop('share_exchange_transition_claims'); plan.pop('share_exchange_claim_contract')
    data['daily_research'] = make_contract(plan)
    with pytest.raises(ResearchBlocked): run_backtest(spec, data)
    manifest = write_snapshot(tmp_path / 'snapshots', data)
    with pytest.raises(ResearchBlocked): run_backtest(spec, open_snapshot(tmp_path / 'snapshots', manifest['id']))


def test_future_truncation_preserves_past_claim_cash_orders_and_signals(tmp_path):
    data, _, spec = inputs(tmp_path)
    full = run_backtest(spec, data)
    cut = deepcopy(data)
    cutoff = DAYS[3]
    cut['calendar'] = cut['calendar'][:-1]
    cut['bars'] = [r for r in cut['bars'] if r['date'] <= cutoff]
    cut['benchmark'] = cut['benchmark'][:-1]
    short = run_backtest({**spec, 'end_date': cutoff}, cut)
    for key in ('equity_curve', 'signals', 'fills', 'ledger'):
        assert short[key] == [r for r in full[key] if r['date'] <= cutoff]
    assert short['pending_conversion_claims'][0]['quantity'] == 900
    assert short['pending_conversion_claims'][0]['sellable'] == 0


def test_explicit_ordinary_exchange_without_transition_is_still_supported(tmp_path):
    data, _, spec = inputs(tmp_path, claim=False)
    result = run_backtest(spec, data)
    assert result['equity_curve'][-1]['positions'] == {TARGET: 900}
    assert 'conversion_claims' not in result['assumptions']


@pytest.mark.parametrize('field,value', [('date_role', 'actual_registration'),
    ('actual_registration_date', DAYS[3]), ('registration_completed_by', DAYS[2]),
    ('completion_date_role', 'exact_registration_date')])
def test_unknown_registration_cannot_be_relabelled_or_moved_early(tmp_path, field, value):
    data, _, _ = inputs(tmp_path)
    metadata = deepcopy(data['corporate_actions'][0]['transition_claim']); metadata[field] = value
    with pytest.raises(ResearchBlocked): checked_metadata(metadata)


@pytest.mark.parametrize('cutoff', [DAYS[1], DAYS[2]])
def test_truncation_before_claim_does_not_require_future_reference_price(tmp_path, cutoff):
    data, _, spec = inputs(tmp_path)
    full = run_backtest(spec, data)
    cut = deepcopy(data)
    cut['calendar'] = [d for d in cut['calendar'] if d <= cutoff]
    cut['bars'] = [r for r in cut['bars'] if r['date'] <= cutoff]
    cut['benchmark'] = [r for r in cut['benchmark'] if r['date'] <= cutoff]
    short = run_backtest({**spec, 'end_date': cutoff}, cut)
    for key in ('equity_curve', 'signals', 'fills', 'ledger'):
        assert short[key] == [r for r in full[key] if r['date'] <= cutoff]


def test_late_price_cannot_revalue_existing_claim(tmp_path):
    data, _, spec = inputs(tmp_path)
    next(r for r in data['bars'] if r['security_id'] == TARGET and r['date'] == DAYS[3])['known_at'] = DAYS[4] + 'T10:00:00+08:00'
    with pytest.raises(ResearchBlocked) as raised: run_backtest(spec, data)
    assert raised.value.code == 'conversion_claim_market_time'


def test_delivered_shares_sell_next_day_without_resetting_carried_cost(tmp_path):
    data, _, spec = inputs(tmp_path)
    spec['strategy'].update(kind='moving_average', lookback=2)
    first = next(r for r in data['bars'] if r['security_id'] == SID and r['date'] == DAYS[0])
    first.update(close='9', low='9')
    next_day = '2020-01-13'
    data['calendar'].append(next_day)
    data['benchmark'].append({**data['benchmark'][-1], 'date': next_day})
    row = deepcopy(next(r for r in data['bars'] if r['security_id'] == TARGET and r['date'] == DAYS[4]))
    row.update(date=next_day, model_available_at=next_day + 'T15:00:00+08:00')
    data['bars'].append(row)
    plan = deepcopy(data['daily_research']['plan'])
    plan['strategy'] = deepcopy(spec['strategy'])
    plan['dates'].update(raw_end=next_day, evaluation_end=next_day)
    data['daily_research'] = make_contract(plan)
    for rule in data['rules']: rule['effective_to'] = next_day
    result = run_backtest({**spec, 'end_date': next_day}, data)
    assert [(f['security_id'], f['side']) for f in result['fills']] == [(SID, 'buy'), (TARGET, 'sell')]
    assert result['equity_curve'][-1]['cash'] == '9990.00'
    assert result['equity_curve'][-1]['positions'] == {}
    assert result['closed_trades'][0]['buy_cost'] == '9005.00'
    assert result['closed_trades'][0]['pnl'] == '-10.00'


@pytest.mark.parametrize('modern', [True, False])
def test_target_equity_during_claim_is_explicitly_blocked(tmp_path, modern):
    from lqw.corporate_actions import RESEARCH_VERSION
    from tests.test_share_exchange_inputs import stage
    data, _, spec = inputs(tmp_path)
    action = {'id': 'target-dividend-during-claim', 'security_id': TARGET, 'kind': 'cash_dividend',
              'record_date': DAYS[3], 'ex_date': DAYS[4], 'pay_date': DAYS[4], 'amount_per_share': '1'}
    if modern:
        action = {'schema_version': RESEARCH_VERSION, 'id': action['id'], 'security_id': TARGET,
            'kind': 'distribution', 'stages': {'registration': stage('registration', DAYS[3]),
                'entitlement': stage('entitlement', DAYS[4], {'retained_ratio': '1', 'bonus_ratio': '0', 'cash_per_old_share': '1'}),
                'cash_payment': stage('cash_payment', DAYS[4])}}
    data['corporate_actions'].append(action)
    with pytest.raises(ResearchBlocked) as raised: run_backtest(spec, data)
    assert raised.value.code == 'conversion_claim_contract'


@pytest.mark.parametrize('mutation', ['delete_elections', 'delete_hashes', 'delete_event_choice', 'changed_choice', 'double_delete_claim'])
def test_frozen_event_role_and_cash_election_cannot_downgrade(tmp_path, mutation):
    data, _, spec = inputs(tmp_path)
    plan = deepcopy(data['daily_research']['plan']); event = data['corporate_actions'][0]
    if mutation == 'delete_elections': plan.pop('share_exchange_cash_elections')
    if mutation == 'delete_hashes': plan.pop('share_exchange_event_sha256')
    if mutation == 'delete_event_choice': event.pop('conversion_election')
    if mutation == 'changed_choice': plan['share_exchange_cash_elections'][event['id']] = 'exercise_cash_option'
    if mutation == 'double_delete_claim':
        event.pop('transition_claim'); plan.pop('share_exchange_transition_claims'); plan.pop('share_exchange_claim_contract')
    data['daily_research'] = make_contract(plan)
    with pytest.raises(ResearchBlocked): run_backtest(spec, data)
