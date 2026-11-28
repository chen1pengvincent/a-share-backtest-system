from pathlib import Path
from decimal import Decimal as D
import json,sys
w=Path(__file__).resolve().parent;p=w.parent;r=p.parents[1]/'股票系统交接包-v3.1.1/source'
sys.path.insert(0,str(r));from lqw.parity_streams import position_quantities
from lqw.data_integrity import sha256
def read(f):return json.loads(f.read_bytes())
def lines(f):
    with f.open('rb') as s:
        for l in s:yield json.loads(l)
for v in read(w/'修复前/完整对比结果.json')['indicators']:
    family=v['case'];cf=v['factor_counterfactual']['comparison'];dirs=[p/'实测'/(prefix+family)/'run' for prefix in ('指标39-','价值归因-指标39-')]
    states=[];accounts=[]
    for run,expected in zip(dirs,[v['local_manifest_sha256'],cf['local_manifest_sha256']],strict=True):
        assert sha256(run/'run_manifest.json')==expected
        m=read(run/'run_manifest.json'); data=Path(m['parameters']['data']);meta=read(data/'meta.json')
        for k in ('daily','decisions','execution_outcomes'):
            f=m['files'][k];assert sha256(run/f['path'])==f['sha256']
        syms={x['code'].replace('.SH','.XSHG').replace('.SZ','.XSHE'):x['security_id'] for x in meta['securities']}
        st={}
        for row in lines(run/'decisions-run.jsonl'):
            ev=row['evaluation'];entry=ev['state']['entry_by_version'].get(ev['strategy_version'],{})
            if entry.get('rebalance'):st[row['date']]=entry
        states.append(st);accounts.append({r['date']:r for r in lines(run/'daily-run.jsonl')})
    assert states[0].keys()==states[1].keys()
    original=p/'聚宽免费流水'/family; reg=read(original/'原件索引.json')
    for k in ('daily','signal_trace'):
        assert sha256(original/(k+'.jsonl'))==reg['stream_sha256'][k]
    exact=list(lines(original/'daily.jsonl')); matches=[]
    for daily in accounts:
        matches.append(sum(position_quantities(daily[q['date']])=={syms[c]:int(it['quantity']) for c,it in q['positions'].items() if int(it['quantity'])>0} for q in exact))
    diffs=[]
    for d in states[0]:
        a,b=(st[d] for st in states)
        if set(a['selected'])!=set(b['selected']):
            diffs.append(dict(day=d,outgoing=sorted(set(a['selected'])-set(b['selected'])),incoming=sorted(set(b['selected'])-set(a['selected'])),production_top6=a.get('scores',[])[:6],control_top6=b.get('scores',[])[:6]))
    changed_positions=[d for d in accounts[0] if position_quantities(accounts[0][d])!=position_quantities(accounts[1][d])]
    min_cash=min(D(q['cash']) for daily in accounts for q in daily.values())
    good=cf['holdings_equal_quantities']==cf['holdings_dates'] and cf['signal_order_equal']==cf['signal_dates'] and min_cash>=0 and bool(diffs) and bool(changed_positions) and matches[1]==len(exact)
    rec=dict(case=family,production=v['local_manifest_sha256'],counterfactual=cf['local_manifest_sha256'],native_index_sha256=v['native_index_sha256'],exact_days=len(exact),exact_quantities_equal=matches,all_disclosed_dates=cf['holdings_dates'],source_switched_quantity_equal=cf['holdings_equal_quantities'],observed_signals=cf['signal_dates'],source_switched_signals_equal=cf['signal_order_equal'],changed_membership_dates=len(diffs),changed_holding_dates=len(changed_positions),first_changed_rebalance=next(iter(diffs),None),first_changed_holding=next(iter(changed_positions),None),min_cash=str(min_cash),proof_on_disclosed_scope=good)
    (w/(family+'-披露及临界点.json')).write_text(json.dumps(rec,ensure_ascii=False,indent=2));print(family,matches,len(exact),len(diffs),len(changed_positions),good)
