from pathlib import Path
import json, hashlib
import numpy as np

p=Path(__file__).resolve().parent
import argparse
parser=argparse.ArgumentParser()
parser.add_argument('--release-root',type=Path,default=p)
release=parser.parse_args().release_root
old=p.parent/'Tushare增量/SHSZ-20261126-时点核验'
new=release/'底座/日常至1126'
read=lambda f: json.loads(f.read_bytes())
a,b=(read(f/'meta.json') for f in (old,new))
assert a['calendar']==b['calendar']
securities=[s['security_id'] for s in a['securities']]
assert securities==[s['security_id'] for s in b['securities']]
threshold=len(read(p.parents[1]/'pkg/data/meta.json')['calendar'])
fi=read(release/'索引/factor_index.json')
factors=np.load(release/'索引/factor_units.npy',mmap_mode='r')
units_by_code={v:i for i,v in enumerate(fi['codes'])}
conflicts=a['increment']['factor_anchor_conflicts']
# The archived first release retained its manifest after deduplicating this large panel.
bars=old/'bars.npz'
if not bars.is_file():bars=p.parent/'Tushare接续实测/沪深至1126-停牌复核/bars.npz'
with bars.open('rb') as stream:assert hashlib.file_digest(stream,'sha256').hexdigest()==read(old/'manifest.json')['files_sha256']['bars.npz']
with np.load(bars) as orig,np.load(new/'bars.npz') as fresh:
    sid=orig['sid'];day=orig['date'];f=fresh['adj_factor']
    assert np.array_equal(sid,fresh['sid']) and np.array_equal(day,fresh['date'])
    before=orig['adj_factor'];added=day>=threshold;traded=(fresh['close']>0)&(fresh['volume']>0)
    holes=added&~np.isfinite(before)
    details={}
    for idx,s in enumerate(a['securities']):
        code=s['code']
        if code not in conflicts:continue
        left,right=np.searchsorted(sid,[idx,idx+1]);i=np.arange(left,right);i=i[day[i]>=threshold]
        raw=factors[units_by_code[code],day[i]]
        direct=raw>0
        assert np.array_equal(np.rint(f[i][direct]*10000).astype(np.int32),raw[direct])
        details[code]=dict(rows=len(i),before_missing=int(np.sum(~np.isfinite(before[i]))),after_missing=int(np.sum(~np.isfinite(f[i]))),matched_direct=int(direct.sum()))
    rep=dict(old_manifest=hashlib.sha256((old/'manifest.json').read_bytes()).hexdigest(),new_manifest=hashlib.sha256((new/'manifest.json').read_bytes()).hexdigest(),first_added=a['calendar'][threshold],
             old_anchor_conflicts=len(conflicts),unresolved_prior_codes=sum(v['after_missing']>0 for v in details.values()),actual_same_day_conflicts=b['precision']['counts']['factor_source_conflicts'],
             prior_missing=int(holes.sum()),prior_still_missing=int((holes&~np.isfinite(f)).sum()),all_added_missing=int((added&~np.isfinite(f)).sum()),
             historical_all_missing=int((~added&~np.isfinite(f)).sum()),historical_old_missing=int((~added&~np.isfinite(before)).sum()),
             all_traded_missing=int((traded&~np.isfinite(f)).sum()),details=details)
assert rep['old_anchor_conflicts']==28 and rep['prior_missing']==863
(release/'旧锚点逐股核验.json').write_text(json.dumps(rep,ensure_ascii=False,indent=2))
print({k:v for k,v in rep.items() if k!='details'})
