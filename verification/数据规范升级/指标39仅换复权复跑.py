"""在 39 股登记策略上只切换历史复权序列，使用同一聚宽免费回测原件对照。"""
import bisect
import importlib
import json
import os
import tempfile
from pathlib import Path

import numpy as np
from 指标原件对照 import compare

m = importlib.import_module('运行升级实测')
p = m.p
snap = p / '冻结实测源码/source'
os.environ['LQW_SOURCE'] = str(snap)
m.inputs = snap / 'audit/rebuild/run_backtest.py'
base = p / '底座/指标39'
target = p / '价值归因/指标39-仅换复权'
raw = p.parent / '聚宽/研究原件/audit20261127_sample300_post_factors.json'
registered = m.read(m.l / '抽样复权因子回执.json')
assert m.sha(raw) == registered['sha256'] and raw.stat().st_size == registered['bytes']
source = m.read(raw)
meta = m.read(base / 'meta.json')
manifest = m.read(base / 'manifest.json')
assert source['calendar'] == [d for d in meta['calendar'] if d <= '2026-10-08']
assert m.sha(base / 'bars.npz') == manifest['files_sha256']['bars.npz']
if not target.exists():
    with np.load(base / 'bars.npz') as data:
        arrays = {k: data[k] for k in data.files}
    eligible = set((p / '指标39股名单.txt').read_text().split())
    bound = {}
    changed = 0
    for sid in np.unique(arrays['sid']):
        code = meta['securities'][sid]['code']
        assert code in eligible
        native = code.replace('.SH', '.XSHG').replace('.SZ', '.XSHE')
        series = source['intervals'][native]
        days = [r[0] for r in series]
        assert days == sorted(set(days))
        last = source['last'][native][0]
        present = blank = 0
        for i in np.flatnonzero(arrays['sid'] == sid):
            day = meta['calendar'][arrays['date'][i]]
            if day > '2026-10-08':
                continue
            j = bisect.bisect_right(days, day) - 1
            v = series[j][1] if j >= 0 and day <= last else None
            old = arrays['adj_factor'][i]
            arr = np.nan if v is None else float(v)
            changed += int(not(old == arr or (np.isnan(old) and np.isnan(arr))))
            arrays['adj_factor'][i] = arr
            present += v is not None
            blank += v is None
        bound[code] = dict(observed=present,missing=blank)
    assert len(bound) == len(eligible) == 39
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        stage = Path(tmp) / 'data'
        stage.mkdir()
        np.savez_compressed(stage / 'bars.npz', **arrays)
        with np.load(base/'bars.npz') as x, np.load(stage/'bars.npz') as y:
            for k in x.files:
                if k != 'adj_factor':
                    assert np.array_equal(x[k],y[k],equal_nan=True)
        for f in base.iterdir():
            if f.name not in ('bars.npz','meta.json','manifest.json'):
                (stage / f.name).symlink_to(f.resolve())
        proof = dict(production=False, parent=m.sha(base/'manifest.json'), source=registered,
                     changed_fields=['adj_factor'], changed_cells=changed, range_by_code=bound)
        meta['dataset_identity'] += ':FORENSIC_INDICATOR_FACTORS'
        for name, obj in [('干预范围.json', proof), ('meta.json', meta)]:
            (stage/name).write_text(json.dumps(obj, ensure_ascii=False))
        manifest['files_sha256'].update({k:m.sha(stage/k) for k in ('meta.json','bars.npz','干预范围.json')})
        (stage/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False))
        stage.rename(target)

proof=m.read(target/'干预范围.json')
assert proof['parent']==m.sha(base/'manifest.json') and proof['source']==registered
families=['IND_02_KDJ_WEEKLY','IND_03_MACD_KDJ_RESONANCE','IND_01_KDJ_DAILY']
for family in families:
    job,cmd,native,cash=next(m.new([family],target,p/'指标39股名单.txt'))
    case='价值归因-'+job
    m.execute((case,cmd,native,cash))
    folder=p/'实测'/case
    obs=compare(family,folder/'run',target)
    production=m.read(p/'实测'/job/'免费原件对照.json')
    assert obs['native_index_sha256']==production['native_index_sha256']
    receipt=dict(production_manifest=production['local_manifest_sha256'],counterfactual_manifest=obs['local_manifest_sha256'],
                 intervention=m.sha(target/'干预范围.json'),source_sha256=registered['sha256'],comparison=obs)
    (p/'价值归因'/(family+'-因子回执.json')).write_text(json.dumps(receipt,ensure_ascii=False,indent=2))
