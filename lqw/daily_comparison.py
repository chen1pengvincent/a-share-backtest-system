"""Explain which inputs differ before comparing two saved research runs."""
import json
from pathlib import Path
from itertools import zip_longest


def compare(left, right):
    def load(root, stem):
        return json.loads((Path(root) / f'{stem}-run.json').read_text())
    a, b = load(left, 'report'), load(right, 'report')
    configs = [load(root, 'execution-config') for root in (left, right)]
    windows = [config.pop('retrospective_window', None) for config in configs]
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
            'macro_window_changed': windows[0] != windows[1], 'first_decision_difference': first_decision(left, right),
            'first_trade_difference': None if fills[0] == fills[1] else {'index': first,
                'left': fills[0][first] if first < len(fills[0]) else None,
                'right': fills[1][first] if first < len(fills[1]) else None},
            'interpretation': '对照条件一致，可追查策略变化造成的差异。' if not different else
                '这些记录同时改变了' + '、'.join(different) + '，收益差不能全部归因于某个因子。'}

def first_decision(left, right):
    paths = [Path(root) / 'decisions-run.jsonl' for root in (left, right)]
    if not all(p.is_file() for p in paths):
        return None
    def view(row):
        candidates = row.get('candidates', [])
        return [(r.get('security_id'), r.get('target_weight')) for r in candidates]
    with paths[0].open() as a, paths[1].open() as b:
        for raw_a, raw_b in zip_longest(a, b):
            da, db = [json.loads(line) if line else {} for line in (raw_a, raw_b)]
            ca, cb = view(da), view(db)
            if ca != cb or da.get('date') != db.get('date'):
                index = next((i for i, (va, vb) in enumerate(zip_longest(ca, cb)) if va != vb), 0)
                return {'left_date': da.get('date'), 'right_date': db.get('date'), 'rank': index + 1,
                        'left': ca[index] if index < len(ca) else None,
                        'right': cb[index] if index < len(cb) else None}
    return None
