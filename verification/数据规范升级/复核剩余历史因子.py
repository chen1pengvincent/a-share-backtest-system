"""按证券切分剩余无报价行的交易状态与历史锚点位置。"""
import json
from collections import Counter
from hashlib import file_digest
from pathlib import Path
import numpy as np

p=Path(__file__).resolve().parent
import argparse
parser=argparse.ArgumentParser()
parser.add_argument('--release-root',type=Path,default=p)
release=parser.parse_args().release_root
base=release/'底座/日常至1126'
meta=json.loads((base/'meta.json').read_bytes())
with np.load(base/'bars.npz') as data:
    sid,date,factor,close,vol,halt=(data[k] for k in ('sid','date','adj_factor','close','volume','suspended'))
gaps=~np.isfinite(factor)
assert not np.any(close[gaps]>0) and not np.any(vol[gaps]>0)
totals=Counter()
securities={}
for i in np.unique(sid[gaps]):
    a,b=np.searchsorted(sid,[i,i+1])
    rows=np.arange(a,b);bad=rows[gaps[rows]];good=rows[~gaps[rows]]
    categories=Counter('全窗无锚' if not len(good) else '首个锚前' if k<good[0] else '末个锚后' if k>good[-1] else '两个有效锚间' for k in bad)
    totals.update(categories)
    securities[meta['securities'][i]['code']]=dict(count=len(bad), first=meta['calendar'][date[bad[0]]],
        last=meta['calendar'][date[bad[-1]]], categories=dict(categories), marked_paused=int((halt[bad]==1).sum()))
with (base/'manifest.json').open('rb') as f:
    digest=file_digest(f,'sha256').hexdigest()
result=dict(base_manifest_sha256=digest,total=int(gaps.sum()),codes=len(securities),calendar_span=[meta['calendar'][0],meta['calendar'][-1]],
            with_positive_close=int((close[gaps]>0).sum()),with_positive_volume=int((vol[gaps]>0).sum()),
            marked_paused=int((halt[gaps]==1).sum()),not_marked_paused=int((halt[gaps]==0).sum()),position=dict(totals),by_code=securities)
(release/'剩余历史复权空值核验.json').write_text(json.dumps(result,ensure_ascii=False,indent=2))
print(result['total'],result['position'])
