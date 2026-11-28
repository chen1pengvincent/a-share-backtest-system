"""Retain BSE history and dated address evidence separately from the Shanghai/Shenzhen release."""
from pathlib import Path
from collections import Counter
import argparse,json
from collect_release_increment import credential,collect
from collect_market_inputs import contracts,LIMITS,ROOT
from enrich_research_dataset import Archive

def main():
    cli=argparse.ArgumentParser(description=__doc__);cli.add_argument('--out',type=Path,required=True)
    cli.add_argument('--through',required=True);opts=cli.parse_args()
    from datetime import date
    end=date.fromisoformat(opts.through).strftime('%Y%m%d')
    root=opts.out/end;f=contracts(ROOT/'config/data-schemas')
    token=credential(); f['bse_mapping']='name,o_code,n_code,list_date'
    inventory=[('stock_basic',dict(exchange='BSE',list_status=x),6000) for x in ('L','D','P')]
    inventory.append(('bse_mapping',{},1000))
    if not collect(root/'identity',f,token,inventory):return 2
    a=Archive(root/'identity')
    roster={r['ts_code']:r for _,rows,_ in a.observations('stock_basic') for r in rows}
    aliases={r['o_code']:r['n_code'] for _,rows,_ in a.observations('bse_mapping') for r in rows}
    codes=set(roster)|set(aliases.values())
    if not codes or any(not code.endswith('.BJ') for code in codes):raise ValueError('北交所供应商地址不完整')
    apis=('daily','adj_factor','daily_basic','stk_limit','suspend_d')
    for api in apis:
        requests=[(api,dict(ts_code=c,start_date='20120104',end_date=end),LIMITS[api]) for c in sorted(codes)]
        if not collect(root/api,f,token,requests):return 2
    dividends=[('dividend',{'ts_code':c},2000) for c in sorted(codes)]
    if not collect(root/'dividend',f,token,dividends):return 2
    counts={};ranges={}
    for api in (*apis,'dividend'):
        src=Archive(root/api);count=0
        for req,rows,h in src.observations(api):
            code=req['params']['ts_code']
            if any(row['ts_code']!=code for row in rows):raise ValueError('返回代码不匹配 '+code)
            count+=len(rows)
            if api=='daily' and rows:
                days={r['trade_date'] for r in rows}
                if len(days)!=len(rows):raise ValueError('同证券同交易日重复 '+code)
                ranges[code]=[min(days),max(days),len(days)]
        counts[api]=count
    (root/'coverage.json').write_text(json.dumps(dict(requested_codes=len(codes),statuses=dict(Counter(r['list_status'] for r in roster.values())),
         old_addresses=len(aliases),daily_address_ranges=ranges,rows=counts,scope='supplier histories; transfer segments and matching rules require independent review'),indent=2))
    from stage_bse_history import build
    build(root)
    print(counts,flush=True);return 0

if __name__=='__main__':raise SystemExit(main())
