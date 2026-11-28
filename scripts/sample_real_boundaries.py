"""Bounded supplementary raw evidence, never a verified snapshot or human review.

Only --run can access the vendor. Every attempted call consumes a prewritten
ledger entry, including failures and interrupted calls; no retries or purchases.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3

from lqw.data import TushareClient, canonical
from lqw.security import Keychain

BASE = Path(__file__).resolve().parents[1]
PRIOR = BASE / 'workspaces/round2-real-data'
ROOT = BASE / 'workspaces/round2-real-boundaries'
REPORT = BASE / 'evidence/round2/real-boundary-sample.json'
NEW_BUDGET = 17
PHASE2_BUDGET = 20


def request(api, code=None, start=None, end=None, exchange=None):
    params = {}
    if code:
        params['ts_code'] = code
    if start:
        params['start_date'] = start
    if end:
        params['end_date'] = end
    if exchange:
        params['exchange'] = exchange
    return {'api': api, 'params': params, 'limit': 1000}


PLAN = [
    request('daily', '600837.SH', '20250120', '20250305'),
    request('daily', '601211.SH', '20250307', '20250321'),
    request('daily', '300799.SZ', '20240705', '20240730'),
    request('daily', '832171.BJ', '20250925', '20250930'),
    request('daily', '920171.BJ', '20250925', '20250930'),
    request('daily', '920171.BJ', '20251009', '20251014'),
    *[request('namechange', code) for code in ('600837.SH', '601211.SH', '300799.SZ')],
    *[request('dividend', code) for code in ('600837.SH', '601211.SH', '300799.SZ', '920171.BJ')],
    request('trade_cal', start='20250120', end='20251014', exchange='SSE'),
    request('trade_cal', start='20240705', end='20240730', exchange='SZSE'),
    request('stk_limit', '300799.SZ', '20240705', '20240730'),
    request('stk_limit', '920171.BJ', '20250925', '20251014'),
]
assert len(PLAN) == NEW_BUDGET


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat()


def durable_new(path, value):
    with path.open('xb') as handle:
        handle.write(canonical(value))
        handle.flush()
        os.fsync(handle.fileno())


class ReadOnlyCredentialReference:
    """Avoid Store initialization, WAL changes or metadata writes in the old run."""
    def meta(self, key, default=None):
        if key not in {'credentials_require_setup', 'credential_tushare', 'instance_id'}:
            raise ValueError('CREDENTIAL_REFERENCE_KEY')
        with sqlite3.connect((PRIOR / 'workspace.sqlite3').as_uri() + '?mode=ro', uri=True) as db:
            row = db.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
        return json.loads(row[0]) if row else default


def summarize():
    prior_report = json.loads((PRIOR / 'round2-sample-report.json').read_bytes())
    first_attempts = prior_report['progress']['attempts']
    prior_phase2 = len(list((PRIOR / 'stage2-cap-probe').glob('request-*.json')))
    spent = len(list(ROOT.glob('request-*.json')))
    results = []
    for req in PLAN:
        identity = sha(canonical(req))
        receipt = ROOT / ('response-' + identity + '.json')
        ledger = ROOT / ('request-' + identity + '.json')
        item = dict(req, request_id=identity)
        if receipt.is_file():
            saved = json.loads(receipt.read_bytes())
            result = saved['result']
            rows = result.get('rows', [])
            dates = sorted({row['trade_date'] for row in rows if row.get('trade_date')})
            item.update(status=result['status'], row_count=len(rows), at_limit=result.get('at_limit'),
                        captured_at=saved['captured_at'], receipt_path=receipt.relative_to(BASE).as_posix(),
                        receipt_sha256=sha(receipt.read_bytes()), trade_dates=dates,
                        result_codes=sorted({row['ts_code'] for row in rows if row.get('ts_code')}),
                        request_matches_plan=saved['request'] == req,
                        ledger_exists=ledger.is_file())
            if req['api'] == 'dividend':
                item['rows_with_each_date'] = {key: sum(bool(row.get(key)) for row in rows) for key in
                                              ('ann_date', 'record_date', 'ex_date', 'pay_date', 'div_listdate', 'imp_ann_date')}
            if req['api'] == 'namechange':
                item['missing_announcement_dates'] = sum(not row.get('ann_date') for row in rows)
        else:
            item['status'] = 'previous_attempt_outcome_unknown_no_retry' if ledger.exists() else 'not_attempted'
        results.append(item)
    report = {'schema_version': 'lqw-real-boundary-sample-v1', 'generated_at': now(),
              'purpose': 'SH merger/delisting, SZ delisting, BJ historical code switch raw evidence',
              'evidence': 'real_unverified', 'verified_snapshot_created': False, 'human_review_created': False,
              'old_collection_modified': False, 'credentials_written': False,
              'endpoint': 'https://api.tushare.pro', 'new_request_budget': NEW_BUDGET,
              'prior_phase1_http_attempts': first_attempts, 'prior_phase2_http_attempts': prior_phase2,
              'new_attempts_upper_bound': spent, 'phase2_attempts_upper_bound': prior_phase2 + spent,
              'combined_round2_attempts_upper_bound': first_attempts + prior_phase2 + spent,
              'budget_pass': spent <= NEW_BUDGET and prior_phase2 + spent <= PHASE2_BUDGET,
              'budget_scope': 'round2 sample only; earlier standalone probe is separately reported',
              'status_counts': dict(Counter(item['status'] for item in results)), 'results': results,
              'limitations': ['Raw supplementary receipts are not a normalized collection or training input.',
                              'Current vendor responses do not prove what was known on the historical date.',
                              'An empty response does not prove that an event or a security did not exist.',
                              'Dividend rows alone cannot certify merger, delisting or all entitlement stages.',
                              'The BSE mapping list_date is not the code-switch effective date.']}
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_bytes(canonical(report))
    (ROOT / 'report.json').write_bytes(canonical(report))
    print(json.dumps({key: value for key, value in report.items() if key != 'results'}, ensure_ascii=False), flush=True)
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--run', action='store_true', help='Use remaining previously authorized request budget')
    args = parser.parse_args()
    ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (ROOT / '.budget.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        plan_path = ROOT / 'plan.json'
        if plan_path.exists():
            if json.loads(plan_path.read_bytes()) != PLAN:
                raise SystemExit('PLAN_CHANGED_NO_REQUESTS_SENT')
        else:
            durable_new(plan_path, PLAN)
        if args.run:
            prior_phase2 = len(list((PRIOR / 'stage2-cap-probe').glob('request-*.json')))
            spent = len(list(ROOT.glob('request-*.json')))
            denied_apis = set()
            halt_all = False
            stop_statuses = {'credential_invalid', 'rate_limited', 'network_error', 'network_timeout',
                             'tls_error', 'service_unavailable', 'http_error', 'response_unrecognized',
                             'redirect_forbidden', 'business_unknown', 'client_error'}
            # Replays preserve earlier stop decisions instead of using a new run to bypass them.
            for receipt in ROOT.glob('response-*.json'):
                saved = json.loads(receipt.read_bytes())
                status = saved['result']['status']
                if status == 'permission_denied':
                    denied_apis.add(saved['request']['api'])
                if status in stop_statuses:
                    halt_all = True
            if not halt_all:
                try:
                    client = TushareClient(Keychain(ReadOnlyCredentialReference()).get(), max_attempts=1, min_interval=1.25)
                except Exception:
                    print('{"status":"credential_access_failed_no_http_requests_sent"}', flush=True)
                    summarize()
                    return
                with client:
                    for req in PLAN:
                        identity = sha(canonical(req))
                        ledger = ROOT / ('request-' + identity + '.json')
                        receipt = ROOT / ('response-' + identity + '.json')
                        if ledger.exists() or receipt.exists() or req['api'] in denied_apis:
                            continue
                        if spent >= NEW_BUDGET or prior_phase2 + spent >= PHASE2_BUDGET:
                            break
                        durable_new(ledger, {'request': req, 'started_at': now(), 'counts_against_budget': True})
                        spent += 1
                        try:
                            result = client.request(req['api'], req['params'], limit=req['limit'])
                        except Exception:
                            result = {'status': 'client_error', 'accepted': False, 'rows': [], 'attempts': 1}
                        durable_new(receipt, {'request': req, 'captured_at': now(), 'result': result})
                        print(json.dumps({'api': req['api'], 'params': req['params'], 'status': result['status'],
                                          'row_count': len(result.get('rows', [])), 'attempts_upper_bound': spent}), flush=True)
                        if result['status'] == 'permission_denied':
                            denied_apis.add(req['api'])
                        if result['status'] in stop_statuses:
                            break
        summarize()


if __name__ == '__main__':
    main()
