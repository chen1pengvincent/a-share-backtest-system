"""在同一分母上计算四种条件直接放行时的上界，绝不将该反例面板用于策略。"""
from pathlib import Path
import sys,json,numpy as np
from decimal import Decimal as D
from collections import defaultdict
w=Path(__file__).resolve().parent;p=w.parent;r=p.parents[1]/'股票系统交接包-v3.1.1/source'
sys.path[:0]=[str(r),str(r/'scripts')]
from enrich_research_dataset import Archive
from precision_equity import evaluate,issuer_events
from lqw.financial_valuation import equity_timeline
class NoFacts:
    def at(self,*args):return None
blank=NoFacts()
rows=defaultdict(list)
for _,part,sha in Archive(p/'balance').observations('balancesheet_vip',exact_decimal=True):
    for v in part:rows[v['ts_code']].append(dict(v,source_sha256=sha))
sup,_=issuer_events(r.parent/'data/market-repaired-20261120/share-transfer-v35-scope30')
for k,records in sup.items():rows[k].extend(records)
def raw(v):
    if 'issuer_status' in v:return v['total_hldr_eqy_exc_min_int'],v['oth_eqt_tools'],v['issuer_status']
    parent,o,kind,rule=evaluate(v,blank)
    return (parent,D(0),rule) if v['oth_eqt_tools'] is None and rule else (parent,o,kind)
seq={c:equity_timeline(v,component_resolver=raw,keep_verified=True)[0] for c,v in rows.items()}
out={}
for name in ('发布窗5562','日常至1126','share-transfer-v35-scope30','share-transfer-v36-scope30','share-transfer-v36-seasonal10','指标39','样本300'):
    base=p/'PB修复/修复前/底座'/name;meta=json.loads((base/'meta.json').read_bytes());md=json.loads((base/'manifest.json').read_bytes());cal=np.array([int(t.replace('-','')) for t in meta['calendar']]);members=set(md.get('projection',{}).get('universe',[]))
    with np.load(base/'bars.npz') as z:
        sid=z['sid'];dd=z['date'];active=(z['volume']>0)&(z['close']>0)&(cal[dd]>=20120104);mv=z['total_mv']
    total=possible=unconditional=0
    for i,s in enumerate(meta['securities']):
        if members and s['code'] not in members:continue
        l,h=np.searchsorted(sid,[i,i+1]);a=active[l:h];total+=int(a.sum())
        data=seq.get(s['code'],[])
        if not a.any() or not data:continue
        ix=np.searchsorted([int(x['effective_date']) for x in data],cal[dd[l:h]],side='left')-1
        pe=np.array([float(x['parent_equity'] or 'nan') for x in data])[ix]
        other=np.array([float(x['other_equity_instruments'] or 'nan') for x in data])[ix]
        common=a&(ix>=0)&(mv[l:h]>0)&(pe>0);possible+=int((common&(pe-other>0)).sum());unconditional+=int((common&(pe-np.nan_to_num(other)>0)).sum())
    out[name]=dict(denominator=total,requested_conditions_optimistic_positive=possible,all_unknown_zero_positive=unconditional)
(w/'原提议覆盖率上界.json').write_text(json.dumps(out,ensure_ascii=False,indent=2));print(out)
