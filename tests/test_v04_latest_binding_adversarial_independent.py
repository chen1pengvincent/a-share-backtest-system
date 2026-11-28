"""A later-observed market row must be bound to this plan's input source."""
from copy import deepcopy

import pytest

from lqw.contracts import ResearchBlocked
from lqw.store import Store
from lqw import v04_execution as execution
from test_v04_latest_observation import inputs, DAY, NEXT
from test_v04_execution import config, lot


def freeze(tmp_path, manifest, market):
    account = execution.create_account(Store(tmp_path), account_id='independent-source-binding',
        initial_cash='10000', execution_config=config(), strategy_family_id='fixture',
        evidence='latest_exploration', mode='historical_replay')
    return execution.freeze_plan(account, signal_date=DAY, execute_date=NEXT,
        buys=[{'security_id': 'A', 'target_weight': '0.5', 'reason': 'registered exploration'}],
        sells=[], market_by_sid=market, strategy_version='v1', exit_version='v1', input_manifest=manifest)


@pytest.mark.parametrize('attack', ['both_source_ids_changed', 'same_id_other_acquisition', 'corporate_source_reused'])
def test_late_observation_cannot_borrow_unbound_or_nonmarket_manifest_source(tmp_path, attack):
    manifest, market = inputs(); row = market['A']; source = manifest['sources'][0]
    if attack == 'both_source_ids_changed':
        row['source_ref'] = 'not-in-this-manifest'
        row['availability_evidence']['source_ref'] = 'not-in-this-manifest'
    elif attack == 'same_id_other_acquisition':
        changed = '2026-10-24T09:00:00+08:00'
        row.update(known_at=changed, acquired_at=changed, validated_at=changed)
        row['availability_evidence']['available_no_later_than'] = changed
    elif attack == 'corporate_source_reused':
        source['role'] = 'corporate_coverage'
        source['published_at'] = DAY + 'T20:00:00+08:00'
    # The manifest can be valid on its own; the row must also reference a
    # matching market observation actually present in this plan's manifest.
    assert execution._input_contract(manifest, DAY, 'historical_replay') is True
    try:
        result = freeze(tmp_path, manifest, market)
    except ResearchBlocked:
        return
    assert not result['orders'], attack
    assert any(item['status'] == 'unknown' for item in result['excluded'])


def test_exact_manifest_source_retains_real_acquisition_and_full_order(tmp_path):
    manifest, market = inputs(); original = deepcopy((manifest, market))
    result = freeze(tmp_path, manifest, market)
    assert len(result['orders']) == 1 and result['orders'][0]['quantity'] == 500
    assert (manifest, market) == original
    assert result['request']['market_by_sid']['A']['known_at'] == '2026-10-24T08:00:00+08:00'


@pytest.mark.parametrize('path', ['holding_valuation', 'sell'])
def test_binding_is_required_for_existing_holdings_and_sell_orders_too(tmp_path, path):
    manifest, market = inputs()
    market['A']['source_ref'] = market['A']['availability_evidence']['source_ref'] = 'unbound-original'
    account = execution.create_account(Store(tmp_path), account_id='held-source-binding', initial_cash='10000',
        execution_config=config(), strategy_family_id='fixture', evidence='latest_exploration', mode='historical_replay')
    held = lot('held-A', 'A'); held.update(buy_date='2025-05-29', sellable_date='2025-05-30')
    account['lots'] = [held]
    result = execution.freeze_plan(account, signal_date=DAY, execute_date=NEXT,
        buys=[{'security_id': 'A', 'target_weight': '0.5', 'reason': 'existing holding target'}] if path == 'holding_valuation' else [],
        sells=[{'lot_id': 'held-A', 'quantity': 100, 'reason': 'known exit'}] if path == 'sell' else [],
        market_by_sid=market, strategy_version='v1', exit_version='v1', input_manifest=manifest)
    assert not result['orders']
    expected = 'frozen_equity_unknown' if path == 'holding_valuation' else 'market_published_after_freeze'
    assert any(row['reason'] == expected and row['status'] == 'unknown' for row in result['excluded'])


@pytest.mark.parametrize('role', ['market_bar', 'market_field_original'])
def test_both_real_market_roles_can_support_exact_late_observations(tmp_path, role):
    manifest, market = inputs(); manifest['sources'][0]['role'] = role
    result = freeze(tmp_path, manifest, market)
    assert len(result['orders']) == 1
