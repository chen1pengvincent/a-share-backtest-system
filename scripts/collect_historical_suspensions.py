"""Refine capped historical suspension intervals without replacing raw parents.

The frozen policy splits trading-day intervals in half until every selected
leaf is below the provider limit. Empty leaves remain unknown-state evidence.
"""
import argparse
import json
from pathlib import Path

from lqw.data import canonical
from lqw.multiyear_provider import PROGRAMME, atomic, digest, now, request_tushare, status
from lqw.security import Keychain
from scripts.sample_real_boundaries import ReadOnlyCredentialReference
from scripts.historical_contract import annual_plan, monthly_intervals, refinement_plan, suspension_request
from scripts.historical_contract import require_unsealed_market, market_writer

ROOT = Path(__file__).resolve().parents[1] / 'evidence/multiyear-research-20261011'


def refine(days, fetch, observe):
    receipt = fetch(days)
    result = receipt.get('result', {})
    observe(days, receipt)
    if not result.get('accepted'):
        raise ValueError('SUSPENSION_PARTITION_UNACCEPTED')
    expected = {day.replace('-', '') for day in days}
    if any(row.get('trade_date') not in expected for row in result['rows']):
        raise ValueError('SUSPENSION_ROWS_OUTSIDE_DECLARED_DATES')
    if result['at_limit']:
        if len(days) <= 1:
            raise ValueError('SINGLE_DAY_AT_LIMIT_REQUIRES_IDENTITY_PARTITION')
        middle = len(days) // 2
        return refine(days[:middle], fetch, observe) + refine(days[middle:], fetch, observe)
    return [{'dates': days, 'receipt_id': receipt['id'], 'rows': result['row_count']}]


def _main(market_lock_fd):
    parser = argparse.ArgumentParser()
    parser.add_argument('year', type=int)
    parser.add_argument('--stop-at', type=int, required=True)
    args = parser.parse_args()
    require_unsealed_market(ROOT)
    if not 2012 <= args.year <= 2026 or not 1 <= args.stop_at <= 30000:
        raise ValueError('OUTSIDE_PROGRAMME')
    directory = ROOT / 'full-market' / str(args.year)
    base_file = directory / 'plan.json'
    base = annual_plan(ROOT, args.year)
    if base_file.read_bytes() != canonical(base):
        raise ValueError('BASE_PLAN_CHANGED')
    days = base['dates']
    months = monthly_intervals(days)
    plan = refinement_plan(args.year, digest(base_file.read_bytes()), days)
    path = directory / 'suspension-refinement-plan-v1.json'
    if path.exists() and path.read_bytes() != canonical(plan):
        raise ValueError('REFINEMENT_PLAN_CHANGED')
    if not path.exists():
        atomic(path, canonical(plan))
    report = {'started_at': now(), 'plan_sha256': digest(canonical(plan)),
              'before': status(), 'requests': [], 'leaves': [], 'complete': False,
              'qualification': 'not_granted'}
    def fetch(interval):
        return request_tushare(token, suspension_request(interval), directory / 'primary',
                               attempt_checkpoint=args.stop_at)

    def observe(interval, receipt):
        result = receipt.get('result', {})
        entry = {'dates': interval, 'receipt_id': receipt['id'],
                 'status': receipt['status'], 'rows': result.get('row_count'),
                 'at_limit': result.get('at_limit')}
        report['requests'].append(entry)
        atomic(directory / 'suspension-refinement-progress.json', canonical(report))
        print(json.dumps({k: v for k, v in entry.items() if k != 'dates'}), flush=True)

    try:
        token = lambda: Keychain(ReadOnlyCredentialReference()).get()
        for month in months:
            report['leaves'].extend(refine(month, fetch, observe))
        covered = [day for leaf in report['leaves'] for day in leaf['dates']]
        if covered != days or len(covered) != len(set(covered)):
            raise ValueError('REFINED_CALENDAR_COVERAGE_MISMATCH')
        report['complete'] = True
        report['selected_rows'] = sum(leaf['rows'] for leaf in report['leaves'])
    except BaseException as exc:
        report['failure'] = str(exc) if type(exc) is ValueError else type(exc).__name__
        raise
    finally:
        report.update(finished_at=now(), after=status())
        raw = canonical(report)
        atomic(directory / ('suspension-refinement-attempt-' + digest(raw) + '.json'), raw)
        atomic(directory / 'suspension-refinement-progress.json', raw)
    print(json.dumps({k: v for k, v in report.items() if k not in {'requests', 'leaves'}}, ensure_ascii=False), flush=True)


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
