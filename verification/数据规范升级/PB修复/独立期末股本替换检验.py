"""检查四个条件外的剩余报表，测量用实际期末股本代替报表映射资本后的勾稽能力。"""
from pathlib import Path
import json,sys
from decimal import Decimal as D
from collections import defaultdict,Counter
v=Path(__file__).resolve().parent;p=v.parent;src=p.parents[1]/'股票系统交接包-v3.1.1/source';sys.path[:0]=[str(src),str(src/'scripts')]
from enrich_research_dataset import Archive
from precision_equity import evaluate,ShareHistory,ReportedBPS,PAR
shares=ShareHistory(p.parent/'Tushare接续实测/沪深至1126-停牌复核');bps=ReportedBPS(v/'每股净资产原件')
counts=Counter();examples=defaultdict(list)
for _,rows,digest in Archive(p/'balance').observations('balancesheet_vip',exact_decimal=True):
    for r in rows:
        other=r['oth_eqt_tools'];code=r['ts_code'];end=r['end_date'];cap=r['total_share']
        if other is not None and other<=0:continue
        total,z,why,orig=evaluate(r,shares,masked=True,bps=bps)
        if why!='unreconciled_components' or not total or not cap or total<=0:continue
        n=shares.at(code,end);par=PAR.get(code,D(1))
        if n is None or abs(n*par-cap)<=1:continue
        fields=['cap_rese','surplus_rese','undistr_porfit','special_rese','ordin_risk_reser','oth_comp_income' if r['oth_comp_income'] is not None else 'forex_differ']
        residual=total-n*par-sum(r[k] or 0 for k in fields)+(r['treasury_share'] or 0)
        reported=bps.rows.get((code,end,max(r['ann_date'],r['f_ann_date'])),set())
        per_share=total/n
        tests={'期末资本重算勾稽到分':abs(residual)<=D('.01'),'且每股净资产四位一致':abs(residual)<=D('.01') and len(reported)==1 and abs(per_share-next(iter(reported)))<=D('.00005')}
        for name,passed in tests.items():
            if passed:
                k=name+('负控误收' if other else '空值版本');counts[k]+=1
                if len(examples[k])<3:examples[k].append([code,end,str(other),str(residual)])
out=dict(counts=counts,examples=examples)
(v/'独立期末股本替换检验.json').write_text(json.dumps(out,ensure_ascii=False,indent=2));print(counts)
