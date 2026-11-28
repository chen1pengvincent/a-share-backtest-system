import hashlib,json
from decimal import Decimal as D
from collections import Counter
from pathlib import Path
import numpy as np
p=Path(__file__).resolve().parent;l=p.parent/'市场实验';exp=l/'聚宽全市场估值'
def read(f):return json.loads(f.read_bytes())
def sha(f):
    with f.open('rb') as s:return hashlib.file_digest(s,'sha256').hexdigest()
old=l/'全市场登记复核-R4_04_VALUE_BLEND-全窗-1'
def check(base,run):
    meta=read(base/'meta.json');manifest=read(run/'run_manifest.json')
    dc=manifest['files']['decisions'];dec=run/dc['path'];assert sha(dec)==dc['sha256']
    valuesfile=next((p.parent/'聚宽/研究原件').glob('audit20261127_full5562_R4_04_VALUE_BLEND_valuation.jsonl'))
    assert sha(valuesfile)==read(exp/'源端哈希.json')[valuesfile.name]['sha256']
    original={v['date']:v['rows'] for line in valuesfile.open() if (v:=json.loads(line))}
    signals_file=valuesfile.with_name(valuesfile.name.replace('_valuation.jsonl','_signal_trace.jsonl'))
    assert sha(signals_file)==read(exp/'源端哈希.json')[signals_file.name]['sha256']
    signals={v['date']:v['security_ids'] for line in signals_file.open() if (v:=json.loads(line))}
    symbols=read(exp/'证券身份.json')
    def rank(pairs):
        good={sid:pair for sid,pair in pairs.items() if all(v is not None and v>0 for v in pair)}
        indexes=[{sid:i for i,sid in enumerate(sorted(good,key=lambda s:(good[s][k],s)))} for k in (0,1)]
        return sorted(good,key=lambda sid:(indexes[0][sid]+indexes[1][sid],sid))[:10]
    with np.load(base/'bars.npz') as z,np.load(base/'day_index.npz') as di:
        sids=z['sid'];close=z['close'];volume=z['volume'];parent=z['parent_equity'];other=z['other_equity_instruments'];mv=z['total_mv']
        pb=z['pb_financial'];pe=z['pe_ttm'];d=z['date'];ptr=di['day_ptr'];idx=di['day_rows'];pub=z['equity_published_date']
    rows_by_day={};total=Counter()
    ranks=Counter()
    for line in dec.open():
        row=json.loads(line);day=row['date']
        if day not in original:continue
        ev=row['evaluation'];state=ev['state']['entry_by_version'][ev['strategy_version']]
        eligible={sid for s,sid in state['scores']}|{sid for sid,why in state['rejected'].items() if why=='positive_PE_and_PB_required'}
        native={symbols[code] for code,pair in original[day].items() if pair[1] is not None and pair[1]>0}
        i=meta['calendar'].index(day);ix=idx[ptr[i]:ptr[i+1]];present={meta['securities'][sids[j]]['security_id'] for j in ix if np.isfinite(pb[j])}
        gaps=(eligible&native)-present
        runtime={meta['securities'][sids[j]]['security_id']:(None if not np.isfinite(pe[j]) else D(str(pe[j])),None if not np.isfinite(pb[j]) else D(str(pb[j]))) for j in ix}
        native_values={symbols[k]:[None if v is None else D(str(v)) for v in pair] for k,pair in original[day].items()}
        local={sid:runtime.get(sid,(None,None)) for sid in eligible}
        src={sid:native_values.get(sid,(None,None)) for sid in eligible}
        choices={'local':rank(local),'native_pe_only':rank({sid:(src[sid][0],local[sid][1]) for sid in eligible}),
                 'native_pb_only':rank({sid:(local[sid][0],src[sid][1]) for sid in eligible}),'both_native':rank(src)}
        if run!=old:assert choices['local']==state['selected'],day
        for k,ordered in choices.items():
            ranks[k+'_exact']+=int(ordered==signals[day]);ranks[k+'_intersection']+=len(set(ordered)&set(signals[day]))

        rows_by_day[day]=dict(eligible=len(eligible),pb_local_missing_native_positive=len(gaps));total.update(rows_by_day[day])
    assert len(rows_by_day)==59
    active=(close>0)&(volume>0)&(d>=meta['calendar'].index('2012-01-04'));missing=active&(~np.isfinite(pb)|(pb<=0));reasons={}
    for reason,mask in [('缺在先披露',pub<=0),('归母净资产缺值',~np.isfinite(parent)),('其他权益工具未核实',~np.isfinite(other)),('普通股权益非正',(parent-other<=0)|(parent<=0)),('市值为空或非正',~np.isfinite(mv)|(mv<=0))]:
        reasons[reason]=int((missing&mask).sum());missing&=~mask
    reasons['剩余']=int(np.count_nonzero(missing))
    return dict(valuation_sha256=sha(valuesfile),decision_sha256=sha(dec),base_manifest_sha256=sha(base/'manifest.json'),dates=rows_by_day,totals=total,rank_tests=ranks,signal_trace_sha256=sha(signals_file),missing_causes=reasons)
if __name__=='__main__':
    new=p/'实测/全市场-R4_04_VALUE_BLEND/run';finished=(new/'run_manifest.json').is_file()
    res=check(p/'底座/发布窗5562',new if finished else old)
    res['eligible_source']='升级后实际决策' if finished else '固定升级前同一候选资格'
    res['previous']=read(exp/'独立估值排名.json')['availability_totals']
    (p/'全市场候选PB核验.json').write_text(json.dumps(res,ensure_ascii=False,indent=2))
    print(res['eligible_source'],res['totals'],res['missing_causes'])
