from pathlib import Path
import sys,json
from decimal import Decimal as D
from collections import defaultdict,Counter
w=Path(__file__).resolve().parent;p=w.parent;r=p.parents[1]/'股票系统交接包-v3.1.1/source';sys.path[:0]=[str(r),str(r/'scripts')]
from precision_equity import evaluate,ShareHistory,PAR
from enrich_research_dataset import Archive
bps=defaultdict(set)
for _,rows,h in Archive(w/'每股净资产原件').observations('fina_indicator_vip',exact_decimal=True):
    for v in rows:
        if v['bps'] is not None:bps[v['ts_code'],v['end_date'],v['ann_date']].add(v['bps'])
counts=Counter();examples={}
shares=ShareHistory(p.parent/'Tushare接续实测/沪深至1126-停牌复核')
for _,rows,h in Archive(p/'balance').observations('balancesheet_vip',exact_decimal=True):
    for v in rows:
        o=v['oth_eqt_tools']
        if o is not None and o<=0:continue
        total,z,why,rule=evaluate(v,shares,masked=True)
        if why!='unreconciled_components' or not total or total<=0:continue
        code,end,ann=v['ts_code'],v['end_date'],max(v['ann_date'],v['f_ann_date']);bs=bps.get((code,end,ann),set())
        if len(bs)!=1:continue
        b=next(iter(bs));cap=v['total_share']/PAR.get(code,D(1));s=shares.at(code,end)
        if cap<=0 or b<=0:continue
        if abs(total/cap-b)>D('.00005'):continue
        for condition,passed in [('仅每股勾稽',True),('同时期末股数相同',s is not None and abs(s-cap)<=1)]:
            if passed:
                k=condition+('负控误判' if o else '空值命中');counts[k]+=1;examples.setdefault(k,[code,end,str(o),str(b),str(cap)])
(w/'四规则外BPS检验.json').write_text(json.dumps(dict(counts=counts,examples=examples),ensure_ascii=False,indent=2));print(counts)
