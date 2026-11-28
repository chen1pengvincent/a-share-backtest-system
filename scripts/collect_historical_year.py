"""Freeze one historical market-year in resumable partitions; never qualify it."""
import argparse
import json
from pathlib import Path
from lqw.data import canonical
from lqw.multiyear_provider import request_tushare, status, atomic, digest, now
from lqw.akshare_provider import ProviderError
from lqw.security import Keychain
from scripts.sample_real_boundaries import ReadOnlyCredentialReference
from scripts.historical_contract import annual_plan, require_unsealed_market, market_writer

ROOT = Path(__file__).resolve().parents[1] / 'evidence/multiyear-research-20261011'


def _main(market_lock_fd):
    parser = argparse.ArgumentParser()
    parser.add_argument('year', type=int)
    parser.add_argument('--stop-at', type=int, required=True)
    args = parser.parse_args()
    require_unsealed_market(ROOT)
    if not 1 <= args.stop_at <= 30000:
        raise ValueError('OUTSIDE_PROGRAMME')
    plan = annual_plan(ROOT, args.year)
    requests = plan['requests']
    root = ROOT / 'full-market' / str(args.year)
    root.mkdir(parents=True, exist_ok=True)
    file = root / 'plan.json'
    if file.exists() and file.read_bytes() != canonical(plan):
        raise ValueError('PLAN_CHANGED')
    if not file.exists():
        atomic(file, canonical(plan))
    progress = {'plan_sha256': digest(canonical(plan)), 'started_at': now(), 'before': status(),
        'rows_by_api': {}, 'completed_requests': 0, 'receipts': [], 'qualification': 'not_granted', 'complete': False}
    try:
        token = lambda: Keychain(ReadOnlyCredentialReference()).get()
        for index, request in enumerate(requests):
            receipt = request_tushare(token, request, root / 'primary', attempt_checkpoint=args.stop_at)
            result = receipt.get('result', {})
            entry = {'index': index, 'id': receipt['id'], 'request': request, 'status': receipt['status'],
                'rows': result.get('row_count'), 'at_limit': result.get('at_limit')}
            progress['receipts'].append(entry)
            if not result.get('accepted') or result.get('at_limit'):
                progress['pause_reason'] = 'partition_unaccepted_or_at_limit'
                print(json.dumps(entry), flush=True)
                break
            progress['completed_requests'] += 1
            progress['rows_by_api'][request['api']] = progress['rows_by_api'].get(request['api'], 0) + result['row_count']
            atomic(root / 'progress.json', canonical(progress))
            if (index + 1) % 25 == 0:
                print(json.dumps({'completed': index + 1, 'total': len(requests), 'rows': progress['rows_by_api']}), flush=True)
        progress['complete'] = progress['completed_requests'] == len(requests)
    except BaseException as exc:
        progress['failure'] = str(exc) if isinstance(exc, (ValueError, ProviderError)) else type(exc).__name__
        if isinstance(exc, ProviderError) and str(exc) == 'DECLARED_REQUEST_CHECKPOINT':
            progress['pause_reason'] = 'declared_checkpoint'
        else:
            raise
    finally:
        progress.update(finished_at=now(), after=status())
        raw = canonical(progress)
        atomic(root / ('attempt-' + digest(raw) + '.json'), raw)
        atomic(root / 'progress.json', raw)
    print(json.dumps({k: v for k, v in progress.items() if k != 'receipts'}, ensure_ascii=False), flush=True)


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
