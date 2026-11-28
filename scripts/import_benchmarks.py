#!/usr/bin/env python3
"""Import four separately observed index series and retain their originals."""
from __future__ import annotations

import argparse
from collections import defaultdict
from decimal import Decimal
import gzip
import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lqw.data_integrity import sha256, value_hash

IDENTITIES = {'000300.SH': ('CSI300', 'price_index'),
              'H00300.CSI': ('CSI300', 'total_return'),
              '000985.CSI': ('CSI_ALL', 'price_index'),
              'H00985.CSI': ('CSI_ALL', 'total_return')}


def import_benchmarks(base, archive, report_path, output):
    base, archive, report_path, output = map(Path, (base, archive, report_path, output))
    if output.exists():
        raise FileExistsError(output)
    manifest = json.loads((base / 'manifest.json').read_text())
    meta = json.loads((base / 'meta.json').read_text())
    if meta.get('benchmarks'):
        raise ValueError('基础版本已有基准，需要显式处理版本差异')
    for name, digest in manifest['files_sha256'].items():
        if sha256(base / name) != digest:
            raise ValueError('基础快照校验失败: ' + name)
    report = json.loads(report_path.read_text())
    if report['status'] != 'passed':
        raise ValueError('原始基准审查尚未通过')
    paths = {name: digest for name, digest in report['original_files_sha256'].items()}
    paths.update({row['path']: row['sha256'] for row in report['outputs']})
    originals = {}
    for name, digest in paths.items():
        source = (archive / name).resolve()
        if not source.is_relative_to(archive.resolve()) or sha256(source) != digest:
            raise ValueError('原始文件校验失败: ' + name)
        originals[digest] = source
    raw_rows = {}
    for receipt in report['verified_request_receipts']:
        if receipt['api'] != 'index_daily':
            continue
        if not receipt['eligible_as_complete']:
            raise ValueError('指数响应可能被截断')
        digest = receipt['body_sha256']
        body = json.loads(originals[digest].read_text(), parse_float=Decimal)
        if body['code'] != 0 or body['data'].get('has_more') or body.get('has_more'):
            raise ValueError('指数原始响应失败或未完成')
        fields = body['data']['fields']
        seen = {}
        for values in body['data']['items']:
            row = dict(zip(fields, values))
            day = row['trade_date']
            key = row['ts_code'], day[:4] + '-' + day[4:6] + '-' + day[6:8]
            if key in seen or row['ts_code'] != receipt['params']['ts_code']:
                raise ValueError('指数原始日期重复或身份不符')
            seen[key] = Decimal(str(row['close']))
        if len(seen) != receipt['rows']:
            raise ValueError('指数行数不符')
        raw_rows[digest] = seen
    aligned = next(originals[r['sha256']] for r in report['outputs'] if r['path'].endswith('.jsonl.gz'))
    calendar_path = next(originals[r['sha256']] for r in report['outputs'] if r['path'].endswith('required-calendar.json'))
    required = json.loads(calendar_path.read_text())
    groups, refs, seen = defaultdict(list), defaultdict(set), set()
    with gzip.open(aligned, 'rt') as stream:
        for line in stream:
            row = json.loads(line)
            code, day = row['ts_code'], row['date']
            key = code, day
            if key in seen or code not in IDENTITIES or (row['family'], row['kind']) != IDENTITIES[code]:
                raise ValueError('基准身份、口径或日期重复')
            seen.add(key)
            value = Decimal(row['close'])
            if not value.is_finite() or value <= 0 or not row['original_versions']:
                raise ValueError('基准价格或来源无效')
            for original in row['original_versions']:
                digest = original['body_sha256']
                if raw_rows[digest].get(key) != value or Decimal(original['close']) != value:
                    raise ValueError('基准整理值与原始值冲突')
                refs[code].add(digest)
            groups[code].append({'date': day, 'close': str(value)})
    if set(groups) != set(IDENTITIES):
        raise ValueError('需要四条独立基准序列')
    benchmarks = defaultdict(list)
    for code, rows in groups.items():
        rows.sort(key=lambda r: r['date'])
        if [r['date'] for r in rows] != required:
            raise ValueError('基准缺少原审查声明的日期')
        family, kind = IDENTITIES[code]
        benchmarks[family].append({'kind': kind, 'ts_code': code,
            'version': 'original-' + value_hash(rows), 'source_refs': sorted(refs[code]), 'rows': rows})
    shutil.copytree(base, output)
    source_dir = output / 'benchmark-originals'
    source_dir.mkdir()
    for digest, source in originals.items():
        shutil.copy2(source, source_dir / (digest + source.suffix))
    shutil.copy2(report_path, source_dir / 'audit-report.json')
    meta['benchmarks'] = dict(benchmarks)
    meta['dataset_identity'] += ':benchmarks:' + value_hash(benchmarks)[:16]
    (output / 'meta.json').write_text(json.dumps(meta, ensure_ascii=False, indent=2) + '\n')
    manifest['benchmark_import'] = {'base_manifest_sha256': sha256(base / 'manifest.json'),
        'report_sha256': sha256(report_path), 'script_sha256': sha256(__file__),
        'series': sorted(groups), 'start': required[0], 'end': required[-1],
        'aligned_values': len(seen), 'scope': 'latest observed index series, reporting only'}
    for path in [output / 'meta.json', *source_dir.iterdir()]:
        manifest['files_sha256'][str(path.relative_to(output))] = sha256(path)
    (output / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')
    return manifest['benchmark_import']


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('base', 'archive', 'report', 'out'):
        parser.add_argument('--' + name, type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(import_benchmarks(args.base, args.archive, args.report, args.out), ensure_ascii=False))
