"""Continue declared historical years serially; preserve every failed attempt."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

from lqw.data import canonical
from lqw.multiyear_provider import PROGRAMME, atomic, digest, now, status
from scripts.historical_contract import require_unsealed_market, market_writer

ROOT = Path(__file__).resolve().parents[1] / 'evidence/multiyear-research-20261011'
REPORT_NAME = 'completion-request-contract-v2.json'


def check_previous(old, actual):
    if 'replayed_original_partitions' in old:
        expected = [{'api': r['api'], 'id': r['receipt_id'], 'rows': r['rows']} for r in actual['selected_responses']]
        okay = (old.get('previous_plan_sha256') == actual['base_plan_sha256']
            and old.get('received_rows') == actual['selected_rows']
            and sorted(old['replayed_original_partitions'], key=lambda r: r['id']) == sorted(expected, key=lambda r: r['id'])
            and old.get('wire_equal') is True)
    elif 'wire_hash_and_redecode_all_pass' in old:
        okay = (old.get('programme_sha256') == PROGRAMME and old.get('plan_sha256') == actual['base_plan_sha256']
            and old.get('days') == actual['days'] and old.get('requests') == actual['original_responses']
            and old.get('rows') == actual['selected_rows'] and old.get('wire_hash_and_redecode_all_pass') is True)
    else:
        keys = ('base_plan_sha256', 'refinement_plan_sha256', 'days', 'original_responses',
                'selected_responses', 'excluded_capped_parents_preserved', 'selected_rows')
        if old.get('schema_version') == 'historical-market-year-replay-v2':
            keys += ('calendar_source', 'preserved_failed_attempts', 'refinement_mode')
        okay = all(old.get(key) == actual[key] for key in keys)
    if not okay:
        raise ValueError('COMPLETED_YEAR_CHANGED')


def _main(market_lock_fd):
    parser = argparse.ArgumentParser()
    parser.add_argument('first_year', type=int)
    parser.add_argument('last_year', type=int)
    parser.add_argument('--stop-at', required=True, type=int)
    args = parser.parse_args()
    require_unsealed_market(ROOT)
    if not 2012 <= args.first_year <= args.last_year <= 2026 or not 1 <= args.stop_at <= 30000:
        raise ValueError('OUTSIDE_DECLARED_PROGRAMME')
    base = Path(__file__).resolve().parents[1]
    directory = ROOT / 'full-market'
    plan = {'programme_sha256': PROGRAMME, 'first_year': args.first_year,
        'last_year': args.last_year, 'global_tushare_attempt_checkpoint': args.stop_at,
        'selection': 'original_declared_all_historical_identity_scope_no_survivor_filter',
        'execution': 'one_request_at_a_time_existing_cache_and_persistent_global_ledger',
        'failure': 'stop_affected_sequence_without_overwriting_original_attempts',
        'qualification': 'not_granted'}
    plan_hash = digest(canonical(plan))
    plan_file = directory / ('continuation-plan-' + plan_hash + '.json')
    if not plan_file.exists():
        atomic(plan_file, canonical(plan))
    elif plan_file.read_bytes() != canonical(plan):
        raise ValueError('CONTINUATION_PLAN_CHANGED')
    run = {'plan_sha256': plan_hash, 'started_at': now(), 'before': status(), 'years': [], 'complete': False}

    def execute(module, year, extra):
        command = [sys.executable, '-m', module, str(year), *extra, '--market-lock-fd', str(market_lock_fd)]
        subprocess.run(command, cwd=base, check=True, pass_fds=(market_lock_fd,))

    try:
        for year in range(args.first_year, args.last_year + 1):
            folder = directory / str(year)
            completed = folder / REPORT_NAME
            legacy = folder / 'completion-replay-v1.json'
            if completed.exists() or legacy.exists():
                # Revalidate the bytes and disjoint selection; do not replace a report.
                from scripts.verify_historical_year import verify
                actual = verify(year)
                previous = completed if completed.exists() else legacy
                check_previous(json.loads(previous.read_bytes()), actual)
                if not completed.exists():
                    actual['previous_report_preserved'] = {'path': previous.name, 'sha256': digest(previous.read_bytes())}
                    with completed.open('xb') as handle:
                        handle.write(canonical(actual))
            else:
                execute('scripts.collect_historical_year', year, ['--stop-at', str(args.stop_at)])
                progress = json.loads((folder / 'progress.json').read_bytes())
                base_plan = json.loads((folder / 'plan.json').read_bytes())
                dense_count = sum(r['api'] != 'suspend_d' for r in base_plan['requests'])
                if (progress['completed_requests'] < dense_count or
                        (not progress['complete'] and progress.get('pause_reason') != 'partition_unaccepted_or_at_limit')):
                    raise ValueError('YEAR_DENSE_PARTITIONS_INCOMPLETE')
                if not progress['complete'] and not (progress['receipts'][-1]['request']['api'] == 'suspend_d'
                        and progress['receipts'][-1]['at_limit']):
                    raise ValueError('YEAR_UNACCEPTED_RESPONSE')
                execute('scripts.collect_historical_suspensions', year, ['--stop-at', str(args.stop_at)])
                execute('scripts.verify_historical_year', year, ['--output', REPORT_NAME])
            run['years'].append({'year': year, 'completion_report': str(completed.relative_to(ROOT)),
                                 'sha256': digest(completed.read_bytes())})
            atomic(directory / ('continuation-progress-' + plan_hash + '.json'), canonical(run))
        run['complete'] = True
    except BaseException as error:
        run['failure'] = str(error) if type(error) is ValueError else type(error).__name__
        raise
    finally:
        run.update(finished_at=now(), after=status())
        raw = canonical(run)
        atomic(directory / ('continuation-attempt-' + digest(raw) + '.json'), raw)
        atomic(directory / ('continuation-progress-' + plan_hash + '.json'), raw)
    print(json.dumps(run, ensure_ascii=False), flush=True)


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
