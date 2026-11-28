"""Cross-check two continuous ledgers with an independent witness account and raw quotes."""
from collections import defaultdict, Counter
from decimal import Decimal as D, ROUND_HALF_UP
from functools import lru_cache
from pathlib import Path
import hashlib,json,sys
import numpy as np

lab=Path(__file__).resolve().parents[2]/'归因实验'
e=lab.parent;root=e.parent;market=e/'市场实验';src=e/'聚宽/研究原件';release=root/'股票系统交接包-v3.1.1'
sys.path[:0]=[str(release/'source'),str(release/'tools')]
from compare_native_streams import records,digest
from verify_parity import build_cases
from 双账审计模型 import inspect
def read(p):return json.loads(p.read_bytes())
def jq_code(s):
    stock,exchange=s.split('.');return stock+'.'+{'SH':'XSHG','SZ':'XSHE','BJ':'XBSE'}[exchange]
def price(v):
    if v is None:return None
    raw=D(str(v));tick=raw.quantize(D('.01'));return tick if abs(raw-tick)<D('.00000001') else raw
witness=market/'公司行动观察';account=read(witness/'独立观察账户核验.json')
assert account['proof'] and account['sessions']==3582 and account['position_days_verified']==3582
assert account['events_sha256']==digest(witness/'平台公司行动逐条.json')
witness_events=read(witness/'平台公司行动逐条.json')['events']
@lru_cache(maxsize=3)
def quotes(sample):
    receipt=read((market/'反转实际账户行情原件回执.json') if sample else (lab/'30股全窗开盘与限制原件回执.json'))
    file=src/receipt['name'];assert digest(file)==receipt['sha256'];data=read(file);cols=data['columns']
    sliced=[cols.index(s) for s in ['time','code','open','close','high_limit','low_limit','paused']]
    openings={};limits={};closes={}
    for r in data['rows']:
        t,c,op,cl,hi,lo,paused=[r[i] for i in sliced];key=(t[:10],c)
        if op is not None:openings[key]=(price(op),bool(paused))
        if cl is not None:closes[key]=price(cl)
        limits[key]=(price(hi),price(lo))
    assert len(limits)==receipt['rows']
    return openings,limits,closes,receipt
@lru_cache(maxsize=3)
def local_input(base):
    meta=read(base/'meta.json')
    with np.load(base/'bars.npz') as b:arr={k:b[k] for k in ('date','sid','open','close','suspended','opening_blocked','limit_up','limit_down')}
    syms={r['security_id']:jq_code(r['code']) for r in meta['securities']}
    quoted=[syms[r['security_id']] for r in meta['securities']]
    byday={(meta['calendar'][int(d)],quoted[int(s)]):i for i,(d,s) in enumerate(zip(arr['date'],arr['sid']))}
    # Rebuild suspended opening marks from the last traded close and Tushare
    # ex-date terms. An unobserved price stays absent if there is no past close.
    corporate=read(base/'corporate.json');ex=defaultdict(list);used=set()
    for event in corporate['distributions']:
        sid=event['security_id'];day=event.get('ex_date')
        if not day or sid not in syms:continue
        terms=(D(str(event.get('price_cash_per_share',event['cash_gross_per_share']))),D(str(event.get('retained_ratio','1'))),D(str(event.get('price_share_change_ratio') or event['bonus_ratio'])))
        identity=(sid,event['record_date'],day,event.get('pay_date'),terms)
        if identity in used:continue
        used.add(identity);ex[(day,syms[sid])].append((event['event_id'],terms))
    halted={};cached={}
    for k,i in byday.items():
        day,code=k
        if int(arr['suspended'][i])==1 and code in cached:
            marker=cached[code]
            if k in ex:
                for _,(cash,retained,bonus) in sorted(ex[k]):marker=(marker-cash)/(retained+bonus)
                marker=marker.quantize(D('.01'),rounding=ROUND_HALF_UP)
            cached[code]=halted[k]=marker
        elif int(arr['close'][i])>0:cached[code]=D(int(arr['close'][i])).scaleb(-4)
    exchange={event['event_id']:event for event in corporate.get('share_exchanges',[])}
    return arr,byday,syms,halted,exchange
def evaluate(name,ref,run,base,native,sample=False):
    manifest=read(run/'run_manifest.json');cal=manifest['calendar'];assert len(cal)==3582 and digest(run/'run_manifest.json')==ref['counterfactual_manifest']
    for f in manifest['files'].values():assert digest(run/f['path'])==f['sha256']
    opens,limits,close,qr=quotes(sample);arr,byday,symbols,halted,exchange=local_input(base)
    local={r['date']:r for r in records(run/'daily-run.jsonl')};nj={r['date']:r for r in native['daily']};assert list(local)==list(nj)==cal
    signals={r['date']:r['selected'] for r in native['signal_trace'] if r.get('rebalance',True)}
    local_signals={}
    for r in records(run/'decisions-run.jsonl'):
        v=r['evaluation'];state=v['state']['entry_by_version'].get(v['strategy_version'],{})
        if state.get('rebalance'):local_signals[r['date']]=[symbols[s] for s in state['selected']]
    signal_diffs=[d for d in sorted(set(local_signals)|set(signals)) if local_signals.get(d)!=signals.get(d)]
    lo=defaultdict(list);no=defaultdict(list);corp_n=defaultdict(list);corp_l=defaultdict(list)
    for r in records(run/'execution-outcomes-run.jsonl'):lo[r['date']].extend(r['outcomes'])
    for r in records(run/'corporate-run.jsonl'):corp_l[r['date']].append(r)
    for r in native['orders']:no[r['date']].append(r)
    interested={r['code'] for r in native['orders']}|{s for r in native['daily'] for s in r['positions']}
    for item in witness_events:
        if item['code'] in interested:corp_n[item['day']].append(item)
    if sample:
        opens=opens.copy();close=close.copy()
        for evt in (v for v in witness_events if v['kind']=='merger'):
            code=evt['code'];last=evt['last_close_date'];exchange_day=evt['day']
            for d in cal:
                if last<d<exchange_day:
                    # The predecessor is legally suspended during the exchange. Its last
                    # recorded traded price remains the mark until the platform converts it.
                    close.setdefault((d,code),D(evt['last_close']));opens.setdefault((d,code),(D(evt['last_close']),True))
    by_order=defaultdict(list)
    for t in native['trades']:by_order[t['date'],str(t['order_id'])].append(t)
    for o in native['orders']:
        filled=int(o['filled'] or 0)
        if filled:
            ts=by_order.pop((o['date'],str(o['order_id'])))
            assert ts and all(t['code']==o['code'] for t in ts) and sum(t['quantity'] for t in ts)==filled
            assert all(D(str(t['price']))==D(str(o['price'])) for t in ts)
    assert not by_order
    env=dict(cal=cal,nj=nj,local=local,no=no,lo=lo,signals=signals,corp_n=corp_n,corp_l=corp_l,jqopen=opens,arr=arr,byday=byday,symbols=symbols,limits=limits,n_prices=close,initial_cash=D(str(manifest['initial_cash'])),same_account=False,fail_fast=True,halted_open=halted,exchange_terms=exchange)
    if sample:
        protection=read(market/'反转科创保护限价逐单.json')
        assert protection['orders_original_sha256']==digest(src/'audit20261127_sample300_R4_03_REV5_orders.jsonl')
        env['star_boards']={jq_code(q['code']) for q in read(base/'meta.json')['securities'] if q.get('board') in ('star','STAR')}
        env['native_unprotected_star']=env['star_boards']
        assert all(q['code'] in env['star_boards'] for q in protection['rejections'])
        env['local_unprotected_star']=env['native_unprotected_star'] if read(run/'execution-config-run.json').get('target_order_style')=='market_without_protection_price' else set()
    out=dict(case=ref['case'],native_sha256=ref['native_sha256'],production_manifest=ref['production_manifest'],counterfactual_manifest=ref['counterfactual_manifest'],source_inputs=ref.get('native_inputs_sha256'),days=len(cal),registered_signals=len(signals),signal_disagreements=len(signal_diffs),first_signal_disagreement=next(iter(signal_diffs),None),native_orders=len(native['orders']),native_trades=len(native['trades']),quote_sha256=qr['sha256'],corporate_log_sha256=account['source_archive'],witness_sha256=digest(witness/'独立观察账户核验.json'),continuous_from_initial_cash=True,arms=[],proof=False)
    out['audit_code_sha256']=digest(Path(__file__));out['model_sha256']=digest(lab/'双账审计模型.py')
    if sample:out['native_order_rule_source']=protection['native_zip_sha256']
    for which in ('聚宽原件','本地严格账本'):
        try:arm=inspect({**env,'signals':signals if which=='聚宽原件' else local_signals},which)
        except (KeyError,AssertionError,ArithmeticError) as ex:
            import traceback
            frame=ex.__traceback__
            while frame.tb_next:frame=frame.tb_next
            arm=dict(arm=which,errors=[dict(kind=type(ex).__name__,detail=str(ex),day=frame.tb_frame.f_locals.get('day'),line=frame.tb_lineno)],counts={})
        out['arms'].append(arm)
    if all(not arm['errors'] and arm['counts'].get('收盘现金')==len(cal) for arm in out['arms']):
        out['kill_tests']={}
        for variant in ['require_funded_native_buy','omit_documented_dividend']:
            witness_day=next((day for i,day in enumerate(cal) if i and any(j['kind']=='dividend' and D(j['net']) and j['code'] in nj[cal[i-1]]['positions'] for j in corp_n[day])),None)
            if not witness_day:continue
            test=inspect({**env,'omit_dividend_date':witness_day},'聚宽原件',variant)
            if test['errors']:out['kill_tests'][variant]=test['errors'][0]
        if sample:
            unprotected=inspect({**env,'native_unprotected_star':set()},'聚宽原件')
            if unprotected['errors']:
                out['kill_tests']['ignore_documented_protection_rule']=unprotected['errors'][0]
            mergers=[(day,j) for i,day in enumerate(cal) if i for j in corp_n[day]
                     if j['kind']=='merger' and D(j['mult'])!=1 and j['code'] in nj[cal[i-1]]['positions']]
            if mergers:
                day,event=mergers[0]
                altered_events=corp_n.copy()
                altered_events[day]=[{**j,'mult':'1'} if j==event else j for j in corp_n[day]]
                altered=inspect({**env,'corp_n':altered_events},'聚宽原件')
                if altered['errors']:out['kill_tests']['ignore_observed_exchange_ratio']=altered['errors'][0]
        out['proof']=not signal_diffs and bool(out['kill_tests']) and (not sample or bool(env.get('local_unprotected_star')))
    dest=Path(__file__).parent/'当前运行双账';dest.mkdir(exist_ok=True);(dest/(name+'.json')).write_text(json.dumps(out,ensure_ascii=False,indent=2,default=str))
    print(name,'signal',len(signal_diffs),[(a['arm'],str(a['errors'][:2])[:360]) for a in out['arms']],out['proof'],flush=True)
    return out
