"""Second bounded sample: <=20 requests, only official cap/coverage probes."""
from __future__ import annotations
from datetime import datetime, timezone
import json
from pathlib import Path
import time

from lqw.data import TushareClient, canonical
from lqw.ingestion import iter_collection_rows
from lqw.security import Keychain
from lqw.store import Store, digest
from scripts.sample_round2_data import ROOT, CONFIG

BUDGET = 20


def main():
    store = Store(ROOT)
    previous = json.loads((ROOT / 'round2-sample-report.json').read_bytes())
    folder = ROOT / 'stage2-cap-probe'
    folder.mkdir(exist_ok=True, mode=0o700)
    date = CONFIG['start_date']
    day = date.replace('-', '')
    master = [item['record'] for item in iter_collection_rows(ROOT, previous['manifest_id'], datasets=['stock_basic'])]
    expected, outside, uncertain = [], [], []
    for row in master:
        code = row['ts_code']
        if row.get('delist_date') and row['delist_date'] <= day:
            outside.append({'code': code, 'reason': 'vendor_delisted_before_scope', 'date': row['delist_date']})
        elif row.get('list_date') and row['list_date'] > day:
            outside.append({'code': code, 'reason': 'vendor_listed_after_scope', 'date': row['list_date']})
        elif row.get('list_status') in {'G', 'UN'}:
            outside.append({'code': code, 'reason': 'vendor_not_yet_traded', 'status': row['list_status']})
        else:
            expected.append(code)
            if not row.get('list_date'):
                uncertain.append(code)
    expected = set(expected)
    report = {'schema_version': 'lqw-cap-probe-v1', 'scope_date': date, 'stage_budget': BUDGET,
              'prior_stage_total_attempts': previous['progress']['attempts'], 'full_expected_universe_certified': False,
              'expected_from_vendor_master': sorted(expected), 'outside_scope_vendor_records': outside,
              'uncertain_vendor_lifetimes': uncertain, 'results': [], 'endpoint': 'https://api.tushare.pro'}
    plan = [('daily', 6000), ('adj_factor', 6000), ('stk_limit', 5800)]
    spent = len(list(folder.glob('request-*.json')))
    start = time.monotonic()
    with TushareClient(Keychain(store).get(), max_attempts=1, min_interval=1.25) as client:
        for api, limit in plan:
            key = digest({'api': api, 'params': {'trade_date': day}, 'limit': limit})
            request_path = folder / ('request-' + key + '.json')
            response_path = folder / ('response-' + key + '.json')
            if response_path.exists():
                saved = json.loads(response_path.read_bytes())
            elif request_path.exists():
                report['results'].append({'api': api, 'limit': limit, 'status': 'previous_attempt_outcome_unknown_no_retry'})
                continue
            else:
                if spent >= BUDGET:
                    break
                request_path.write_bytes(canonical({'api': api, 'params': {'trade_date': day}, 'limit': limit,
                                                     'started_at': datetime.now(timezone.utc).isoformat(), 'counts_against_budget': True}))
                spent += 1
                try:
                    result = client.request(api, {'trade_date': day}, limit=limit)
                except Exception:
                    result = {'status': 'client_error', 'accepted': False, 'rows': []}
                saved = {'api': api, 'params': {'trade_date': day}, 'limit': limit,
                         'captured_at': datetime.now(timezone.utc).isoformat(), 'result': result}
                response_path.write_bytes(canonical(saved))
            result = saved['result']
            codes = {row.get('ts_code') for row in result.get('rows', [])}
            report['results'].append({'api': api, 'requested_limit': limit, 'status': result.get('status'),
                                      'row_count': len(result.get('rows', [])), 'at_requested_limit': result.get('at_limit'),
                                      'missing_expected_codes': sorted(expected - codes), 'outside_master_codes': sorted(codes - expected),
                                      'receipt_path': response_path.relative_to(ROOT).as_posix(),
                                      'receipt_sha256': digest(saved), 'receipt_bytes': response_path.stat().st_size,
                                      'complete_historical_evidence': False})
    report.update(stage_http_attempts=spent, combined_http_attempts=previous['progress']['attempts'] + spent,
                  elapsed_seconds=round(time.monotonic() - start, 3))
    (folder / 'report.json').write_bytes(canonical(report))
    # Lists remain in the reviewable file; terminal output is bounded.
    public = {key: value for key, value in report.items() if key not in {'expected_from_vendor_master', 'outside_scope_vendor_records', 'uncertain_vendor_lifetimes', 'results'}}
    public['expected_vendor_codes'] = len(expected)
    public['outside_scope_vendor_count'] = len(outside)
    public['results'] = [{key: value for key, value in row.items() if key not in {'missing_expected_codes', 'outside_master_codes'}} |
                         {'missing_expected_count': len(row.get('missing_expected_codes', [])), 'outside_master_count': len(row.get('outside_master_codes', []))}
                         for row in report['results']]
    print(json.dumps(public, ensure_ascii=False, sort_keys=True))


if __name__ == '__main__':
    main()
