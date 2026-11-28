from pathlib import Path
import argparse,hashlib,json
import numpy as np
p=Path(__file__).resolve().parent;r=p.parents[1]/'股票系统交接包-v3.1.1'
base=p.parents[1]/'pkg/data'
def read(f):return json.loads(f.read_bytes())
parser=argparse.ArgumentParser();parser.add_argument('--release-root',type=Path,default=p);release=parser.parse_args().release_root
out={}
for f in sorted((release/'底座').glob('*/precision-report.json')):
    n=f.parent.name
    if n.startswith('share-transfer'):prior=r/'data/market-repaired-20261120'/n
    elif n=='日常至1126':prior=p.parent/'Tushare接续实测/沪深至1126-停牌复核'
    else:prior=base
    cal=read(f.parent/'meta.json')['calendar']
    first,last=cal.index('2012-01-04'),cal.index('2026-10-08')
    assert last-first+1==3582
    with np.load(prior/'bars.npz') as orig,np.load(f.parent/'bars.npz') as now:
        d=now['date'];mask=(d>=first)&(d<=last)&(now['close']>0)&(now['volume']>0)
        a=orig['pb_financial'];oldfactor=orig['adj_factor']
        if n in ('指标39','样本300'):
            keep=np.isin(orig['sid'],np.unique(now['sid']))
            assert np.array_equal(orig['date'][keep],d)
            assert np.array_equal(orig['sid'][keep],now['sid'])
            a,oldfactor=a[keep],oldfactor[keep]
            members=set(read(f.parent/'manifest.json')['projection']['universe'])
            allowed=[i for i,v in enumerate(read(f.parent/'meta.json')['securities']) if v['code'] in members]
            assert len(allowed)==len(members)
            mask&=np.isin(now['sid'],allowed)
        else:assert np.array_equal(orig['date'],d)
        b=now['pb_financial'];c=now['adj_factor']
        out[n]=dict(base_manifest_sha256=hashlib.sha256((f.parent/'manifest.json').read_bytes()).hexdigest(),days=3582,denominator=int(mask.sum()),pb_before=int((mask&np.isfinite(a)&(a>0)).sum()),pb_after=int((mask&np.isfinite(b)&(b>0)).sum()),factor_before_missing=int((mask&~np.isfinite(oldfactor)).sum()),factor_after_missing=int((mask&~np.isfinite(c)).sum()))
previous=release/'修复前/精确回测窗覆盖.json'
if previous.is_file():
    earlier=read(previous)
    for name,record in out.items():
        archived=release/'修复前/底座'/name/'manifest.json'
        assert earlier[name]['denominator']==record['denominator'] and earlier[name]['days']==3582
        record['previous_release_pb']=earlier[name]['pb_after']
        record['previous_release_manifest_sha256']=hashlib.sha256(archived.read_bytes()).hexdigest()
        record['pb_before_basis']='最初发布的输入；previous_release_pb 为本次修复前已签发结果'
(release/'精确回测窗覆盖.json').write_text(json.dumps(out,ensure_ascii=False,indent=2));print(out['发布窗5562'])
