"""Offline reconstruction of the frozen v2 plan using captured real responses.

This script has no HTTP client, credentials or network fallback. Missing cached
responses stop the replay. The original v1 job and every prior receipt survive.
"""
from __future__ import annotations

from collections import defaultdict
import hashlib
import json
from pathlib import Path
import resource
import time

from lqw.data import canonical
from lqw.evidence import publish_normalization
from lqw.ingestion import (PLANNER_VERSION, _advance, _checkpoint, _config, _hash, _meta, _publish, _record,
                            iter_collection_rows, validate_collection)
from lqw.normalization import normalize_collections
from lqw.store import Store, digest
from scripts.sample_round2_data import ROOT, CONFIG


def main():
    store = Store(ROOT)
    first = json.loads((ROOT / 'round2-sample-report.json').read_bytes())
    probe_path = ROOT / 'stage2-cap-probe' / 'report.json'
    probe = json.loads(probe_path.read_bytes())
    if probe['stage_http_attempts'] != 3 or probe['combined_http_attempts'] != 103:
        raise ValueError('Unexpected recorded request budget')
    original = validate_collection(ROOT, first['manifest_id'])
    expected_config = _config(CONFIG)
    if original['metadata']['config'] != expected_config:
        raise ValueError('Recorded source configuration mismatch')
    source_rows = defaultdict(list)
    selected = {row['receipt_id'] for row in original['metadata']['requests'] if row['status'] == 'completed'}
    for item in iter_collection_rows(ROOT, first['manifest_id'], manifest=original):
        receipt_id = item['provenance']['receipt_id']
        if receipt_id in selected:
            source_rows[receipt_id].append((item['provenance']['row_index'], item['record']))
    summaries = {row['id']: row for row in original['metadata']['receipts']}
    recorded = {}
    for request in original['metadata']['requests']:
        if request['status'] != 'completed':
            continue
        receipt = summaries[request['receipt_id']]
        rows = [row for _, row in sorted(source_rows[receipt['id']])]
        if len(rows) != receipt['row_count'] or _hash(rows) != receipt['rows_sha256']:
            raise ValueError('Original receipt row mismatch')
        recorded[request['id']] = {'status': receipt['status'], 'accepted': receipt['accepted'], 'rows': rows,
                                   'response_sha256': receipt['response_sha256'], 'captured_at': receipt['captured_at'],
                                   'source': {'collection_id': first['collection_id'], 'receipt_id': receipt['id']}}
    cap_sources = []
    for entry in probe['results']:
        path = ROOT / entry['receipt_path']
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != entry['receipt_sha256']:
            raise ValueError('Probe receipt fingerprint mismatch')
        saved = json.loads(raw)
        if saved['params'] != {'trade_date': CONFIG['start_date'].replace('-', '')}:
            raise ValueError('Probe date mismatch')
        identity = _hash({key: saved[key] for key in ('api', 'params', 'limit')})
        recorded[identity] = {**saved['result'], 'captured_at': saved['captured_at'],
                              'source': {'receipt_sha256': entry['receipt_sha256'], 'recorded_path': entry['receipt_path']}}
        cap_sources.append({'api': saved['api'], 'limit': saved['limit'], 'receipt_sha256': entry['receipt_sha256']})
    provenance = {'mode': 'offline_replay_of_recorded_real_responses', 'network_requests': 0,
                  'original_collection_id': first['collection_id'], 'cap_probe_sources': cap_sources,
                  'original_http_attempts_total': 103, 'planner_version': PLANNER_VERSION}
    job_id = 'collect-' + digest({'provenance': provenance, 'config': expected_config})[:32]
    started = time.perf_counter()
    consumed = 0
    with _checkpoint(store.root, job_id, expected_config) as (db, directory, config):
        with db:
            _meta(db, 'recorded_response_import', provenance)
        while True:
            with db:
                _advance(db, directory, config)
            if _meta(db, 'stage') in {'done', 'blocked'}:
                break
            request = db.execute("SELECT * FROM requests WHERE status='pending' ORDER BY rowid LIMIT 1").fetchone()
            if request is None or request['id'] not in recorded:
                raise ValueError('Recorded response missing; no network fallback permitted')
            source = recorded[request['id']]
            with db:
                db.execute("UPDATE requests SET status='running',attempts=attempts+1 WHERE id=?", (request['id'],))
                request = db.execute('SELECT * FROM requests WHERE id=?', (request['id'],)).fetchone()
                _record(db, directory, request, source, captured_at=source['captured_at'])
            consumed += 1
        result = _publish(store.root, db, directory, config, used=0, cancelled=False)
    store.publish_collection(result['manifest_id'])
    manifest = validate_collection(ROOT, result['manifest_id'])
    normalization_started = time.perf_counter()
    normalized = normalize_collections(store, [result['collection_id']], max_rows=5_000_000)
    normalization = publish_normalization(store, normalized)
    report = {'schema_version': 'lqw-round2-offline-replay-v1', 'network_requests': 0,
              'original_http_attempts_total': 103, 'offline_recorded_responses_consumed_this_run': consumed,
              'job_id': job_id, 'collection_id': result['collection_id'], 'manifest_id': result['manifest_id'],
              'status': result['status'], 'progress': result['progress'],
              'vendor_coverage': manifest['metadata']['vendor_coverage'],
              'collection_files_bytes': sum(item['bytes'] for item in manifest['files']),
              'collection_manifest_bytes': len(canonical(manifest)), 'collection_file_count': len(manifest['files']),
              'normalization_id': normalization['id'], 'normalization_status': normalized['status'],
              'snapshot_id': normalized['snapshot_id'], 'counts': normalized['report']['counts'],
              'normalization_seconds': round(time.perf_counter() - normalization_started, 3),
              'total_seconds': round(time.perf_counter() - started, 3),
              'process_peak_rss_bytes': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
              'issues': [{key: row[key] for key in ('contract', 'code', 'count')} for row in normalized['report']['issues']]}
    output_path = ROOT / 'round2-offline-v2-replay-report.json'
    output_path.write_bytes(canonical(report))
    print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    main()
