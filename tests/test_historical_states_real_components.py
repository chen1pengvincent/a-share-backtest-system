"""Replays existing real wire bytes only; no downloads, account runs or grants."""
from collections import defaultdict
from copy import deepcopy
from decimal import Decimal
import importlib.util
import json
from pathlib import Path

import pytest

from lqw.contracts import ResearchBlocked
from lqw.data import canonical
from lqw.dated_price_rules import DatedStatePrices, expected_limits, check_opening_bounds
from lqw.historical_states import HistoricalStates, corroborate_state_rows, state_from_name
from tests.component_compile import compile_component_inputs as compile_inputs
from lqw.multiyear_inputs import check_bundle
from lqw.multiyear_provider import digest, validate_tushare
from tests.market_bundle_fixture import build

BASE = Path(__file__).resolve().parents[1]
FROZEN = BASE / 'evidence/multiyear-research-20261011/review/offline-purpose-product-batch-v1'
if not FROZEN.is_dir():
    pytest.skip(f"精简交接包未附历史归档 {FROZEN.relative_to(BASE)}", allow_module_level=True)


def materials():
    payload = (FROZEN / 'real-component-fixtures.json').read_bytes()
    assert digest(payload) == 'c784c466f127b9c4c24225c38aed3e82eb34fdd0688ea086a7a70676aa285bdd'
    fixture = json.loads(payload)
    candidate = next(c for c in fixture['candidates'] if c['registered_code'] == '300799.SZ')
    inventory = [r for r in fixture['receipt_inventory'] if r['receipt_id'] in candidate['receipt_ids']
                 or (r['call']['api'] == 'trade_cal' and r['call']['params'].get('exchange') == 'SZSE'
                     and r['call']['params']['start_date'] == '20180101')]
    raw, sources = defaultdict(list), defaultdict(list)
    for item in inventory:
        path = BASE / item['receipt']['frozen_copy']
        payload = path.read_bytes()
        assert digest(payload) == item['receipt']['sha256'] and len(payload) == item['receipt']['bytes']
        value = json.loads(payload)
        assert value['id'] == item['receipt_id']
        body = (BASE / item['body']['frozen_copy']).read_bytes()
        assert digest(body) == item['body']['sha256'] and len(body) == item['body']['bytes']
        validate_tushare(value, path.parent, value['call'])
        api = value['call']['api']
        raw[api].extend(value['result']['rows'])
        sources[api].append({'id': value['id'], 'path': path.relative_to(BASE).as_posix(),
                            'wire_bytes_retained': True, 'request': value['call']})
    calendar = sorted(r['cal_date'][:4] + '-' + r['cal_date'][4:6] + '-' + r['cal_date'][6:]
                      for r in raw['trade_cal'] if r['is_open'])
    return fixture, candidate, raw, sources, calendar


def test_286_real_ST_rows_corroborate_but_do_not_grant_official_state():
    _, _, raw, _, calendar = materials()
    active = [d for d in calendar if '2019-10-29' <= d < '2024-07-29']
    original = canonical(raw)
    result = corroborate_state_rows(raw['namechange'], raw['stock_st'], active)
    assert len(active) == 1153
    assert result['risk_warning_days'] == 286 and result['delisting_days'] == 15
    assert result['state_by_day']['2023-05-04'] == 'risk_warning'
    assert result['state_by_day']['2024-07-05'] == 'risk_warning'
    assert result['state_by_day']['2024-07-08'] == 'delisting'
    assert result['qualification_granted'] is False and result['historical_known_at'] is None
    assert canonical(raw) == original
    with pytest.raises(ResearchBlocked):
        corroborate_state_rows(raw['namechange'], raw['stock_st'][1:], active)


def test_real_supplier_ST_agreement_cannot_pass_without_official_start_fact():
    _, candidate, raw, sources, _ = materials()
    sid = candidate['security_id']
    sec = {'security_id': sid, 'vendor_code': '300799.SZ', 'list_date': '2019-10-29',
           'delist_date': '2024-07-29', 'board': 'CHINEXT', 'exchange': 'SZSE'}
    spans = [('normal', '2019-10-29', '2023-05-04'), ('risk_warning', '2023-05-04', '2024-07-08'),
             ('delisting', '2024-07-08', '2024-07-29')]
    rules, intervals = [], []
    for state, first, end in spans:
        rule_id = 'component-only-' + state
        rules.append({'id': rule_id, 'state': state, 'board': 'CHINEXT', 'effective_from': first,
                      'effective_to': None, 'price_limit_contract': 'dated-state-price-limit-v1'})
        refs = {}
        for api in ('namechange', 'stock_st'):
            source = sources[api][0]
            refs[api] = [{'receipt_id': source['id'], 'row_index_zero_based': i, 'record_sha256': digest(canonical(r))}
                         for i, r in enumerate(raw[api]) if api == 'stock_st' or state_from_name(r) == state]
        intervals.append({'id': state, 'security_id': sid, 'state': state, 'effective_from': first,
            'effective_to_exclusive': end, 'rule_contract_id': rule_id, 'raw_name_refs': refs['namechange'],
            'raw_st_refs': refs['stock_st'] if state == 'risk_warning' else [], 'official_refs': ['retained_rules_only'],
            'known_at': None, 'model_available_at': first + 'T15:00:00+08:00'})
    # The actual general rule PDF is not an issuer ST transition notice. Merely
    # citing it cannot fill in a missing issuer-specific official start fact.
    proof_file = BASE / 'evidence/multiyear-research-20261011/frozen-inputs-pingan-v2/proofs/szse-2023-rules.pdf'
    assert digest(proof_file.read_bytes()) == '7018114a6e11deb239c2a72e71e49defc6e8841b3e2c093b3bbf809282c67222'
    with pytest.raises(ResearchBlocked) as exc:
        HistoricalStates(BASE, {'schema_version': 'explicit-state-intervals-v1', 'intervals': intervals},
                         {'selection': {'security_ids': [sid]}}, [sec], rules,
                         [{'id': 'retained_rules_only', 'state_facts': []}], sources, raw)
    assert exc.value.code == 'historical_state_official'


def test_real_15_delisting_sessions_keep_raw_first_day_and_null_reference():
    fixture, _, raw, _, calendar = materials()
    days = [d for d in calendar if '2024-07-08' <= d < '2024-07-29']
    assert len(days) == 15 and days[-1] == '2024-07-26'
    daily = {r['trade_date']: r for r in raw['daily']}
    limits = {r['trade_date']: r for r in raw['stk_limit']}
    original = canonical(raw)
    for current in days:
        key = current.replace('-', '')
        primary, limit = daily[key], limits[key]
        rule = {'unrestricted': current == days[0], 'reference_basis': 'previous_close',
                'up_rate': Decimal('.2'), 'down_rate': Decimal('.2')}
        up, down = expected_limits(rule, Decimal(str(primary['pre_close'])))
        if current == days[0]:
            assert up is down is None and limit['up_limit'] == 999999.999 and limit['down_limit'] == .01
        else:
            assert (up, down) == (Decimal(str(limit['up_limit'])), Decimal(str(limit['down_limit'])))
            assert down <= Decimal(str(primary['low'])) <= Decimal(str(primary['high'])) <= up
    assert limits['20240723']['pre_close'] is None
    assert daily['20240723']['pre_close'] == daily['20240722']['close'] == 1.06
    assert fixture['state_and_delisting_rule_example']['qualification_granted'] is False
    assert canonical(raw) == original


@pytest.mark.parametrize('transfer', [False, True])
def test_legacy_snapshot_and_report_are_byte_identical_to_frozen_compiler(tmp_path, transfer):
    source = FROZEN / 'sources/lqw/multiyear_inputs.py'
    assert digest(source.read_bytes()) == 'f50abb3107b0fcc29d2a7140b0df955bd1407e5c84eb0dcac780d77c8e84117c'
    spec = importlib.util.spec_from_file_location('lqw._frozen_pre_state_compiler', source)
    frozen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(frozen)
    root = build(tmp_path / 'input', transfer=transfer)
    current, previous = compile_inputs(root), frozen.compile_inputs(root)
    assert canonical(current[0]) == canonical(previous[0])
    assert canonical(current[1]) == canonical(previous[1])


def test_real_source_bound_IPO_ST_and_delisting_modules_are_positive():
    from tests.real_state_price_fixture import components
    c = components(); sid = c['security']['security_id']
    states = HistoricalStates(BASE, c['states'], {'selection': {'security_ids': [sid]}},
                              [c['security']], c['rules'], c['proofs'], c['sources'], c['raw'])
    checks = states.validate_security(sid, c['active_days'], c['raw']['namechange'], c['raw']['stock_st'])
    prices = DatedStatePrices(c['events'], [c['security']], c['rules'], states, c['proofs'])
    by_date = {r['trade_date']: r for r in c['raw']['daily']}
    ipo = prices.at(sid, '2019-10-29', c['calendar'])
    assert ipo['issue_price'] == Decimal('21.48')
    assert expected_limits(ipo, Decimal('21.48')) == (Decimal('30.93'), Decimal('13.75'))
    check_opening_bounds(ipo, by_date['20191029'])
    assert ipo['opening_order_policy'] == 'block_ipo_auction_unmodeled'
    assert prices.at(sid, '2020-08-21', c['calendar'])['rate'] == Decimal('.1')
    changed = prices.at(sid, '2020-08-24', c['calendar'])
    assert changed['rate'] == Decimal('.2') and changed['unrestricted'] is False
    assert changed['initial_sessions'] == ['2019-10-29']
    assert checks['risk_warning_days'] == 286 and checks['delisting_days'] == 15
    assert prices.at(sid, '2024-07-08', c['calendar'])['unrestricted'] is True
    assert prices.at(sid, '2024-07-09', c['calendar'])['unrestricted'] is False
    prices.report()
    assert c['account_runs'] == 0 and c['qualification_granted'] is False


@pytest.mark.parametrize('missing', ['state', 'issue_price', 'listing_date'])
def test_real_source_bound_component_loses_capability_if_required_official_fact_removed(missing):
    from tests.real_state_price_fixture import components
    c = components(); sid = c['security']['security_id']
    proof_id, table = {'state': ('szse-zuojiang-risk-warning-20230428', 'state_facts'),
                       'issue_price': ('szse-zuojiang-ipo-result-20191023', 'price_event_facts'),
                       'listing_date': ('cninfo-zuojiang-listing-notice-20191028', 'price_event_facts')}[missing]
    next(p for p in c['proofs'] if p['id'] == proof_id).pop(table)
    with pytest.raises(ResearchBlocked):
        states = HistoricalStates(BASE, c['states'], {'selection': {'security_ids': [sid]}},
                                  [c['security']], c['rules'], c['proofs'], c['sources'], c['raw'])
        DatedStatePrices(c['events'], [c['security']], c['rules'], states, c['proofs'])


def test_real_whole_candidate_passes_state_prices_then_blocks_unexplained_factor(tmp_path):
    from tests.real_state_price_fixture import build_real_candidate
    root = build_real_candidate(tmp_path / 'candidate')
    manifest, _, raw, *_ = check_bundle(root)
    assert len(raw['daily']) == 1101 and len(raw['stk_limit']) == len(raw['adj_factor']) == 1153
    assert len(raw['stock_st']) == 286 and len(raw['suspend_d']) == 56
    assert manifest['legacy_primary'][0]['tables'] == ['stock_basic']
    with pytest.raises(ResearchBlocked) as exc: compile_inputs(root)
    assert exc.value.code == 'multiyear_unexplained_adjustment'
