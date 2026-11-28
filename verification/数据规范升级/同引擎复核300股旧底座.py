"""把同一冻结引擎分别用于旧、新样本行情，分解跨版本成绩差异。"""
from concurrent.futures import ThreadPoolExecutor
import importlib
import json
import os
from pathlib import Path
import tempfile
import numpy as np
from 核对历史归因继承 import find_previous

m=importlib.import_module('运行升级实测')
p=m.p
source=p/'冻结实测源码/source'
m.inputs=source/'audit/rebuild/run_backtest.py'
os.environ['LQW_SOURCE']=str(source)
lab=p/'价值归因/样本300-同引擎旧底座'
prior=m.l/'样本行情'
sample=p/'抽样修订/底座/样本300'
rows=m.score['sample300']
data_hash={}
original_configs={}
for ref in rows:
    old=find_previous(ref,ref['local_manifest'])
    previous=m.read(old/'run_manifest.json')
    pointer=previous['files']['data_inventory']
    assert m.sha(old/pointer['path'])==pointer['sha256']
    signed={v['path']:v['sha256'] for v in m.read(old/pointer['path'])}
    assert not data_hash or signed==data_hash
    data_hash=signed
    original_configs[ref['case']]=m.read(old/'execution-config-run.json')
assert all(m.sha(prior/name)==h for name,h in data_hash.items())
if not lab.exists():
    with tempfile.TemporaryDirectory(dir=lab.parent) as tmp:
        stage=Path(tmp)/'data';stage.mkdir()
        for f in prior.iterdir():
            (stage/f.name).symlink_to(f.resolve())
        manifest=dict(production=False,files_sha256=data_hash,description='四个原始运行共同签发的行情、公司行为、行索引与元数据')
        (stage/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2))
        stage.rename(lab)
assert m.read(lab/'manifest.json')['files_sha256']==data_hash
with np.load(lab/'bars.npz') as old,np.load(sample/'bars.npz') as new:
    for key in ('date','sid'):
        assert np.array_equal(old[key],new[key])
    diff={}
    for key in sorted(set(old.files)&set(new.files)):
        a,b=old[key],new[key]
        assert a.shape==b.shape
        ck=(a!=b)&~(np.isnan(a)&np.isnan(b))
        if ck.any():diff[key]=int(ck.sum())
    field_summary=dict(rows=len(old['sid']),changed=diff,old_only=sorted(set(old.files)-set(new.files)),new_only=sorted(set(new.files)-set(old.files)))
(p/'价值归因/样本300-新旧输入逐列核验.json').write_text(json.dumps(field_summary,ensure_ascii=False,indent=2))
families=['R4_01_CHANNEL55','R4_04_VALUE_BLEND','PXVOL10','R4_03_REV5']
def run(job):
    normal,cmd,native,cash=job
    family=normal.split('-',1)[1];key='价值归因-旧底座同引擎-'+family
    m.execute((key,cmd,native,cash))
    folder=p/'实测'/key
    r=m.read(folder/'结果.json')
    config=m.read(folder/'run/execution-config-run.json')
    old_cfg=original_configs[family]
    diffs={k:dict(old=old_cfg.get(k),now=config.get(k)) for k in sorted(set(old_cfg)|set(config)) if old_cfg.get(k)!=config.get(k)}
    sig=m.read(folder/'run/run_manifest.json')
    receipt=dict(case=family,manifest=r['manifest'],registered_native=r['native_sha256'],local_return_pct=r['local_return_pct'],
                 daily=r['metrics']['max_daily_rel_pct'],terminal=r['metrics']['terminal_pp'],numeric_grade=r['numeric_grade'],
                 min_cash=r['min_cash'],old_data_inventory=data_hash,old_execution_config_changes=diffs,
                 strategy_sha256=sig['strategy_sha256'],frozen_code_sha256=sig['code_sha256'],execution_config_sha256=sig['execution_config_sha256'])
    f=p/'价值归因'/(family+'-同引擎旧底座回执.json');temp=f.with_suffix('.tmp')
    temp.write_text(json.dumps(receipt,ensure_ascii=False,indent=2));temp.replace(f)
with ThreadPoolExecutor(max_workers=2) as pool:
    list(pool.map(run,m.new(families,lab,m.l/'sample300.txt')))
