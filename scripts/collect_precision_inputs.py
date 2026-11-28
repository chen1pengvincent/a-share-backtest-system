"""Archive the actual field contract, market-wide factor history and dated equity components."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json

from collect_market_inputs import API_FIELDS, Collector
from collect_release_increment import credential, save

BALANCE = ('ts_code,ann_date,f_ann_date,end_date,report_type,comp_type,update_flag,'
           'total_assets,total_liab,total_hldr_eqy_exc_min_int,oth_eqt_tools,oth_eqt_tools_p_shr,oth_eq_ppbond,'
           'total_share,cap_rese,surplus_rese,undistr_porfit,oth_comp_income,special_rese,'
           'ordin_risk_reser,forex_differ,treasury_share,invest_loss_unconf')
FIELDS = {**API_FIELDS, 'balancesheet_vip': BALANCE,
          'income_vip': 'ts_code,ann_date,f_ann_date,end_date,report_type,comp_type,update_flag,n_income_attr_p',
          'cashflow_vip': 'ts_code,ann_date,f_ann_date,end_date,report_type,comp_type,update_flag,n_cashflow_act',
          'fina_indicator_vip': 'ts_code,ann_date,end_date,update_flag,eps,roe',
          'daily_basic': 'ts_code,trade_date,close,total_share,float_share,free_share,total_mv,circ_mv,turnover_rate,pb,pe_ttm'}
def plan(domain, meta):
    def request(api, params, limit=6000):
        return dict(api=api, params=params, limit=limit, fields=FIELDS[api])
    if domain == 'contract':
        day = {'trade_date':'20261126'}
        work=[request('trade_cal',{'exchange':'SSE','start_date':'20261123','end_date':'20261126'})]
        work.extend(request('stock_basic',{'list_status':s}) for s in 'LDP')
        work.extend([request('namechange',{'ts_code':'000001.SZ'},1000),request('bse_mapping',{}),
                     request('dividend',{'ts_code':'600000.SH'},2000),
                     request('index_daily',dict(ts_code='000300.SH',**day))])
        work.extend(request(a,day,{'stk_limit':5800,'stock_st':1000,'suspend_d':5000}.get(a,6000))
                    for a in ('daily','adj_factor','daily_basic','stk_limit','stock_st','suspend_d','bak_basic'))
        work.extend(request(a,{'ts_code':'600000.SH','period':'20251231'},100) for a in FIELDS if a.endswith('_vip'))
        return work
    if domain=='balance':
        return [request('balancesheet_vip',{'period':f'{y}{q}','report_type':'1'},2000)
                for y in range(2009,2027) for q in ('0331','0630','0930','1231') if f'{y}{q}'<='20260930']
    if domain=='delisted':
        addresses=set()
        for security in meta['securities']:
            end=security.get('delist_date')
            if not end or end<'2010-11-01':
                continue
            addresses.add(security['code'])
            addresses.update(a['code'] for a in security.get('provider_addresses',[]))
        return [request(api,{'ts_code':code,'start_date':'20101101','end_date':'20261126'})
                for code in sorted(addresses) for api in ('daily','daily_basic')]
    return [request('adj_factor',{'trade_date':d.replace('-','')}) for d in meta['calendar']
            if '2010-11-01'<=d<='2026-11-26']

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('domain',choices=['contract','balance','factors','delisted'])
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--meta',type=Path,required=True)
    args=parser.parse_args()
    root=args.out/args.domain;root.mkdir(parents=True,exist_ok=True)
    work=plan(args.domain,json.loads(args.meta.read_bytes()))
    if (root/'plan.json').exists() and json.loads((root/'plan.json').read_bytes())!=work:
        raise ValueError('归档目录已有其他请求')
    save(root/'plan.json',work)
    collector=Collector(credential(),FIELDS,root,retry_failed=True,interval=.45)
    results=[]
    with ThreadPoolExecutor(max_workers=4) as pool:
        for result in pool.map(collector.collect,work,buffersize=8):
            results.append(result)
            if not result['complete'] or len(results)%100==0:
                print(len(results),len(work),result,flush=True)
    complete=sum(v['complete'] for v in results)
    save(root/'summary.json',dict(requests=len(work),complete=complete,results=results))
    print(args.domain,len(work),complete,flush=True)
    return int(complete!=len(work))
if __name__=='__main__':
    raise SystemExit(main())
