"""Add reproducible financial PB to a new dataset, preserving vendor pb_ratio.

Usage: --base DATA --archive RAW --financial-archive RAW_VERSIONS --out NEW_DATA
Missing components remain unavailable. Reviewed issuer supplements can supply
exact report versions; neither source implies complete historical PIT coverage.
"""
import argparse
from collections import defaultdict, Counter
import gzip
from itertools import chain
import json
from pathlib import Path
import shutil
import sys
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from enrich_research_dataset import Archive, request_id
from lqw.data_integrity import sha256, value_hash
from lqw.financial_valuation import EQUITY_DETAILS, equity_timeline
from lqw.issuer_equity import read_supplement, source_file


def build(base, archives, out, blank_other_equity='unavailable', *, equity_supplements=()):
    if blank_other_equity != 'unavailable':
        raise ValueError('其他权益工具缺失须保留为空，不能假定为零')
    if out.exists():
        raise FileExistsError(out)
    manifest = json.loads((base / 'manifest.json').read_text())
    for name, expected in manifest['files_sha256'].items():
        if sha256(base / name) != expected:
            raise ValueError('数据原件校验失败: ' + name)
    meta = json.loads((base / 'meta.json').read_text())
    collected = [Archive(p) for p in archives]
    rows_by_code = defaultdict(list)
    fields = ('ts_code', 'ann_date', 'f_ann_date', 'end_date', 'report_type', 'update_flag',
              'total_hldr_eqy_exc_min_int', 'oth_eqt_tools', *EQUITY_DETAILS)
    for request, rows, digest in chain.from_iterable(a.observations('balancesheet_vip') for a in collected):
        for row in rows:
            if row['end_date'] != request['params']['period']:
                raise ValueError('财报返回期末与请求不符')
            rows_by_code[row['ts_code']].append({**{k: row[k] for k in fields if k in row}, 'source_sha256': digest})
    inherited = meta.get('financial_valuation', {}).get('issuer_equity_supplements', [])
    supplemental_paths = [source_file(base, item['facts']) for item in inherited]
    supplemental_paths.extend(Path(p) for p in equity_supplements)
    if (meta.get('financial_valuation', {}).get('issuer_supplement')
            and not supplemental_paths):
        raise ValueError('旧数据含发行人核定补充；请用 --equity-supplement 指定原核定记录，避免重建时丢失')
    supplements, seen = [], set()
    for path in supplemental_paths:
        digest = sha256(path)
        if digest in seen:
            continue
        seen.add(digest)
        rows, details, used = read_supplement(path, rows_by_code)
        supplements.append((Path(path), details, used))
        for row in rows:
            rows_by_code[row['ts_code']].append(row)
    with np.load(base / 'bars.npz') as source:
        arrays = {k: source[k] for k in source.files}
    n = len(arrays['sid'])
    for k in ('pb_financial', 'parent_equity', 'other_equity_instruments'):
        arrays[k] = np.full(n, np.nan, dtype=np.float64)
    for k in ('financial_pb_observed', 'other_equity_blank_assumed_zero'):
        arrays[k] = np.zeros(n, dtype=np.int8)
    for k in ('equity_report_period', 'equity_published_date'):
        arrays[k] = np.zeros(n, dtype=np.int32)
    calendar = np.array([int(d.replace('-', '')) for d in meta['calendar']])
    order = np.lexsort((arrays['date'], arrays['sid']))
    counts = np.bincount(arrays['sid'], minlength=len(meta['securities']))
    starts = np.r_[0, np.cumsum(counts)]
    code_counts = Counter(v['code'] for v in meta['securities'])
    timelines, diagnostics = {}, {}
    for sid, security in enumerate(meta['securities']):
        code = security['code']
        if code_counts[code] != 1:
            continue
        timeline, detail = equity_timeline(rows_by_code.get(code, []), blank_other_equity=blank_other_equity)
        timelines[code], diagnostics[code] = timeline, detail
        indices = order[starts[sid]:starts[sid + 1]]
        days = calendar[arrays['date'][indices]]
        for i, item in enumerate(timeline):
            until = int(timeline[i + 1]['effective_date']) if i + 1 < len(timeline) else 99999999
            selected = indices[(days > int(item['effective_date'])) & (days <= until)]
            arrays['financial_pb_observed'][selected] = int(item['observed'])
            # Keep the legacy column for reading old results; new rows never assume zero.
            arrays['equity_report_period'][selected] = int(item['report_period'])
            arrays['equity_published_date'][selected] = int(item['published_date'])
            for field in ('parent_equity', 'other_equity_instruments'):
                arrays[field][selected] = np.nan if item[field] is None else float(item[field])
    denominator = arrays['parent_equity'] - arrays['other_equity_instruments']
    valid = (np.isfinite(denominator) & (denominator > 0) & (arrays['parent_equity'] > 0)
             & np.isfinite(arrays['total_mv']) & (arrays['total_mv'] > 0))
    arrays['pb_financial'][valid] = arrays['total_mv'][valid] / denominator[valid]
    arrays['financial_pb_observed'] &= arrays['daily_basic_observed']
    traded = (arrays['suspended'] != 1) & (calendar[arrays['date']] >= 20120104)
    report = dict(base_manifest_sha256=sha256(base / 'manifest.json'), script_sha256=sha256(__file__),
        module_sha256=sha256(ROOT / 'lqw/financial_valuation.py'),
        formula='total_mv_yuan / (published_consolidated_parent_equity - other_equity_instruments)',
        original_field='pb_ratio retained unchanged', derived_field='pb_financial',
        blank_other_equity=blank_other_equity, per_row_blank_flag='other_equity_blank_assumed_zero',
        financial_date_policy='strictly after max(ann_date,f_ann_date); latest period then revision; prefer updated version on same date; ties with conflicting values unavailable',
        scope='latest-series reconstruction with any exact-version issuer supplements; no claim of complete historical versions or unreported intraquarter capital adjustments',
        issuer_equity_supplements=[dict(details,
            facts='issuer-equity-originals/' + details['facts_sha256'] + '/' + path.name)
            for path, details, _ in supplements],
        coverage=dict(rows=n, derived_finite=int(np.isfinite(arrays['pb_financial']).sum()),
            missing_or_conflicting_traded=int((~np.isfinite(arrays['pb_financial']) & traded).sum()),
            blank_other_assumed_zero=int(arrays['other_equity_blank_assumed_zero'].sum())), diagnostics=diagnostics)
    shutil.copytree(base, out)
    added = []
    for path, details, used in supplements:
        destination = out / 'issuer-equity-originals' / details['facts_sha256']
        for relative in used:
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source_file(path.parent, relative), target)
            added.append(str(target.relative_to(out)))
    for i, archive in enumerate(collected):
        destination = out / 'valuation-originals' / str(i)
        for relative in sorted(archive.used):
            target = destination / relative; target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(archive.root / relative, target)
            added.append(str(target.relative_to(out)))
        plan = [r for r in archive.plan if r['api'] == 'balancesheet_vip']
        for name, value in [('plan.json', plan), ('summary.json', {'results': [archive.results[request_id(r)] for r in plan]})]:
            p = destination / name; p.write_text(json.dumps(value, ensure_ascii=False)); added.append(str(p.relative_to(out)))
    for name, value in [('equity-timeline.json.gz', timelines), ('equity-observations.json.gz', rows_by_code)]:
        (out / name).write_bytes(gzip.compress(json.dumps(value, ensure_ascii=False, sort_keys=True).encode(), mtime=0)); added.append(name)
    meta['dataset_identity'] += ':valuation:' + value_hash(report)[:16]
    meta['financial_valuation'] = {k: v for k, v in report.items() if k != 'diagnostics'}
    for name, value in [('meta.json', meta), ('financial-valuation.json', report)]:
        (out / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n'); added.append(name)
    np.savez_compressed(out / 'bars.npz', **arrays); added.append('bars.npz')
    manifest['financial_valuation'] = {k: v for k, v in report.items() if k != 'diagnostics'}
    manifest['files_sha256'].update({name: sha256(out / name) for name in added})
    (out / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--base', type=Path, required=True); p.add_argument('--archive', type=Path, required=True)
    p.add_argument('--financial-archive', type=Path, required=True); p.add_argument('--out', type=Path, required=True)
    p.add_argument('--blank-other-equity', choices=['unavailable'], default='unavailable')
    p.add_argument('--equity-supplement', type=Path, action='append', default=[],
                   help='Reviewed issuer facts.json with its retained PDFs and receipts; repeat for multiple packages')
    a = p.parse_args(); report = build(a.base, [a.archive, a.financial_archive], a.out,
                                     a.blank_other_equity, equity_supplements=a.equity_supplement)
    print(json.dumps(report['coverage']), flush=True)


if __name__ == '__main__':
    main()
