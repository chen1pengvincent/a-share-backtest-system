"""只重跑七个指定案例及对应的同口径对照，输出在独立版本目录。"""
import concurrent.futures
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

import numpy as np

m = importlib.import_module('运行升级实测')
history_control = importlib.import_module('历史价值单源复跑')
single = importlib.import_module('复核PB与均线单字段')
market = importlib.import_module('核验价值策略剩余归因')
v = m.p / 'PB修复'
bases, lab, results = v/'底座', v/'价值归因', v/'实测'
lab.mkdir(exist_ok=True)
history_control.lab = lab
history_control.target = lab/'历史30-仅换估值底座'
locks = {name: threading.Lock() for name in ('历史30','全市场','样本300','F01_BP','S05_VALUE')}
engine_slots = threading.Semaphore(5)


def build_pe(parent, target):
    archived = m.e/'归因实验/S05-仅更换季度PE/data'
    prior_manifest = m.read(archived/'manifest.json')
    intervention = prior_manifest['counterfactual']
    assert intervention['columns'] == ['pe_ttm'] and m.sha(archived/'bars.npz') == prior_manifest['files_sha256']['bars.npz']
    prior = m.r/'data/market-repaired-20261120'/parent.name
    assert m.sha(prior/'manifest.json') == intervention['parent_manifest_sha256']
    assert m.sha(prior/'bars.npz') == m.read(prior/'manifest.json')['files_sha256']['bars.npz']
    with np.load(parent/'bars.npz') as z, np.load(prior/'bars.npz') as a, np.load(archived/'bars.npz') as b:
        values = {name:z[name] for name in z.files}
        for k in ('sid','date'):
            assert np.array_equal(a[k],b[k]) and np.array_equal(b[k],values[k])
        assert np.array_equal(a['pe_ttm'],values['pe_ttm'],equal_nan=True)
        values['pe_ttm'] = b['pe_ttm']
    with tempfile.TemporaryDirectory(dir=lab) as tmp:
        stage = Path(tmp)/'data'
        stage.mkdir()
        np.savez_compressed(stage/'bars.npz',**values)
        for f in parent.iterdir():
            if f.name not in ('bars.npz','meta.json','manifest.json'):
                (stage/f.name).symlink_to(f.resolve())
        meta = m.read(parent/'meta.json')
        meta['dataset_identity'] += ':FORENSIC_QUARTER_PE'
        proof = dict(parent=m.sha(parent/'manifest.json'),changed_fields=['pe_ttm'],
                     observed_sha256=intervention['native_sha256'],old_control=m.sha(archived/'manifest.json'))
        for n, obj in [('meta.json',meta),('干预范围.json',proof)]:
            (stage/n).write_text(json.dumps(obj,ensure_ascii=False))
        man=m.read(parent/'manifest.json')
        man['files_sha256'].update({n:m.sha(stage/n) for n in ('bars.npz','meta.json','干预范围.json')})
        (stage/'manifest.json').write_text(json.dumps(man,ensure_ascii=False))
        stage.rename(target)


def prepare(key, parent):
    scope = ('样本300' if key.startswith('样本300-') else '全市场' if key.startswith('全市场-')
             else key.split('-')[0] if key.startswith(('F01_','S05_')) else '历史30')
    target=lab/(scope+'-单源')
    with locks[scope]:
        if scope=='历史30':
            history_control.build(parent)
            target=history_control.target
        elif not target.exists() and scope=='F01_BP':
            single.intervention(scope,parent,target)
        elif not target.exists() and scope=='S05_VALUE':
            build_pe(parent,target)
        elif not target.exists():
            section=m.score['sample300' if scope=='样本300' else 'full_market']
            market.build(parent,target,next(r for r in section if r['case']=='R4_04_VALUE_BLEND'))
    assert m.read(target/'干预范围.json')['parent']==m.sha(parent/'manifest.json')
    return target


def run(job, controlled):
    key, cmd, native, cash = job
    cmd=list(cmd)
    i=cmd.index('--data')+1
    parent=bases/Path(cmd[i]).name
    while not (parent/'manifest.json').is_file():
        time.sleep(5)
    case='价值归因-'+key if controlled else key
    cmd[i]=prepare(key,parent) if controlled else parent
    from contextlib import nullcontext
    with (nullcontext() if key.startswith('F01_BP-') else engine_slots):
        m.execute((case,cmd,native,cash),output_root=results)
    result=m.read(results/case/'结果.json')
    assert result['days']==3582
    return result


def sign(key,prod,cf):
    assert prod['native_sha256']==cf['native_sha256']
    command=m.read(results/('价值归因-'+key)/'命令.json')
    source=Path(command[command.index('--data')+1])
    cert=dict(case=key,production_manifest=prod['manifest'],native=prod['native_sha256'],
              counterfactual_manifest=cf['manifest'],counterfactual_grade=cf['numeric_grade'],
              daily=cf['metrics']['max_daily_rel_pct'],terminal=cf['metrics']['terminal_pp'],
              production_min_cash=prod['min_cash'],counterfactual_min_cash=cf['min_cash'],
              intervention=m.read(source/'干预范围.json'))
    target=lab/(key+'-归因回执.json')
    with tempfile.NamedTemporaryFile('w',dir=lab,delete=False) as file:
        json.dump(cert,file,ensure_ascii=False,indent=2)
    os.replace(file.name,target)


def main():
    jobs=[j for j in m.history() if j[0].startswith(('R4_04_VALUE_BLEND-','F01_BP-','S05_VALUE-'))]
    for name,universe in [('样本300',m.l/'sample300.txt'),('发布窗5562',None)]:
        jobs.extend(m.new(['R4_04_VALUE_BLEND'],bases/name,universe))
    jobs.sort(key=lambda j: (not j[0].startswith('F01'),not j[0].startswith('S05'),j[0]))
    assert len(jobs)==7
    with concurrent.futures.ThreadPoolExecutor(max_workers=14) as pool:
        futures={j[0]:[pool.submit(run,j,mode) for mode in (False,True)] for j in jobs}
        waiting={future:(key,mode) for key,pair in futures.items() for mode,future in enumerate(pair)}
        finished={}
        for future in concurrent.futures.as_completed(waiting):
            key,mode=waiting[future]
            pair=finished.setdefault(key,{})
            pair[mode]=future.result()
            if len(pair)==2:sign(key,pair[0],pair[1])


if __name__=='__main__':
    import fcntl
    with (v/'价值复跑.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        main()
