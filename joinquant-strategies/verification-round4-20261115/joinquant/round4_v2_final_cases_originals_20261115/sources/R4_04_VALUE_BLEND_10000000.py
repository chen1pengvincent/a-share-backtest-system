# Fourth-round independent JoinQuant reference. No local data is supplied.
from jqdata import *
from builtins import all,any,min,max,sum
import json,math,hashlib
CASE={'id': 'R4_04_VALUE_BLEND_10000000', 'case': {'id': 'R4_04_VALUE_BLEND', 'name': '双估值组合', 'family': '价值', 'frequency': 'quarterly', 'holdings': 10, 'window': 1, 'rule': '正PE_TTM和正PB_financial的横截面升序名次相加，分数小者优先选10只；不填补空值。'}, 'start': '2012-01-04', 'end': '2026-10-08', 'last_signal': '2026-09-30', 'initial_cash': 10000000, 'codes': ['000001.XSHE', '000060.XSHE', '000423.XSHE', '000623.XSHE', '000725.XSHE', '000800.XSHE', '000927.XSHE', '002001.XSHE', '002142.XSHE', '002405.XSHE', '600009.XSHG', '600031.XSHG', '600089.XSHG', '600125.XSHG', '600177.XSHG', '600256.XSHG', '600316.XSHG', '600395.XSHG', '600500.XSHG', '600549.XSHG', '600642.XSHG', '600717.XSHG', '600811.XSHG', '600879.XSHG', '600999.XSHG', '601111.XSHG', '601288.XSHG', '601558.XSHG', '601717.XSHG', '601898.XSHG'], 'security_ids': {'000001.XSHE': 'CN_A_SZ_SDB_1991', '000060.XSHE': 'VENDOR_IDENTITY_SZSE_000060_19970123', '000423.XSHE': 'VENDOR_IDENTITY_SZSE_000423_19960729', '000623.XSHE': 'VENDOR_IDENTITY_SZSE_000623_19961028', '000725.XSHE': 'VENDOR_IDENTITY_SZSE_000725_20010112', '000800.XSHE': 'VENDOR_IDENTITY_SZSE_000800_19970618', '000927.XSHE': 'VENDOR_IDENTITY_SZSE_000927_19990727', '002001.XSHE': 'VENDOR_IDENTITY_SZSE_002001_20040625', '002142.XSHE': 'VENDOR_IDENTITY_SZSE_002142_20070719', '002405.XSHE': 'VENDOR_IDENTITY_SZSE_002405_20100518', '600009.XSHG': 'VENDOR_IDENTITY_SSE_600009_19980218', '600031.XSHG': 'VENDOR_IDENTITY_SSE_600031_20030703', '600089.XSHG': 'VENDOR_IDENTITY_SSE_600089_19970618', '600125.XSHG': 'VENDOR_IDENTITY_SSE_600125_19980511', '600177.XSHG': 'VENDOR_IDENTITY_SSE_600177_19981119', '600256.XSHG': 'VENDOR_IDENTITY_SSE_600256_20000526', '600316.XSHG': 'VENDOR_IDENTITY_SSE_600316_20001215', '600395.XSHG': 'VENDOR_IDENTITY_SSE_600395_20010531', '600500.XSHG': 'VENDOR_IDENTITY_SSE_600500_20000301', '600549.XSHG': 'VENDOR_IDENTITY_SSE_600549_20021107', '600642.XSHG': 'VENDOR_IDENTITY_SSE_600642_19930416', '600717.XSHG': 'VENDOR_IDENTITY_SSE_600717_19960614', '600811.XSHG': 'VENDOR_IDENTITY_SSE_600811_19940106', '600879.XSHG': 'VENDOR_IDENTITY_SSE_600879_19951115', '600999.XSHG': 'VENDOR_IDENTITY_SSE_600999_20091117', '601111.XSHG': 'VENDOR_IDENTITY_SSE_601111_20060818', '601288.XSHG': 'VENDOR_IDENTITY_SSE_601288_20100715', '601558.XSHG': 'VENDOR_IDENTITY_SSE_601558_20110113', '601717.XSHG': 'VENDOR_IDENTITY_SSE_601717_20100803', '601898.XSHG': 'VENDOR_IDENTITY_SSE_601898_20080201'}, 'output_prefix': 'round4_v2_R4_04_VALUE_BLEND_10000000_46329d1c6a67', 'run_token': '46329d1c6a67', 'source_build_sha256': '8df1c620376f82a9a341584abef0ea84fbdba95978ee8bbb621e90aa91e8f8f5', 'preregistration_sha256': '5d31e4f2a0a16ab99896d6f57fabda97e4bab73e062aaba0959f2f2a23ef17af', 'export_revision': 'UTF8_CHUNK_LIMIT_FIX_ONLY'}
"""Registered, pure signal rules shared by two independent data adapters.

Only information through the decision date is accepted. This module does not
read files, accounts, future rows, production code, or platform result lists.
"""
from decimal import Decimal

def number(value):
    if value is None:
        return None
    result=Decimal(str(value))
    return result if result.is_finite() else None

def week_number(day):
    y,m,d=[int(x) for x in day.split('-')]
    p=y-1
    days=365*p+p//4-p//100+p//400
    lengths=[31,28+int(y%4==0 and (y%100!=0 or y%400==0)),31,30,31,30,31,31,30,31,30,31]
    return (days+sum(lengths[:m-1])+d-1)//7

def is_rebalance(day, previous_day, frequency):
    if previous_day is None or frequency=='daily':
        return True
    if frequency=='weekly':
        return week_number(day)!=week_number(previous_day)
    return (day[:4],(int(day[5:7])-1)//3)!=(previous_day[:4],(int(previous_day[5:7])-1)//3)

def select(case, day, securities, current, history, membership):
    scores=[]; rejected={}; value_rows=[]
    for sid in securities:
        row=current.get(sid)
        if not row or row.get('suspended') is not False or row.get('st') is not False or row.get('delisting') is not False or membership.get(sid)!='included':
            rejected[sid]='not_eligible_or_unknown_status';continue
        close=number(row.get('close'))
        if close is None or close<=0:
            rejected[sid]='close_missing';continue
        key=case['id']
        if key=='R4_04_VALUE_BLEND':
            pe=number(row.get('pe_ttm'));pb=number(row.get('pb_financial'))
            if pe is None or pb is None or min(pe,pb)<=0:
                rejected[sid]='positive_PE_and_PB_required';continue
            value_rows.append((sid,pe,pb));continue
        rows=[r for r in (history.get(sid) or []) if r['date']<=day and r.get('suspended') is False][-case['window']:]
        if len(rows)<case['window'] or rows[-1]['date']!=day:
            rejected[sid]='insufficient_effective_history';continue
        prices=[]
        for r in rows:
            c=number(r.get('close'));factor=number(r.get('adj_factor'))
            if c is None or factor is None or c<=0 or factor<=0:
                break
            prices.append(c*factor)
        if len(prices)!=len(rows):
            rejected[sid]='history_value_missing';continue
        if key=='R4_01_CHANNEL55':
            score=prices[-1]/max(prices[:-1])
        elif key=='R4_02_RSI2':
            changes=[prices[i+1]-prices[i] for i in range(2)]
            gains=sum(max(v,Decimal(0)) for v in changes)
            losses=sum(max(-v,Decimal(0)) for v in changes)
            if gains+losses==0:
                rejected[sid]='flat_RSI_denominator';continue
            score=-gains/(gains+losses)
        elif key=='R4_03_REV5':
            score=-(prices[-1]/prices[0]-1)
        elif key=='R4_05_DOWNSIDE60':
            returns=[prices[i+1]/prices[i]-1 for i in range(60)]
            score=-sum(min(v,Decimal(0))**2 for v in returns)/60
        elif key=='R4_06_VOLUME_EVENT':
            volumes=[number(r.get('volume')) for r in rows]
            if any(v is None or v<0 for v in volumes) or sum(volumes[:-1])<=0:
                rejected[sid]='volume_missing_or_zero_baseline';continue
            score=volumes[-1]*20/sum(volumes[:-1])
        elif key=='R4_07_ROT120_20':
            score=prices[-21]/prices[0]-1
        elif key=='R4_08_RANGE20':
            span=max(prices)-min(prices)
            if span==0:
                rejected[sid]='zero_price_range';continue
            score=-(prices[-1]-min(prices))/span
        else:
            raise ValueError('Unknown registered strategy')
        scores.append((score,sid))
    if case['id']=='R4_04_VALUE_BLEND':
        pe_rank={r[0]:i+1 for i,r in enumerate(sorted(value_rows,key=lambda r:(r[1],r[0])))}
        pb_rank={r[0]:i+1 for i,r in enumerate(sorted(value_rows,key=lambda r:(r[2],r[0])))}
        scores=[(Decimal(-pe_rank[sid]-pb_rank[sid]),sid) for sid,pe,pb in value_rows]
    scores.sort(key=lambda r:(-r[0],r[1]))
    return dict(selected=[r[1] for r in scores[:case['holdings']]], scores=[[str(r[0]),r[1]] for r in scores], rejected=rejected)

def evaluate(context, parameters, state):
    day=context['date']
    if day>parameters['last_signal']:
        return {'candidates':[],'exits':[],'state':{'rebalance':False,'selected':(state or {}).get('selected',[])}}
    visible=[d for d in context['calendar_through_date'] if d>=parameters['signal_start']]
    previous=visible[-2] if len(visible)>1 else None
    case=parameters['case']
    if not is_rebalance(day,previous,case['frequency']):
        return {'candidates':[],'exits':[],'state':{'date':day,'rebalance':False,'selected':(state or {}).get('selected',[])}}
    result=select(case,day,context['securities'],context['current'],context['history'],
                  {sid:context['membership'][sid]['status'] for sid in context['securities']})
    state=dict(result,date=day,rebalance=True)
    weight=str(Decimal(1)/len(result['selected'])) if result['selected'] else '0'
    score_by={sid:score for score,sid in result['scores']}
    candidates=[]
    if context['phase']=='new_opportunities':
        for sid in result['selected']:
            bar=context['current'][sid]
            candidates.append({'security_id':sid,'score':score_by[sid],'target_weight':weight,
                'anchors':{'signal_date':day,'signal_low':bar['low'],'signal_close':bar['close']},'reason':case['id']})
    # The unchanged opening-target engine owns all reductions and additions.
    return {'candidates':candidates,'exits':[],'state':state}


def clean(value):
    if isinstance(value,dict):return {str(k):clean(v) for k,v in value.items()}
    if isinstance(value,(list,tuple)):return [clean(v) for v in value]
    if hasattr(value,'item'):return clean(value.item())
    if isinstance(value,float):return value if math.isfinite(value) else None
    if isinstance(value,(str,int,bool)) or value is None:return value
    return str(value)

def initialize(context):
    set_option('use_real_price',True)
    set_option('avoid_future_data',True)
    set_option('order_volume_ratio',1)
    set_slippage(PriceRelatedSlippage(0.0015))
    set_order_cost(OrderCost(open_tax=0,close_tax=0.0005,open_commission=0.0001,close_commission=0.0001,min_commission=5),type='stock')
    set_benchmark('000300.XSHG')
    g.daily=[];g.signals=[];g.orders=[];g.trades=[];g.input_batches=[]
    g.history={sid:[] for sid in CASE['security_ids'].values()}
    g.pending=None;g.previous_day=None;g.started=False
    run_daily(execute_targets,time='09:30')
    run_daily(after_close,time='after_close')

def place(context,code,target):
    before=context.portfolio.available_cash
    o=order_target_value(code,target)
    after=context.portfolio.available_cash
    g.orders.append(dict(date=str(context.current_dt.date()),code=code,target_value=target,
        cash_before=str(before),cash_after=str(after),order_id=str(o.order_id) if o else None,
        amount=int(o.amount) if o else None,filled=int(o.filled) if o else None,
        price=str(o.price) if o else None,status=str(o.status) if o else None,
        is_buy=bool(o.is_buy) if o else None))

def execute_targets(context):
    if g.pending is None:return
    selected=g.pending
    for code in sorted(context.portfolio.positions):
        if code not in selected:place(context,code,0)
    if selected:
        target=context.portfolio.total_value/len(selected)
        for code in sorted(selected,key=lambda c:(context.portfolio.positions[c].value<=target,c)):
            place(context,code,target)
    g.pending=None

def price_batch(day):
    options=dict(end_date=day,frequency='daily',skip_paused=False,panel=False)
    if not g.started:options['start_date']='2010-11-01'
    else:options['count']=1
    raw=get_price(CASE['codes'],fields=['close','high','low','volume','paused'],fq=None,**options)
    factors=get_price(CASE['codes'],fields=['factor'],fq='post',**options)
    rawrows=raw.to_dict('records');factorrows=factors.to_dict('records')
    fmap={(str(r['time'].date()),r['code']):r['factor'] for r in factorrows}
    rows=[]
    for r in rawrows:
        date=str(r['time'].date());sid=CASE['security_ids'][r['code']]
        row=dict(date=date,security_id=sid,code=r['code'],close=clean(r['close']),high=clean(r['high']),low=clean(r['low']),
                 volume=clean(r['volume']),adj_factor=clean(fmap.get((date,r['code']))),
                 suspended=bool(r['paused']) if math.isfinite(float(r['paused'])) else None)
        rows.append(row)
        if row['suspended'] is False:
            g.history[sid].append(row)
            g.history[sid]=g.history[sid][-CASE['case']['window']:]
    g.started=True
    g.input_batches.append(dict(observed_on=day,kind='raw_prices_and_post_factors',rows=rows))
    return {r['security_id']:r for r in rows if r['date']==day}

def after_close(context):
    day=str(context.current_dt.date())
    g.daily.append(dict(date=day,equity=str(context.portfolio.total_value),cash=str(context.portfolio.available_cash),
        holdings_value=str(context.portfolio.positions_value),positions={c:dict(quantity=int(p.total_amount),
        closeable_quantity=int(p.closeable_amount),price=str(p.price),value=str(p.value))
        for c,p in context.portfolio.positions.items() if p.total_amount>0}))
    for key,t in get_trades().items():
        g.trades.append(dict(trade_id=day+':'+str(key),order_id=str(t.order_id),date=day,code=t.security,
                             quantity=int(t.amount),price=str(t.price),time=str(t.time)))
    if day>CASE['last_signal'] or day==CASE['end']:
        if day==CASE['end']:export_result()
        return
    current=price_batch(day)
    rebalance=is_rebalance(day,g.previous_day,CASE['case']['frequency'])
    g.previous_day=day
    if not rebalance:return
    listed=set(get_all_securities(types=['stock'],date=day).index)
    cd=get_current_data();membership={};statuses=[]
    for code,sid in CASE['security_ids'].items():
        included=code in listed
        membership[sid]='included' if included else 'excluded'
        if sid in current:
            current[sid]['st']=bool(cd[code].is_st) if included else None
            current[sid]['delisting']=('退' in str(cd[code].name)) if included else None
            statuses.append(dict(security_id=sid,code=code,membership=membership[sid],st=current[sid]['st'],delisting=current[sid]['delisting']))
    g.input_batches.append(dict(observed_on=day,kind='membership_and_flags',rows=statuses))
    if CASE['case']['id']=='R4_04_VALUE_BLEND':
        q=query(valuation.code,valuation.pe_ratio,valuation.pb_ratio).filter(valuation.code.in_(CASE['codes']))
        financial=get_fundamentals(q,date=day).to_dict('records')
        g.input_batches.append(dict(observed_on=day,kind='native_PE_TTM_PB',rows=clean(financial)))
        for r in financial:
            sid=CASE['security_ids'][r['code']]
            if sid in current:
                current[sid]['pe_ttm']=clean(r['pe_ratio']);current[sid]['pb_financial']=clean(r['pb_ratio'])
    result=select(CASE['case'],day,sorted(CASE['security_ids'].values()),current,g.history,membership)
    inverse={sid:code for code,sid in CASE['security_ids'].items()}
    selected=[inverse[sid] for sid in result['selected']]
    g.signals.append(dict(date=day,selected=selected,security_ids=result['selected'],scores=result['scores'],
                          rejected=result['rejected'],rebalance=True))
    g.pending=selected

def write_chunks(path,obj):
    content=json.dumps(clean(obj),ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)
    for i,start in enumerate(range(0,len(content),512*1024)):
        write_file(path,content[start:start+512*1024],append=i>0)

def export_result():
    write_chunks(CASE['output_prefix']+'_result.json',dict(schema_version='round4-native-rotation-v1',metadata=CASE,
        run_complete=g.daily[-1]['date']==CASE['end'],daily=g.daily,signal_trace=g.signals,orders=g.orders,trades=g.trades))
    write_chunks(CASE['output_prefix']+'_inputs.json',dict(metadata=CASE,batches=g.input_batches))
    log.info('ROUND4_DONE '+json.dumps(dict(case=CASE['id'],days=len(g.daily),trades=len(g.trades),equity=g.daily[-1]['equity'])))
