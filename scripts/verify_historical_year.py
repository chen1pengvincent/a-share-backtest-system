"""Rebuild the year from frozen calendar and actual requests, never from progress."""
from collections import Counter
from pathlib import Path
import argparse
import json
from lqw.data import canonical
from lqw.multiyear_provider import PROGRAMME, digest, now, status, validate_tushare
from scripts.historical_contract import (annual_plan, full_call, monthly_intervals,
    suspension_request, refinement_plan, CALENDAR_SNAPSHOT, CALENDAR_SNAPSHOT_SHA256)

ROOT = Path(__file__).resolve().parents[1] / 'evidence/multiyear-research-20261011'


def receipt_integrity(receipt, primary):
    if receipt.get('id') != digest(canonical({k: v for k, v in receipt.items() if k != 'id'})):
        raise ValueError('RECEIPT_HASH_MISMATCH')
    if 'body_path' in receipt:
        if receipt['body_path'] != 'bodies/' + receipt.get('body_sha256', '') + '.bin':
            raise ValueError('BODY_PATH_MISMATCH')
        raw = (primary / receipt['body_path']).read_bytes()
        if digest(raw) != receipt['body_sha256'] or len(raw) != receipt['body_size']:
            raise ValueError('BODY_HASH_MISMATCH')


def verify(year):
    directory = ROOT / 'full-market' / str(year)
    primary = directory / 'primary'
    plan_path = directory / 'plan.json'
    plan_raw = plan_path.read_bytes()
    plan = annual_plan(ROOT, year)
    if plan_raw != canonical(plan):
        raise ValueError('PLAN_DIFFERS_FROM_FROZEN_CALENDAR_AND_REQUEST_CONTRACT')
    base_hash = digest(plan_raw)
    refinement_path = directory / 'suspension-refinement-plan-v1.json'
    progress_path = directory / 'suspension-refinement-progress.json'
    expected_refinement = refinement_plan(year, base_hash, plan['dates'])
    refinement_hash = None
    if refinement_path.exists():
        if refinement_path.read_bytes() != canonical(expected_refinement):
            raise ValueError('REFINEMENT_PLAN_CHANGED')
        refinement_hash = digest(refinement_path.read_bytes())
    elif progress_path.exists():
        raise ValueError('REFINEMENT_PLAN_MISSING')
    by_call, entries, seen_ids = {}, {}, set()
    for path in sorted(primary.glob('*.json')):
        raw = path.read_bytes()
        receipt = json.loads(raw)
        receipt_integrity(receipt, primary)
        call = receipt['call']
        expected_call = full_call({k: call[k] for k in ('api', 'params', 'limit')})
        if call != expected_call or path.name != digest(canonical(call)) + '.json':
            raise ValueError('RESPONSE_CALL_MISMATCH')
        validate_tushare(receipt, primary, call)
        key = canonical(call)
        if key in by_call or receipt['id'] in seen_ids:
            raise ValueError('DUPLICATE_RESPONSE')
        by_call[key] = {"id": receipt["id"], "status": receipt["status"],
            "result": {k: receipt["result"][k] for k in ("row_count", "at_limit")},
            "observed_dates": {row.get("trade_date") for row in receipt["result"]["rows"]}}
        seen_ids.add(receipt['id'])
        entries[receipt['id']] = {'path': path.relative_to(directory).as_posix(), 'sha256': digest(raw),
            'receipt_id': receipt['id'], 'api': call['api'], 'rows': receipt['result']['row_count']}
    selected_ids, excluded_ids, visited = set(), set(), set()
    leaves, nodes = [], []

    def fetch(request, dates):
        key = canonical(full_call(request))
        if key not in by_call or key in visited:
            raise ValueError('EXPECTED_PARTITION_MISSING_OR_DUPLICATE')
        visited.add(key)
        receipt = by_call[key]
        allowed = {d.replace('-', '') for d in dates}
        if not receipt['observed_dates'] <= allowed:
            raise ValueError('RESPONSE_OUTSIDE_REQUESTED_TRADING_DAYS')
        return receipt

    for request in plan['requests']:
        if request['api'] == 'suspend_d':
            continue
        day = request['params']['trade_date']
        receipt = fetch(request, [day[:4] + '-' + day[4:6] + '-' + day[6:]])
        if receipt['result']['at_limit']:
            raise ValueError('DENSE_RESPONSE_INCOMPLETE')
        selected_ids.add(receipt['id'])

    def walk(days):
        receipt = fetch(suspension_request(days), days)
        result = receipt['result']
        nodes.append({'dates': days, 'receipt_id': receipt['id'], 'status': receipt['status'],
            'rows': result['row_count'], 'at_limit': result['at_limit']})
        if result['at_limit']:
            excluded_ids.add(receipt['id'])
            if len(days) <= 1:
                raise ValueError('SINGLE_DAY_INCOMPLETE')
            middle = len(days) // 2
            walk(days[:middle])
            walk(days[middle:])
        else:
            selected_ids.add(receipt['id'])
            leaves.append({'dates': days, 'receipt_id': receipt['id'], 'rows': result['row_count']})

    for month in monthly_intervals(plan['dates']):
        walk(month)
    if set(by_call) != visited:
        raise ValueError('UNDECLARED_OR_UNRELATED_PARTITION')
    if refinement_hash is not None:
        progress = json.loads(progress_path.read_bytes())
        if (progress.get('plan_sha256') != refinement_hash or progress.get('complete') is not True
                or progress.get('leaves') != leaves or progress.get('requests') != nodes
                or progress.get('selected_rows') != sum(leaf['rows'] for leaf in leaves)):
            raise ValueError('REFINEMENT_PROGRESS_DISAGREES_WITH_ACTUAL_REQUEST_TREE')
    elif excluded_ids:
        raise ValueError('REFINEMENT_REQUIRED_FOR_CAPPED_PARENT')

    # The original 2012/2013 runs have complete monthly leaves without refinement.
    history = []
    for index_path in sorted((primary / 'attempt-history').glob('*/index.json')):
        index = json.loads(index_path.read_bytes())
        request_key = index_path.parent.name
        current = json.loads((primary / (request_key + '.json')).read_bytes())
        if index.get('request_key') != request_key or index.get('current_receipt_id') != current['id']:
            raise ValueError('ATTEMPT_HISTORY_CURRENT_MISMATCH')
        records = index.get('preserved_attempts', [])
        expected_paths = {p.name for p in index_path.parent.glob('*.json') if p.name != 'index.json'}
        if len(records) != len(expected_paths) or {r['path'] for r in records} != expected_paths:
            raise ValueError('ATTEMPT_HISTORY_INDEX_MISMATCH')
        for entry in records:
            if entry['path'] != entry['receipt_id'] + '.json' or Path(entry['path']).name != entry['path']:
                raise ValueError('ATTEMPT_HISTORY_PATH')
            path = index_path.parent / entry['path']
            raw = path.read_bytes()
            receipt = json.loads(raw)
            receipt_integrity(receipt, primary)
            if (digest(raw) != entry['sha256'] or receipt['id'] != entry['receipt_id']
                    or receipt['call'] != current['call'] or receipt.get('result', {}).get('accepted')
                    or entry['disposition'] != 'superseded_by_explicit_counted_retry_not_used_for_coverage'):
                raise ValueError('ATTEMPT_HISTORY_DISPOSITION_MISMATCH')
            history.append({**entry, 'path': path.relative_to(directory).as_posix(), 'status': receipt['status'],
                'current_receipt_id': current['id'], 'index_sha256': digest(index_path.read_bytes())})
    if any(not (p / 'index.json').is_file() for p in (primary / 'attempt-history').glob('*') if p.is_dir()):
        raise ValueError('ATTEMPT_HISTORY_INDEX_MISSING')
    selected = [e for e in entries.values() if e['receipt_id'] in selected_ids]
    excluded = [e for e in entries.values() if e['receipt_id'] in excluded_ids]
    rows = Counter()
    for entry in selected:
        rows[entry['api']] += entry['rows']
    return {'schema_version': 'historical-market-year-replay-v2', 'at': now(), 'programme_sha256': PROGRAMME,
        'calendar_source': {'path': CALENDAR_SNAPSHOT, 'sha256': CALENDAR_SNAPSHOT_SHA256,
            'scope': 'SSE frozen calendar; not a proof of BSE calendar'},
        'base_plan_sha256': base_hash, 'refinement_plan_sha256': refinement_hash,
        'refinement_mode': 'validated_recursive_tree' if refinement_hash else 'original_complete_months_no_refinement_required',
        'days': len(plan['dates']), 'original_responses': len(seen_ids), 'selected_responses': selected,
        'excluded_capped_parents_preserved': excluded, 'preserved_failed_attempts': history,
        'selected_rows': dict(rows), 'raw_hash_and_redecode_all_pass': True,
        'complete_for_declared_request_partitions': True, 'qualification': 'not_granted', 'ledger': status()}


def _main(market_lock_fd):
    from scripts.historical_contract import require_unsealed_market, market_writer
    require_unsealed_market(ROOT)
    parser = argparse.ArgumentParser()
    parser.add_argument('year', type=int)
    parser.add_argument('--output', default='completion-replay-v2.json')
    args = parser.parse_args()
    if Path(args.output).name != args.output:
        raise ValueError('OUTPUT_MUST_BE_BASENAME')
    result = verify(args.year)
    path = ROOT / 'full-market' / str(args.year) / args.output
    with path.open('xb') as stream:
        stream.write(canonical(result))
    print(json.dumps({'path': str(path), 'sha256': digest(path.read_bytes()), 'original_responses': result['original_responses'],
        'selected_responses': len(result['selected_responses']), 'excluded_capped_parents': len(result['excluded_capped_parents_preserved']),
        'rows': result['selected_rows']}, ensure_ascii=False))


def main():
    import sys
    from scripts.historical_contract import market_writer
    inherited = None
    if '--market-lock-fd' in sys.argv:
        index = sys.argv.index('--market-lock-fd')
        inherited = int(sys.argv[index + 1])
        del sys.argv[index:index + 2]
    with market_writer(ROOT, inherited) as descriptor:
        return _main(descriptor)


if __name__ == '__main__':
    main()
