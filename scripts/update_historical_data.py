"""Resume a registered acquisition plan without changing old observations."""
import argparse
import json
from pathlib import Path
from lqw.historical_update import checked_plan, run_plan
from lqw.security import Keychain
from scripts.sample_real_boundaries import ReadOnlyCredentialReference


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--stop-at', type=int, required=True, help='Absolute Tushare total checkpoint; never an additional allowance')
    parser.add_argument('--execute', action='store_true')
    args = parser.parse_args()
    plan = json.loads(args.plan.read_bytes())
    identity = checked_plan(plan)
    if not 1 <= args.stop_at <= 30000:
        parser.error('stop-at must be within the existing absolute cap')
    if not args.execute:
        print(json.dumps({'plan_id': identity, 'requests': len(plan['requests']), 'network_requests': 0}))
        return
    result = run_plan(plan, args.output, stop_at=args.stop_at,
        token=lambda: Keychain(ReadOnlyCredentialReference()).get(),
        cancelled=lambda: (args.output / 'CANCEL').exists(),
        progress=lambda value:print(json.dumps(value),flush=True) if value['completed']%25==0 else None)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
