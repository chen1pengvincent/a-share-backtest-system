"""Run the actual frozen normalization/import/export code on synthetic facts.

The source driver prepares MockTransport collections and explicitly synthetic
review fixtures only. It never calls normalize_collections, never reads real
credentials and never certifies the downloaded real boundary samples.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import uuid

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / 'tests'))

from lqw.build_info import build_identity
from lqw.data import canonical, open_snapshot
from lqw.evidence import checked_pack, review_pack, CONTRACTS
from lqw.ingestion import collect_raw, validate_collection
from lqw.normalization import publication_value_hash
from lqw.store import Store
from test_ingestion import CODES, CONFIG, Vendor, response, vendor_rows
from test_normalization import evidence_pack

SYNTHETIC_NOTE = '仅用于实际安装包的纯合成边界验收；所有行情、证券类别、交易代码与原文均为虚构测试夹具，不认证任何真实市场资料。'


def sha(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def raw_hashes(store):
    return {path.relative_to(store.root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted((store.root / 'collections').rglob('*')) if path.is_file()}


def prepare(store):
    def override(payload, _):
        api, params = payload['api_name'], payload['params']
        if api == 'index_daily':
            return response(api, [vendor_rows(api, {'ts_code': '000300.SH', 'trade_date': day})[0]
                                  for day in ('20240102', '20240103')])
        if api == 'stk_limit':
            return response(api, vendor_rows(api, params) + vendor_rows(api, {'ts_code': '200011.SZ', 'trade_date': params['trade_date']}))
    collections = []
    for marker in ('a', 'b'):
        # Vendor.client always installs httpx.MockTransport; no real network.
        with Vendor(override).client() as client:
            raw = collect_raw(store, CONFIG, client=client, job_id='collect-' + marker * 32)
        assert raw['status'] == 'completed'
        collections.append(store.publish_collection(raw['manifest_id'])['id'])
    assert len(set(collections)) == 2
    pack = evidence_pack(store)
    alias = next(row for row in pack['aliases'] if row['security_id'] == 'TEST-BSE')
    old = {**alias, 'code': '830999.BJ', 'effective_to': '2024-01-02'}
    alias['effective_from'] = '2024-01-03'
    pack['aliases'].append(old)
    pack['vendor_code_mappings'] = [
        {'provider': 'tushare', 'api': api, 'code': CODES['BSE'], 'security_id': 'TEST-BSE',
         'start_date': '2024-01-02', 'end_date': '2024-01-03', 'collection_ids': collections,
         'source_refs': alias['source_refs']}
        for api in ('daily', 'adj_factor', 'stk_limit', 'suspend_d', 'stock_st')]
    pack['raw_scope_exclusions'] = [{'provider': 'tushare', 'api': 'stk_limit', 'code': '200011.SZ',
        'instrument_type': 'b_share', 'start_date': '2024-01-02', 'end_date': '2024-01-03',
        'collection_ids': collections, 'source_refs': alias['source_refs']}]
    publication = next(row for row in pack['publications'] if row['security_id'] == 'TEST-BSE'
                       and row['date'] == '2024-01-02' and row['field'] == 'price_limits')
    exemption = {'date': '2024-01-02', 'security_id': 'TEST-BSE', 'status': 'unrestricted', 'source_refs': publication['source_refs']}
    pack['price_limit_exemptions'] = [exemption]
    publication['value_sha256'] = publication_value_hash('2024-01-02', 'TEST-BSE', 'price_limits', exemption)
    path = store.root / 'synthetic-boundary-evidence.json'
    path.write_bytes(canonical(pack))
    return collections, pack, path


def approve_only_synthetic_fixture(store, pack_id):
    doc = checked_pack(store, pack_id)
    for source in doc['pack']['sources']:
        assert source['url'].startswith('https://example.org/test-fixture/')
        value = json.loads((store.root / source['path']).read_bytes())
        assert value['fixture'] == 'synthetic test evidence, not actual market facts'
    return review_pack(store, pack_id, {'contracts': dict.fromkeys(CONTRACTS, True),
        'source_review_confirmed': True, 'review_note': SYNTHETIC_NOTE})


def verify_normalized(store, document, collections, pack, expected_source):
    assert document['status'] == 'completed'
    assert document['provenance']['packaged'] is True
    assert document['provenance']['source_sha256'] == expected_source
    reader = open_snapshot(store.root / 'snapshots', document['snapshot_id'])
    reader.verify()
    assert reader.metadata['source']['normalization_version'] == 'lqw-normalization-v2'
    for key in ('aliases', 'vendor_code_mappings', 'raw_scope_exclusions'):
        assert reader.metadata[key] == pack[key]
    rows = list(reader.iter_rows('bars'))
    assert len(rows) == 6
    selected = [row for row in rows if row['security_id'] == 'TEST-BSE']
    assert [(row['date'], row['trading_code']) for row in selected] == [
        ('2024-01-02', '830999.BJ'), ('2024-01-03', CODES['BSE'])]
    for row in selected:
        provenance = json.loads(row['row_provenance'])
        assert provenance['raw_code'] == CODES['BSE']
        assert len(provenance['identical_row_sources']) == 1
        for api in ('daily', 'adj_factor', 'stk_limit'):
            source = provenance['market_inputs'][api][0]
            original = vendor_rows(api, {'ts_code': CODES['BSE'], 'trade_date': row['date'].replace('-', '')})[0]
            assert source['raw_row_sha256'] == sha(original)
            assert {source['collection_id'], *[x['collection_id'] for x in source['identical_row_sources']]} == set(collections)
            for origin in [source, *source['identical_row_sources']]:
                receipts = {value['id']: value['response_sha256'] for value in store.get_document(origin['collection_id'])['receipts']}
                assert receipts[origin['receipt_id']] == origin['response_sha256']
            resolutions = source['identity_resolutions']
            assert {x['collection_id'] for x in resolutions} == set(collections)
            assert all(x['mapping_sha256'] == sha(next(item for item in pack['vendor_code_mappings'] if item['api'] == api)) for x in resolutions)
    assert selected[0]['price_limit_status'] == 'unrestricted' and selected[0]['limit_up'] is selected[0]['limit_down'] is None
    assert selected[1]['price_limit_status'] == 'limited'
    exclusions = document['report']['raw_scope_exclusions']
    assert exclusions['count'] == len(exclusions['rows']) == 2
    for excluded in exclusions['rows']:
        assert excluded['raw_code'] == '200011.SZ' and excluded['instrument_type'] == 'b_share'
        assert {item['collection_id'] for item in excluded['exclusion_facts']} == set(collections)
        assert all(item['exclusion_sha256'] == sha(pack['raw_scope_exclusions'][0]) for item in excluded['exclusion_facts'])
    decisions = document['report']['price_limit_decisions']
    assert decisions['count'] == len(decisions['rows']) == 1
    assert decisions['rows'][0]['vendor_limits_overridden'] is True
    assert decisions['rows'][0]['exemption_sha256'] == sha(pack['price_limit_exemptions'][0])
    return {'normalization_id': document['id'], 'snapshot_id': document['snapshot_id'],
            'provenance': document['provenance'], 'normalized_rows': len(rows),
            'trading_codes': [{'date': row['date'], 'trading_code': row['trading_code']} for row in selected],
            'all_duplicate_collection_origins_verified': True, 'raw_scope_exclusions': exclusions,
            'price_limit_decisions': decisions}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--app', type=Path, default=PROJECT / 'dist/Local Quant Workbench.app')
    parser.add_argument('--report', type=Path, default=PROJECT / 'evidence/round2/boundary-bundle-smoke.json')
    parser.add_argument('--expect-source', default=build_identity()['source_sha256'])
    args = parser.parse_args()
    report_path = args.report.resolve()
    if report_path.exists():
        shutil.copy2(report_path, report_path.with_name(report_path.stem + '-previous-' + str(time.time_ns()) + '.json'))
    workspace = PROJECT / 'workspaces' / ('最终边界规范化合成验收-' + uuid.uuid4().hex[:10])
    evidence = {'schema_version': 'lqw-frozen-boundary-smoke-v1', 'status': 'running', 'workspace': str(workspace),
        'app': str(args.app.resolve()), 'expected_source_sha256': args.expect_source, 'fixture_evidence': 'synthetic',
        'description': SYNTHETIC_NOTE, 'real_http_requests': 0, 'real_human_reviews_created': 0,
        'driver_role': 'prepare MockTransport inputs and synthetic review fixtures only; frozen worker performs import/normalize/export/import',
        'physical_clean_machine': False, 'second_mac': False, 'steps': []}
    report_path.parent.mkdir(parents=True, exist_ok=True)
    def save():
        report_path.write_text(json.dumps(evidence, ensure_ascii=False, sort_keys=True, indent=2))
    save()
    try:
        executable = args.app.resolve() / 'Contents/MacOS/LocalQuantWorkbench'
        manifest_paths = [args.app.resolve() / name for name in ('Contents/Resources/build-manifest.json',
            'Contents/Frameworks/build-manifest.json', 'Contents/MacOS/_internal/build-manifest.json')]
        manifest = json.loads(next(path for path in manifest_paths if path.is_file()).read_bytes())
        assert manifest['source_sha256'] == args.expect_source == build_identity()['source_sha256']
        env = {key: value for key, value in os.environ.items() if key in {'HOME', 'TMPDIR', 'LANG', 'USER', 'LOGNAME'}}
        env['PATH'] = '/usr/bin:/bin:/usr/sbin:/sbin'
        def task(store, kind, payload, expected='succeeded'):
            queued = store.enqueue(kind, payload)
            command = [str(executable), '--workspace', str(store.root), '--worker', '--once', '--no-browser']
            started = time.monotonic()
            done = subprocess.run(command, env=env, cwd='/private/tmp', capture_output=True, text=True, timeout=180)
            completed = store.task(queued['id'])
            step = {'kind': kind, 'task_id': queued['id'], 'workspace': str(store.root), 'exit_code': done.returncode,
                    'status': completed['status'], 'seconds': round(time.monotonic() - started, 3)}
            evidence['steps'].append(step)
            save()
            assert done.returncode == 0 and completed['status'] == expected, step
            if kind == 'normalize':
                doc = store.get_document(completed['result']['id'])
                assert doc['provenance']['packaged'] is True and doc['provenance']['source_sha256'] == args.expect_source
            return completed['result']
        store = Store(workspace)
        store.set_meta('credentials_require_setup', True)
        store.set_meta('synthetic_boundary_smoke_warning', SYNTHETIC_NOTE)
        collections, pack, path = prepare(store)
        before = raw_hashes(store)
        evidence.update(collection_ids=collections, raw_files_before=before)
        imported = task(store, 'evidence_import', {'path': str(path)})
        pack_id = imported['id']
        evidence['synthetic_review_id'] = approve_only_synthetic_fixture(store, pack_id)['id']
        result = task(store, 'normalize', {'collection_ids': collections, 'evidence_pack_id': pack_id})
        evidence['normalized'] = verify_normalized(store, store.get_document(result['id']), collections, pack, args.expect_source)
        assert raw_hashes(store) == before
        exported = task(store, 'export', {})
        restored_info = task(store, 'import', {'path': exported['path']})
        restored = Store(restored_info['path'])
        evidence.update(export=exported, restored_workspace=str(restored.root))
        assert restored.meta('evidence_reviews') is None and restored.meta('normalized_snapshots') is None
        assert restored.meta('credentials_require_setup') is True
        assert restored.get_document(pack_id)['pack']['vendor_code_mappings'] == pack['vendor_code_mappings']
        assert restored.get_document(pack_id)['pack']['raw_scope_exclusions'] == pack['raw_scope_exclusions']
        assert raw_hashes(restored) == before
        for cid in collections:
            validate_collection(restored.root, cid.removeprefix('collection-'))
        blocked = task(restored, 'normalize', {'collection_ids': collections, 'evidence_pack_id': pack_id}, expected='blocked')
        assert blocked['snapshot_id'] is None
        assert any(row['code'] == 'LOCAL_SOURCE_FACT_REVIEW_REQUIRED' for row in restored.get_document(blocked['id'])['report']['issues'])
        evidence['post_migration_blocked_without_local_review'] = True
        approve_only_synthetic_fixture(restored, pack_id)
        rebuilt = task(restored, 'normalize', {'collection_ids': collections, 'evidence_pack_id': pack_id})
        evidence['restored_normalized'] = verify_normalized(restored, restored.get_document(rebuilt['id']), collections, pack, args.expect_source)
        assert rebuilt['snapshot_id'] == result['snapshot_id']
        assert raw_hashes(restored) == before
        assert build_identity()['source_sha256'] == args.expect_source
        evidence.update(status='passed', raw_files_preserved=True, same_snapshot_after_synthetic_review=True,
                        credentials_read=False, server_started=False)
    except BaseException as exc:
        evidence.update(status='failed', failure_type=type(exc).__name__, failure=str(exc))
        raise
    finally:
        save()
    print(json.dumps({'status': evidence['status'], 'workspace': str(workspace), 'steps': len(evidence['steps']),
                      'source_sha256': args.expect_source, 'report': str(report_path)}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
