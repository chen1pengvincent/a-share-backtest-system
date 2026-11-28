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
                try:log.info('INDICATOR_LIBRARY '+name+' '+str(inspect.signature(f))+' '+str(f(['000001.XSHE'],check_date=day)))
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
