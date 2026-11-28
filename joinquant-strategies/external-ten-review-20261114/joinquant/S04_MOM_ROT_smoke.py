# Native source-rule reference for cross-sectional strategies.
# Inputs, selection, orders, cash and holdings all come from JoinQuant.
from jqdata import *
from builtins import any,all,sum,min,max
import json,math,hashlib
CASE={'id': 'S04_MOM_ROT_smoke', 'kind': 'momentum_rotation', 'start': '2012-01-04', 'end': '2012-03-01', 'last_signal': '2012-03-01', 'initial_cash': '1000000', 'codes': ['000001.XSHE', '000060.XSHE', '000423.XSHE', '000623.XSHE', '000725.XSHE', '000800.XSHE', '000927.XSHE', '002001.XSHE', '002142.XSHE', '002405.XSHE', '600009.XSHG', '600031.XSHG', '600089.XSHG', '600125.XSHG', '600177.XSHG', '600256.XSHG', '600316.XSHG', '600395.XSHG', '600500.XSHG', '600549.XSHG', '600642.XSHG', '600717.XSHG', '600811.XSHG', '600879.XSHG', '600999.XSHG', '601111.XSHG', '601288.XSHG', '601558.XSHG', '601717.XSHG', '601898.XSHG'], 'security_ids': {'000001.XSHE': 'CN_A_SZ_SDB_1991', '000060.XSHE': 'VENDOR_IDENTITY_SZSE_000060_19970123', '000423.XSHE': 'VENDOR_IDENTITY_SZSE_000423_19960729', '000623.XSHE': 'VENDOR_IDENTITY_SZSE_000623_19961028', '000725.XSHE': 'VENDOR_IDENTITY_SZSE_000725_20010112', '000800.XSHE': 'VENDOR_IDENTITY_SZSE_000800_19970618', '000927.XSHE': 'VENDOR_IDENTITY_SZSE_000927_19990727', '002001.XSHE': 'VENDOR_IDENTITY_SZSE_002001_20040625', '002142.XSHE': 'VENDOR_IDENTITY_SZSE_002142_20070719', '002405.XSHE': 'VENDOR_IDENTITY_SZSE_002405_20100518', '600009.XSHG': 'VENDOR_IDENTITY_SSE_600009_19980218', '600031.XSHG': 'VENDOR_IDENTITY_SSE_600031_20030703', '600089.XSHG': 'VENDOR_IDENTITY_SSE_600089_19970618', '600125.XSHG': 'VENDOR_IDENTITY_SSE_600125_19980511', '600177.XSHG': 'VENDOR_IDENTITY_SSE_600177_19981119', '600256.XSHG': 'VENDOR_IDENTITY_SSE_600256_20000526', '600316.XSHG': 'VENDOR_IDENTITY_SSE_600316_20001215', '600395.XSHG': 'VENDOR_IDENTITY_SSE_600395_20010531', '600500.XSHG': 'VENDOR_IDENTITY_SSE_600500_20000301', '600549.XSHG': 'VENDOR_IDENTITY_SSE_600549_20021107', '600642.XSHG': 'VENDOR_IDENTITY_SSE_600642_19930416', '600717.XSHG': 'VENDOR_IDENTITY_SSE_600717_19960614', '600811.XSHG': 'VENDOR_IDENTITY_SSE_600811_19940106', '600879.XSHG': 'VENDOR_IDENTITY_SSE_600879_19951115', '600999.XSHG': 'VENDOR_IDENTITY_SSE_600999_20091117', '601111.XSHG': 'VENDOR_IDENTITY_SSE_601111_20060818', '601288.XSHG': 'VENDOR_IDENTITY_SSE_601288_20100715', '601558.XSHG': 'VENDOR_IDENTITY_SSE_601558_20110113', '601717.XSHG': 'VENDOR_IDENTITY_SSE_601717_20100803', '601898.XSHG': 'VENDOR_IDENTITY_SSE_601898_20080201'}, 'output_prefix': 'extten_S04_MOM_ROT_smoke_bf9fb28fc1af', 'run_token': 'bf9fb28fc1af', 'source_build_sha256': '1fba4b7495214bf847065b51f5866aac0b16db5297f71cce496199364613fae6', 'source_rule': {'id': 'S04_MOM_ROT', 'type': 'strategy', 'category': '动量轮动', 'name': 'QuantConnect跨股票动量', 'kind': 'momentum_rotation', 'source_file': 'quantconnect-behavioral-finance.html', 'source_url': 'https://www.quantconnect.com/docs/v2/writing-algorithms/key-concepts/behavioral-finance', 'source_sha256': '2170c84c9d57ed76dd4f203f75fef2628f5098b58a804ea42b39b9ac69599042', 'pdf_pages_1based': [], 'definition': '每月首日按原代码280根记录、最后21日跳过规则排序，取前10%等权；保留完整调仓要求。'}, 'native_target_weight_rebalance': True, 'source_value_unchanged_selection_no_rebalance': True}

def norm(value):
    if isinstance(value,dict):return {str(k):norm(v) for k,v in value.items()}
    if isinstance(value,(list,tuple)):return [norm(v) for v in value]
    if isinstance(value,(str,bool,int)) or value is None:return value
    if hasattr(value,'item'):return norm(value.item())
    if isinstance(value,float):return value if math.isfinite(value) else None
    return str(value)

def initialize(context):
    set_option('use_real_price',True)
    set_option('avoid_future_data',True)
    set_option('order_volume_ratio',1)
    set_benchmark('000300.XSHG')
    set_slippage(PriceRelatedSlippage(0.0015))
    set_order_cost(OrderCost(open_tax=0,close_tax=0.0005,open_commission=0.0001,close_commission=0.0001,min_commission=5),type='stock')
    g.daily=[];g.signals=[];g.inputs=[];g.trades=[];g.orders=[]
    g.pending=None;g.previous_selected=None;g.last_month=None
    run_daily(execute_targets,time='09:30')
    run_daily(record_and_select,time='after_close')

def snapshot(context):
    return {'date':str(context.current_dt.date()),'equity':str(context.portfolio.total_value),'cash':str(context.portfolio.available_cash),'holdings_value':str(context.portfolio.positions_value),'positions':{code:{'quantity':int(p.total_amount),'closeable_quantity':int(p.closeable_amount),'price':str(p.price),'value':str(p.value)} for code,p in context.portfolio.positions.items() if p.total_amount>0}}

def place(context,code,target):
    before=context.portfolio.available_cash
    result=order_target_value(code,target)
    after=context.portfolio.available_cash
    g.orders.append({'date':str(context.current_dt.date()),'code':code,'target_value':target,'cash_before':str(before),'cash_after':str(after),'order_id':str(result.order_id) if result else None,'amount':int(result.amount) if result else None,'filled':int(result.filled) if result else None,'price':str(result.price) if result else None,'status':str(result.status) if result else None})

def execute_targets(context):
    if g.pending is None:return
    selected=g.pending
    for code in sorted(context.portfolio.positions):
        if code not in selected:place(context,code,0)
    if selected:
        # Keep source equal-weight targets, including currently held selections.
        target=context.portfolio.total_value/len(selected)
        ordered=sorted(selected,key=lambda c:(context.portfolio.positions[c].value<=target,c))
        for code in ordered:place(context,code,target)
    g.pending=None

def record_and_select(context):
    day=str(context.current_dt.date());g.daily.append(snapshot(context))
    for key,trade in get_trades().items():
        g.trades.append({'trade_id':day+':'+str(key),'order_id':str(trade.order_id),'date':day,'code':trade.security,'quantity':int(trade.amount),'price':str(trade.price),'time':str(trade.time)})
    if day>CASE['last_signal'] or day==CASE['end']:
        if day==CASE['end']:export_result(context)
        return
    month=day[:7]
    if month==g.last_month:return
    g.last_month=month
    if CASE['kind']=='value_rotation' and int(day[5:7]) not in (1,4,7,10):return
    listed=set(get_all_securities(types=['stock'],date=day).index)
    current=get_current_data();codes=[c for c in CASE['codes'] if c in listed and not current[c].is_st and not current[c].paused and '退' not in str(current[c].name)]
    scores=[];inputs=[]
    if CASE['kind']=='momentum_rotation':
        for code in codes:
            raw=get_price(code,end_date=day,count=400,frequency='daily',fields=['close','money','paused'],skip_paused=False,fq=None)
            adj=get_price(code,end_date=day,count=400,frequency='daily',fields=['factor'],skip_paused=False,fq='post')
            raw=raw[raw.paused==0].tail(280)
            if len(raw)<252 or str(raw.index[-1].date())!=day:continue
            first=float(raw.close.iloc[0])*float(adj.loc[raw.index[0],'factor'])
            last=float(raw.close.iloc[-22])*float(adj.loc[raw.index[-22],'factor'])
            info={'code':code,'date':day,'bars':len(raw),'first_date':str(raw.index[0].date()),'skip_endpoint':str(raw.index[-22].date()),'first_adjusted':first,'last_adjusted':last,'close':float(raw.close.iloc[-1]),'amount':float(raw.money.iloc[-1])}
            inputs.append(info)
            if info['close']>5 and info['amount']>10000000 and first>0:scores.append((last/first-1,code))
        scores.sort(key=lambda x:(-x[0],CASE['security_ids'][x[1]]))
        selected=[code for score,code in scores[:max(1,len(scores)//10)]]
    else:
        q=query(valuation.code,valuation.pe_ratio,valuation.market_cap).filter(valuation.code.in_(codes))
        financial=get_fundamentals(q,date=day)
        for row in financial.to_dict('records'):
            code=row['code'];bar=get_price(code,end_date=day,count=1,frequency='daily',fields=['close','money'],fq=None).iloc[-1]
            info=dict(row,date=day,close=float(bar.close),amount=float(bar.money));inputs.append(info)
            if all(math.isfinite(float(row[k])) for k in ('pe_ratio','market_cap')) and 0<float(row['pe_ratio'])<50 and float(row['market_cap'])>10 and info['close']>5 and info['amount']>5000000:scores.append((-float(row['pe_ratio']),code))
        scores.sort(key=lambda x:(-x[0],CASE['security_ids'][x[1]]))
        selected=[code for score,code in scores[:20]]
    # QC's value example executes via OnSecuritiesChanged: unchanged selection
    # does not create a new target rebalance. Retain that actual source behavior.
    rebalance=CASE['kind']=='momentum_rotation' or set(selected)!=set(g.previous_selected or [])
    g.signals.append({'date':day,'scores':norm(scores),'selected':selected,'rebalance':rebalance})
    g.inputs.append({'date':day,'rows':norm(inputs)})
    if rebalance:g.pending=selected
    g.previous_selected=selected

def export_result(context):
    result={'schema_version':'external-ten-native-rotation-v1','metadata':CASE,'run_complete':g.daily[-1]['date']==CASE['end'],'daily':g.daily,'signal_trace':g.signals,'orders':g.orders,'trades':g.trades,'inputs':g.inputs}
    content=json.dumps(norm(result),ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)
    for index,start in enumerate(range(0,len(content),4*1024*1024)):
        write_file(CASE['output_prefix']+'_result.json',content[start:start+4*1024*1024],append=index>0)
    log.info('EXTERNAL_TEN_DONE '+json.dumps({'case':CASE['id'],'sessions':len(g.daily),'trades':len(g.trades),'last_equity':g.daily[-1]['equity']}))
