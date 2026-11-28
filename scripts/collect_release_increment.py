"""Retain immutable Tushare responses after a release cutoff in a separate directory."""
import argparse
import csv
import fcntl
import json
import os
from datetime import date, datetime, timedelta
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from zoneinfo import ZoneInfo

from collect_market_inputs import Collector, contracts, DAY_APIS, LIMITS, ROOT
from enrich_research_dataset import Archive


def credential():
    token = os.environ.get('TUSHARE_TOKEN')
    if token:
        return token
    with (Path.home() / 'tk.csv').open(encoding='utf-8-sig') as stream:
        values = [item.strip() for row in csv.reader(stream) for item in row
                  if len(item.strip()) >= 32 and item.strip().isalnum()]
    if len(values) != 1:
        raise ValueError('请通过 TUSHARE_TOKEN 配置凭据')
    return values[0]


def save(path, value):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(value,ensure_ascii=False,indent=2))
    temp.replace(path)


def collect(root, fields, token, work, *, workers=1):
    root.mkdir(parents=True,exist_ok=True)
    requests = [dict(api=api, params=params, limit=limit, fields=fields[api]) for api,params,limit in work]
    plan = root / 'plan.json'
    if plan.exists() and json.loads(plan.read_text()) != requests:
        raise ValueError('采集目录已有其他请求计划')
    save(plan,requests)
    client = Collector(token, fields, root, retry_failed=True, interval=.55 if workers>1 else 1.3)
    results = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for item,result in zip(requests,pool.map(client.collect,requests,buffersize=workers)):
            results.append(result)
            if not result['complete']:
                print(item['api'],item['params'],result['status'],flush=True)
                if client.stop.is_set():
                    break
    save(root/'summary.json',dict(requests=len(requests),complete=sum(x['complete'] for x in results),results=results))
    return len(results)==len(requests) and all(r['complete'] for r in results)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--start',type=date.fromisoformat)
    parser.add_argument('--end',type=date.fromisoformat)
    parser.add_argument('--base',type=Path,help='从此基准的截止点开始自动延续')
    parser.add_argument('--candidate',type=Path,help='同时构建独立候选运行集')
    parser.add_argument('--precision-financials',action='store_true',
                        help='从 2009 年起覆盖各报告期在本次公告窗口的合并报表、利润和每股净资产')
    parser.add_argument('--out',type=Path,required=True)
    args=parser.parse_args()
    now=datetime.now(ZoneInfo('Asia/Shanghai'))
    latest=now.date() if now.hour >= (15 if args.end else 22) else now.date()-timedelta(days=1)
    if args.candidate and not args.base: parser.error('--candidate 需要 --base')
    meta = json.loads((args.base/'meta.json').read_bytes()) if args.base else None
    if not args.start:
        if not meta: parser.error('请指定 --start 或 --base')
        args.start=date.fromisoformat(meta.get('increment',{}).get('end',meta['calendar'][-1]))+timedelta(days=1)
    if not args.end: args.end=latest
    if args.base and args.start>args.end and args.end<=latest:
        print('基准已覆盖所选截止日');return 0
    if not args.start<=args.end<=latest:
        parser.error('请选择已收盘且完成日终数据发布的区间')
    root=args.out / (args.start.isoformat()+'_'+args.end.isoformat())
    root.mkdir(parents=True,exist_ok=True)
    with (root/'.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        fields=contracts(ROOT/'config/data-schemas'); token=credential()
        span={'start_date':args.start.strftime('%Y%m%d'),'end_date':args.end.strftime('%Y%m%d')}
        markets=['SSE','SZSE']
        calendars=[('trade_cal',dict(exchange=m,**span),6000) for m in markets]
        if not collect(root/'calendar',fields,token,calendars): return 2
        days={}
        for _,rows,_ in Archive(root/'calendar').observations('trade_cal'):
            for row in rows: days.setdefault(row['exchange'],{})[row['cal_date']]=int(row['is_open'])
        if days.get('SSE')!=days.get('SZSE') or len(days.get('SSE',{}))!=(args.end-args.start).days+1:
            raise ValueError('沪深交易日历缺失或冲突')
        if not any(days['SSE'].values()):
            print(json.dumps(dict(complete=True,trading_days=0,calendar_archive=str(root/'calendar'),
                deferred_until_next_session='休市期间的披露将在下次从原运行集截止日连续采集。'),ensure_ascii=False))
            return 0
        work=[('stock_basic',dict(exchange=m,list_status=status),6000)
              for m in ['SSE','SZSE','BSE'] for status in ['L','D','P']]
        for day,opened in sorted(days['SSE'].items()):
            if opened:
                work.extend((api,{'trade_date':day},LIMITS[api]) for api in DAY_APIS)
            work.extend(('dividend',{key:day},2000) for key in ('ann_date','imp_ann_date','ex_date'))
        work.append(('index_daily',dict(ts_code='000300.SH',**span),6000))
        ok=collect(root/'market',fields,token,work)
        from collect_precision_inputs import BALANCE
        fields.update(balancesheet_vip=BALANCE,
                      income_vip='ts_code,ann_date,f_ann_date,end_date,report_type,comp_type,n_income_attr_p,update_flag')
        quarters=[f'{year}{suffix}' for year in range(2009 if args.precision_financials else 2011,args.end.year+1)
                  for suffix in ('0331','0630','0930','1231') if f'{year}{suffix}'<=span['end_date']]
        # Earlier periods can have a new announcement inside the update window.
        filings=[(api,dict(period=period,**span),2000) for period in quarters
                 for api in ('balancesheet_vip','income_vip')]
        if args.precision_financials:
            # Actual publication can be years later than ann_date. A server-side
            # ann_date range loses those revisions. Filter the verified quarterly pages locally.
            fields['fina_indicator_vip']='ts_code,ann_date,end_date,update_flag,bps'
            filings=[(api,dict(period=period,report_type='1') if api!='fina_indicator_vip' else dict(period=period),2000)
                     for period in quarters for api in ('balancesheet_vip','income_vip','fina_indicator_vip')]
            (root/'financial').mkdir(exist_ok=True)
            save(root/'financial/visible-window.json',span)
        financial_ok=collect(root/'financial',fields,token,filings,workers=3 if args.precision_financials else 1)
        ok=ok and financial_ok
        if ok:
            reports = list(Archive(root/'calendar').observations('trade_cal'))
            before = next(row['pretrade_date'] for _, rows, _ in reports for row in rows
                          if row['exchange']=='SSE' and row['cal_date']==min(days['SSE']))
            fields['bak_basic']='trade_date,ts_code,name'
            continuity=[(a,{'trade_date':before},LIMITS[a]) for a in ('daily','adj_factor','daily_basic')]
            continuity += [('bak_basic',{'trade_date':d},6000) for d,opened in sorted(days['SSE'].items()) if opened]
            continuity += [('index_daily',dict(ts_code='000985.CSI',**span),6000)]
            ok=collect(root/'continuity',fields,token,continuity)
        if ok:
            indexes=[('index_daily',dict(ts_code=c,**span),6000) for c in ('H00300.CSI','H00985.CSI')]
            ok=collect(root/'return-indexes',fields,token,indexes)
        if ok and meta:
            prior = [d for d in meta['calendar'] if d.replace('-', '') < before][-2:]
            overlap = [(api, {'trade_date': d.replace('-', '')}, LIMITS[api])
                       for d in prior for api in ('daily', 'adj_factor')]
            if overlap:
                ok = collect(root/'factor-overlap', fields, token, overlap)
            if ok and meta.get('increment', {}).get('factor_rebased_on_three_identical_ohlc_and_relative_factors'):
                shared_days = [day.replace('-', '') for day in prior] + [before]
                requests = [('suspend_d', {'trade_date': day}, LIMITS['suspend_d']) for day in shared_days]
                ok = collect(root/'factor-overlap-halts', fields, token, requests)
        if ok:
            from stage_release_increment import build
            build(root)
            if args.candidate:
                from extend_release_runtime import build as extend
                extend(args.base.resolve(),root.resolve(),args.candidate.resolve())
        print(json.dumps(dict(complete=ok,trading_days=sum(days['SSE'].values()),market_requests=len(work),financial_requests=len(filings))),flush=True)
        return 0 if ok else 2


if __name__=='__main__':
    raise SystemExit(main())
