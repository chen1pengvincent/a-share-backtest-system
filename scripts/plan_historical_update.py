"""Generate immutable update plans and cutoffs; never perform market requests."""
import argparse
from datetime import date,datetime,timedelta,timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import json

from lqw.data import canonical
from lqw.historical_data import sha_file
from lqw.historical_update import VERSION,checked_plan,latest_closed,checked_latest_evidence
from lqw.multiyear_provider import PROGRAMME,validate_tushare,now,digest


def save(path,value):
    path=Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('xb') as stream:stream.write(canonical(value))


def dates(start,end):
    first,last=date.fromisoformat(start),date.fromisoformat(end)
    if first>last:raise ValueError('START_AFTER_END')
    return [(first+timedelta(days=i)).isoformat() for i in range((last-first).days+1)]


def primary(directories,api):
    result=[];seen=set()
    for directory in directories:
        for path in sorted(Path(directory).glob('*.json')):
            value=json.loads(path.read_bytes())
            if value.get('call',{}).get('api')!=api or value.get('id') in seen:continue
            if value.get('status') not in ('accepted','accepted_empty'):continue
            if value.get('id')!=digest(canonical({key:item for key,item in value.items() if key!='id'})):
                raise ValueError('RECEIPT_CONTENT_CHANGED')
            validate_tushare(value,path.parent,value['call'])
            if value['result']['at_limit']:raise ValueError('TRUNCATED_CALENDAR_SOURCE')
            result.append((path.resolve(),value));seen.add(value['id'])
    return result


def calendar_days(originals,start,end):
    calendars={exchange:{} for exchange in ('SSE','SZSE')}
    for _,source in originals:
        for row in source['result']['rows']:
            exchange=row['exchange'];day=row['cal_date'];day=day[:4]+'-'+day[4:6]+'-'+day[6:]
            if exchange not in calendars or not start<=day<=end:continue
            previous=calendars[exchange].get(day)
            if type(row['is_open']) is not int or row['is_open'] not in (0,1) or previous is not None and previous!=row['is_open']:
                raise ValueError('CALENDAR_CONFLICT_OR_UNKNOWN')
            calendars[exchange][day]=row['is_open']
    expected=set(dates(start,end))
    if any(set(calendar)!=expected for calendar in calendars.values()):raise ValueError('CALENDAR_DATE_GAP')
    return sorted({day for calendar in calendars.values() for day,opened in calendar.items() if opened})


def plan(requests,reason,output_bytes,**metadata):
    value={'schema_version':VERSION,'programme_sha256':PROGRAMME,'observe_not_before':now(),
           'reason':reason,'requests':requests,'maximum_output_bytes':output_bytes,
           'account_qualification_granted':False,**metadata}
    checked_plan(value)
    return value


def request(api,params,limit,refresh=False):
    return {'provider':'tushare','request':{'api':api,'params':params,'limit':limit},'refresh':refresh}


def main():
    parser=argparse.ArgumentParser(description='仅生成计划；原始请求由 update_historical_data 显式执行')
    commands=parser.add_subparsers(dest='mode',required=True)
    calendar=commands.add_parser('calendar');calendar.add_argument('--start');calendar.add_argument('--end')
    cutoff=commands.add_parser('cutoff');cutoff.add_argument('--primary',action='append',type=Path,required=True)
    market=commands.add_parser('market');market.add_argument('--primary',action='append',type=Path,required=True)
    market.add_argument('--start',required=True);market.add_argument('--end',required=True)
    market.add_argument('--latest',type=Path,required=True)
    market.add_argument('--refresh',action='store_true');market.add_argument('--include-master',action='store_true')
    market.add_argument('--security',action='append',default=[])
    refine=commands.add_parser('refine');refine.add_argument('--receipt',type=Path,required=True)
    for command in (calendar,market,refine):
        command.add_argument('--reason',required=True)
        command.add_argument('--maximum-output-bytes',type=int,default=2*1024**3)
    for command in (calendar,cutoff,market,refine):command.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    if args.mode=='calendar':
        today=datetime.now(timezone.utc).astimezone(ZoneInfo('Asia/Shanghai')).date()
        start=args.start or (today-timedelta(days=31)).isoformat();end=args.end or (today+timedelta(days=1)).isoformat()
        dates(start,end)
        value=plan([request('trade_cal',{'exchange':exchange,'start_date':start.replace('-',''),'end_date':end.replace('-','')},6000,True)
                    for exchange in ('SSE','SZSE')],args.reason,args.maximum_output_bytes,
                   bse_calendar='not_certified_by_SSE_or_SZSE',requested_start=start,requested_end=end)
    elif args.mode=='cutoff':
        originals=primary(args.primary,'trade_cal');observations=[]
        for exchange in ('SSE','SZSE'):
            candidates=[(path,source) for path,source in originals if source['call']['params'].get('exchange')==exchange]
            if not candidates:raise ValueError('LATEST_CALENDAR_EXCHANGE_MISSING')
            path,source=max(candidates,key=lambda pair:datetime.fromisoformat(pair[1]['finished_at']).timestamp())
            observation=latest_closed(source['result']['rows'],source['finished_at'],exchange=exchange)
            observations.append({**observation,'receipt_id':source['id'],'receipt':{'path':str(path),'sha256':sha_file(path)}})
        if len({item['last_closed_day'] for item in observations})!=1:raise ValueError('EXCHANGE_CUTOFF_DISAGREEMENT')
        value={'latest_closed_day':observations[0]['last_closed_day'],'observations':observations,
               'bse_calendar':'not_verified','checked_through_observation_not_future_closes':True}
    elif args.mode=='market':
        latest=json.loads(args.latest.read_bytes())
        checked_latest_evidence(latest)
        if args.end>latest['latest_closed_day']:raise ValueError('REQUEST_EXCEEDS_VERIFIED_CUTOFF')
        originals=primary(args.primary,'trade_cal');days=calendar_days(originals,args.start,args.end)
        requests=[]
        for day in days:
            requests.extend(request(api,{'trade_date':day.replace('-','')},limit,args.refresh)
                            for api,limit in [('daily',6000),('adj_factor',6000),('stk_limit',5800),('stock_st',1000)])
        months={day[:7] for day in days}
        for month in sorted(months):
            month_days=[day for day in days if day.startswith(month)]
            requests.append(request('suspend_d',{'start_date':month_days[0].replace('-',''),'end_date':month_days[-1].replace('-','')},5000,args.refresh))
        requests.append(request('index_daily',{'ts_code':'000300.SH','start_date':args.start.replace('-',''),'end_date':args.end.replace('-','')},6000,args.refresh))
        if args.include_master:
            requests.extend(request('stock_basic',{'list_status':status},6000,True) for status in ('L','D','P'))
        for code in sorted(set(args.security)):
            requests.extend(request(api,{'ts_code':code},limit,args.refresh) for api,limit in [('namechange',1000),('dividend',2000)])
        value=plan(requests,args.reason,args.maximum_output_bytes,dates=days,requested_start=args.start,requested_end=args.end,
                   latest_evidence={'path':str(args.latest.resolve()),'sha256':sha_file(args.latest)},
                   calendar_sources=[{'path':str(path),'sha256':sha_file(path)} for path,_ in originals],
                   unknown_BSE_calendar_retained=True)
    else:
        source=json.loads(args.receipt.read_bytes());call=source['call']
        if source.get('id')!=digest(canonical({key:item for key,item in source.items() if key!='id'})):
            raise ValueError('RECEIPT_CONTENT_CHANGED')
        validate_tushare(source,args.receipt.parent,call)
        if call['api']!='suspend_d' or not source['result']['at_limit']:
            raise ValueError('ONLY_CONFIRMED_TRUNCATED_SUSPENSION_RANGE_CAN_BE_SPLIT')
        p=call['params'];start=p['start_date'];end=p['end_date']
        days=dates(start[:4]+'-'+start[4:6]+'-'+start[6:],end[:4]+'-'+end[4:6]+'-'+end[6:])
        if len(days)<2:raise ValueError('SINGLE_DAY_TRUNCATION_REQUIRES_DIFFERENT_PARTITION_DESIGN')
        middle=len(days)//2
        requests=[request('suspend_d',{**p,'start_date':part[0].replace('-',''),'end_date':part[-1].replace('-','')},call['limit'],
                          refresh=call.get('observation_version') is not None)
                  for part in (days[:middle],days[middle:])]
        value=plan(requests,args.reason,args.maximum_output_bytes,
                   parent_original={'path':str(args.receipt.resolve()),'sha256':sha_file(args.receipt),'id':source['id']},
                   incomplete_parent_preserved=True)
    save(args.output,value)
    print(json.dumps({'output':str(args.output),'network_requests':0,
                      'requests':len(value.get('requests',[])),'latest_closed_day':value.get('latest_closed_day')},ensure_ascii=False))


if __name__=='__main__':main()
