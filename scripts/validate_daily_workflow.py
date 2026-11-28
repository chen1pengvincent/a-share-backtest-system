"""Reproducible real-data integration matrix; does not download or change inputs."""
import argparse
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lqw.daily_comparison import compare


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--data', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    codes = args.out / 'codes.txt'
    codes.write_text('601229.SH\n603218.SH\n603717.SH\n002895.SZ\n')
    ma = json.loads((ROOT / 'audit/examples/price_above_ma.json').read_text())
    cases = {'ma': ma, 'ma_repeat': deepcopy(ma),
             'momentum': json.loads((ROOT / 'audit/examples/momentum.json').read_text()),
             'python': json.loads((ROOT / 'audit/examples/python_momentum.json').read_text()),
             'bbi': json.loads((ROOT / 'audit/rebuild/strategy.json').read_text())}
    for use in ('display', 'rank', 'filter', 'position', 'exit'):
        spec = deepcopy(ma)
        spec['name'] += ' · ' + use
        layer = {'factor': {'kind': 'momentum', 'window': 5, 'price_basis': 'raw'}, 'uses': [use]}
        if use == 'rank':
            layer['direction'] = 'ascending'
        if use == 'filter':
            layer['filter'] = {'operator': '>', 'threshold': '.03'}
        if use == 'position':
            layer['position'] = {'intercept': '.1', 'slope': '.5', 'min': '.05', 'max': '.3', 'rebalance_existing': True}
        if use == 'exit':
            layer['exit'] = {'operator': '<', 'threshold': '0', 'fraction': '.5'}
        spec['factor_layers'] = [layer]
        cases[use] = spec
    combined = deepcopy(ma)
    combined['name'] += ' · 筛选和仓位组合'
    layer = deepcopy(cases['filter']['factor_layers'][0])
    layer['uses'] = ['filter', 'position']
    layer['position'] = deepcopy(cases['position']['factor_layers'][0]['position'])
    combined['factor_layers'] = [layer]
    cases['combined'] = combined
    results = {}
    for name, spec in cases.items():
        strategy = args.out / (name + '.json')
        strategy.write_text(json.dumps(spec, ensure_ascii=False, indent=2))
        result = args.out / name
        command = [sys.executable, str(ROOT / 'scripts/run_verified_backtest.py'), '--data', str(args.data),
                   '--strategy', str(strategy), '--codes-file', str(codes), '--start', '2018-05-02',
                   '--end', '2018-09-28', '--tag', 'run', '--out', str(result),
                   '--fill-model', 'capped', '--participation', '.05', '--dividend-tax', 'none']
        started = time.monotonic()
        with (args.out / (name + '.log')).open('w') as log:
            completed = subprocess.run(command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
        outcome = {'returncode': completed.returncode, 'seconds': round(time.monotonic() - started, 2)}
        if completed.returncode == 0:
            report = json.loads((result / 'report-run.json').read_text())
            checks = json.loads((result / 'verification.json').read_text())
            outcome.update(fills=report['summary']['fills'], sessions=report['summary']['sessions'],
                           independently_verified=checks['passed'], checks=len(checks['checks']))
        results[name] = outcome
        print(name, json.dumps(outcome), flush=True)
        (args.out / 'matrix.json').write_text(json.dumps(results, ensure_ascii=False, indent=2))
    if any(value['returncode'] != 0 for value in results.values()):
        raise SystemExit(1)
    comparisons = {name: compare(args.out / 'ma', args.out / name) for name in cases if name != 'ma'}
    def economic_fills(name):
        return [(row['date'], row['security_id'], row['side'], row['quantity'], row['fill_price'], row['fees'])
                for line in (args.out / name / 'trades-run.jsonl').read_text().splitlines() if (row := json.loads(line))]
    checks = {'repeat_same_fills': economic_fills('ma') == economic_fills('ma_repeat'),
              'display_same_fills': economic_fills('ma') == economic_fills('display')}
    for use in ('filter', 'position', 'exit', 'combined'):
        checks[use + '_changes_trades'] = economic_fills('ma') != economic_fills(use)
    # Sorting may legitimately leave fills unchanged when capacity is sufficient.
    rank_rows = [json.loads(line)['evaluation'] for line in (args.out / 'rank/decisions-run.jsonl').read_text().splitlines()]
    checks['rank_changes_order'] = any(row['base_order'] != row['layer_results'][0]['order_after'] for row in rank_rows)
    (args.out / 'comparisons.json').write_text(json.dumps(comparisons, ensure_ascii=False, indent=2))
    (args.out / 'behavior-checks.json').write_text(json.dumps(checks, ensure_ascii=False, indent=2))
    print(json.dumps(checks), flush=True)
    if not all(checks.values()):
        raise SystemExit(2)


if __name__ == '__main__':
    main()
