"""全窗对照实验，只替换 59 个真实决策日上的聚宽 PE 和 PB。"""
import concurrent.futures,hashlib,json,os,shutil,subprocess,sys,tempfile,time
from pathlib import Path
from zipfile import ZipFile,ZIP_DEFLATED
import numpy as np
import importlib
m=importlib.import_module('运行升级实测');p=m.p;base_name='R4_04_VALUE_BLEND'
lab=p/'价值归因';lab.mkdir(exist_ok=True)
snap=p/'冻结实测源码/source';m.inputs=snap/'audit/rebuild/run_backtest.py';os.environ['LQW_SOURCE']=str(snap)
def build(parent,target,original):
    if target.exists():return
    raw=p.parent/'聚宽/研究原件';native=raw/'audit20261127_full5562_R4_04_VALUE_BLEND_valuation.jsonl'
    reference=m.read(p.parent/'市场实验/聚宽全市场估值/源端哈希.json')
    assert m.sha(native)==reference[native.name]['sha256']
    meta=m.read(parent/'meta.json');codes=[v['code'].replace('.SH','.XSHG').replace('.SZ','.XSHE') for v in meta['securities']]
    assert len(codes)==len(set(codes))
    manifest=m.read(parent/'manifest.json');assert manifest['files_sha256']['bars.npz']==m.sha(parent/'bars.npz')
    with np.load(parent/'bars.npz') as z:
        dd=z['date'];sid=z['sid'];edited={k:z[k].copy() for k in ('pe_ttm','pb_financial')}
    market_days=[];counts={};hits=0
    for line in native.open():
        row=json.loads(line);day=row['date'];market_days.append(day);facts=row['rows']
        ix=np.flatnonzero(dd==meta['calendar'].index(day));counts[day]=len(ix)
        for i in ix:
            pair=facts.get(codes[sid[i]],(None,None))
            for k,v in zip(edited,pair,strict=True):edited[k][i]=np.nan if v is None else float(v)
            hits+=int(codes[sid[i]] in facts)
    sig=next(name for name in original['native_originals'] if name.endswith('_signal_trace.jsonl'))
    assert m.sha(raw/sig)==original['native_originals'][sig]['sha256']
    assert market_days==[r['date'] for l in (raw/sig).open() if (r:=json.loads(l)).get('rebalance',True)] and len(market_days)==59
    with tempfile.TemporaryDirectory(dir=target.parent) as td:
        stage=Path(td)/'data';stage.mkdir()
        with ZipFile(parent/'bars.npz') as z,ZipFile(stage/'bars.npz','w',ZIP_DEFLATED,compresslevel=2) as dst:
            for name in z.namelist():
                key=name.removesuffix('.npy')
                with dst.open(name,'w',force_zip64=True) as f:
                    if key in edited:np.lib.format.write_array(f,edited[key],allow_pickle=False)
                    else:
                        with z.open(name) as src:shutil.copyfileobj(src,f,2**20)
        with ZipFile(parent/'bars.npz') as a,ZipFile(stage/'bars.npz') as b:
            for name in a.namelist():
                if name.removesuffix('.npy') in edited:continue
                with a.open(name) as f1,b.open(name) as f2:assert hashlib.file_digest(f1,'sha256').digest()==hashlib.file_digest(f2,'sha256').digest()
        for f in parent.iterdir():
            if f.name not in ('bars.npz','meta.json','manifest.json'):(stage/f.name).symlink_to(f.resolve())
        meta['dataset_identity']+=':FOR_COMPARISON_NATIVE_PE_PB'
        (stage/'meta.json').write_text(json.dumps(meta,ensure_ascii=False,separators=(',',':')))
        proof=dict(production=False,parent=m.sha(parent/'manifest.json'),native_sha256=m.sha(native),changed_fields=list(edited),decision_dates=counts,matched_provider_security_dates=hits)
        (stage/'干预范围.json').write_text(json.dumps(proof,ensure_ascii=False,indent=2))
        manifest['files_sha256'].update({k:m.sha(stage/k) for k in ('bars.npz','meta.json','干预范围.json')})
        (stage/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False));stage.rename(target)
def run(scope,base,reg,univ):
    key=scope+'-'+base_name;regular=p/'实测'/key
    while not (regular/'结果.json').is_file():time.sleep(40)
    production=m.read(regular/'结果.json')
    if production['numeric_grade'] in ('A','B'):return
    if scope=='全市场':
        while not (p/'实测/全市场-PXVOL10/结果.json').is_file():time.sleep(40)
    target=lab/(scope+'-仅换估值底座');build(m.b/base,target,reg)
    case,cmd,reference,cash=next(m.new([base_name],target,univ))
    exp='价值归因-'+key;m.execute((exp,cmd,reference,cash))
    result=m.read(p/'实测'/exp/'结果.json')
    assert result['native_sha256']==production['native_sha256'] and result['days']==production['days']==3582
    price=m.read(target/'干预范围.json')
    assert price['parent']==m.sha(m.b/base/'manifest.json')
    cert=dict(case=key,production_manifest=production['manifest'],native=production['native_sha256'],intervention=price,
             counterfactual_manifest=result['manifest'],counterfactual_grade=result['numeric_grade'],daily=result['metrics']['max_daily_rel_pct'],terminal=result['metrics']['terminal_pp'],
             counterfactual_min_cash=result['min_cash'],production_min_cash=production['min_cash'])
    (lab/(scope+'-归因回执.json')).write_text(json.dumps(cert,ensure_ascii=False,indent=2))
if __name__=='__main__':
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        jobs=[]
        for section,scope,base,u in [('full_market','全市场','发布窗5562',None),('sample300','样本300','样本300',m.l/'sample300.txt')]:
            reg=next(x for x in m.score[section] if x['case']==base_name)
            jobs.append(pool.submit(run,scope,base,reg,u))
        for j in jobs:j.result()
