"""Synthetic code switch fixtures; never grant review to real market evidence."""
import copy
import json
from unittest.mock import patch

import pytest

from lqw.data import canonical, open_snapshot
from lqw.evidence import import_pack, publish_normalization, require_snapshot_review, EvidenceError
from lqw.migration import export_workspace, import_workspace
from lqw.normalization import normalize_collections, evidence_facts_hash
from lqw.store import Store
from test_evidence import approve
from test_ingestion import CODES
from test_migration import fake_build
from test_normalization import raw_collection, evidence_pack, register_test_review


def code_switch_fixture(tmp_path):
    store, collection = raw_collection(tmp_path)
    pack = evidence_pack(store)
    sid, new_code, old_code = 'TEST-BSE', CODES['BSE'], '830999.BJ'
    current = next(row for row in pack['aliases'] if row['security_id'] == sid)
    old = dict(current, code=old_code, effective_to='2024-01-02')
    current['effective_from'] = '2024-01-03'
    pack['aliases'].append(old)
    pack['vendor_code_mappings'] = [
        {'provider': 'tushare', 'api': api, 'code': new_code, 'security_id': sid,
         'start_date': '2024-01-02', 'end_date': '2024-01-03',
         'collection_ids': [collection], 'source_refs': current['source_refs']}
        for api in ('daily', 'adj_factor', 'stk_limit', 'suspend_d', 'stock_st')]
    return store, collection, pack


def test_backfilled_vendor_code_keeps_real_trading_alias_dates(tmp_path):
    store, collection, pack = code_switch_fixture(tmp_path)
    register_test_review(store, pack)
    result = normalize_collections(store, [collection], evidence_pack=pack)
    assert result['status'] == 'completed', result['report']['issues']
    snapshot = open_snapshot(store.root / 'snapshots', result['snapshot_id'])
    rows = [row for row in snapshot.iter_rows('bars') if row['security_id'] == 'TEST-BSE']
    assert [(r['date'], r['trading_code']) for r in rows] == [
        ('2024-01-02', '830999.BJ'), ('2024-01-03', CODES['BSE'])]
    assert snapshot.metadata['aliases'] == pack['aliases']
    assert snapshot.metadata['vendor_code_mappings'] == pack['vendor_code_mappings']
    provenance = json.loads(rows[0]['row_provenance'])
    assert provenance['raw_code'] == CODES['BSE']
    assert provenance['collection_id'] == collection
    assert len(provenance['raw_row_sha256']) == len(provenance['response_sha256']) == 64
    assert all(row['known_at'] is not None for row in rows)


def test_no_mapping_stays_blocked_without_moving_actual_alias(tmp_path):
    store, collection, pack = code_switch_fixture(tmp_path)
    del pack['vendor_code_mappings']
    register_test_review(store, pack)
    result = normalize_collections(store, [collection], evidence_pack=pack)
    assert result['status'] == 'blocked' and result['snapshot_id'] is None
    assert any(row['code'] == 'CODE_MISSING_OR_AMBIGUOUS_ON_DATE' for row in result['report']['issues'])
    assert next(a for a in pack['aliases'] if a['code'] == CODES['BSE'])['effective_from'] == '2024-01-03'


def test_vendor_mapping_cannot_hide_a_row_before_listing(tmp_path):
    store, collection, pack = code_switch_fixture(tmp_path)
    next(row for row in pack['securities'] if row['security_id'] == 'TEST-BSE')['list_date'] = '2024-01-03'
    register_test_review(store, pack)
    result = normalize_collections(store, [collection], evidence_pack=pack)
    assert result['status'] == 'blocked' and result['snapshot_id'] is None
    assert any(row['code'] == 'RAW_ROW_OUTSIDE_SECURITY_LIFETIME' for row in result['report']['issues'])


def test_new_mapping_facts_invalidate_existing_review(tmp_path):
    store, collection, pack = code_switch_fixture(tmp_path)
    register_test_review(store, pack)
    original_hash = evidence_facts_hash(pack)
    changed = copy.deepcopy(pack)
    changed['vendor_code_mappings'][0]['start_date'] = '2024-01-01'
    assert evidence_facts_hash(changed) != original_hash
    result = normalize_collections(store, [collection], evidence_pack=changed)
    assert result['snapshot_id'] is None
    assert any(row['code'] == 'LOCAL_SOURCE_FACT_REVIEW_REQUIRED' for row in result['report']['issues'])


def test_vendor_mapping_import_review_normalize_offline_roundtrip(tmp_path):
    store, collection, pack = code_switch_fixture(tmp_path / 'source')
    path = store.root / 'synthetic-code-switch.json'
    path.write_bytes(canonical(pack))
    imported = import_pack(store, path)
    approve(store, imported['id'])
    result = normalize_collections(store, [collection], evidence_pack_id=imported['id'])
    assert result['status'] == 'completed', result['report']['issues']
    publish_normalization(store, result)
    with patch('lqw.migration.build_identity', return_value=fake_build('vendor-code-mapping')):
        exported = export_workspace(store)
        restored_meta = import_workspace(exported['path'], tmp_path / 'imports')
    restored = Store(restored_meta['path'])
    assert restored.get_document(imported['id'])['pack']['vendor_code_mappings'] == pack['vendor_code_mappings']
    snapshot = open_snapshot(restored.root / 'snapshots', result['snapshot_id'])
    with pytest.raises(EvidenceError, match='本机审查'):
        require_snapshot_review(restored, snapshot)
    approve(restored, imported['id'])
    rebuilt = normalize_collections(restored, [collection], evidence_pack_id=imported['id'])
    assert rebuilt['snapshot_id'] == result['snapshot_id']
