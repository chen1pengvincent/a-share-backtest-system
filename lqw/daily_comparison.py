"""Explain which inputs differ before comparing two saved research runs."""
import json
from pathlib import Path


def compare(left, right):
    def load(root, stem):
        return json.loads((Path(root) / f'{stem}-run.json').read_text())
    a, b = load(left, 'report'), load(right, 'report')
    configs = [load(root, 'execution-config') for root in (left, right)]
    strategies = [load(root, 'resolved-strategy') for root in (left, right)]
    manifests = [json.loads((Path(root) / 'run_manifest.json').read_text()) for root in (left, right)]
    different = []
    for label, x, y in [('数据版本', manifests[0]['data_sha256'], manifests[1]['data_sha256']),
                        ('源码版本', manifests[0]['code_sha256'], manifests[1]['code_sha256']),
                        ('研究日期', manifests[0]['calendar'], manifests[1]['calendar']),
                        ('初始资金', manifests[0]['initial_cash'], manifests[1]['initial_cash']),
                        ('股票池', strategies[0]['universe'], strategies[1]['universe']),
                        ('执行与成本', configs[0], configs[1])]:
        if x != y:
            different.append(label)
    changes = [key for key in sorted(set(strategies[0]) | set(strategies[1]))
               if key not in {'name', 'version', 'purpose', 'family_id'} and strategies[0].get(key) != strategies[1].get(key)]
    metrics = {}
    for key in ('total_return', 'max_drawdown', 'sharpe', 'win_rate', 'closed_positions', 'total_transaction_fees'):
        x, y = a['metrics'].get(key), b['metrics'].get(key)
        metrics[key] = {'left': x, 'right': y, 'right_minus_left': float(y) - float(x) if x is not None and y is not None else None}
    def rows(root, stem):
        return [json.loads(line) for line in (Path(root) / f'{stem}-run.jsonl').read_text().splitlines()]
    fills = [[(x['date'], x['security_id'], x['side'], x['quantity'], x['fill_price']) for x in rows(root, 'trades')]
             for root in (left, right)]
    first = next((i for i, pair in enumerate(zip(*fills)) if pair[0] != pair[1]), min(map(len, fills)))
    return {'schema': 'daily-comparison-v1', 'same_control_conditions': not different,
            'control_differences': different, 'strategy_changes': changes, 'metrics': metrics,
            'first_trade_difference': None if fills[0] == fills[1] else {'index': first,
                'left': fills[0][first] if first < len(fills[0]) else None,
                'right': fills[1][first] if first < len(fills[1]) else None},
            'interpretation': '对照条件一致，可追查策略变化造成的差异。' if not different else
                '这些记录同时改变了' + '、'.join(different) + '，收益差不能全部归因于某个因子。'}
