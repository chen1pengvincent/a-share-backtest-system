"""允许同日互相矛盾的版本任择其一、同报告期旧值择优继承，计算正 PB 可达行数的上界。"""
from pathlib import Path
from collections import defaultdict
import json,sys
import numpy as np
v=Path(__file__).resolve().parent;p=v.parent;src=p.parents[1]/'股票系统交接包-v3.1.1/source'
sys.path[:0]=[str(src),str(src/'scripts')]
from precision_equity import evaluate,issuer_events
from enrich_research_dataset import Archive
class Missing:
    def at(self,*args):return None
missing=Missing()
events=defaultdict(lambda:defaultdict(lambda:defaultdict(list)))
issuer=issuer_events(src.parent/'data/market-repaired-20261120/share-transfer-v35-scope30')[0]
def add(r):
    code,end=r['ts_code'],r['end_date'];ann,actual=r['ann_date'],r['f_ann_date']
    if not end or not ann or not actual or min(ann,actual)<end:return
    parent,other=r['total_hldr_eqy_exc_min_int'],r['oth_eqt_tools']
    rule=evaluate(r,missing)[3] if other is None else None
    # Ignore sub-instrument warnings and any disagreement between sources.
    positive=parent is not None and parent>0 and ((other is not None and parent-other>0) or (other is None and rule is not None))
    events[code][max(ann,actual)][end].append((parent,other is None,positive))
for _,rows,_ in Archive(p/'balance').observations('balancesheet_vip',exact_decimal=True):
    for r in rows:add(r)
for items in issuer.values():
    for r in items:add(r)
possible={}
for code,days in events.items():
    period_possible={};previous_parents=defaultdict(set);seq=[]
    for visible,periods in sorted(days.items()):
        for end,versions in periods.items():
            positive={parent for parent,blank,valid in versions if valid or (blank and parent in previous_parents[end])}
            # Allow ALL earlier versions with the same parent as a potential carrier,
            # including superseded values. This is an upper bound on lawful version choice.
            previous_parents[end].update(positive)
            period_possible[end]=bool(positive)
        valid=period_possible[max(period_possible)]
        if not seq or valid!=seq[-1][1]:seq.append((int(visible),valid))
    possible[code]=np.array([t for t,_ in seq]),np.array([x for _,x in seq],dtype=bool)
out={}
cov=json.loads((v/'七套底座分母及输入差异.json').read_bytes())
for ds,c in cov.items():
    base=v/'底座'/ds
    meta=json.loads((base/'meta.json').read_bytes());m=json.loads((base/'manifest.json').read_bytes());cal=np.array([int(t.replace('-','')) for t in meta['calendar']]);members=set(m.get('projection',{}).get('universe',[]))
    with np.load(base/'bars.npz') as z:
        sid=z['sid'];dates=cal[z['date']];eligible=(dates>=20120104)&(z['close']>0)&(z['volume']>0)&(z['total_mv']>0)
    count=0
    for i,sec in enumerate(meta['securities']):
        code=sec['code']
        if code not in possible or (members and code not in members):continue
        times,positive=possible[code];lo,hi=np.searchsorted(sid,[i,i+1]);idx=times.searchsorted(dates[lo:hi],side='left')-1
        count+=int((eligible[lo:hi]&(idx>=0)&positive[idx]).sum())
    assert count>=c['current'];out[ds]={'maximum_positive':count,'denominator':c['denominator'],'upper_pct':100*count/c['denominator']}
(v/'四规则宽松数学上界.json').write_text(json.dumps(out,ensure_ascii=False,indent=2));print(out)
