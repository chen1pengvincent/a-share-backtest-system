"""按原时间线证据类型统计 PB 正值的新增和退出，分母与七套签发底座一致。"""
from pathlib import Path
from collections import Counter
import gzip,json,numpy as np
v=Path(__file__).resolve().parent
with gzip.open(v/'索引/balances.json.gz') as f:finance=json.load(f)
cov=json.loads((v/'七套底座分母及输入差异.json').read_bytes())
out={}
for ds,verified in cov.items():
    base=v/'底座'/ds;prev=v/'修复前/底座'/ds
    meta=json.loads((base/'meta.json').read_bytes());manifest=json.loads((base/'manifest.json').read_bytes());cal=np.array([int(s.replace('-','')) for s in meta['calendar']])
    members=set(manifest.get('projection',{}).get('universe',[]))
    with np.load(base/'bars.npz') as a,np.load(prev/'bars.npz') as b:
        sid=a['sid'];days=cal[a['date']];active=(days>=20120104)&(a['close']>0)&(a['volume']>0);left=b['pb_financial']>0;right=a['pb_financial']>0
    counts={'gained':Counter(),'lost':Counter()}
    for i,sec in enumerate(meta['securities']):
        code=sec['code']
        if members and code not in members:continue
        rows=finance.get(code,[]);lo,hi=np.searchsorted(sid,[i,i+1])
        for kind,change in [('gained',(~left[lo:hi])&right[lo:hi]),('lost',left[lo:hi]&(~right[lo:hi]))]:
            subset=days[lo:hi][active[lo:hi]&change]
            if not len(subset):continue
            indices,numbers=np.unique(np.searchsorted([int(r['effective_date']) for r in rows],subset,side='left')-1,return_counts=True)
            for index,n in zip(indices,numbers):
                reason='+'.join(rows[index]['ordinary_equity_evidence']) if index>=0 else '无在先公告'
                counts[kind][reason or '报表冲突']+=int(n)
    gained=sum(counts['gained'].values());lost=sum(counts['lost'].values())
    assert gained-lost==verified['current']-verified['previous'],ds
    out[ds]=dict(previous=verified['old_manifest'],current=verified['new_manifest'],gross_gain=gained,gross_loss=lost,net=gained-lost,evidence=counts)
(v/'正PB增减逐类回执.json').write_text(json.dumps(out,ensure_ascii=False,indent=2));print(out['发布窗5562'])
