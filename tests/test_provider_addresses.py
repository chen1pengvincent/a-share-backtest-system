"""Address lineage: synthetic full compiler runs plus frozen real wire evidence.

The real candidates remain unqualified: these tests never invent a BSE calendar,
do not revise the frozen source fixtures, and do not run a trading account.
"""
from collections import defaultdict
from copy import deepcopy
import json
from pathlib import Path
import shutil

import pytest

from lqw.contracts import ResearchBlocked
from lqw.data import canonical, resolve_code, DataError
from lqw.multiyear_inputs import check_bundle
from tests.component_compile import compile_component_inputs as compile_inputs
from lqw.multiyear_provider import digest, validate_tushare
from lqw.provider_addresses import APIS, VERSION, ProviderAddresses, requested_range
from tests.market_bundle_fixture import build, change_doc, put, receipt, seal, CODE, DAYS, SID

OLD = '000002.SZ'
BASE = Path(__file__).resolve().parents[1]
FIXTURE = BASE / 'evidence/multiyear-research-20261011/review/offline-purpose-product-batch-v1/real-component-fixtures.json'


def read(root, name):
    return json.loads((root / name).read_bytes())


def address_document(security_id, aliases, calls, codes, proof_refs):
    addresses = []
    for code in codes:
        intervals = []
        for value, market in calls:
            call = value['call']
            if call['api'] not in APIS or (not market and call['params'].get('ts_code') != code):
                continue
            first, last = requested_range(call)
            intervals.append({'api': call['api'], 'receipt_id': value['id'], 'start': first, 'end_exclusive': last})
        addresses.append({'provider': 'tushare', 'query_code': code,
            'api_scope': sorted({r['api'] for r in intervals}), 'requested_intervals': intervals,
            'source_refs': proof_refs, 'historical_known_at': None})
    return {'schema_version': VERSION, 'identities': [{'security_id': security_id,
        'historical_market_code_intervals': [{**alias, 'source_refs': proof_refs, 'historical_known_at': None}
                                              for alias in aliases], 'addresses': addresses}]}


def reseal_addresses(root):
    manifest, plan = read(root, 'manifest.json'), read(root, 'plan.json')
    calls = [(read(root, item['path']), bool(item.get('row_selection'))) for item in manifest['primary']]
    aliases = [{'code': OLD, 'effective_from': DAYS[0], 'effective_to': DAYS[2]},
               {'code': CODE, 'effective_from': DAYS[2], 'effective_to': None}]
    put(root / 'addresses.json', address_document(SID, aliases, calls, [OLD, CODE], ['synthetic_rule']))
    manifest['provider_addresses_file'] = 'addresses.json'
    plan['identity_address_contract'] = VERSION
    plan['selection']['vendor_codes'] = [OLD, CODE]
    put(root / 'plan.json', plan)
    seal(root, manifest)


def change_primary(root, api, predicate, callback):
    manifest = read(root, 'manifest.json')
    for index, item in enumerate(manifest['primary']):
        value = read(root, item['path'])
        call = value['call']
        if call['api'] == api and predicate(call):
            rows = deepcopy(value['result']['rows'])
            callback(rows)
            manifest['primary'][index] = receipt(root, api, call['params'], rows,
                limit=call['limit'], market=bool(item.get('row_selection')))
    seal(root, manifest)
    reseal_addresses(root)


def synthetic(root, *, copies=True, halt=True):
    build(root)
    manifest = read(root, 'manifest.json')
    for api in ('namechange', 'dividend'):
        manifest['primary'].append(receipt(root, api, {'ts_code': OLD}, []))
    seal(root, manifest)
    if copies:
        # One wire response returns the same observation through two query codes.
        change_primary(root, 'daily', lambda call: True,
                       lambda rows: rows.append({**rows[0], 'ts_code': OLD}))
    if halt:
        change_primary(root, 'suspend_d', lambda call: True, lambda rows: rows.append({
            'ts_code': OLD, 'trade_date': DAYS[1].replace('-', ''), 'suspend_type': 'S', 'suspend_timing': '10:00-10:30'}))
        change_doc(root, 'plan.json', lambda plan: plan.update(
            intraday_halt_policy='explicit_interval_after_open_with_complete_daily_prices'))
    reseal_addresses(root)
    return root


def test_complete_compile_stable_identity_all_raw_rows_and_dated_market_aliases(tmp_path):
    root = synthetic(tmp_path / 'input')
    snapshot, report = compile_inputs(root)
    assert snapshot['coverage']['securities'] == 1
    assert len(snapshot['bars']) == 5
    assert {r['security_id'] for r in snapshot['bars']} == {SID}
    assert [r['market_code'] for r in snapshot['bars']] == [OLD, OLD, CODE, CODE, CODE]
    assert resolve_code(snapshot['aliases'], OLD, DAYS[1]) == SID
    assert resolve_code(snapshot['aliases'], CODE, DAYS[2]) == SID
    with pytest.raises(DataError):
        resolve_code(snapshot['aliases'], OLD, DAYS[2])
    with pytest.raises(DataError):
        resolve_code(snapshot['aliases'], CODE, DAYS[1])
    lineage = report['provider_address_lineage']
    assert lineage['logical_row_counts']['daily'] == 5
    assert report['raw_counts_preserved']['daily'] == 10
    assert lineage['qualification_granted_by_address_mapping'] is False
    for row in lineage['logical_observations']['daily']:
        refs = row['provider_address_lineage']
        assert {r['query_code'] for r in refs} == {OLD, CODE}
        assert {r['record']['ts_code'] for r in refs} == {OLD, CODE}
        assert {r['row_index_zero_based'] for r in refs} == {0, 2}
        assert all(r['body_sha256'] and r['receipt_path'] for r in refs)
    halt = report['price_comparisons'][1]['suspension_records'][0]
    assert halt['security_id'] == SID and halt['ts_code'] == OLD
    assert not snapshot['bars'][1]['suspended']


def test_new_address_backfill_keeps_original_query_code_and_old_market_code(tmp_path):
    root = synthetic(tmp_path / 'input', copies=False, halt=False)
    snapshot, report = compile_inputs(root)
    row = report['price_comparisons'][0]['primary']
    assert row['ts_code'] == CODE and row['provider_address_lineage'][0]['query_code'] == CODE
    assert row['market_code'] == OLD == snapshot['bars'][0]['market_code']


@pytest.mark.parametrize('field,new_value', [('close', 10.01), ('amount', 101), ('pre_close', 9.9)])
def test_dense_difference_is_not_hidden_by_code_normalization(tmp_path, field, new_value):
    root = synthetic(tmp_path / 'input')
    change_primary(root, 'daily', lambda call: call['params']['trade_date'] == DAYS[1].replace('-', ''),
                   lambda rows: rows[-1].update({field: new_value}))
    with pytest.raises(ResearchBlocked) as raised:
        compile_inputs(root)
    assert raised.value.code == 'provider_address_conflict'
    assert raised.value.address_conflicts['differing_fields'] == [field]
    assert len(raised.value.address_conflicts['all_source_rows']) == 2


@pytest.mark.parametrize('first', [False, True])
@pytest.mark.parametrize('different', [True, 1.0])
def test_exact_json_type_conflict_is_blocked_in_both_wire_orders(tmp_path, first, different):
    root = synthetic(tmp_path / 'input', copies=False, halt=False)
    def change(rows):
        extra = {**rows[0], 'ts_code': OLD, 'adj_factor': different}
        rows.insert(0, extra) if first else rows.append(extra)
    change_primary(root, 'adj_factor', lambda call: call['params']['trade_date'] == DAYS[0].replace('-', ''), change)
    with pytest.raises(ResearchBlocked) as raised:
        compile_inputs(root)
    assert raised.value.code == 'provider_address_conflict'
    conflict = raised.value.address_conflicts
    assert conflict['differing_fields'] == ['adj_factor']
    assert {type(r['record']['adj_factor']) for r in conflict['all_source_rows']} == {int, type(different)}


def test_conflict_diagnostic_distinguishes_absent_field_from_explicit_null(tmp_path):
    root = synthetic(tmp_path / 'input', halt=False)
    _, contract, raw, sources, _, identities, _ = check_bundle(root)
    addresses = ProviderAddresses(read(root, 'addresses.json'), contract['plan'], identities, {'synthetic_rule'})
    addresses.bind_checked_sources(sources)
    raw['daily'][0].pop('amount')
    raw['daily'][1]['amount'] = None
    with pytest.raises(ResearchBlocked) as raised:
        addresses.logical_rows(raw, sources)
    assert raised.value.code == 'provider_address_conflict'
    assert raised.value.address_conflicts['differing_fields'] == ['amount']


@pytest.mark.parametrize('api,extra', [
    ('suspend_d', {'suspend_type': 'R'}), ('stock_st', {'type': 'ST'}),
    ('daily', {'offset': 100}), ('adj_factor', {'limit': 1}),
    ('stk_limit', {'exchange': 'SZSE'}), ('stock_basic', {'list_status': 'L'}),
    ('namechange', {'name': '合成甲'}), ('dividend', {'div_proc': '实施'}),
])
def test_filtered_requests_cannot_claim_complete_coverage_through_compile(tmp_path, api, extra):
    root = synthetic(tmp_path / 'input', copies=False, halt=False)
    manifest, document = read(root, 'manifest.json'), read(root, 'addresses.json')
    manifest['primary'] = [item for item in manifest['primary'] if read(root, item['path'])['call']['api'] != api]
    for address in document['identities'][0]['addresses']:
        code = address['query_code']
        params = {'ts_code': code, **extra}
        first = end = None
        if api in {'daily', 'adj_factor', 'stk_limit', 'stock_st', 'suspend_d'}:
            params.update(start_date=DAYS[0].replace('-', ''), end_date=DAYS[-1].replace('-', ''))
            first, end = DAYS[0], '2020-01-11'
        item = receipt(root, api, params, [], limit=5000)
        manifest['primary'].append(item)
        # Build the malicious registration directly. Calling the production
        # requested_range helper here would reject before compile is exercised.
        if api not in address['api_scope']:
            address['api_scope'].append(api)
        address['requested_intervals'] = [r for r in address['requested_intervals'] if r['api'] != api]
        address['requested_intervals'].append({'api': api, 'receipt_id': read(root, item['path'])['id'],
                                               'start': first, 'end_exclusive': end})
    put(root / 'addresses.json', document)
    seal(root, manifest)
    with pytest.raises(ResearchBlocked) as raised:
        compile_inputs(root)
    assert raised.value.code == 'provider_address_request_coverage'


@pytest.mark.parametrize('api,params', [
    ('stock_basic', {'ts_code': CODE, 'start_date': '20200106', 'end_date': '20200110'}),
    ('namechange', {'ts_code': CODE, 'trade_date': '20200106'}),
    ('dividend', {'ts_code': CODE, 'ann_date': '20200106'}),
    ('daily', {'start_date': '20200106', 'end_date': '20200110'}),
    ('stock_st', {'trade_date': '20200106', 'start_date': '20200106'}),
])
def test_request_shapes_are_specific_to_supported_api(api, params):
    with pytest.raises(ResearchBlocked):
        requested_range({'api': api, 'params': params})


def test_old_st_observation_survives_empty_new_address_and_still_blocks(tmp_path):
    root = synthetic(tmp_path / 'input', copies=False, halt=False)
    change_primary(root, 'stock_st', lambda call: call['params']['trade_date'] == DAYS[1].replace('-', ''),
        lambda rows: rows.append({'ts_code': OLD, 'trade_date': DAYS[1].replace('-', ''),
                                 'name': '*ST合成', 'type': 'ST', 'type_name': '风险警示'}))
    with pytest.raises(ResearchBlocked) as raised:
        compile_inputs(root)
    assert raised.value.code == 'multiyear_state_rules'


def test_unrequested_old_sparse_period_not_proved_by_new_address_empty_rows(tmp_path):
    root = synthetic(tmp_path / 'input', copies=False, halt=False)
    def drop(doc):
        old = doc['identities'][0]['addresses'][0]
        old['api_scope'].remove('suspend_d')
        old['requested_intervals'] = [r for r in old['requested_intervals'] if r['api'] != 'suspend_d']
    change_doc(root, 'addresses.json', drop)
    with pytest.raises(ResearchBlocked) as raised:
        compile_inputs(root)
    assert raised.value.code == 'provider_address_request_coverage'


@pytest.mark.parametrize('api', ['namechange', 'dividend'])
def test_missing_old_history_request_is_not_replaced_by_new_address_history(tmp_path, api):
    root = synthetic(tmp_path / 'input', copies=False, halt=False)
    manifest = read(root, 'manifest.json')
    manifest['primary'] = [item for item in manifest['primary'] if not (
        read(root, item['path'])['call']['api'] == api
        and read(root, item['path'])['call']['params'].get('ts_code') == OLD)]
    seal(root, manifest)
    reseal_addresses(root)
    with pytest.raises(ResearchBlocked) as raised:
        compile_inputs(root)
    assert raised.value.code == 'provider_address_request_coverage'


@pytest.mark.parametrize('change', [
    lambda d: d['identities'][0]['historical_market_code_intervals'][0].update(effective_to=DAYS[3]),
    lambda d: d['identities'][0]['historical_market_code_intervals'][1].update(effective_from=DAYS[3]),
    lambda d: d['identities'].append(deepcopy(d['identities'][0])),
    lambda d: d['identities'][0]['addresses'][0].update(source_refs=['not_frozen']),
    lambda d: d['identities'][0]['addresses'][0].update(historical_known_at='2020-01-01'),
    lambda d: d['identities'][0]['addresses'][0]['requested_intervals'][0].update(end_exclusive=DAYS[0]),
    lambda d: d['identities'][0]['addresses'][0]['requested_intervals'][0].update(receipt_id='0' * 64),
    lambda d: d['identities'][0]['addresses'][0].update(api_scope=['made_up_api']),
    lambda d: d.update(schema_version='provider-address-lineage-v999'),
])
def test_contract_mutations_fail_closed_through_full_compile(tmp_path, change):
    root = synthetic(tmp_path / 'input')
    change_doc(root, 'addresses.json', change)
    with pytest.raises(ResearchBlocked):
        compile_inputs(root)


@pytest.mark.parametrize('which', ['plan', 'manifest', 'unknown_plan'])
def test_new_contract_requires_both_explicit_opt_ins(tmp_path, which):
    root = synthetic(tmp_path / 'input')
    if which == 'plan':
        change_doc(root, 'plan.json', lambda plan: plan.pop('identity_address_contract'))
    elif which == 'unknown_plan':
        change_doc(root, 'plan.json', lambda plan: plan.update(identity_address_contract='unknown'))
    else:
        manifest = read(root, 'manifest.json')
        manifest.pop('provider_addresses_file')
        seal(root, manifest)
    with pytest.raises(ResearchBlocked) as raised:
        compile_inputs(root)
    assert raised.value.code == 'provider_address_contract'


def test_same_receipt_duplicate_is_not_disguised_as_two_address_copies(tmp_path):
    root = synthetic(tmp_path / 'input')
    change_primary(root, 'daily', lambda call: call['params']['trade_date'] == DAYS[0].replace('-', ''),
                   lambda rows: rows.append(deepcopy(rows[0])))
    with pytest.raises(ResearchBlocked, match='重复逻辑观察'):
        compile_inputs(root)


def test_address_contract_is_hash_bound_and_legacy_outputs_are_unchanged(tmp_path):
    legacy = build(tmp_path / 'legacy')
    first = compile_inputs(legacy)
    second = compile_inputs(legacy)
    assert canonical(first) == canonical(second)
    assert 'provider_address_lineage' not in first[1]
    assert all('market_code' not in row for row in first[0]['bars'])
    root = synthetic(tmp_path / 'addressed')
    (root / 'addresses.json').write_text('{}')
    with pytest.raises(ResearchBlocked) as raised:
        compile_inputs(root)
    assert raised.value.code == 'multiyear_input_file'


def real_component(code):
    if not FIXTURE.parent.is_dir():
        pytest.skip(f"精简交接包未附历史归档 {FIXTURE.parent.relative_to(BASE)}")
    fixture = json.loads(FIXTURE.read_bytes())
    assert digest(FIXTURE.read_bytes()) == 'c784c466f127b9c4c24225c38aed3e82eb34fdd0688ea086a7a70676aa285bdd'
    candidate = next(c for c in fixture['candidates'] if c['registered_code'] == code)
    inventory = [r for r in fixture['receipt_inventory'] if r['receipt_id'] in candidate['receipt_ids']]
    receipts = []
    for item in inventory:
        value = None
        for kind in ('receipt', 'body'):
            ref = item[kind]
            payload = (BASE / ref['frozen_copy']).read_bytes()
            assert digest(payload) == ref['sha256'] and len(payload) == ref['bytes']
            if kind == 'receipt':
                value = json.loads(payload)
        assert value['id'] == item['receipt_id']
        validate_tushare(value, (BASE / item['receipt']['frozen_copy']).parent, value['call'])
        receipts.append(value)
    aliases = [{'code': a['code'], 'effective_from': a['start'], 'effective_to': a['end']}
               for a in candidate['historical_market_aliases']]
    sec = {'security_id': candidate['security_id'], 'vendor_code': code,
           'list_date': aliases[0]['effective_from'], 'delist_date': None, 'board': 'BSE', 'exchange': 'BSE',
           'interval_status': 'candidate_component_only', 'name': code}
    plan = {'selection': {'security_ids': [sec['security_id']], 'vendor_codes': candidate['provider_query_addresses']}}
    document = address_document(sec['security_id'], aliases, [(r, False) for r in receipts],
                                candidate['provider_query_addresses'], ['bse_mapping', 'bse_switch'])
    addresses = ProviderAddresses(document, plan, [sec], {'bse_mapping', 'bse_switch'})
    raw, sources = defaultdict(list), defaultdict(list)
    for item, value in zip(inventory, receipts):
        api = value['call']['api']
        rows = value['result']['rows']
        refs = addresses.bind_receipt(value, rows)
        raw[api].extend(rows)
        sources[api].append({'provider_address_row_refs': [{**r, 'receipt_path': item['receipt']['frozen_copy']} for r in refs],
                            'request': value['call'], 'id': value['id'], 'wire_bytes_retained': True})
    addresses.finish_requests()
    return candidate, addresses, raw, sources, inventory, sec, document


@pytest.mark.parametrize('code,observed,old,switch', [
    ('920047.BJ', 1187, '430047.BJ', '2025-10-09'),
    ('920171.BJ', 1184, '832171.BJ', '2025-10-09'),
    ('920489.BJ', 1187, '430489.BJ', '2025-05-06'),
])
def test_frozen_real_dense_component_preserves_query_and_dated_market_addresses(code, observed, old, switch):
    candidate, addresses, raw, sources, *_ = real_component(code)
    raw_without_events = {api: rows for api, rows in raw.items() if api != 'dividend'}
    source_without_events = {api: rows for api, rows in sources.items() if api != 'dividend'}
    logical = addresses.logical_rows(raw_without_events, source_without_events)
    assert len(logical['daily']) == observed
    assert {r['security_id'] for r in logical['daily']} == {candidate['security_id']}
    assert all(r['ts_code'] == code for r in logical['daily'])
    assert addresses.market_code(candidate['security_id'], switch) == code
    assert addresses.market_code(candidate['security_id'], '2025-05-05') == old
    assert logical['daily'][0]['provider_address_lineage'][0]['record'] in raw['daily']
    expected = sorted({r['trade_date'][:4] + '-' + r['trade_date'][4:6] + '-' + r['trade_date'][6:] for r in raw['adj_factor']})
    for api in ('stock_st', 'suspend_d'):
        addresses.require_sparse_days(api, candidate['security_id'], expected)
    assert candidate['dense_observations']['daily']['expected_calendar_denominator'] is None
    if code == '920171.BJ':
        assert len(logical['suspend_d']) == 6
        assert {r['ts_code'] for r in logical['suspend_d']} == {old}
        assert any(r['suspend_timing'] == '09:33:39-09:43:39,09:45:16-09:55:16' for r in logical['suspend_d'])


@pytest.mark.parametrize('code', ['920171.BJ', '920489.BJ'])
def test_real_implemented_event_announcement_conflicts_are_retained_not_deduped(code):
    candidate, addresses, raw, sources, *_ = real_component(code)
    assert candidate['implemented_event_conflicts']
    with pytest.raises(ResearchBlocked) as raised:
        addresses.logical_rows(raw, sources)
    assert raised.value.code == 'provider_address_conflict'
    conflict = raised.value.address_conflicts
    assert {'ann_date', 'imp_ann_date'} <= set(conflict['differing_fields'])
    source_rows = conflict['all_source_rows']
    assert len(source_rows) == 2
    assert {r['query_code'] for r in source_rows} == set(candidate['provider_query_addresses'])
    assert len({r['record']['ann_date'] for r in source_rows}) == 2
    assert len({r['record']['imp_ann_date'] for r in source_rows}) == 2
    assert all(r['record'] in raw['dividend'] for r in source_rows)


def test_real_no_conflict_event_copies_keep_every_original_row():
    candidate, addresses, raw, sources, *_ = real_component('920047.BJ')
    logical = addresses.logical_rows(raw, sources)
    assert sum(len(r['provider_address_lineage']) for r in logical['dividend']) == len(raw['dividend']) == 56
    assert len(logical['dividend']) < 56
    assert candidate['qualification_granted'] is False


def real_unqualified_bundle(root, code):
    candidate, _, _, _, inventory, sec, document = real_component(code)
    # Use an isolated assembly, keeping the source fixture and its qualification
    # untouched. This plan covers the real full purpose; it has no invented days.
    root.mkdir()
    template = build(root.parent / ('synthetic-plan-template-' + code))
    plan = read(template, 'plan.json')
    plan.update(id='real-address-assembly-calendar-intentionally-missing', identity_address_contract=VERSION)
    plan.pop('market_partition_policy')
    plan['dates'].update(raw_start='2021-11-15', raw_end='2026-10-09', evaluation_start='2021-11-16', evaluation_end='2026-10-09')
    plan['selection'].update(security_ids=[sec['security_id']], vendor_codes=candidate['provider_query_addresses'],
                             scope_kind='real_component_assembly_unqualified')
    plan['strategy'].update(weights={sec['security_id']: '0.95'}, priority=[sec['security_id']])
    plan['benchmarks'][0]['base_date'] = '2021-11-15'
    put(root / 'plan.json', plan)
    put(root / 'identities.json', [sec])
    put(root / 'addresses.json', document)
    put(root / 'rules.json', [])
    manifest = {'schema_version': 'lqw-multiyear-inputs-v1', 'plan_file': 'plan.json',
        'identities_file': 'identities.json', 'rules_file': 'rules.json', 'provider_addresses_file': 'addresses.json',
        'primary': [], 'secondary': [], 'proofs': []}
    for item in inventory:
        source = BASE / item['receipt']['frozen_copy']
        value = json.loads(source.read_bytes())
        target = root / 'primary' / source.name
        target.parent.mkdir(exist_ok=True)
        shutil.copy2(source, target)
        body_target = root / 'primary' / value['body_path']
        body_target.parent.mkdir(exist_ok=True, parents=True)
        shutil.copy2(BASE / item['body']['frozen_copy'], body_target)
        manifest['primary'].append({'path': target.relative_to(root).as_posix(), 'body_root': 'primary'})
    # The real SSE calendar is present. Only BSE's calendar is missing; observed
    # stock-price dates must never be promoted into the expected denominator.
    calendar_root = BASE / 'evidence/multiyear-research-20261011'
    calendar_name = 'primary/e82d5bc960a964fb495a2eca6c42b88fd6fe787be7bfda78ffecc5e0f62d51ad.json'
    calendar_bytes = (calendar_root / calendar_name).read_bytes()
    assert digest(calendar_bytes) == '0c7893370c58be6a8ece1b573e56f624e26ef3b44d7ef2bc778c660942703788'
    calendar = json.loads(calendar_bytes)
    calendar_body = calendar_root / 'primary' / calendar['body_path']
    assert digest(calendar_body.read_bytes()) == 'fe143ac4b3988a66a2a8bb2784cd0f5580f8b435acba0b02de71cbf7f746dbee'
    shutil.copy2(calendar_root / calendar_name, root / calendar_name)
    shutil.copy2(calendar_body, root / 'primary' / calendar['body_path'])
    manifest['primary'].append({'path': calendar_name, 'body_root': 'primary'})
    proofs = BASE / 'evidence/multiyear-research-20261011/review/offline-purpose-product-batch-v1/sources/evidence/multiyear-research-20261011/review/public-docs'
    for proof_id, filename, sha, url in [
        ('bse_mapping', 'bse-code-mapping.reused-round2.html',
         '95d43bba3b5ca2d6e5a2654755ea732ef52fa8d2c39fe667b5d4eab533a3b877',
         'https://www.bse.cn/service/code_mapping.html'),
        ('bse_switch', 'xcsc-mirror-bse-full-switch-original.curl.pdf',
         'e669eebd0587eddb2037a837b106eb406e3954f98ae0ee918f2b823e077a666b',
         'https://www.xcsc.com/ueditor/jsp/upload/file/20250926/1758863914813063933.pdf')]:
        assert digest((proofs / filename).read_bytes()) == sha
        shutil.copy2(proofs / filename, root / filename)
        manifest['proofs'].append({'id': proof_id, 'path': filename, 'sha256': sha,
            'url': url, 'meaning': '已有换码原件组件，未证明完整上市资格或日历。'})
    seal(root, manifest)
    return root


def test_real_full_purpose_replays_then_blocks_missing_bse_calendar(tmp_path):
    root = real_unqualified_bundle(tmp_path / 'real-unqualified', '920047.BJ')
    manifest, _, raw, _, *_ = check_bundle(root)
    assert len(raw['daily']) == 1187
    assert {row['exchange'] for row in raw['trade_cal']} == {'SSE'}
    assert manifest['provider_addresses_file'] == 'addresses.json'
    with pytest.raises(ResearchBlocked) as raised:
        compile_inputs(root)
    assert raised.value.code == 'multiyear_calendar'
