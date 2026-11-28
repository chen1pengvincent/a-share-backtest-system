"""Independent exported-row rank/group audit; no production statistics imports."""
from collections import Counter, defaultdict
from decimal import Decimal
from itertools import groupby
from pathlib import Path
import argparse
import hashlib
import json
import math


def ranks(values):
    buckets = defaultdict(list)
    for index, value in enumerate(values):
        buckets[value].append(index)
    result = [0.0] * len(values)
    lower = 1
    for value in sorted(buckets):
        indices = buckets[value]
        rank = lower + (len(indices) - 1) / 2
        for index in indices:
            result[index] = rank
        lower += len(indices)
    return result


def correlation(xs, ys):
    ax, ay = sum(xs) / len(xs), sum(ys) / len(ys)
    covariance = sum((x - ax) * (y - ay) for x, y in zip(xs, ys))
    variance = sum((x - ax) ** 2 for x in xs) * sum((y - ay) ** 2 for y in ys)
    return covariance / math.sqrt(variance) if variance else None


def verify(root):
    report = json.loads((root / 'factor-report.json').read_text())
    manifest = json.loads((root / 'run_manifest.json').read_text())
    for filename, record in manifest['files'].items():
        assert hashlib.file_digest((root / filename).open('rb'), 'sha256').hexdigest() == record['sha256'], filename
    diagnostics = {row['date']: row for row in report['diagnostics']['daily']}
    counts, split_counts, missing, checked = Counter(), Counter(), Counter(), []
    ic_difference, group_difference = 0.0, Decimal(0)
    split = report['registration'].get('split') or json.loads((root / 'study.json').read_text()).get('split')
    with (root / 'factor-rows.jsonl').open() as stream:
        for day, iterator in groupby((json.loads(line) for line in stream), key=lambda row: row['date']):
            rows = list(iterator)
            assert day not in checked and len({row['security_id'] for row in rows}) == len(rows)
            checked.append(day)
            values = []
            for row in rows:
                counts['rows'] += 1
                assert row['membership_status'] == 'included', row
                if split:
                    part = ('purged_overlap' if row['date'] <= split['train_end'] and
                            (row['label_end'] is None or row['label_end'] >= split['validation_start']) else
                            'training' if row['date'] <= split['train_end'] else 'validation')
                    split_counts[part] += 1
                if row['factor_status'] == 'known' and row['label_status'] == 'mature':
                    values.append((Decimal(row['factor_value']), row['security_id'], Decimal(row['label_value'])))
                    counts['valid'] += 1
                else:
                    missing[(row['factor_status'], row['factor_reason'], row['label_status'], row['label_reason'])] += 1
            saved = diagnostics[day]
            assert saved['valid_samples'] == len(values), day
            values.sort()
            ic = correlation(ranks([v[0] for v in values]), ranks([v[2] for v in values]))
            assert ic is not None and saved['rank_ic'] is not None
            ic_difference = max(ic_difference, abs(ic - saved['rank_ic']))
            count = len(saved['groups'])
            means = []
            for group in saved['groups']:
                index = group['group'] - 1
                bucket = values[index * len(values) // count:(index + 1) * len(values) // count]
                mean = sum(item[2] for item in bucket) / len(bucket)
                means.append(mean)
                assert group['count'] == len(bucket)
                group_difference = max(group_difference, abs(mean - Decimal(group['mean_label_return'])))
            assert abs(means[-1] - means[0] - Decimal(saved['high_minus_low'])) < Decimal('1e-20')
    assert counts['rows'] == report['row_count'] == report['coverage']['expected']
    assert counts['valid'] == report['diagnostics']['sample_states']['valid']
    assert checked == sorted(diagnostics)
    assert ic_difference < 1e-12 and group_difference < Decimal('1e-20')
    if split:
        assert dict(split_counts) == report['label_split']['row_counts']
    return {'passed': True, 'days': len(checked), 'rows': counts['rows'], 'valid_pairs': counts['valid'],
            'max_rank_ic_difference': ic_difference, 'max_group_mean_difference': str(group_difference),
            'split_counts': dict(split_counts),
            'unavailable_samples': [{'factor_status': key[0], 'factor_reason': key[1],
                'label_status': key[2], 'label_reason': key[3], 'count': value} for key, value in missing.items()],
            'scope': 'All exported rows, daily exact-order ranks, group means, high-minus-low and split denominators; independent of production statistics code.',
            'input_manifest_sha256': hashlib.file_digest((root / 'run_manifest.json').open('rb'), 'sha256').hexdigest()}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('result', type=Path)
    args = parser.parse_args()
    result = verify(args.result)
    (args.result / 'independent-statistics-verification.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps(result, ensure_ascii=False))
