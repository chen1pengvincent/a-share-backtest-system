"""按聚宽原件的实际精度、日期和可观测字段对照正常引擎输出。"""
from decimal import Decimal as D
from pathlib import Path
from collections import defaultdict
import ast,json,sys,hashlib
import numpy as np
p=Path(__file__).resolve().parent
sys.path.insert(0,str(p.parents[1]/'股票系统交接包-v3.1.1/source'))
from lqw.technical_bars import TechnicalStream,week_key
def read(f):return json.loads(f.read_bytes())
def rows(f):
    with f.open() as stream:
        for line in stream:
            if line.strip():yield json.loads(line)
def digest(f):
    with f.open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()
def overlap(a,b):
    a,b=set(a),set(b);return len(a&b)/len(a|b) if a|b else 1.
def compare(family,out,data_base=None):
    folder=p/'聚宽免费流水'/family
    reg=read(folder/'原件索引.json')
    for k,h in reg['stream_sha256'].items():assert digest(folder/(k+'.jsonl'))==h
    assert digest(folder/'公开曲线.jsonl')==reg['chart_dates_sha256']
    data_base=Path(data_base) if data_base else p/'底座/指标39'
    meta=read(data_base/'meta.json')
    strategy_dir=p.parents[1]/'股票系统交接包-v3.1.1/joinquant-strategies/indicator-validation'
    source=strategy_dir/(family+'.py')
    assert digest(source)==read(p/'三组事前登记.json')[source.name]
    config=next(ast.literal_eval(node.value) for node in ast.parse(source.read_text()).body
                if isinstance(node,ast.Assign) and isinstance(node.targets[0],ast.Name) and node.targets[0].id=='CASE')
    symbols=config['security_ids']
    assert len(symbols)==39
    days={o['date']:o for o in rows(out/'daily-run.jsonl')}
    native={o['date']:o for o in rows(folder/'daily.jsonl')}
    chart=list(rows(folder/'公开曲线.jsonl'))
    assert len(chart)==len(days)==3582 and list(days)==[x['date'] for x in chart]
    lo=hi=mid=D(0);exact=[];cash=D(100000)
    for row in chart:
        date=row['date'];eq=D(days[date]['equity']);val=D(row['equity_display'])
        a,b=val-5,val+5
        if date in native:
            actual=D(native[date]['equity'])
            assert a-D('0.00000001')<=actual<=b+D('0.00000001')
            a=b=actual
            exact.append(abs(eq/actual-1)*100)
        diff=lambda v:abs(eq/v-1)*100
        lower=D(0) if a<=eq<=b else min(diff(a),diff(b))
        lo=max(lo,lower);hi=max(hi,diff(a),diff(b));mid=max(mid,diff(val))
    eq=D(days[chart[-1]['date']]['equity']);val=D(chart[-1]['equity_display'])
    terminal=(eq-val)/cash*100
    gr={o['date']:o['positions'] for o in rows(folder/'持仓表完整日.jsonl')}
    gr.update({d:v['positions'] for d,v in native.items()})
    from lqw.parity_streams import position_quantities
    jacc=[];identical=0;identical_quantity=0
    for d,pos in sorted(gr.items()):
        left={k for k,weight in days[d]['position_weights'].items() if D(str(weight))>0}
        right={symbols[k] for k,v in pos.items() if int(v['quantity'])>0}
        jacc.append(overlap(left,right));identical+=left==right
        observed={symbols[k]:int(v['quantity']) for k,v in pos.items() if int(v['quantity'])>0}
        identical_quantity+=position_quantities(days[d])==observed
    signals={a['date']:a for a in rows(folder/'signal_trace.jsonl')};selected=[];order=0;score=[]
    for row in rows(out/'decisions-run.jsonl'):
        d=row['date']
        if d not in signals:continue
        ev=row['evaluation'];state=ev['state']['entry_by_version'][ev['strategy_version']]
        orig=signals[d]
        left=state['selected'] if state['rebalance'] else []
        selected.append(overlap(left,orig['security_ids']));order+=left==orig['security_ids']
        a={sid:float(v) for v,sid in state.get('scores',[])}
        score.extend(abs(a[sid]-float(v)) for v,sid in orig['scores'] if sid in a)
    assert len(selected)==len(signals)
    diffs=defaultdict(list);worst={};end=max(signals);cal=meta['calendar']
    with np.load(data_base/'bars.npz') as z:
        data={k:z[k] for k in ('sid','date','adj_factor','open','high','low','close','volume','amount','suspended')}
    streams=defaultdict(TechnicalStream)
    for i,sid in enumerate(data['sid']):
        n=int(data['date'][i]);d=cal[n];f=float(data['adj_factor'][i])
        if d>end or data['suspended'][i]!=0 or not np.isfinite(f) or f<=0:continue
        item={k:int(data[k][i])/10000 for k in ('open','high','low','close','volume','amount')}
        if any(item[k]<=0 for k in ('open','high','low','close')):continue
        item.update(date=d,adj_factor=f);s=streams[int(sid)];day=s.add(item)
        if d not in signals:continue
        symbol=meta['securities'][int(sid)]['security_id']
        actual=signals[d]['indicators'].get(symbol)
        if actual is None:continue
        weekly_close=n+1<len(cal) and week_key(d)!=week_key(cal[n+1])
        w=s.completed_week() if weekly_close else s.last_week
        for k,x,y in zip(('daily_j','weekly_j','weekly_dif','weekly_dea'),[day['j'],w['j'] if w else None,w['dif']/f if w else None,w['dea']/f if w else None],actual):
            # 聚宽日策略在周中额外打印未完周，比较完结周时仅使用周末同口径值。
            if k!='daily_j' and not weekly_close:continue
            if x is not None and y is not None:
                deviation=abs(float(x)-float(y));diffs[k].append(deviation)
                if k not in worst or deviation>worst[k]['absolute_error']:
                    worst[k]=dict(date=d,security_id=symbol,code=meta['securities'][int(sid)]['code'],
                                  local=float(x),native=float(y),absolute_error=deviation)
    stat=lambda v:dict(n=len(v),mean_abs=sum(v)/len(v),max_abs=max(v)) if v else dict(n=0,mean_abs=None,max_abs=None)
    report=dict(native_index_sha256=digest(folder/'原件索引.json'),local_manifest_sha256=digest(out/'run_manifest.json'),full_exact=reg['complete'],
                source_precision_pp='0.01',jq_display_return_pct=chart[-1]['return_pct'],local_return_pct=str((eq/cash-1)*100),
                max_daily_rel_pct_display=str(mid),max_daily_rel_pct_interval=[str(lo),str(hi)],terminal_pp_display=str(terminal),terminal_pp_interval=[str(terminal-D('.005')),str(terminal+D('.005'))],
                exact_native_days=len(exact),max_daily_rel_pct_on_exact_native_dates=str(max(exact)),holdings_dates=len(gr),holdings_first=min(gr),holdings_last=max(gr),
                holdings_equal_sets=identical,holdings_equal_quantities=identical_quantity,holdings_mean_jaccard=sum(jacc)/len(jacc),signal_dates=len(signals),signal_order_equal=order,
                signal_mean_jaccard=sum(selected)/len(selected),score_errors=stat(score),indicator_errors={k:dict(stat(v),worst=worst[k]) for k,v in diffs.items()})
    bounds_receipt=read(folder/'公开盈亏约束回执.json')
    if bounds_receipt['valid']:
        boundfile=folder/'公开盈亏约束权益.jsonl'
        assert digest(boundfile)==bounds_receipt['sha256']
        low=high=D(0)
        for ref in rows(boundfile):
            a,b=D(ref['lower']),D(ref['upper'])
            equity=D(days[ref['date']]['equity'])
            limits=[abs(equity/a-1)*100,abs(equity/b-1)*100]
            low=max(low,D(0) if a<=equity<=b else min(limits))
            high=max(high,*limits)
        a,b=map(D,bounds_receipt['terminal'])
        report['pnl_constrained']=dict(
            assumption='页面逐日盈亏显示至分，误差每股票账户日最多半分。已披露的精确日另行核验。',
            sha256=bounds_receipt['sha256'],max_daily_rel_pct_interval=[str(low),str(high)],
            terminal_pp_interval=[str((eq-b)/cash*100),str((eq-a)/cash*100)],
            native_return_pct_interval=[str((a/cash-1)*100),str((b/cash-1)*100)])
    (out.parent/'免费原件对照.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
    return report
if __name__=='__main__':
    for folder in (p/'实测').glob('指标39-*'):
        if (folder/'run/run_manifest.json').is_file():compare(folder.name.split('-',1)[1],folder/'run')
