"""在历史 30 股原件上逐日核验 PB 缺值、排序与估值替换。"""
import json,hashlib,sys,tempfile,shutil
from pathlib import Path
from collections import Counter
from decimal import Decimal as D
import numpy as np
p=Path(__file__).resolve().parent
sys.path.insert(0,str(p));import importlib
m=importlib.import_module('运行升级实测')
lab=p/'价值归因';lab.mkdir(exist_ok=True)
def inspect(release=p):
    lab=release/'价值归因'
    key='R4_04_VALUE_BLEND-100000';cmd=m.read(release/'实测'/key/'命令.json')
    base=Path(cmd[cmd.index('--data')+1]);old=m.r/'data/market-repaired-20261120'/base.name
    raw=next((p/'聚宽页面再下载').glob('round4_v2_R4_04*inputs.json'))
    old_inter=m.read(p.parent/'归因实验/R4_04_VALUE_BLEND-聚宽单源对照/data/manifest.json')['counterfactual']
    assert m.sha(raw)==old_inter['native_sha256'] and m.sha(old/'manifest.json')==old_inter['parent_manifest_sha256']
    native=m.read(raw);snaps={b['observed_on']:{v['code']:(v['pe_ratio'],v['pb_ratio']) for v in b['rows']} for b in native['batches'] if b['kind']=='native_PE_TTM_PB'}
    actual=m.read(next(j[2][0] for j in m.history() if j[0]==key))
    signals={v['date']:v['security_ids'] for v in actual['signal_trace'] if v.get('rebalance')}
    assert set(signals)==set(snaps) and len(snaps)==59
    meta=m.read(base/'meta.json');days=meta['calendar'];dates=set(snaps)
    codes=[v['code'].replace('.SH','.XSHG').replace('.SZ','.XSHE') for v in meta['securities']]
    ids=[v['security_id'] for v in meta['securities']]
    with np.load(base/'bars.npz') as z,np.load(old/'bars.npz') as a:
        day,sid,newpe,newpb,oldpe,oldpb=[x.copy() for x in [z['date'],z['sid'],z['pe_ttm'],z['pb_financial'],a['pe_ttm'],a['pb_financial']]]
        assert np.array_equal(day,a['date']) and np.array_equal(sid,a['sid'])
    def rank(vals):
        good={k:r for k,r in vals.items() if all(v is not None and np.isfinite(v) and v>0 for v in r)}
        ranks=[{s:i for i,s in enumerate(sorted(good,key=lambda s:(good[s][k],s)))} for k in (0,1)]
        return sorted(good,key=lambda s:(ranks[0][s]+ranks[1][s],s))[:len(want)]
    ctr=Counter();details={};manifest=m.read(release/'实测'/key/'run/run_manifest.json');dc=manifest['files']['decisions']
    df=release/'实测'/key/'run'/dc['path'];assert m.sha(df)==dc['sha256']
    for l in df.open():
        v=json.loads(l);d=v['date']
        if d not in dates:continue
        want=signals[d];state=v['evaluation']['state']['entry_by_version'][v['evaluation']['strategy_version']]
        eligible={s for _,s in state['scores']}|{s for s,reason in state['rejected'].items() if reason=='positive_PE_and_PB_required'}
        ix=np.flatnonzero(day==days.index(d))
        books={n:{} for n in ('old','new','native','native_pb','native_pe')};loss=[]
        for i in ix:
            s=ids[sid[i]];code=codes[sid[i]]
            if s not in eligible:continue
            pe,pb=snaps[d].get(code,(None,None))
            for n,pair in [('old',(oldpe[i],oldpb[i])),('new',(newpe[i],newpb[i])),('native',(pe,pb)),('native_pb',(newpe[i],pb)),('native_pe',(pe,newpb[i]))]:books[n][s]=pair
            if np.isfinite(oldpb[i]) and not (np.isfinite(newpb[i]) and newpb[i]>0):
                if oldpb[i]>0:loss.append([code,float(oldpb[i]),pb])
                elif not np.isfinite(newpb[i]):ctr['old_nonpositive_now_missing_on_eligible_dates']+=1
        sel={k:rank(b) for k,b in books.items()};assert sel['new']==state['selected']
        for name,seq in sel.items():ctr[name+'_order_equal']+=seq==want;ctr[name+'_overlap']+=len(set(seq)&set(want))
        ctr['slots']+=len(want);ctr['old_positive_now_missing_on_eligible_dates']+=len(loss)
        details[d]=dict(want=want,selected=sel,lost_pb=loss)
    assert len(details)==59
    out=dict(native_input_sha256=m.sha(raw),new_manifest_sha256=m.sha(base/'manifest.json'),old_manifest_sha256=m.sha(old/'manifest.json'),daily_decisions_sha256=dc['sha256'],counts=ctr,dates=details)
    (lab/'历史30股选股归因.json').write_text(json.dumps(out,ensure_ascii=False,indent=2));print(ctr)
if __name__=='__main__':inspect()
