from pathlib import Path
import json,os,sys,time,shutil,tempfile,hashlib,importlib
import numpy as np
m=importlib.import_module('运行升级实测');p=m.p
lab=p/'价值归因';target=lab/'历史30-仅换估值底座'
snap=p/'冻结实测源码/source';m.inputs=snap/'audit/rebuild/run_backtest.py';os.environ['LQW_SOURCE']=str(snap)
cases=[r for r in m.history() if r[0].startswith('R4_04_VALUE_BLEND-')]
def build(parent):
    if target.exists():return
    frozen=p.parent/'归因实验/R4_04_VALUE_BLEND-聚宽单源对照/data'
    cert=m.read(frozen/'manifest.json')['counterfactual']
    raw=next((p/'聚宽页面再下载').glob('round4_v2_R4_04*inputs.json'))
    assert m.sha(raw)==cert['native_sha256']
    facts=m.read(raw);pi=m.read(parent/'manifest.json');meta=m.read(parent/'meta.json')
    assert m.sha(parent/'bars.npz')==pi['files_sha256']['bars.npz']
    syms={s['code'].replace('.SH','.XSHG').replace('.SZ','.XSHE'):i for i,s in enumerate(meta['securities'])}
    assert set(syms)==set(facts['metadata']['codes'])
    with np.load(parent/'bars.npz') as data:a={k:data[k] for k in data.files}
    byrow={(int(s),int(d)):i for i,(s,d) in enumerate(zip(a['sid'],a['date'],strict=True))}
    days=set();matched=set()
    for batch in facts['batches']:
        if batch['kind']!='native_PE_TTM_PB':continue
        day=batch['observed_on'];days.add(day);t=meta['calendar'].index(day)
        for row in batch['rows']:
            i=byrow.get((syms[row['code']],t))
            if i is None:continue
            assert i not in matched;matched.add(i)
            for field,key in [('pe_ttm','pe_ratio'),('pb_financial','pb_ratio')]:
                a[field][i]=np.nan if row[key] is None else row[key]
    assert len(days)==59 and len(matched)==cert['positions']
    with tempfile.TemporaryDirectory(dir=lab) as td:
        stage=Path(td)/'data';stage.mkdir()
        np.savez_compressed(stage/'bars.npz',**a)
        for f in parent.iterdir():
            if f.name not in ('meta.json','manifest.json','bars.npz'):(stage/f.name).symlink_to(f.resolve())
        meta['dataset_identity']+=':FORENSIC_NATIVE_PE_PB'
        (stage/'meta.json').write_text(json.dumps(meta,ensure_ascii=False))
        proof=dict(production=False,parent=m.sha(parent/'manifest.json'),source_sha256=m.sha(raw),fields=['pe_ttm','pb_financial'],sessions=len(days),rows=len(matched))
        (stage/'干预范围.json').write_text(json.dumps(proof,ensure_ascii=False,indent=2))
        pi['files_sha256'].update({k:m.sha(stage/k) for k in ('bars.npz','meta.json','干预范围.json')})
        (stage/'manifest.json').write_text(json.dumps(pi,ensure_ascii=False))
        with np.load(parent/'bars.npz') as x,np.load(stage/'bars.npz') as y:
            mask=np.ones(len(a['date']),bool);mask[list(matched)]=False
            for k in x.files:
                if k in proof['fields']:assert np.array_equal(x[k][mask],y[k][mask],equal_nan=True)
                else:assert np.array_equal(x[k],y[k],equal_nan=True)
        stage.rename(target)
if __name__ == '__main__':
    for key,cmd,native,cash in cases:
        regular=p/'实测'/key
        while not (regular/'结果.json').is_file():time.sleep(40)
        production=m.read(regular/'结果.json')
        if production['numeric_grade'] in ('A','B'):continue
        j=cmd.index('--data')+1;parent=Path(cmd[j]);build(parent);cmd[j]=str(target)
        alt='价值归因-历史30-'+key;m.execute((alt,cmd,native,cash));cf=m.read(p/'实测'/alt/'结果.json')
        assert cf['days']==3582 and cf['native_sha256']==production['native_sha256'] and m.read(target/'干预范围.json')['parent']==m.sha(parent/'manifest.json')
        out=dict(case=key,production_manifest=production['manifest'],native=production['native_sha256'],counterfactual_manifest=cf['manifest'],counterfactual_grade=cf['numeric_grade'],daily=cf['metrics']['max_daily_rel_pct'],terminal=cf['metrics']['terminal_pp'],
                 production_min_cash=production['min_cash'],counterfactual_min_cash=cf['min_cash'],intervention=m.read(target/'干预范围.json'))
        (lab/(key+'-归因回执.json')).write_text(json.dumps(out,ensure_ascii=False,indent=2))
