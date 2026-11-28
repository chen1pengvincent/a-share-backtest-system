"""Complete wire replay, state/rule compilation and adversarial mutations."""
from copy import deepcopy
from decimal import Decimal

import pytest

from lqw.contracts import ResearchBlocked
from lqw.historical_states import normalized_name_interval, corroborate_state_rows
from lqw.multiyear_inputs import check_bundle
from tests.component_compile import compile_component_inputs as compile_inputs
from tests.market_bundle_fixture import change_doc, seal, put, DAYS, SID, CODE
from tests.state_bundle_fixture import build_states, read, replace_rows, raw_refs


def test_complete_three_state_compile_preserves_raw_sentinels_and_unknown_times(tmp_path):
    root = build_states(tmp_path / 'input')
    check_bundle(root)
    data, report = compile_inputs(root)
    assert [r['state'] for r in data['bars']] == ['normal', 'normal', 'risk_warning', 'delisting', 'delisting']
    first = data['bars'][3]
    assert first['limit_up'] is first['limit_down'] is None and first['price_limit_status'] == 'unrestricted'
    raw = report['price_comparisons'][3]['dated_price_limit_rule']['provider_row_retained']
    assert raw['up_limit'] == 999999.999 and raw['down_limit'] == .01
    assert Decimal(data['bars'][4]['limit_up']) == Decimal('12')
    assert all(r['known_at'] is r['opening_state_known_at'] is r['price_limits_known_at'] is None for r in data['bars'])
    assert report['historical_states']['supplier_observation_checks'][SID]['qualification_granted'] is False
    assert report['historical_states']['supplier_observation_checks'][SID]['risk_warning_days'] == 1


def test_tax_slice_never_restarts_delisting_unrestricted_session(tmp_path):
    root = build_states(tmp_path / 'input', split_delisting=True)
    data, report = compile_inputs(root)
    assert data['bars'][3]['price_limit_status'] == 'unrestricted'
    assert data['bars'][4]['price_limit_status'] == 'limited'
    assert report['price_comparisons'][4]['dated_price_limit_rule']['delisting_initial_sessions'] == [DAYS[3]]


@pytest.mark.parametrize('mutation', [
    lambda d: d['intervals'][1].update(state='normal'),
    lambda d: d['intervals'][1].update(effective_from=DAYS[3]),
    lambda d: d['intervals'][1].update(effective_to_exclusive=DAYS[2]),
    lambda d: d['intervals'][1].update(known_at='2020-01-07T12:00:00+08:00'),
    lambda d: d['intervals'][1].update(model_available_at='2020-01-07T12:00:00+08:00'),
    lambda d: d['intervals'][1].update(raw_st_refs=[]),
    lambda d: d['intervals'][1]['raw_name_refs'][0].update(row_index_zero_based=0),
    lambda d: d['intervals'][1]['raw_st_refs'][0].update(record_sha256='0' * 64),
    lambda d: d['intervals'][1]['raw_st_refs'][0].update(row_index_zero_based=True),
    lambda d: d['intervals'][1]['raw_st_refs'].append(deepcopy(d['intervals'][1]['raw_st_refs'][0])),
    lambda d: d['intervals'].pop(1),
    lambda d: d['intervals'][1].update(official_refs=[]),
])
def test_invalid_state_interval_never_compiles(tmp_path, mutation):
    root = build_states(tmp_path / 'input')
    change_doc(root, 'states.json', mutation)
    with pytest.raises(ResearchBlocked): compile_inputs(root)


def test_supplier_agreement_does_not_manufacture_official_ST_transition(tmp_path):
    root = build_states(tmp_path / 'input')
    change_doc(root, 'manifest.json', lambda d: d['proofs'][0].update(state_facts=[f for f in d['proofs'][0]['state_facts'] if f['state'] != 'risk_warning']))
    with pytest.raises(ResearchBlocked) as exc: compile_inputs(root)
    assert exc.value.code == 'historical_state_official'


@pytest.mark.parametrize('kind', ['missing', 'conflict', 'extra', 'wrong_type'])
def test_all_ST_rows_must_match_no_ignoring_or_normal_downgrade(tmp_path, kind):
    root = build_states(tmp_path / 'input')
    manifest = read(root, 'manifest.json')
    current = '20200107' if kind == 'extra' else '20200108'
    rows = [] if kind == 'missing' else [{'ts_code': CODE, 'trade_date': current,
        'name': '*ST错误' if kind == 'conflict' else '*ST合成', 'type': 'normal' if kind == 'wrong_type' else 'ST', 'type_name': '风险警示板'}]
    replace_rows(root, manifest, 'stock_st', {'trade_date': current}, rows)
    states = read(root, 'states.json')
    states['intervals'][1]['raw_st_refs'] = raw_refs(root, manifest, 'stock_st', lambda r: r['trade_date'] == '20200108')
    put(root / 'states.json', states); seal(root, manifest)
    with pytest.raises(ResearchBlocked) as exc: compile_inputs(root)
    assert exc.value.code == 'historical_state_observation'


def test_unfiltered_empty_ST_request_is_required_even_during_warmup(tmp_path):
    root = build_states(tmp_path / 'input')
    manifest = read(root, 'manifest.json')
    manifest['primary'] = [p for p in manifest['primary'] if not (lambda r: r['call']['api'] == 'stock_st' and r['call']['params'] == {'trade_date': '20200106'})(read(root, p['path']))]
    seal(root, manifest)
    with pytest.raises(ResearchBlocked) as exc: compile_inputs(root)
    assert exc.value.code == 'historical_state_request_coverage'


def test_name_inclusive_end_is_explicitly_converted_and_original_retained():
    original = {'name': '*ST合成', 'start_date': '20200108', 'end_date': '20200108', 'change_reason': '*ST'}
    row = normalized_name_interval(original)
    assert row['effective_to_exclusive'] == '2020-01-09' and row['source_record'] == original
    assert row['source_record'] is not original


@pytest.mark.parametrize('mutation', [
    lambda d: d['events'][1].update(date=DAYS[4]),
    lambda d: d['events'][0].update(date=DAYS[1]),
    lambda d: d['events'][1].update(listing_interval_start=DAYS[3]),
    lambda d: d['events'][0]['session_policy'].update(event_effective_from='2021-01-01'),
    lambda d: d['events'][1]['session_policy'].update(sessions=True),
    lambda d: d['events'][1].update(known_at='2020-01-08T21:30:00+08:00'),
    lambda d: d['events'].append(deepcopy(d['events'][1])),
    lambda d: d['events'].pop(0),
])
def test_wrong_event_anchors_or_unknown_time_never_compile(tmp_path, mutation):
    root = build_states(tmp_path / 'input')
    change_doc(root, 'price-events.json', mutation)
    with pytest.raises(ResearchBlocked): compile_inputs(root)


def test_new_price_rule_cannot_be_retroactively_applied(tmp_path):
    root = build_states(tmp_path / 'input')
    change_doc(root, 'rules.json', lambda d: d[0]['price_provision'].update(effective_from='2021-01-01'))
    with pytest.raises(ResearchBlocked) as exc: compile_inputs(root)
    assert exc.value.code == 'dated_state_price_rule'


def test_first_IPO_day_checks_asymmetric_all_day_and_open_bounds(tmp_path):
    root = build_states(tmp_path / 'input', ipo_kind='issue_price_first_session')
    data, report = compile_inputs(root)
    assert Decimal(data['bars'][0]['limit_up']) == Decimal('14.4') and Decimal(data['bars'][0]['limit_down']) == Decimal('6.4')
    assert data['bars'][0]['opening_order_policy'] == 'block_ipo_auction_unmodeled'
    assert all(b['opening_order_policy'] == 'standard_proxy' for b in data['bars'][1:])
    assert report['price_comparisons'][0]['dated_price_limit_rule']['reference_basis'] == 'independent_official_issue_price'


def test_supplier_preclose_is_not_independent_issue_price(tmp_path):
    root = build_states(tmp_path / 'input', ipo_kind='issue_price_first_session')
    change_doc(root, 'manifest.json', lambda d: d['proofs'][0]['price_event_facts'][0].pop('issue_price'))
    with pytest.raises(ResearchBlocked) as exc: compile_inputs(root)
    assert exc.value.code == 'dated_state_issue_price'


def test_IPO_all_day_bound_cannot_substitute_opening_bound(tmp_path):
    root = build_states(tmp_path / 'input', ipo_kind='issue_price_first_session')
    manifest = read(root, 'manifest.json')
    replace_rows(root, manifest, 'daily', {'trade_date': '20200106'}, [{'ts_code': CODE, 'trade_date': '20200106',
        'open': 12.01, 'high': 12.01, 'low': 10, 'close': 10, 'pre_close': 10, 'vol': 100, 'amount': 100}])
    seal(root, manifest)
    with pytest.raises(ResearchBlocked) as exc: compile_inputs(root)
    assert exc.value.code == 'dated_state_opening_bounds'


@pytest.mark.parametrize('table,index,field,value', [
    ('state_facts', 1, 'state', 'normal'),
    ('price_rule_facts', 1, 'rate', '.2'),
    ('initial_price_rule_facts', 1, 'kind', 'ordinary_from_first_session'),
])
@pytest.mark.parametrize('insert_first', [False, True])
def test_all_cited_overlapping_facts_are_checked_regardless_of_order(tmp_path, table, index, field, value, insert_first):
    root = build_states(tmp_path / 'input')
    def contradict(d):
        rows = d['proofs'][0][table]
        opposite = deepcopy(rows[index]); opposite[field] = value
        if table == 'initial_price_rule_facts': opposite['sessions'] = 0
        rows.insert(0 if insert_first else len(rows), opposite)
    change_doc(root, 'manifest.json', contradict)
    with pytest.raises(ResearchBlocked, match='矛盾'): compile_inputs(root)


def test_IPO_date_and_price_can_be_bound_to_separate_official_originals(tmp_path):
    root = build_states(tmp_path / 'input', ipo_kind='issue_price_first_session')
    manifest = read(root, 'manifest.json')
    original = manifest['proofs'][0]
    other = deepcopy(original); other['id'] = 'synthetic_issue_price_source'
    fact = original['price_event_facts'][0]
    price = fact.pop('issue_price')
    other['price_event_facts'] = [{'security_id': SID, 'kind': 'ipo', 'issue_price': price, 'known_at': None}]
    manifest['proofs'].append(other)
    events = read(root, 'price-events.json')
    events['events'][0]['official_refs'].append(other['id'])
    put(root / 'price-events.json', events); seal(root, manifest)
    compile_inputs(root)
    def conflict(d): d['proofs'][1]['price_event_facts'][0]['issue_price'] = '11'
    change_doc(root, 'manifest.json', conflict)
    with pytest.raises(ResearchBlocked, match='冲突'): compile_inputs(root)


def test_removing_all_new_entry_markers_cannot_downgrade_remaining_new_rules(tmp_path):
    root = build_states(tmp_path / 'input')
    # All normal prices could otherwise pass the legacy 10% branch after entry
    # markers disappear; the rule marker itself must demand the full contract.
    plan = read(root, 'plan.json')
    for field in ('historical_state_contract', 'market_rule_contract', 'state_admission_policy'): plan.pop(field)
    put(root / 'plan.json', plan)
    manifest = read(root, 'manifest.json')
    manifest.pop('state_intervals_file'); manifest.pop('price_rule_events_file')
    seal(root, manifest)
    with pytest.raises(ResearchBlocked) as exc: check_bundle(root)
    assert exc.value.code == 'multiyear_price_rule'


@pytest.mark.parametrize('field,value', [('price_tick', '.1'), ('price_tick', '.001'),
                                       ('known_at', '2010-01-01T00:00:00+08:00')])
def test_new_price_contract_cannot_change_cent_precision_or_invent_publication_time(tmp_path, field, value):
    root = build_states(tmp_path / 'input')
    change_doc(root, 'rules.json', lambda rules: rules[0].update({field: value}))
    with pytest.raises(ResearchBlocked) as exc: compile_inputs(root)
    assert exc.value.code == 'dated_state_price_rule'
