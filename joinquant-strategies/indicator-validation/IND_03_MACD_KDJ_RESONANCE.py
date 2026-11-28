from jqdata import *
from builtins import min,max,sum,any,all
import json,math,hashlib,zlib,base64
CASE={'id': 'IND_03_MACD_KDJ_RESONANCE', 'security_ids': {'000001.XSHE': 'CN_A_SZ_SDB_1991', '600009.XSHG': 'VENDOR_IDENTITY_SSE_600009_19980218', '600031.XSHG': 'VENDOR_IDENTITY_SSE_600031_20030703', '600089.XSHG': 'VENDOR_IDENTITY_SSE_600089_19970618', '600125.XSHG': 'VENDOR_IDENTITY_SSE_600125_19980511', '600177.XSHG': 'VENDOR_IDENTITY_SSE_600177_19981119', '600256.XSHG': 'VENDOR_IDENTITY_SSE_600256_20000526', '600316.XSHG': 'VENDOR_IDENTITY_SSE_600316_20001215', '600395.XSHG': 'VENDOR_IDENTITY_SSE_600395_20010531', '600500.XSHG': 'VENDOR_IDENTITY_SSE_600500_20000301', '600549.XSHG': 'VENDOR_IDENTITY_SSE_600549_20021107', '600642.XSHG': 'VENDOR_IDENTITY_SSE_600642_19930416', '600717.XSHG': 'VENDOR_IDENTITY_SSE_600717_19960614', '600811.XSHG': 'VENDOR_IDENTITY_SSE_600811_19940106', '600879.XSHG': 'VENDOR_IDENTITY_SSE_600879_19951115', '600999.XSHG': 'VENDOR_IDENTITY_SSE_600999_20091117', '601111.XSHG': 'VENDOR_IDENTITY_SSE_601111_20060818', '601288.XSHG': 'VENDOR_IDENTITY_SSE_601288_20100715', '601558.XSHG': 'VENDOR_IDENTITY_SSE_601558_20110113', '601717.XSHG': 'VENDOR_IDENTITY_SSE_601717_20100803', '601898.XSHG': 'VENDOR_IDENTITY_SSE_601898_20080201', '000060.XSHE': 'VENDOR_IDENTITY_SZSE_000060_19970123', '000423.XSHE': 'VENDOR_IDENTITY_SZSE_000423_19960729', '000623.XSHE': 'VENDOR_IDENTITY_SZSE_000623_19961028', '000725.XSHE': 'VENDOR_IDENTITY_SZSE_000725_20010112', '000800.XSHE': 'VENDOR_IDENTITY_SZSE_000800_19970618', '000927.XSHE': 'VENDOR_IDENTITY_SZSE_000927_19990727', '002001.XSHE': 'VENDOR_IDENTITY_SZSE_002001_20040625', '002142.XSHE': 'VENDOR_IDENTITY_SZSE_002142_20070719', '002405.XSHE': 'VENDOR_IDENTITY_SZSE_002405_20100518', '600000.XSHG': 'CN_A_SH_600000_19991110', '600030.XSHG': 'CN_A_SH_600030_20030106', '600019.XSHG': 'VENDOR_IDENTITY_SSE_600019_20001212', '600028.XSHG': 'VENDOR_IDENTITY_SSE_600028_20010808', '600036.XSHG': 'VENDOR_IDENTITY_SSE_600036_20020409', '600519.XSHG': 'VENDOR_IDENTITY_SSE_600519_20010827', '601398.XSHG': 'VENDOR_IDENTITY_SSE_601398_20061027', '601857.XSHG': 'VENDOR_IDENTITY_SSE_601857_20071105', '601988.XSHG': 'VENDOR_IDENTITY_SSE_601988_20060705'}, 'codes': ['000001.XSHE', '000060.XSHE', '000423.XSHE', '000623.XSHE', '000725.XSHE', '000800.XSHE', '000927.XSHE', '002001.XSHE', '002142.XSHE', '002405.XSHE', '600000.XSHG', '600009.XSHG', '600019.XSHG', '600028.XSHG', '600030.XSHG', '600031.XSHG', '600036.XSHG', '600089.XSHG', '600125.XSHG', '600177.XSHG', '600256.XSHG', '600316.XSHG', '600395.XSHG', '600500.XSHG', '600519.XSHG', '600549.XSHG', '600642.XSHG', '600717.XSHG', '600811.XSHG', '600879.XSHG', '600999.XSHG', '601111.XSHG', '601288.XSHG', '601398.XSHG', '601558.XSHG', '601717.XSHG', '601857.XSHG', '601898.XSHG', '601988.XSHG'], 'end': '2026-10-08', 'last_signal': '2026-10-07', 'case': {'id': 'IND_03_MACD_KDJ_RESONANCE', 'frequency': 'weekly', 'holdings': 5, 'window': 1}, 'output_prefix': 'indicator_check_20261127_IND_03_MACD_KDJ_RESONANCE'}
"""Causal daily and completed ISO-week indicators for OHLC, volume in shares and amount in yuan."""
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP


def week_key(day):
    year, week, _ = datetime.strptime(day,"%Y-%m-%d").date().isocalendar()
    return year, week


def anchored_price(raw, factor, anchor, mode='precise'):
    if mode not in ('precise','jq_pre_2dp'):
        raise ValueError('未知复权价格模式')
    raw,factor,anchor=(Decimal(str(x)) for x in (raw,factor,anchor))
    if min(raw,factor,anchor)<=0 or not all(v.is_finite() for v in (raw,factor,anchor)):
        raise ValueError('价格和复权锚点应为正数')
    answer=raw*factor/anchor
    return answer if mode=='precise' else answer.quantize(Decimal('0.01'),rounding=ROUND_HALF_UP)


def merge_bar(bar, item):
    if bar is None:return dict(item)
    return dict(date=item['date'],open=bar['open'],high=max(bar['high'],item['high']),
                low=min(bar['low'],item['low']),close=item['close'],
                volume=bar['volume']+item['volume'],amount=bar['amount']+item['amount'])


def weekly_bars(rows, decision_day, anchor, *, mode='precise', include_current=False):
    """Previous calendar weeks by default. include_current emits a through-T partial bar."""
    result=[];last_week=None;current=None
    for row in rows:
        if row['date']>decision_day:break
        if row.get('suspended') is True:continue
        if row.get('suspended') is not False:raise ValueError('未证实交易状态')
        w=week_key(row['date'])
        if not include_current and w==week_key(decision_day):continue
        if last_week!=w:
            if current is not None:result.append(current)
            current=None;last_week=w
        item={k:anchored_price(row[k],row['adj_factor'],anchor,mode) for k in ('open','high','low','close')}
        item.update(date=row['date'],volume=row['volume'],amount=row['amount'])
        current=merge_bar(current,item)
    if current is not None:result.append(current)
    return result


def initial_recursive():
    return dict(highs=[],lows=[],k=50.0,d=50.0,rsv=50.0,n=0,fast=None,slow=None,dea=0.0)


def update_recursive(state, bar):
    """Explicit convention: full nine-bar window, last valid RSV (neutral 50 before first)."""
    highs,lows=state['highs'],state['lows'];h,l,c=(float(bar[k]) for k in ('high','low','close'))
    highs.append(h);lows.append(l)
    if len(highs)>9:highs.pop(0);lows.pop(0)
    state['n']+=1
    if state['fast'] is None:state['fast']=state['slow']=c
    else:
        state['fast']+=(2.0/13)*(c-state['fast'])
        state['slow']+=(2.0/27)*(c-state['slow'])
    dif=state['fast']-state['slow'];state['dea']+=.2*(dif-state['dea'])
    j=None
    if len(highs)==9:
        high,low=max(highs),min(lows)
        if high>low:state['rsv']=100.0*(c-low)/(high-low)
        state['k']=(2*state['k']+state['rsv'])/3
        state['d']=(2*state['d']+state['k'])/3
        j=3*state['k']-2*state['d']
    return dict(k=state['k'] if j is not None else None,d=state['d'] if j is not None else None,
                j=j,dif=dif,dea=state['dea'],bars=state['n'])


class TechnicalStream:
    """The positive common price scale cancels in RSV. Divide MACD by the decision factor."""
    def __init__(self):
        self.daily=initial_recursive();self.weekly=initial_recursive()
        self.week=None;self.week_bar=None;self.last_week=None;self.last_date=None
    def add(self,row):
        day=row['date']
        if self.last_date and day<=self.last_date:raise ValueError('日线重复或乱序')
        self.last_date=day;w=week_key(day)
        if self.week!=w:
            if self.week_bar is not None:self.last_week=update_recursive(self.weekly,self.week_bar)
            self.week=w;self.week_bar=None
        factor=float(row['adj_factor'])
        if factor<=0:raise ValueError('无有效复权因子')
        item={k:float(row[k])*factor for k in ('open','high','low','close')}
        if min(item.values())<=0:raise ValueError('无有效价格')
        item.update(date=day,volume=row['volume'],amount=row['amount'])
        current=update_recursive(self.daily,item);self.week_bar=merge_bar(self.week_bar,item)
        return current
    def completed_week(self):
        # Preview the current week only at an independently scheduled last market session.
        if self.week_bar is None:return self.last_week
        state=dict(self.weekly,highs=list(self.weekly['highs']),lows=list(self.weekly['lows']))
        return update_recursive(state,self.week_bar)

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
    g.tech={sid:TechnicalStream() for sid in CASE['security_ids'].values()}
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


from datetime import timedelta
def clean_number(v):
    return float(v) if v is not None and math.isfinite(float(v)) else None

def record_prices(day):
    symbols=[c for c in CASE['codes'] if not c.startswith('T')]
    opts={'end_date':day,'frequency':'daily','skip_paused':False,'panel':False}
    if not g.started:opts['start_date']='2010-11-01'
    else:opts['count']=1
    df=get_price(symbols,fields=['open','high','low','close','volume','money','paused'],fq=None,**opts)
    fac=get_price(symbols,fields=['factor'],fq='post',**opts)
    factor={(str(r['time'].date()),r['code']):clean_number(r['factor']) for r in fac.to_dict('records')}
    values={}
    for r in sorted(df.to_dict('records'),key=lambda r:(r['time'],r['code'])):
        dt=str(r['time'].date());code=r['code'];sid=CASE['security_ids'][code];f=factor.get((dt,code))
        if not f or clean_number(r['paused'])!=0 or not all(clean_number(r[k]) is not None and r[k]>0 for k in ('open','high','low','close')):continue
        stream=g.tech[sid];item={k:float(r[k]) for k in ('open','high','low','close')}
        item.update(date=dt,volume=float(r['volume']),amount=float(r['money']),adj_factor=f)
        daily=stream.add(item)
        if dt==day:values[code]=(daily,stream.completed_week(),f)
    g.started=True
    return values

def after_close(context):
    day=str(context.current_dt.date())
    if g.daily and day[:7]!=g.daily[-1]['date'][:7]:flush_records()
    g.daily.append(dict(date=day,equity=str(context.portfolio.total_value),cash=str(context.portfolio.available_cash),
        holdings_value=str(context.portfolio.positions_value),positions={c:dict(quantity=int(p.total_amount),closeable_quantity=int(p.closeable_amount),price=str(p.price),value=str(p.value)) for c,p in context.portfolio.positions.items() if p.total_amount>0}))
    for key,t in get_trades().items():
        g.trades.append(dict(trade_id=day+':'+str(key),order_id=str(t.order_id),date=day,code=t.security,quantity=int(t.amount),price=str(t.price),time=str(t.time)))
    if day==CASE['end']:
        flush_records();log.info('INDICATOR_DONE '+day);return
    if not g.started:
        from jqlib import technical_analysis as ta
        import inspect
        for name in ('KDJ','KD','MACD','RSI','BOLL','MA','EMA','STD'):
            f=getattr(ta,name,None)
            if callable(f):
                try:log.info('INDICATOR_LIBRARY '+name+' '+str(inspect.signature(f))+' '+str(f(['000001.XSHE'],check_date=str(context.previous_date)[:10])))
                except Exception as exc:log.info('INDICATOR_LIBRARY '+name+' '+str(exc)[:160])
    values=record_prices(day)
    next_days=get_trade_days(start_date=context.current_dt.date(),end_date=context.current_dt.date()+timedelta(days=16))
    next_date=next((str(v)[:10] for v in next_days if str(v)[:10]>day),None)
    weekend=next_date is not None and week_key(day)!=week_key(next_date)
    if CASE['case']['frequency']=='weekly' and not weekend:return
    members=set(get_all_securities(types=['stock'],date=day).index)
    current=get_current_data();ranks=[];values_out={}
    for code,(d,w,f) in values.items():
        if code not in members or current[code].is_st or '退' in str(current[code].name):continue
        sid=CASE['security_ids'][code];family=CASE['id']
        j=w['j'] if family=='IND_02_KDJ_WEEKLY' and w else d['j']
        if family=='IND_02_KDJ_WEEKLY' and not w:j=None
        if j is None or family=='IND_03_MACD_KDJ_RESONANCE' and (not w or w['bars']<26 or w['dif']<=w['dea']):continue
        ranks.append((j,sid,code));values_out[sid]=[d['j'],w['j'] if w else None,w['dif']/f if w else None,w['dea']/f if w else None]
    ranks.sort();selected=[v[2] for v in ranks[:5]]
    g.signals.append(dict(date=day,selected=selected,security_ids=[v[1] for v in ranks[:5]],scores=[[str(-v[0]),v[1]] for v in ranks],indicators=values_out,rebalance=True))
    g.pending=selected

def flush_records():
    # One immutable compressed month per strategy, with a source hash also emitted in ordinary logs.
    period=g.daily[-1]['date'][:7];tag=CASE['output_prefix']+'_'+period
    obj=dict(daily=g.daily,orders=g.orders,trades=g.trades,signal_trace=g.signals)
    raw=json.dumps(clean(obj),ensure_ascii=True,separators=(',',':'),allow_nan=False).encode('utf-8')
    packed=base64.b64encode(zlib.compress(raw,9)).decode('ascii');digest=hashlib.sha256(raw).hexdigest()
    try:write_file(tag+'.txt',packed,append=False);log.info('INDICATOR_FILE '+period+' '+digest+' '+str(len(raw)))
    except Exception as exc:
        log.info('INDICATOR_EMBED '+period+' '+digest+' '+str(len(raw)))
        for n in range(0,len(packed),4000):log.info('INDICATOR_PART '+period+' '+str(n)+' '+packed[n:n+4000])
    g.daily=[];g.orders=[];g.trades=[];g.signals=[]
