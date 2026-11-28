"""Re-run registered economic scenarios with the installed engine; preserve dashboard-grade attribution separately."""
from pathlib import Path
import concurrent.futures,fcntl,json,os,sys,subprocess,hashlib
from decimal import Decimal
import numpy as np
p=Path(__file__).resolve().parent;root=p.parents[1];r=root/'股票系统交接包-v3.1.1';src=r/'source';sys.path.insert(0,str(r/'tools'))
import verify_parity as parity
e=root/'核验记录';l=e/'市场实验';b=p/'底座';inputs=src/'audit/rebuild/run_backtest.py'
score=json.loads((e/'34组及新增实测.json').read_bytes())
def read(f):return json.loads(Path(f).read_bytes())
def sha(f):
    with Path(f).open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()
def digest_run(out):
    m=read(out/'run_manifest.json')
    if any(sha(out/v['path'])!=v['sha256'] for v in m['files'].values()):raise ValueError('本地流水摘要不符')
    return sha(out/'run_manifest.json')
def verify_requested_data(out,data):
    signed=read(out/'run_manifest.json')['files']['data_inventory']
    inventory=out/signed['path']
    assert sha(inventory)==signed['sha256']
    base=read(data/'manifest.json')['files_sha256']
    assert all(base[item['path']]==item['sha256'] for item in read(inventory)), '已签发的运行使用了另一套底座'
def registered_base(key,folder,requested):
    # The 36 PB-independent results keep their original signed input. The column
    # comparison links that exact input to the active release for the same universe.
    if not (p/'完整对比结果.json').is_file():return requested
    release=read(p/'完整对比结果.json')
    if release.get('schema')!='普通股PB双口径-v1':return requested
    rows=(r for group in ('histories','full','sample300','indicators') for r in release[group])
    row=next(r for r in rows if r['key']==key)
    assert row['local_manifest_sha256']==sha(folder/'run/run_manifest.json')
    cert=release['pb_repair'][requested.name]
    original=p/row['signed_input']['path']
    assert requested.name==original.parent.name
    assert sha(requested/'manifest.json')==cert['new_manifest']
    assert sha(original)==row['signed_input']['sha256']==cert['new_manifest' if row['production_rerun'] else 'old_manifest']
    assert set(cert['changed_columns'])<={'pb_financial','parent_equity','other_equity_instruments','equity_report_period','equity_published_date','other_equity_blank_assumed_zero','financial_pb_observed'}
    return original.parent

def execute(config,output_root=None):
    key,cmd,native,cash=config;folder=(output_root or p/'实测')/key;folder.mkdir(parents=True,exist_ok=True);out=folder/'run'
    cmd=[str(x) for x in cmd]+['--out',str(out),'--checkpoint-every','600']
    (folder/'命令.json').write_text(json.dumps(cmd,ensure_ascii=False))
    if not (out/'run_manifest.json').is_file():
        if (out/'checkpoint.json').is_file():cmd.append('--resume')
        with (folder/'运行.log').open('a') as f:
            rc=subprocess.run(cmd,cwd=r,stdout=f,stderr=subprocess.STDOUT).returncode
        if rc or not (out/'run_manifest.json').is_file():
            (folder/'失败.json').write_text(json.dumps(dict(returncode=rc,run_failure=(out/'run_failure.json').exists())));print('FAILED',key,rc,flush=True);return
    verify_requested_data(out,Path(cmd[cmd.index('--data')+1]))
    manifest=digest_run(out);result=dict(case=key,manifest=manifest)
    local=parity.load_curve(out/'daily-run.jsonl');result.update(days=len(local),first=local[0]['date'],last=local[-1]['date'],
        local_return_pct=str((local[-1]['equity']/Decimal(cash)-1)*100),min_cash=str(min(row['cash'] for row in local)))
    if native:
        path,digest=native
        if sha(path)!=digest:raise ValueError('聚宽原件摘要不符')
        raw=read(path)['daily'] if path.suffix=='.json' else [json.loads(line) for line in path.open() if line.strip()]
        curves=[dict(date=v['date'],equity=Decimal(str(v['equity'])),cash=Decimal(str(v['cash'])),holdings=Decimal(str(v['holdings_value']))) for v in raw]
        result['jq_return_pct']=str((curves[-1]['equity']/Decimal(cash)-1)*100)
        metrics=parity.compare_curves(local,curves,cash,rel_denominator='new',terminal_sign='base_minus_new')
        assert metrics['dates_identical'] and len(local)==3582
        result.update(metrics=metrics,native_sha256=digest,numeric_grade=parity.grade_of(Decimal(metrics['max_daily_rel_pct']),Decimal(metrics['terminal_pp']),False))
    if key.startswith('指标39-'):
        from 指标原件对照 import compare
        result['free_page']=compare(key.split('-',1)[1],out)
    temp=folder/'结果.tmp';temp.write_text(json.dumps(result,ensure_ascii=False,indent=2));temp.replace(folder/'结果.json')
    print(key,result.get('numeric_grade'),len(local),flush=True)
def history():
    old=parity.build_cases(r,r/'verify/delivery-summary.json')[1];baseline={row['key']:row for row in score['historical']}
    for c in old:
        oldrow=baseline[c['key']];base=b/Path(c['data_orig']).name
        cmd=parity.build_command(c,Path(sys.executable),inputs,base,Path('out'),None)
        j=cmd.index('--out');del cmd[j:j+2]
        parent=(root/oldrow['source']).parent
        candidates=[parent/'command.json',parent.parent/'command.json']
        for candidate in candidates:
            if not candidate.is_file():continue
            prior=read(candidate)
            if isinstance(prior,dict):continue
            for flag in ('--registered-inputs','--rebalance-at-open','--joinquant-target-shares','--joinquant-reference-fees'):
                if flag in prior and flag not in cmd:cmd.append(flag)
            if '--strategy' in prior:cmd[cmd.index('--strategy')+1]=prior[prior.index('--strategy')+1]
            break
        yield (c['key'].replace(':','-'),cmd,(Path(c['native_path']),c['native_sha256']),c['cash'])
def new(families,data,universe=None):
    for family in families:
        ind=family.startswith('IND_');spec=r/'joinquant-strategies/indicator-validation'/(family+'.json') if ind else l/(family+'.json')
        cmd=[sys.executable,inputs,'--data',data,'--strategy',spec,'--start','2012-01-04','--end','2026-10-08','--cash','100000','--tag','run','--jq-parity','--quantity-mode','jq_100','--rebalance-at-open','--registered-inputs']
        if universe:cmd.extend(['--codes-file',universe])
        if not ind:cmd.extend(['--opening-prints',l/'Tushare逐分补证/已核实开盘-v1.json'])
        native=None
        if ind:
            original=p/'聚宽免费流水'/family
            receipt=original/'原件索引.json'
            if receipt.is_file() and read(receipt)['complete']:
                native=original/'daily.jsonl',read(receipt)['stream_sha256']['daily']
        if not ind:
            sec='sample300' if universe else 'full_market'
            reg=next(i for i in score[sec] if i['case']==family);name=next(k for k in reg['native_originals'] if k.endswith('_daily.jsonl'))
            native=e/'聚宽/研究原件'/name,reg['native_originals'][name]['sha256']
        yield ((('指标39' if ind else '样本300') if universe else '全市场')+'-'+family,cmd,native,100000)
if __name__=='__main__':
    mode=sys.argv[1]
    frozen=p/'冻结实测源码/source'
    if frozen.is_dir():
        inputs=frozen/'audit/rebuild/run_backtest.py';os.environ['LQW_SOURCE']=str(frozen)
    if mode=='history':
        cases=list(history());cases.sort(key=lambda row:(not any(v in row[0] for v in ('R4_04','S01','R4_01','R4_02','R4_03','R4_08')),row[0]))
    elif mode=='small':
        cases=list(new(['R4_04_VALUE_BLEND','PXVOL10','R4_01_CHANNEL55','R4_03_REV5'],b/'样本300',l/'sample300.txt'))
        cases=list(new(['IND_01_KDJ_DAILY','IND_02_KDJ_WEEKLY','IND_03_MACD_KDJ_RESONANCE'],b/'指标39',p/'指标39股名单.txt'))+cases
    else:cases=list(new(['R4_04_VALUE_BLEND','PXVOL10'],b/'发布窗5562'))
    lock_dir=p/'实测锁';lock_dir.mkdir(exist_ok=True)
    def registered(job):
        key=job[0];folder=p/'实测'/key
        with (lock_dir/key).open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            if (folder/'结果.json').is_file():
                verify_requested_data(folder/'run',registered_base(key,folder,Path(job[1][job[1].index('--data')+1])))
                assert digest_run(folder/'run')==read(folder/'结果.json')['manifest']
                return
            execute(job)
            if not (folder/'结果.json').is_file():raise RuntimeError('运行未签发 '+key)
    with concurrent.futures.ThreadPoolExecutor(max_workers={'history':3,'small':2,'full':1}[mode]) as pool:list(pool.map(registered,cases))
