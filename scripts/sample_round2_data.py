"""Bounded official-source sampling. Never print credentials or raw exceptions."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import time

from lqw.data import TushareClient, canonical
from lqw.ingestion import collect_raw, DATASETS, validate_collection
from lqw.security import Keychain
from lqw.store import Store, digest

import os
ROOT = Path(os.environ.get('ASHARE_ROUND2_ROOT', str(Path(__file__).resolve().parents[1] / 'workspaces' / 'round2-real-data')))
CONFIG = {'start_date': '2026-09-30', 'end_date': '2026-09-30',
          'datasets': sorted([*DATASETS, 'stock_st', 'bse_mapping']), 'benchmark_codes': ['000300.SH']}
JOB = 'collect-' + digest({'purpose': 'round2-bounded-sample-v1', 'config': CONFIG})[:32]
TOTAL_BUDGET = 100


def main():
    store = Store(ROOT)
    used = 0
    journal = ROOT / '.ingestion-staging' / JOB / 'checkpoint.sqlite3'
    if journal.is_file():
        with sqlite3.connect('file:' + str(journal) + '?mode=ro', uri=True) as db:
            used = db.execute('SELECT COUNT(*) FROM receipts').fetchone()[0]
    report = {'schema_version': 'lqw-real-sample-v1', 'workspace': str(ROOT), 'config': CONFIG,
              'job_id': JOB, 'total_request_budget': TOTAL_BUDGET, 'prior_http_attempts': used,
              'credentials_written': False, 'endpoint': 'https://api.tushare.pro'}
    start = time.monotonic()
    try:
        if used >= TOTAL_BUDGET:
            report.update(status='budget_exhausted', http_attempts_this_run=0)
        else:
            print(json.dumps({'status': 'sampling_started', 'request_budget_remaining': TOTAL_BUDGET - used}), flush=True)
            with TushareClient(Keychain(store).get(), max_attempts=1, min_interval=1.25) as client:
                raw = collect_raw(store, CONFIG, client=client, job_id=JOB, max_requests=TOTAL_BUDGET - used, retry_failed=True)
            document = store.publish_collection(raw['manifest_id'])
            manifest = validate_collection(ROOT, raw['manifest_id'])
            requests = manifest['metadata']['requests']
            by_api = {}
            for row in requests:
                stats = by_api.setdefault(row['api'], {'blocks': 0, 'attempts': 0, 'status_counts': {}, 'error_codes': []})
                stats['blocks'] += 1
                stats['attempts'] += row['attempts']
                stats['status_counts'][row['status']] = stats['status_counts'].get(row['status'], 0) + 1
                if row['error'] and row['error'] not in stats['error_codes']:
                    stats['error_codes'].append(row['error'])
            report.update(status=raw['status'], collection_id=document['id'], manifest_id=raw['manifest_id'],
                          http_attempts_this_run=raw['http_attempts_this_run'], progress=raw['progress'],
                          raw_evidence=raw['evidence'], quality=raw['quality'], api_summary=by_api,
                          calendar_evidence=manifest['metadata']['calendar_evidence'],
                          published_bytes=sum(item['bytes'] for item in manifest['files']),
                          published_file_count=len(manifest['files']))
    except Exception as exc:
        # Only a class category from our fixed list is exposed; exception text
        # can contain provider messages and must never leave this process.
        category = type(exc).__name__
        report.update(status='blocked', http_attempts_this_run=None,
                      error_category=category if category in {'CredentialError', 'IngestionError', 'StoreError', 'DataError', 'OSError'} else 'InternalError')
    report['elapsed_seconds'] = round(time.monotonic() - start, 3)
    target = ROOT / 'round2-sample-report.json'
    reports = ROOT / 'sample-reports'
    reports.mkdir(exist_ok=True)
    if target.is_file():
        previous = target.read_bytes()
        previous_report = json.loads(previous)
        previous_copy = reports / (digest(previous_report) + '.json')
        if not previous_copy.exists():
            previous_copy.write_bytes(previous)
    version = reports / (digest(report) + '.json')
    if not version.exists():
        version.write_bytes(canonical(report))
    target.write_bytes(canonical(report))
    print(json.dumps(report, ensure_ascii=False, sort_keys=True), flush=True)


if __name__ == '__main__':
    main()
