"""Synthetic arithmetic and execution boundaries; no real investor eligibility."""
from copy import deepcopy

import pytest

from lqw.contracts import ResearchBlocked
from lqw.engine import run_backtest
from lqw.multiyear_contract import make_contract, check_spec, BASE_CASH
from tests.component_compile import compile_component_inputs as compile_inputs
from lqw.rules import RuleBook
from lqw.state_admission import checked_policy, StateBuyGuard, POLICY_VERSION, RULE_CONTRACT
from tests.market_bundle_fixture import build, SID, DAYS


def policy(risk='allow', delisting='allow'):
    return {'schema_version': POLICY_VERSION,
            'scope': 'single_simulated_investor_all_accounts_no_external_trades',
            'evidence_kind': 'explicit_research_assumption_not_verified_personal_eligibility',
            'risk_warning': {'buy': risk, 'risk_disclosure': 'assumed_signed' if risk == 'allow' else 'not_assumed'},
            'delisting': {'buy': delisting, 'risk_disclosure': 'assumed_signed' if delisting == 'allow' else 'not_assumed',
                          'experience_and_assets': 'assumed_eligible' if delisting == 'allow' else 'not_assumed'}}


def enabled_plan(plan, value=None):
    plan.update(historical_state_contract='explicit-state-intervals-v1',
                market_rule_contract='dated-state-price-limit-v1', state_admission_policy=value or policy())
    return plan


def execution_rule(base, state, cap=500000):
    return {**base, 'id': 'synthetic-' + state, 'state': state,
            'state_execution_contract': RULE_CONTRACT, 'buy_admission': state,
            'daily_buy_limit': cap, 'daily_buy_limit_source_refs': base['source_refs'] if cap else []}


def inputs(tmp_path, *, state='risk_warning', cap=500000, admission=None):
    # Compile the existing synthetic normal fixture, then explicitly create a
    # synthetic engine input. This is not a state compiler qualification fixture.
    data, _ = compile_inputs(build(tmp_path / 'input'))
    plan = enabled_plan(deepcopy(data['daily_research']['plan']), admission)
    plan['account']['max_participation'] = '1'
    data['daily_research'] = make_contract(plan)
    data['rules'].append(execution_rule(data['rules'][0], state, cap))
    for row in data['bars']:
        row['state'] = state
        row['opening_order_policy'] = 'standard_proxy'
    spec = {**deepcopy(plan['account']), 'strategy': deepcopy(plan['strategy']),
            'start_date': DAYS[1], 'end_date': DAYS[-1], 'decision_time': '21:30', 'cash_payment_timing': BASE_CASH}
    return data, spec


@pytest.mark.parametrize('mutation', [
    lambda p: p.pop('state_admission_policy'),
    lambda p: p.update(historical_state_contract='unknown'),
    lambda p: p['state_admission_policy'].update(scope='only_this_account_unknown_other_accounts'),
    lambda p: p['state_admission_policy'].update(evidence_kind='personal_eligibility_verified'),
    lambda p: p['state_admission_policy']['risk_warning'].update(risk_disclosure='not_assumed'),
    lambda p: p['state_admission_policy']['delisting'].update(risk_disclosure='not_assumed'),
    lambda p: p['state_admission_policy']['delisting'].update(experience_and_assets='not_assumed'),
    lambda p: p['state_admission_policy']['delisting'].update(experience_and_assets=1000000),
    lambda p: p['state_admission_policy']['risk_warning'].update(buy=True),
    lambda p: p['state_admission_policy']['risk_warning'].update(extra_permission=True),
])
def test_missing_ambiguous_or_unjustified_assumptions_block(mutation):
    plan = enabled_plan({})
    mutation(plan)
    with pytest.raises(ResearchBlocked, match='假设|合同|经验|准入'):
        checked_policy(plan)


def test_policy_is_frozen_and_personal_cash_is_never_a_qualification():
    plan = enabled_plan({'account': {'initial_cash': '1000000000'}}, policy(delisting='reject'))
    original = deepcopy(plan)
    checked = checked_policy(plan)
    assert checked['delisting']['buy'] == 'reject' and plan == original
    checked['delisting']['buy'] = 'allow'
    assert plan == original
    assert checked_policy({}) is None


def test_daily_cap_counts_split_buys_not_sales_or_unfilled_checks(tmp_path):
    data, _ = inputs(tmp_path)
    rule = RuleBook(data['rules'], 'research_model').at(DAYS[1], 'SZ_MAIN', 'risk_warning')
    guard = StateBuyGuard(policy())
    assert guard.reason(DAYS[1], SID, 'buy', 300000, 'risk_warning', rule) is None
    # Merely checking an order that later fails price/cash does not consume cap.
    assert guard.reason(DAYS[1], SID, 'buy', 500000, 'risk_warning', rule) is None
    guard.record_fill(DAYS[1], SID, 'buy', 300000)
    guard.record_fill(DAYS[1], SID, 'sell', 300000)
    assert guard.reason(DAYS[1], SID, 'buy', 200000, 'risk_warning', rule) is None
    guard.record_fill(DAYS[1], SID, 'buy', 200000)
    assert guard.reason(DAYS[1], SID, 'buy', 1, 'risk_warning', rule) == 'investor_daily_buy_limit'
    assert guard.reason(DAYS[1], 'DIFFERENT_STABLE_ID', 'buy', 500000, 'risk_warning', rule) is None
    assert guard.reason(DAYS[2], SID, 'buy', 500000, 'risk_warning', rule) is None
    with pytest.raises(ResearchBlocked): guard.reason(DAYS[1], SID, 'buy', 1, 'risk_warning', rule)


def test_delisting_does_not_inherit_warning_cap(tmp_path):
    data, _ = inputs(tmp_path, state='delisting', cap=None)
    rule = RuleBook(data['rules'], 'research_model').at(DAYS[1], 'SZ_MAIN', 'delisting')
    guard = StateBuyGuard(policy())
    guard.record_fill(DAYS[1], SID, 'buy', 500000)
    assert guard.reason(DAYS[1], SID, 'buy', 1000000, 'delisting', rule) is None


@pytest.mark.parametrize('field,value', [('daily_buy_limit', True), ('daily_buy_limit', '500000'),
    ('daily_buy_limit', -1), ('daily_buy_limit', None), ('daily_buy_limit_source_refs', []),
    ('daily_buy_limit_source_refs', ['unknown_source']), ('state_execution_contract', 'unknown'),
    ('buy_admission', 'delisting')])
def test_invalid_or_unbound_dated_limit_blocks(tmp_path, field, value):
    data, _ = inputs(tmp_path)
    data['rules'][-1][field] = value
    with pytest.raises(ResearchBlocked): RuleBook(data['rules'], 'research_model')


def test_current_execution_state_controls_buy_permission(tmp_path):
    data, spec = inputs(tmp_path, admission=policy(risk='reject'))
    for row in data['bars']:
        if row['date'] <= DAYS[1]: row['state'] = 'normal'
    result = run_backtest(spec, data)
    assert result['orders'][0]['decision_date'] == DAYS[1]
    assert result['orders'][0]['execution_date'] == DAYS[2]
    assert result['orders'][0]['reason'] == 'risk_warning_buy_not_assumed_eligible'
    assert not result['fills'] and result['equity_curve'][-1]['cash'] == '1000000.00'
    assert result['assumptions']['state_admission_policy']['risk_warning']['buy'] == 'reject'


def test_engine_limit_is_not_order_resized_and_rejected_buy_has_no_fee(tmp_path):
    data, spec = inputs(tmp_path, cap=500)
    result = run_backtest(spec, data)
    assert result['orders'][0]['quantity'] > 500
    assert result['orders'][0]['reason'] == 'investor_daily_buy_limit'
    assert not result['fills'] and result['equity_curve'][-1]['cash'] == '1000000.00'


def test_engine_allows_assumed_eligible_buys_and_matches_plain_arithmetic(tmp_path):
    data, spec = inputs(tmp_path)
    # Actual prior volume caps this fixture at 10,000 shares, so use small cash.
    spec['initial_cash'] = '10000'
    result = run_backtest(spec, data)
    first = result['fills'][0]
    assert first['side'] == 'buy' and first['quantity'] == 900
    assert first['notional'] == '9000.00' and first['fees']['commission'] == '5.00'
    assert result['equity_curve'][-1]['cash'] == '995.00'


def test_warning_permission_does_not_grant_delisting_permission(tmp_path):
    data, spec = inputs(tmp_path, state='delisting', cap=None, admission=policy(delisting='reject'))
    result = run_backtest(spec, data)
    assert result['orders'][0]['reason'] == 'delisting_buy_not_assumed_eligible'
    assert not result['fills']


def test_buy_permission_does_not_block_sale_of_existing_holding(tmp_path):
    data, spec = inputs(tmp_path, admission=policy(risk='reject'))
    spec['initial_cash'] = '10000'
    spec['strategy'].update(kind='moving_average', lookback=2)
    for row in data['bars']:
        if row['date'] <= DAYS[2]: row['state'] = 'normal'
        if row['date'] == DAYS[1]: row.update(close='11', high='11')
        if row['date'] == DAYS[2]: row.update(close='9', low='9')
    result = run_backtest(spec, data)
    assert [(f['date'], f['side']) for f in result['fills']][:2] == [(DAYS[2], 'buy'), (DAYS[3], 'sell')]
    assert result['fills'][1]['rule_id'] == 'synthetic-risk_warning'
    assert result['equity_curve'][-1]['positions'] == {}


def test_state_execution_contract_is_checked_for_sells_even_without_cap(tmp_path):
    data, _ = inputs(tmp_path, state='delisting', cap=None)
    rule = RuleBook(data['rules'], 'research_model').at(DAYS[1], 'SZ_MAIN', 'delisting')
    guard = StateBuyGuard(policy(delisting='reject'))
    assert guard.reason(DAYS[1], SID, 'sell', 100, 'delisting', rule) is None
    with pytest.raises(ResearchBlocked): guard.reason(DAYS[1], SID, 'sell', 100, 'risk_warning', rule)


def test_nonnormal_rule_contract_cannot_be_omitted_or_used_without_policy(tmp_path):
    data, spec = inputs(tmp_path)
    bad = deepcopy(data)
    for key in ('state_execution_contract', 'buy_admission', 'daily_buy_limit', 'daily_buy_limit_source_refs'):
        bad['rules'][-1].pop(key)
    with pytest.raises(ResearchBlocked): run_backtest(spec, bad)
    plan = deepcopy(data['daily_research']['plan'])
    plan.pop('historical_state_contract'); plan.pop('state_admission_policy')
    plan['market_rule_contract'] = 'dated-normal-price-limit-v1'
    data['daily_research'] = make_contract(plan)
    with pytest.raises(ResearchBlocked): run_backtest(spec, data)


def test_ui_request_cannot_change_frozen_admission_policy(tmp_path):
    data, spec = inputs(tmp_path)
    spec['state_admission_policy'] = policy(risk='reject')
    with pytest.raises(ResearchBlocked): check_spec(data['daily_research'], spec)
    with pytest.raises(ResearchBlocked): run_backtest(spec, data)


@pytest.mark.parametrize('state', ['risk_warning', 'delisting', 'unknown', None, True, ['normal']])
def test_omitting_both_rule_and_plan_contract_never_downgrades_state(tmp_path, state):
    data, spec = inputs(tmp_path)
    for key in ('state_execution_contract', 'buy_admission', 'daily_buy_limit', 'daily_buy_limit_source_refs'):
        data['rules'][-1].pop(key)
    plan = deepcopy(data['daily_research']['plan'])
    plan.pop('historical_state_contract'); plan.pop('state_admission_policy')
    plan['market_rule_contract'] = 'dated-normal-price-limit-v1'
    data['daily_research'] = make_contract(plan)
    for row in data['bars']: row['state'] = state
    with pytest.raises(ResearchBlocked) as error: run_backtest(spec, data)
    assert error.value.code == 'state_admission_contract'


def test_new_price_contract_alone_cannot_omit_state_and_admission():
    with pytest.raises(ResearchBlocked): checked_policy({'market_rule_contract': 'dated-state-price-limit-v1'})


@pytest.mark.parametrize('value', [None, 'unknown', True])
def test_new_opening_policy_cannot_be_deleted_or_unknown(tmp_path, value):
    data, spec = inputs(tmp_path)
    data['bars'][2]['opening_order_policy'] = value
    with pytest.raises(ResearchBlocked): run_backtest(spec, data)


def test_ipo_auction_blocks_frozen_order_without_fees_or_cap_consumption(tmp_path):
    data, spec = inputs(tmp_path)
    data['bars'][2]['opening_order_policy'] = 'block_ipo_auction_unmodeled'
    result = run_backtest(spec, data)
    assert result['orders'][0]['reason'] == 'ipo_opening_auction_not_modeled'
    assert all(f['date'] != DAYS[2] for f in result['fills'])
    assert result['equity_curve'][1]['cash'] == '1000000.00'
