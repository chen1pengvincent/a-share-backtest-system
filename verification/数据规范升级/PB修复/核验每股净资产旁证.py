"""按财报版本的可见日匹配另一张表的 BPS，用遮蔽负控检验其鉴别力。"""
from pathlib import Path
from decimal import Decimal as D
from collections import defaultdict,Counter
import sys,json,gzip
w=Path(__file__).resolve().parent;p=w.parent;r=p.parents[1]/'股票系统交接包-v3.1.1/source'
sys.path[:0]=[str(r),str(r/'scripts')]
from enrich_research_dataset import Archive
from precision_equity import evaluate,ShareHistory,PAR
def run():
    bps=defaultdict(set)
    for _,rows,h in Archive(w/'每股净资产原件').observations('fina_indicator_vip',exact_decimal=True):
        for row in rows:
            if row['bps'] is not None:bps[row['ts_code'],row['end_date'],row['ann_date']].add(row['bps'])
    shares=ShareHistory(p.parent/'Tushare接续实测/沪深至1126-停牌复核');ctr=Counter();examples={}
    for _,rows,h in Archive(p/'balance').observations('balancesheet_vip',exact_decimal=True):
        for r1 in rows:
            o=r1['oth_eqt_tools']
            if o is not None and o<=0:continue
            total,z,why,rule=evaluate(r1,shares,masked=True)
            if why not in ('period_share_capital_conflict','unconfirmed_share_change'):continue
            code,end,ann=r1['ts_code'],r1['end_date'],max(r1['ann_date'],r1['f_ann_date'])
            key=(code,end,ann);facts=bps.get(key,set())
            if len(facts)!=1:continue
            b=next(iter(facts));par=PAR.get(code,D(1));cap=r1['total_share']
            for tag,den in [('市场期末',shares.at(code,end)),('报表列',cap/par),('公告日',shares.at(code,ann))]:
                if not den or not b or b<=0 or total<=0:continue
                difference=abs(b-total/den)
                for scale in (D('.00005'),D('.0005'),D('.005')):
                    if difference<=scale:
                        kind='负控命中' if o else '未知候选';k=f'{why}/{tag}/{scale}/{kind}';ctr[k]+=1
                        examples.setdefault(k,dict(code=code,end=end,other=str(o),bps=str(b),implied=str(total/den)))
    (w/'每股净资产鉴别力.json').write_text(json.dumps(dict(counts=ctr,examples=examples),ensure_ascii=False,indent=2));print(ctr)
if __name__=='__main__':run()
