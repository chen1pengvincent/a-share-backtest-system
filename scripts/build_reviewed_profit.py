"""Compile dated issuer profit corrections to a new dataset, retaining provider PE.

The reviewed overlay is partial. Unreviewed dates retain the existing provider
observation, never a stale reviewed profit. Run after primary-data enrichment.
"""
import argparse
from bisect import bisect_right
from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import shutil
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lqw.issuer_profit import profit_snapshot, pe_from_snapshot, read_package


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def save(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + '\n')


def build(base, facts_path, out):
    base, facts_path, out = map(Path, (base, facts_path, out))
    if out.exists(): raise FileExistsError(out)
    package = read_package(facts_path)
    manifest = json.loads((base / 'manifest.json').read_text())
    for name, expected in manifest['files_sha256'].items():
        if sha(base / name) != expected: raise ValueError('Base data differs: ' + name)
    meta = json.loads((base / 'meta.json').read_text())
    if meta.get('reviewed_profit'):
        raise ValueError('Rebuild from the retained pre-correction base and cumulative facts package')
    with np.load(base / 'bars.npz') as data:
        arrays = {k: data[k] for k in data.files}
    for key in ['pe_ttm_provider', 'pe_ttm_reviewed', 'reviewed_profit_ttm']:
        if key in arrays: raise ValueError('Existing profit overlay requires its original base')
    arrays['pe_ttm_provider'] = arrays['pe_ttm'].copy()
    arrays['pe_ttm_reviewed'] = np.zeros(len(arrays['sid']), dtype=np.int8)
    arrays['reviewed_profit_ttm'] = np.full(len(arrays['sid']), np.nan)
    counts = Counter(s['code'] for s in meta['securities'])
    codes = {s['code']: i for i, s in enumerate(meta['securities']) if counts[s['code']] == 1}
    calendar = np.asarray([int(d.replace('-', '')) for d in meta['calendar']])
    # Restrict masks to the issuers in this supplement rather than scan all
    # market rows once for every publication.
    timeline, ledger, stats = {}, [], {}
    for code in sorted({f['code'] for f in package['facts']}):
        if code not in codes: raise ValueError('Reviewed issuer is absent or ambiguous: ' + code)
        releases = [r for r in package['disclosures'] if r['code'] == code]
        facts = [r for r in package['facts'] if r['code'] == code]
        days = sorted({(datetime.strptime(r['published'], '%Y%m%d') + timedelta(days=1)).strftime('%Y%m%d')
                       for r in releases})
        states = [profit_snapshot(facts, releases, code=code, as_of=day) for day in days]
        timeline[code] = states
        rows = np.flatnonzero((arrays['sid'] == codes[code]) & (arrays['volume'] > 0)
                             & (arrays['close'] > 0) & (calendar[arrays['date']] >= 20120104))
        reasons = Counter()
        for index in rows:
            date = str(calendar[arrays['date'][index]])
            at = bisect_right(days, date) - 1
            state = states[at] if at >= 0 else dict(observed=False, reason='no_visible_report')
            if not state['observed']:
                reasons[state['reason']] += 1
                continue
            market_cap = arrays['total_mv'][index]
            if (arrays['daily_basic_observed'][index] != 1 or not np.isfinite(market_cap)
                    or market_cap <= 0):
                reasons['market_cap_missing'] += 1
                continue
            value = pe_from_snapshot(state, repr(float(market_cap)))
            previous = arrays['pe_ttm_provider'][index]
            arrays['pe_ttm'][index] = np.nan if value is None else float(value)
            arrays['pe_ttm_reviewed'][index] = 1
            arrays['reviewed_profit_ttm'][index] = float(state['profit_ttm'])
            ledger.append(dict(code=code, date=date, row=int(index),
                provider_pe=None if np.isnan(previous) else repr(float(previous)),
                reviewed_pe=value, total_mv=repr(float(market_cap)), profit_ttm=state['profit_ttm'],
                report_period=state['report_period'], basis_id=state['basis_id'], inputs=state['inputs']))
        stats[code] = dict(traded_rows=len(rows), fallback_reasons=dict(reasons),
                          reviewed_rows=sum(r['code'] == code for r in ledger))
    report = dict(status='COMPILED_PARTIAL_REVIEWED_OVERLAY', base=str(base.resolve()),
        base_manifest_sha256=sha(base / 'manifest.json'), facts_sha256=sha(facts_path),
        module_sha256=sha(ROOT / 'lqw/issuer_profit.py'), script_sha256=sha(__file__),
        fields=dict(pe_ttm='reviewed value when pe_ttm_reviewed=1, otherwise retained provider value',
            pe_ttm_provider='original provider observation, including null',
            pe_ttm_reviewed='1 only when dated reviewed profit and positive observed market cap are available',
            reviewed_profit_ttm='reviewed consolidated parent TTM profit in yuan; unknown is NaN'),
        calendar_scope=package['calendar_scope'], market_cap_policy=package['market_cap_policy'],
        date_policy='Published date strictly earlier than bar date; newer known unreviewed report stops override',
        covered_rows=len(ledger), stats=stats, source_package='reviewed-profit-originals/facts.json',
        changes=ledger, timelines=timeline)
    shutil.copytree(base, out)
    destination = out / 'reviewed-profit-originals'
    destination.mkdir()
    retained = ['facts.json', *package['files_sha256']]
    for name in retained:
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(facts_path if name == 'facts.json' else facts_path.parent / name, target)
    save(out / 'reviewed-profit.json', report)
    np.savez_compressed(out / 'bars.npz', **arrays)
    detail = {k: v for k, v in report.items() if k not in {'changes', 'timelines', 'base'}}
    meta['dataset_identity'] += ':reviewed-profit:' + sha(facts_path)[:16]
    meta['reviewed_profit'] = detail
    save(out / 'meta.json', meta)
    manifest['reviewed_profit'] = detail
    for name in ['bars.npz', 'meta.json', 'reviewed-profit.json',
                 *['reviewed-profit-originals/' + name for name in retained]]:
        manifest['files_sha256'][name] = sha(out / name)
    save(out / 'manifest.json', manifest)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', type=Path, required=True)
    parser.add_argument('--facts', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    report = build(args.base, args.facts, args.out)
    print(json.dumps({k: report[k] for k in ['status', 'covered_rows', 'stats']}, ensure_ascii=False))
