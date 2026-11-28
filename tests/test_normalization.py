import copy
import hashlib
import json

import pytest

from lqw.data import canonical, open_snapshot
from lqw.normalization import (normalize_collections, publication_value_hash, NormalizationError, PACK_VERSION,
                               ACTION_TYPES, CONTRACTS, evidence_pack_identity, evidence_facts_hash)
from lqw.store import Store
from test_ingestion import Vendor, CONFIG, CODES, run, vendor_rows, response


def raw_collection(tmp_path):
    store = Store(tmp_path)
    def override(payload, _):
        if payload['api_name'] == 'index_daily':
            return response('index_daily', [vendor_rows('index_daily', {'ts_code': '000300.SH', 'trade_date': day})[0] for day in ('20240102', '20240103')])
    result = run(store, Vendor(override))
    store.publish_collection(result['manifest_id'])
    return store, result['collection_id']


def evidence_pack(store):
    pack = {'schema_version': PACK_VERSION, 'sources': [], 'securities': [], 'aliases': [], 'states': [], 'rules': [],
            'corporate_actions': [], 'corporate_action_coverage': [], 'publications': []}
    folder = store.root / 'evidence-sources'
    folder.mkdir(exist_ok=True)
    def source(identity, published):
        raw = canonical({'fixture': 'synthetic test evidence, not actual market facts', 'id': identity, 'published_at': published})
        path = folder / (identity + '.json')
        path.write_bytes(raw)
        pack['sources'].append({'id': identity, 'path': path.relative_to(store.root).as_posix(),
                                'sha256': hashlib.sha256(raw).hexdigest(), 'url': 'https://example.org/test-fixture/' + identity,
                                'published_at': published, 'retrieved_at': '2024-01-10T10:00:00+08:00'})
        return identity
    root_source = source('identity-fixture', '1999-12-31T10:00:00+08:00')
    refs = [root_source]
    days = ['2024-01-02', '2024-01-03']
    sids = []
    for exchange, code in CODES.items():
        sid = 'TEST-' + exchange
        sids.append(sid)
        pack['securities'].append({'security_id': sid, 'board': exchange, 'list_date': '2000-01-01', 'delist_date': None, 'source_refs': refs})
        pack['aliases'].append({'code': code, 'security_id': sid, 'effective_from': '2000-01-01', 'effective_to': None, 'source_refs': refs})
        pack['states'].append({'security_id': sid, 'effective_from': '2000-01-01', 'effective_to': None, 'state': 'normal', 'known_at': '1999-12-31T10:00:00+08:00', 'source_refs': refs})
        pack['rules'].append({'id': 'test-' + exchange, 'board': exchange, 'state': 'normal', 'effective_from': '2000-01-01', 'effective_to': None,
                              'known_at': '1999-12-31T10:00:00+08:00', 'source': 'synthetic fixture for validation', 'source_refs': refs,
                              'price_tick': '0.01', 'sell_odd_lot': True, 'buy_min': 100, 'buy_step': 100, 'sell_step': 100,
                              't_plus': 1, 'stamp_tax_sell': '0.001', 'transfer_fee': '0'})
        pack['corporate_action_coverage'].append({'security_id': sid, 'start_date': days[0], 'end_date': days[-1], 'event_types': sorted(ACTION_TYPES), 'source_refs': refs})
    pack['identity_coverage'] = {'start_date': days[0], 'end_date': days[-1], 'security_ids': sids, 'source_refs': refs}
    pack['calendar'] = {'trading_dates': days, 'exchanges': ['SSE', 'SZSE', 'BSE'], 'source_refs': refs}
    for day in days:
        for sid, code in zip(sids, CODES.values()):
            daily = vendor_rows('daily', {'ts_code': code, 'trade_date': day.replace('-', '')})[0]
            limits = vendor_rows('stk_limit', {'ts_code': code, 'trade_date': day.replace('-', '')})[0]
            board = sid.removeprefix('TEST-')
            for field, value, hour in [('raw_prices', daily, '18:00'), ('opening_state', {'board': board, 'state': 'normal', 'suspended': False}, '09:00'), ('price_limits', limits, '09:00')]:
                published = day + 'T' + hour + ':00+08:00'
                ref = source(sid + '-' + day + '-' + field, published)
                pack['publications'].append({'date': day, 'security_id': sid, 'field': field, 'known_at': published,
                                             'value_sha256': publication_value_hash(day, sid, field, value), 'source_refs': [ref]})
    return pack


def register_test_review(store, pack):
    """Exercise the controlled local gate using explicitly synthetic fixtures."""
    identity = evidence_pack_identity(pack)
    pack_sha = hashlib.sha256(canonical(pack)).hexdigest()
    facts_sha = evidence_facts_hash(pack)
    store.add_document('evidence_pack', {'schema_version': 'lqw-evidence-pack-document-v1', 'pack_sha256': pack_sha,
                                       'facts_sha256': facts_sha, 'pack': pack,
                                       'source_ids': ['evidence-source-' + row['sha256'] for row in pack['sources']]}, identity)
    store.set_meta('evidence_reviews', {identity: {'schema_version': 'lqw-local-evidence-review-v1', 'decision': 'accepted',
                   'reviewer_kind': 'human', 'review_record_id': 'evidence-review-' + 'a' * 32,
                   'reviewed_at': '2024-01-10T11:00:00+08:00', 'pack_sha256': pack_sha, 'facts_sha256': facts_sha,
                   'sources': sorted([{'source_id': row['id'], 'sha256': row['sha256']} for row in pack['sources']], key=lambda row: row['source_id']),
                   'contracts': {contract: True for contract in CONTRACTS}}})
    return identity


def test_completed_raw_requests_are_not_historical_evidence(tmp_path):
    store, collection = raw_collection(tmp_path)
    result = normalize_collections(store, [collection])
    assert result['status'] == 'blocked' and result['snapshot_id'] is None
    assert result['report']['counts']['normalized_rows'] == 6
    assert result['report']['counts']['expected_security_days'] == 6
    assert {row['contract'] for row in result['report']['issues']} >= {'identity', 'calendar', 'corporate_actions', 'historical_rules', 'point_in_time'}
    first = result['report']['normalized_preview'][0]
    assert first['volume'] == '10000' and first['amount'] == '1000000'
    assert first['known_at'] is None
    assert not list((store.root / 'snapshots').glob('*/manifest.json'))


def test_exact_field_evidence_produces_repeatable_streamed_snapshot(tmp_path):
    store, collection = raw_collection(tmp_path)
    pack = evidence_pack(store)
    identity = register_test_review(store, pack)
    result = normalize_collections(store, [collection], evidence_pack_id=identity)
    assert result['status'] == 'completed', result['report']['issues']
    assert all(row['status'] == 'passed' for row in result['report']['contracts'].values())
    reader = open_snapshot(store.root / 'snapshots', result['snapshot_id'])
    assert reader.verify()['rows']['bars'] == 6
    assert reader.metadata['evidence'] == 'verified'
    again = normalize_collections(store, [collection], evidence_pack=pack)
    assert again['snapshot_id'] == result['snapshot_id']
    assert again['normalization_id'] == result['normalization_id']


def test_true_flag_and_url_cannot_replace_source_bytes_or_actual_values(tmp_path):
    store, collection = raw_collection(tmp_path)
    pack = evidence_pack(store)
    pack['publications'][0]['value_sha256'] = 'a' * 64
    result = normalize_collections(store, [collection], evidence_pack=pack)
    assert result['status'] == 'blocked'
    assert any(row['code'] == 'HISTORICAL_PUBLICATION_OR_VINTAGE_MISSING' for row in result['report']['issues'])
    pack['sources'][0]['sha256'] = 'b' * 64
    result = normalize_collections(store, [collection], evidence_pack=pack)
    assert result['status'] == 'blocked'
    assert any(row['code'] == 'EVIDENCE_SOURCE_INVALID' for row in result['report']['issues'])
    pack['complete'] = True
    with pytest.raises(NormalizationError, match='PACK_CONTRACT'):
        normalize_collections(store, [collection], evidence_pack=pack)


def test_future_publication_and_unknown_event_coverage_fail_closed(tmp_path):
    store, collection = raw_collection(tmp_path)
    pack = evidence_pack(store)
    item = next(row for row in pack['publications'] if row['field'] == 'opening_state')
    source = next(row for row in pack['sources'] if row['id'] == item['source_refs'][0])
    item['known_at'] = source['published_at'] = item['date'] + 'T10:00:00+08:00'
    pack['corporate_action_coverage'][0]['event_types'].remove('rights_issue')
    result = normalize_collections(store, [collection], evidence_pack=pack)
    assert result['snapshot_id'] is None
    assert {row['code'] for row in result['report']['issues']} >= {'PUBLICATION_NOT_AVAILABLE_AT_DECISION', 'ALL_EQUITY_EVENT_COVERAGE_MISSING'}


def test_missing_price_never_becomes_a_suspension_or_a_smaller_universe(tmp_path):
    from test_ingestion import response
    def override(payload, _):
        if payload['api_name'] == 'daily':
            rows = vendor_rows('daily', payload['params'])
            return response('daily', [row for row in rows if row['ts_code'] != '600000.SH'])
    store = Store(tmp_path)
    raw = run(store, Vendor(override))
    store.publish_collection(raw['manifest_id'])
    result = normalize_collections(store, [raw['collection_id']], evidence_pack=evidence_pack(store))
    assert result['status'] == 'blocked'
    assert result['report']['counts']['expected_security_days'] == 6
    assert result['report']['counts']['normalized_rows'] == 4
    issue = next(row for row in result['report']['issues'] if row['code'] == 'MISSING_BAR_NOT_SUSPENSION')
    assert issue['count'] == 2


def test_cancel_and_row_budget_prevent_partial_publication(tmp_path):
    store, collection = raw_collection(tmp_path)
    result = normalize_collections(store, [collection], cancel=lambda: True)
    assert result['status'] == 'cancelled' and result['snapshot_id'] is None
    with pytest.raises(NormalizationError, match='ROW_BUDGET'):
        normalize_collections(store, [collection], max_rows=1)


def test_unrelated_files_and_exact_self_authored_hashes_cannot_certify_facts(tmp_path):
    store, collection = raw_collection(tmp_path)
    pack = evidence_pack(store)
    # Every file is a small unrelated synthetic JSON statement, yet timestamps,
    # hashes and all field declarations look structurally complete. No trusted
    # local review was performed, so this must never become a verified snapshot.
    result = normalize_collections(store, [collection], evidence_pack=pack)
    assert result['snapshot_id'] is None and result['status'] == 'blocked'
    assert result['report']['local_source_review']['status'] == 'unreviewed'
    assert {row['contract'] for row in result['report']['issues'] if row['code'] == 'LOCAL_SOURCE_FACT_REVIEW_REQUIRED'} == set(CONTRACTS)
    store.add_document('source_review', {'reviewed': True, 'complete': True, 'pack_sha256': hashlib.sha256(canonical(pack)).hexdigest()})
    again = normalize_collections(store, [collection], evidence_pack=pack)
    assert again['snapshot_id'] is None


def test_local_review_is_bound_to_all_facts_and_is_not_portable(tmp_path):
    store, collection = raw_collection(tmp_path)
    pack = evidence_pack(store)
    identity = register_test_review(store, pack)
    review = store.meta('evidence_reviews')[identity]
    review['facts_sha256'] = '0' * 64
    store.set_meta('evidence_reviews', {identity: review})
    result = normalize_collections(store, [collection], evidence_pack_id=identity)
    assert result['status'] == 'blocked' and result['snapshot_id'] is None
    register_test_review(store, pack)
    assert normalize_collections(store, [collection], evidence_pack_id=identity)['status'] == 'completed'
    store.set_meta('evidence_reviews', {})
    assert normalize_collections(store, [collection], evidence_pack_id=identity)['snapshot_id'] is None


def put_fact_file(store, pack, table, rows, *, raw=None, declared_rows=None):
    payload = raw if raw is not None else b''.join(canonical(row) + b'\n' for row in rows)
    digest = hashlib.sha256(payload).hexdigest()
    identity = 'facts-' + table
    path = store.root / 'evidence-sources' / (identity + '.jsonl')
    path.write_bytes(payload)
    pack['sources'].append({'id': identity, 'path': path.relative_to(store.root).as_posix(), 'sha256': digest,
                            'url': 'https://example.org/test-fixture/' + identity,
                            'retrieved_at': '2024-01-10T10:00:00+08:00'})
    pack.setdefault('fact_files', []).append({'table': table, 'source_id': identity, 'encoding': 'canonical-jsonl',
                                            'rows': len(rows) if declared_rows is None else declared_rows})


def test_streamed_fact_files_have_same_field_values_and_no_in_memory_publication_index(tmp_path):
    store, collection = raw_collection(tmp_path)
    pack = evidence_pack(store)
    for table in ('publications', 'states', 'corporate_action_coverage'):
        put_fact_file(store, pack, table, pack.pop(table))
    identity = register_test_review(store, pack)
    result = normalize_collections(store, [collection], evidence_pack_id=identity)
    assert result['status'] == 'completed', result['report']['issues']
    reader = open_snapshot(store.root / 'snapshots', result['snapshot_id'])
    assert sum(1 for _ in reader.iter_rows('bars')) == 6
    assert all(row['known_at'] for row in reader.iter_rows('bars'))


def test_duplicate_streamed_fact_cannot_overwrite_inline_version(tmp_path):
    store, collection = raw_collection(tmp_path)
    pack = evidence_pack(store)
    put_fact_file(store, pack, 'publications', [pack['publications'][0]])
    identity = register_test_review(store, pack)
    result = normalize_collections(store, [collection], evidence_pack_id=identity)
    assert result['status'] == 'blocked' and result['snapshot_id'] is None
    assert any(row['code'] == 'DUPLICATE_FACT_KEY' for row in result['report']['issues'])


@pytest.mark.parametrize('raw,count', [(b'{"x":1,"x":2}\n', 1), (b'{ "x": 1 }\n', 1), (b'{}', 1), (b'{}\n', 2)])
def test_fact_file_rejects_duplicate_keys_noncanonical_lines_and_false_count(tmp_path, raw, count):
    store, collection = raw_collection(tmp_path)
    pack = evidence_pack(store)
    put_fact_file(store, pack, 'publications', [], raw=raw, declared_rows=count)
    with pytest.raises(NormalizationError, match='FACT_(LINE_INVALID|FILE_MISMATCH)'):
        normalize_collections(store, [collection], evidence_pack=pack)
    assert not list((store.root / 'snapshots').glob('*/manifest.json'))


def test_company_action_requires_each_phase_original_source_and_time(tmp_path):
    from lqw.corporate_actions import terms_hash
    store, collection = raw_collection(tmp_path)
    pack = evidence_pack(store)
    source = pack['sources'][0]
    def stage(day, terms):
        return {'date': day, 'known_at': source['published_at'], 'source_refs': [source['id']],
                'terms': terms, 'terms_sha256': terms_hash(terms)}
    event = {'schema_version': 'lqw-corporate-action-v2', 'id': 'synthetic-split', 'kind': 'distribution',
             'security_id': pack['securities'][0]['security_id'], 'stages': {
                 'registration': stage('2024-01-02', {}),
                 'entitlement': stage('2024-01-03', {'retained_ratio': '2', 'bonus_ratio': '0', 'cash_per_old_share': '0'})}}
    pack['corporate_actions'] = [event]
    identity = register_test_review(store, pack)
    result = normalize_collections(store, [collection], evidence_pack_id=identity)
    assert result['status'] == 'completed', result['report']['issues']
    assert open_snapshot(store.root / 'snapshots', result['snapshot_id']).metadata['corporate_actions'] == [event]
    event['stages']['entitlement']['known_at'] = '2024-01-03T11:00:00+08:00'
    identity = register_test_review(store, pack)
    invalid = normalize_collections(store, [collection], evidence_pack_id=identity)
    assert invalid['status'] == 'blocked' and invalid['snapshot_id'] is None
    assert any(row['code'] == 'CORPORATE_ACTION_V2_EVIDENCE_INVALID' for row in invalid['report']['issues'])
