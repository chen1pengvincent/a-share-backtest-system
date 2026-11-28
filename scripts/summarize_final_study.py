"""Summarize predeclared completed comparisons and descriptive concentration."""
from collections import defaultdict
from decimal import Decimal
import hashlib
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
STUDY=ROOT/'evidence/final/studies/bbi-continuous'
CASES=[('baseline','基线：J=-13，滑点15基点'),('j-minus-12','J=-12'),('j-minus-14','J=-14'),('slippage-0','滑点0'),('slippage-30','滑点30基点')]


def concentration(values):
    positive=sorted([(key,value) for key,value in values.items() if value>0],key=lambda r:r[1],reverse=True);total=sum(v for _,v in positive)
    return {'positive_total':str(total),'positive_items':len(positive),'top_shares':{str(n):str(sum(v for _,v in positive[:n])/total) if total else None for n in (1,5,10)},'largest':[{'key':key,'profit':str(value)} for key,value in positive[:10]]}


def main():
    rows=[];identities=[]
    for name,title in CASES:
        path=ROOT/'evidence/final/runs'/('bbi-'+name+'-final03-20261114');m=json.loads((path/'run_manifest.json').read_text());v=json.loads((path/'verification.json').read_text());r=json.loads((path/'report-run.json').read_text());assert v['passed'] and v['manifest_sha256']==hashlib.sha256((path/'run_manifest.json').read_bytes()).hexdigest()
        assert r['summary']['run_complete'] and r['summary']['sessions']==3582;identities.append((m['data_sha256'],m['code_sha256']))
        metrics={k:r['metrics'][k] for k in ['total_return','cagr','max_drawdown','win_rate','profit_factor','trades','closed_positions','total_transaction_fees','annual_two_way_turnover','annual','continuous_account_segments','benchmark_comparisons']}
        for b in metrics['benchmark_comparisons']:b.pop('daily',None)
        rows.append({'case':name,'title':title,'result':str(path),'manifest_sha256':v['manifest_sha256'],'metrics':metrics})
    assert len(set(identities))==1
    base=ROOT/'evidence/final/runs/bbi-baseline-final03-20261114';positions=defaultdict(Decimal)
    for line in (base/'closed-trades-run.jsonl').read_text().splitlines():
        r=json.loads(line);positions[r['security_id']]+=Decimal(r['net_pnl'])
    daily={};previous=Decimal('10000000')
    for line in (base/'daily-run.jsonl').read_text().splitlines():
        r=json.loads(line);assert r['status'] in {'known','frozen'} and not r['missing'];value=Decimal(r['equity']);daily[r['date']]=value-previous;previous=value
    report={'all_completed_and_independently_verified':True,'same_data_and_code_across_cases':True,'input_identity':identities[0],'cases':rows,'concentration':{'daily_account_positive_profit':concentration(daily),'closed_position_net_profit_by_security':concentration(positions),'definition':'正盈利为各自占比分母。日期口径含整体账户估值变化；证券口径仅含已结束持仓的税前分红和费用后净盈亏。它们不是移除某些交易后的重新回测。'},'interpretation':'基线及已登记相邻参数、成本场景全部按连续账户重跑；本次是已看过历史上的探索。'}
    (STUDY/'summary.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({'cases':[{'case':r['case'],'return':r['metrics']['total_return'],'drawdown':r['metrics']['max_drawdown'],'fees':r['metrics']['total_transaction_fees']} for r in rows],'concentration':report['concentration']},ensure_ascii=False))


if __name__=='__main__':main()
