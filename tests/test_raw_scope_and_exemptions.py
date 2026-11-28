"""Synthetic source-backed exceptions, never automatic classification by code/price."""
import hashlib
import json

from lqw.data import canonical, open_snapshot
from lqw.normalization import normalize_collections, publication_value_hash
from test_ingestion import CODES, Vendor, vendor_rows, response, run
from test_normalization import raw_collection, evidence_pack, register_test_review
from lqw.store import Store


def test_explicit_unrestricted_fact_overrides_numeric_vendor_limits(tmp_path):
    store, collection = raw_collection(tmp_path)
    pack = evidence_pack(store)
    publication = next(row for row in pack['publications'] if row['date'] == '2024-01-02' and row['security_id'] == 'TEST-SSE' and row['field'] == 'price_limits')
    exemption = {'date': '2024-01-02', 'security_id': 'TEST-SSE', 'status': 'unrestricted', 'source_refs': publication['source_refs']}
    pack['price_limit_exemptions'] = [exemption]
    publication['value_sha256'] = publication_value_hash('2024-01-02', 'TEST-SSE', 'price_limits', exemption)
    register_test_review(store, pack)
    result = normalize_collections(store, [collection], evidence_pack=pack)
    assert result['status'] == 'completed', result['report']['issues']
    reader = open_snapshot(store.root / 'snapshots', result['snapshot_id'])
    row = next(row for row in reader.iter_rows('bars') if row['date'] == '2024-01-02' and row['security_id'] == 'TEST-SSE')
    assert row['price_limit_status'] == 'unrestricted'
    assert row['limit_up'] is row['limit_down'] is None
    provenance = json.loads(row['row_provenance'])
    original = vendor_rows('stk_limit', {'ts_code': CODES['SSE'], 'trade_date': '20240102'})[0]
    assert provenance['market_inputs']['stk_limit'][0]['raw_row_sha256'] == hashlib.sha256(canonical(original)).hexdigest()
    decisions = result['report']['price_limit_decisions']
    assert decisions['count'] == 1 and decisions['rows'][0]['vendor_limits_overridden'] is True
    assert decisions['rows'][0]['exemption_sha256'] == hashlib.sha256(canonical(exemption)).hexdigest()


def raw_b_share_fixture(tmp_path):
    store = Store(tmp_path)
    extra = '200011.SZ'
    def override(payload, _):
        api, params = payload['api_name'], payload['params']
        if api == 'index_daily':
            return response(api, [vendor_rows(api, {'ts_code': '000300.SH', 'trade_date': day})[0] for day in ('20240102', '20240103')])
        if api == 'stk_limit':
            return response(api, vendor_rows(api, params) + vendor_rows(api, {'ts_code': extra, 'trade_date': params['trade_date']}))
    raw = run(store, Vendor(override))
    store.publish_collection(raw['manifest_id'])
    pack = evidence_pack(store)
    pack['raw_scope_exclusions'] = [{'provider': 'tushare', 'api': 'stk_limit', 'code': extra,
        'instrument_type': 'b_share', 'start_date': '2024-01-02', 'end_date': '2024-01-03',
        'collection_ids': [raw['collection_id']], 'source_refs': pack['securities'][0]['source_refs']}]
    return store, raw['collection_id'], pack


def test_explicit_b_share_exclusion_preserves_raw_rows_and_reports_evidence(tmp_path):
    store, collection, pack = raw_b_share_fixture(tmp_path)
    raw_dir = store.root / 'collections' / collection.removeprefix('collection-')
    before = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in raw_dir.rglob('*') if path.is_file()}
    register_test_review(store, pack)
    result = normalize_collections(store, [collection], evidence_pack=pack)
    assert result['status'] == 'completed', result['report']['issues']
    report = result['report']['raw_scope_exclusions']
    assert report['count'] == 2 and len(report['rows']) == 2
    assert all(row['raw_code'] == '200011.SZ' and row['instrument_type'] == 'b_share' for row in report['rows'])
    after = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in raw_dir.rglob('*') if path.is_file()}
    assert after == before
