"""在升级底座上分别替换 F01 的 PB、S01 的复权因子，核对全窗收益。"""
import importlib
import json
import os
import tempfile
import time
from pathlib import Path

import numpy as np

m = importlib.import_module('运行升级实测')
p = m.p
frozen = p / '冻结实测源码/source'
m.inputs = frozen / 'audit/rebuild/run_backtest.py'
os.environ['LQW_SOURCE'] = str(frozen)
receipts = m.read(p.parent / '归因实验/semantic_proofs-全窗反事实.json')
jobs = {job[0]: job for job in m.history()}


def original_values(family, original):
    values = {}
    for block in original['blocks']:
        if family == 'F01_BP' and block['kind'] == 'market_caps':
            panel = block['data']
            for line in panel['rows']:
                row = dict(zip(panel['columns'], line, strict=True))
                key = (block['date'], row['code'])
                assert key not in values
                values[key] = row['pb_ratio']
        if family == 'S01_DMA' and block['kind'] in ('seed_prices', 'daily_prices'):
            panel = block['data']['factor']
            for line in panel['rows']:
                row = dict(zip(panel['columns'], line, strict=True))
                key = (row['time'][:10], '000001.XSHE')
                assert key not in values or values[key] == row['factor']
                values[key] = row['factor']
    return values


def intervention(family, parent, target):
    field = 'pb_financial' if family == 'F01_BP' else 'adj_factor'
    original = next(v for v in receipts if v['case'] == family)['evidence']
    stock = original['observed_input']
    raw = m.root / stock['file']
    assert m.sha(raw) == stock['sha256']
    parent_hash = m.sha(parent / 'manifest.json')
    observed = original_values(family, m.read(raw))
    days = {day for day, _ in observed}
    codes = {symbol for _, symbol in observed}
    meta = m.read(parent / 'meta.json')
    manifest = m.read(parent / 'manifest.json')
    assert m.sha(parent / 'bars.npz') == manifest['files_sha256']['bars.npz']
    with np.load(parent / 'bars.npz') as data:
        arrays = {name: data[name] for name in data.files}
    symbols = [s['code'].replace('.SZ', '.XSHE').replace('.SH', '.XSHG') for s in meta['securities']]
    selected = []
    for i, (date, sid) in enumerate(zip(arrays['date'], arrays['sid'], strict=True)):
        day, code = meta['calendar'][date], symbols[sid]
        if day in days and code in codes and day <= '2026-10-08':
            assert family == 'F01_BP' or (day, code) in observed
            value = observed.get((day, code))
            arrays[field][i] = np.nan if value is None else float(value)
            selected.append(i)
    archived = m.root / original['dataset']['file']
    assert m.sha(archived) == original['dataset']['sha256']
    archived_manifest = m.read(archived)
    old = archived.parent / 'bars.npz'
    assert m.sha(old) == archived_manifest['files_sha256']['bars.npz']
    with np.load(old) as check:
        for k in ('date', 'sid'):
            assert np.array_equal(check[k], arrays[k])
        assert np.array_equal(check[field][selected], arrays[field][selected], equal_nan=True)
    assert len(selected) == (105565 if family == 'F01_BP' else 3871)
    proof = dict(production=False, parent=parent_hash, changed_fields=[field], rows=len(selected),
                 observed_sha256=stock['sha256'], previous_control_sha256=original['dataset']['sha256'])
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        stage = Path(tmp) / 'data'
        stage.mkdir()
        np.savez_compressed(stage / 'bars.npz', **arrays)
        for f in parent.iterdir():
            if f.name not in ('meta.json', 'manifest.json', 'bars.npz'):
                (stage / f.name).symlink_to(f.resolve())
        with np.load(stage / 'bars.npz') as candidate, np.load(parent / 'bars.npz') as before:
            other = np.ones(len(arrays['sid']), dtype=bool)
            other[selected] = False
            for k in before.files:
                x, y = before[k], candidate[k]
                if k == field:
                    x, y = x[other], y[other]
                assert np.array_equal(x, y, equal_nan=True)
        meta['dataset_identity'] += ':FORENSIC_' + family
        for name, body in [('meta.json', meta), ('干预范围.json', proof)]:
            (stage / name).write_text(json.dumps(body, ensure_ascii=False))
        manifest['files_sha256'].update({name: m.sha(stage / name) for name in ('meta.json', 'bars.npz', '干预范围.json')})
        (stage / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False))
        stage.rename(target)


if __name__ == '__main__':
    for family in ('S01_DMA', 'F01_BP'):
        key = family + '-1000000'
        prod_path = p / '实测' / key / '结果.json'
        while not prod_path.is_file():
            time.sleep(30)
        production = m.read(prod_path)
        if production['numeric_grade'] in ('A', 'B'):
            continue
        _, cmd, native, cash = jobs[key]
        i = cmd.index('--data') + 1
        parent = Path(cmd[i])
        control = p / '价值归因' / (family + '-单字段底座')
        if not control.exists():
            intervention(family, parent, control)
        proof = m.read(control / '干预范围.json')
        assert proof['parent'] == m.sha(parent / 'manifest.json')
        cmd[i] = str(control)
        test_key = '价值归因-历史单字段-' + key
        m.execute((test_key, cmd, native, cash))
        result = m.read(p / '实测' / test_key / '结果.json')
        assert result['native_sha256'] == production['native_sha256'] and result['days'] == production['days'] == 3582
        cert = dict(case=key, production_manifest=production['manifest'], native=production['native_sha256'],
                    intervention=proof, counterfactual_manifest=result['manifest'], counterfactual_grade=result['numeric_grade'],
                    daily=result['metrics']['max_daily_rel_pct'], terminal=result['metrics']['terminal_pp'],
                    production_min_cash=production['min_cash'], counterfactual_min_cash=result['min_cash'])
        (p / '价值归因' / (key + '-归因回执.json')).write_text(json.dumps(cert, ensure_ascii=False, indent=2))
