"""以已签发生产决策为正控，只换聚宽复权原件，另对两端账户从初始现金独立记账。"""
import json, sys, importlib
from pathlib import Path
from collections import Counter
from hashlib import file_digest
w=Path(__file__).resolve().parent;p=w.parent;r=p.parents[1]/'股票系统交接包-v3.1.1'
frozen=p/'冻结实测源码/source'; lab=p.parent/'归因实验'
sys.path[:0]=[str(frozen/'audit/rebuild'),str(frozen),str(p),str(w),str(lab),str(r/'tools')]
import indicators
from strategy_adapter import StrategyAdapter
from lqw.registered_inputs import registered_case
from lqw.data_integrity import sha256
from compare_native_streams import records
from 本轮账户独立核验 import evaluate as account
from 核对历史归因继承 import find_previous
def read(f):return json.loads(f.read_bytes())
def save(f,obj):f.write_text(json.dumps(obj,ensure_ascii=False,indent=2,default=str))
original=read(p.parent/'34组及新增实测.json')['historical']
selection={'R4_02_RSI2','R4_03_REV5','R4_08_RANGE20','S04_MOM_ROT'}
raw=next((p/'聚宽页面再下载').glob('round4_v2_R4_04*inputs.json'))
assert sha256(raw)==read(lab/'S04-仅更换聚宽复权/manifest.json')['counterfactual']['input_sha256']
factors={(v['date'],v['code']):v['adj_factor'] for b in read(raw)['batches'] if b['kind']=='raw_prices_and_post_factors' for v in b['rows']}
cached={}
for reg in original:
    if reg['case'] not in selection:continue
    key=reg['key'].replace(':','-');run=p/'实测'/key/'run';nativefile=p.parents[1]/reg['native_path']
    assert sha256(nativefile)==reg['native_sha256']
    native=read(nativefile);man=read(run/'run_manifest.json');manifest=sha256(run/'run_manifest.json')
    base=w/'修复前/底座'/Path(man['parameters']['data']).name
    assert all(sha256(base/x['path'])==x['sha256'] for x in read(run/'data-inventory-run.json'))
    spec=read(run/'resolved-strategy-run.json');assert registered_case(spec)
    syms={v['security_id']:v['code'].replace('.SZ','.XSHE').replace('.SH','.XSHG') for v in read(base/'meta.json')['securities']}
    local={}
    for row in records(run/'decisions-run.jsonl'):
        ev=row['evaluation'];st=ev['state']['entry_by_version'].get(ev['strategy_version'],{})
        if st.get('rebalance'):local[row['date']]=[syms[sid] for sid in st['selected']]
    ns={v['date']:v['selected'] for v in native['signal_trace'] if v.get('rebalance',True)}
    assert set(local)==set(ns)
    ck=(reg['case'],sha256(base/'manifest.json'))
    if ck not in cached:
        panel=indicators.load(base);adapter=StrategyAdapter(panel,spec,registered_inputs=True)
        registered={};exec(compile(spec['source'],'<registered strategy>','exec'),registered)
        before={};switched={};missing=Counter();changes=Counter();examples=[]
        for day in local:
            ctx=adapter.context(panel.calendar.index(day),{'lots':[],'cash':'100000','pending_sells':[]})
            ctx['phase']='new_opportunities'
            def selected():
                rr=registered['evaluate'](ctx,spec['parameters'],{})['state']
                return [syms[s] for s in rr['selected']]
            before[day]=selected()
            for sid,hist in ctx['history'].items():
                for bar in hist:
                    k=(bar['date'],syms[sid]);v=factors.get(k)
                    if v is None:
                        missing[day]+=1
                    else:
                        changes[day]+=float(bar['adj_factor'] or 0)!=float(v)
                        bar['adj_factor']=str(v)
            switched[day]=selected()
            if before[day]!=switched[day] and len(examples)<5:
                examples.append(dict(day=day,local=before[day],after_factor=switched[day]))
        cached[ck]=before,switched,dict(missing),dict(changes),examples
    before,switched,missing,changes,examples=cached[ck]
    assert before==local, key+' 未复现正常决策'
    old_manifest=reg.get('after_local_manifest') or reg.get('after_manifest')
    olddata=find_previous(reg,old_manifest)
    prior_base=r/'data/market-repaired-20261120'/base.name
    from numpy import load,array_equal,isfinite
    with load(prior_base/'bars.npz') as a,load(base/'bars.npz') as b:
        assert array_equal(a['sid'],b['sid']) and array_equal(a['date'],b['date'])
        x,y=a['adj_factor'],b['adj_factor'];changed=int(((x!=y)&~(~isfinite(x)&~isfinite(y))).sum())
    ref=dict(case=reg['key'],native_sha256=reg['native_sha256'],production_manifest=manifest,counterfactual_manifest=manifest,native_inputs_sha256=sha256(raw))
    evidence=account(key,ref,run,base,native)
    arms=evidence['arms'];ledger_ok=all(not arm['errors'] and arm['counts'].get('收盘现金')==3582 for arm in arms)
    proof=dict(case=key,new_manifest=manifest,original_sha256=sha256(nativefile),factor_source_sha256=sha256(raw),
               previous_manifest=old_manifest,verified_data=sha256(base/'manifest.json'),previous_to_current_factor_cells=changed,
               signals=len(ns),production_reproduced=len(local),native_equal=sum(ns[k]==local[k] for k in ns),
               native_factor_equal=sum(ns[k]==switched[k] for k in ns),dates_missing_native_factors=len(missing),
               first_factor_change=examples,minimum_cash=min(float(v['cash']) for v in records(run/'daily-run.jsonl')),
               ledger_ok=ledger_ok,ledger_sha256=sha256(w/'当前运行双账'/(key+'.json')),
               differences_after_native_factor=[k for k in ns if ns[k]!=switched[k]][:20])
    proof['proved']=ledger_ok and proof['minimum_cash']>=0 and proof['native_factor_equal']==len(ns) and bool(evidence.get('kill_tests'))
    save(w/'当前运行双账'/(key+'-因子订单核验.json'),proof)
    print('技术',key,proof['native_factor_equal'],len(ns),ledger_ok,flush=True)
