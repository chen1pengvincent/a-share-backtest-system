"""Standalone, cancellable factor research on the frozen compact panel."""
import argparse
import csv
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'audit/rebuild'))
import indicators
from factor_dataset import CompactFactorDataset
from lqw.daily_verification import file_hash
from lqw.store import Store
from lqw.v04_research import factor_study
from lqw.v04_streaming import iter_detail_rows
from lqw.daily_checkpoint import atomic_json


def main(argv=None):
    parser = argparse.ArgumentParser()
    for name in ('data', 'factor', 'study', 'out'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--codes-file', type=Path)
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    if not args.resume and any(args.out.iterdir()):
        raise ValueError('请使用新的空结果目录，以保留既有研究记录')
    if args.resume and (args.out / 'run_manifest.json').exists():
        raise ValueError('本项研究已经完成，请创建新的运行。')
    factor, study = json.loads(args.factor.read_text()), json.loads(args.study.read_text())
    names = ('meta.json', 'bars.npz', 'day_index.npz', 'corporate.json')
    inputs = {name: file_hash(args.data / name) for name in names}
    sources = {str(path.relative_to(ROOT)): file_hash(path)
               for path in [*sorted((ROOT / 'lqw').glob('*.py')), ROOT / 'audit/rebuild/factor_dataset.py',
                            ROOT / 'audit/rebuild/strategy_adapter.py', ROOT / 'audit/rebuild/indicators.py', Path(__file__).resolve()]}
    panel = indicators.load(args.data)
    codes = args.codes_file.read_text().split() if args.codes_file else None
    if codes is not None and (not codes or set(codes) - {row['code'] for row in panel.securities}):
        raise ValueError('股票代码为空或不在冻结数据内')
    if codes is not None and study['scope'] == 'declared_full_shsz':
        raise ValueError('指定股票池不能标为沪深全市场')
    for key in ('start_date', 'end_date'):
        if study[key] not in panel.calendar:
            raise ValueError('研究起止日期须为数据内的交易日')
    binding = {'inputs': inputs, 'sources': sources, 'factor': factor, 'study': study,
               'codes': sorted(codes) if codes is not None else None}
    saved_inputs = args.out / 'resume-inputs.json'
    if args.resume:
        if json.loads(saved_inputs.read_text()) != binding:
            raise ValueError('本次数据、源码或因子研究设置已改变，请创建新的运行。')
    else:
        atomic_json(saved_inputs, binding)
    dataset = CompactFactorDataset(panel, codes)
    store = Store(args.out / 'research-workspace')
    def progress(value):
        target = args.out / 'progress.json'
        temporary = target.with_suffix('.tmp')
        temporary.write_text(json.dumps({'fraction': value}))
        temporary.replace(target)
    result = factor_study(dataset, factor, study, detail_store=store, progress=progress)
    with (args.out / 'factor-rows.jsonl').open('w') as raw, (args.out / 'factor-rows.csv').open('w', newline='', encoding='utf-8-sig') as csvfile:
        writer = None
        for row in iter_detail_rows(store, result, 'rows'):
            raw.write(json.dumps(row, ensure_ascii=False) + '\n')
            if writer is None:
                writer = csv.DictWriter(csvfile, fieldnames=list(row))
                writer.writeheader()
            writer.writerow(row)
    # The full rows travel with the report; SQLite checkpoints stay local.
    result['details_export'] = 'factor-rows.jsonl'
    for name, value in [('factor-report.json', result), ('factor.json', factor), ('study.json', study)]:
        (args.out / name).write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n')
    if inputs != {name: file_hash(args.data / name) for name in names} or any(file_hash(ROOT / name) != sha for name, sha in sources.items()):
        raise ValueError('运行期间输入或源码已改变，请按新版本重跑')
    outputs = ['factor-report.json', 'factor-rows.jsonl', 'factor-rows.csv', 'factor.json', 'study.json']
    manifest = {'schema_version': 'compact-factor-study-v1', 'input_sha256': inputs, 'code_sha256': sources,
                'files': {name: {'path': name, 'sha256': file_hash(args.out / name)} for name in outputs}}
    (args.out / 'run_manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({'status': result['status'], 'rows': result['row_count'], 'coverage': result['coverage']['counts']}, ensure_ascii=False))


if __name__ == '__main__':
    main()
