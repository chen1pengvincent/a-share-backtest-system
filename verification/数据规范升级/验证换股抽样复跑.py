import concurrent.futures,fcntl,hashlib,json,os,subprocess,time
from pathlib import Path
import importlib
m=importlib.import_module('运行升级实测');p=m.p
stage=p/'抽样修订';base=stage/'底座/样本300';snap=p/'冻结实测源码/source'
m.inputs=snap/'audit/rebuild/run_backtest.py';os.environ['LQW_SOURCE']=str(snap)
while not (base/'manifest.json').exists():time.sleep(8)
info=m.read(base/'precision-report.json')
assert info['valuation_only_codes']==['601766.SH'] and info['selection_codes']==300
univ=m.l/'sample300.txt';codes=set(univ.read_text().split())
meta=m.read(base/'meta.json');allowed={v['security_id'] for v in meta['securities'] if v['code'] in codes}
support=next(s['security_id'] for s in meta['securities'] if s['code']=='601766.SH')
cs=list(m.new(['R4_03_REV5','R4_04_VALUE_BLEND','R4_01_CHANNEL55','PXVOL10'],base,univ))
def run(job):
    m.execute(job,output_root=stage/'实测')
    key=job[0];folder=stage/'实测'/key;out=folder/'run'
    v=m.read(folder/'结果.json');assert v['days']==3582 and v['metrics']['dates_identical']
    end_days=0;qty=[]
    from decimal import Decimal
    for line in (out/'decisions-run.jsonl').open():
        r=json.loads(line);ev=r.get('evaluation') or {}
        state=ev.get('state',{}).get('entry_by_version',{}).get(ev.get('strategy_version'),{})
        assert set(state.get('selected',[]))<=allowed,r['date']
    for line in (out/'daily-run.jsonl').open():
        r=json.loads(line);held={k for k,w in r['position_weights'].items() if Decimal(w)>0}
        assert held<=allowed|{support}
        if support in held:end_days+=1;qty.append(r['date'])
    receipt=dict(selection_size=len(allowed),support='601766.SH',support_held_days=end_days,first_held=qty[0] if qty else None,last_held=qty[-1] if qty else None,manifest=v['manifest'])
    (folder/'证券范围核验.json').write_text(json.dumps(receipt,ensure_ascii=False,indent=2))
    if key.endswith('R4_03_REV5'):assert end_days>0
    return key
with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:list(pool.map(run,cs))
# The old projection is still needed by its already-running counterfactual.
old_cf=p/'价值归因/样本300-归因回执.json'
while not old_cf.exists():time.sleep(20)
for job in cs:
    key=job[0];old=p/'实测'/key
    while not ((old/'结果.json').exists() or (old/'失败.json').exists()):time.sleep(10)
archive=stage/'修订前';archive.mkdir(exist_ok=True)
for f in [old_cf,p/'实测/价值归因-样本300-R4_04_VALUE_BLEND',p/'价值归因/样本300-仅换估值底座']:
    if f.exists():f.rename(archive/f.name)
old_base=p/'底座/样本300'
if old_base.resolve()!=base.resolve():
    old_base.rename(archive/'原样本300底座');old_base.symlink_to(base,target_is_directory=True)
overview={}
for job in cs:
    key=job[0];old=p/'实测'/key;new=stage/'实测'/key
    if old.resolve()!=new.resolve():
        old.rename(archive/key);old.symlink_to(new,target_is_directory=True)
    before=archive/key/'结果.json';v=m.read(new/'结果.json');summary=m.read(new/'证券范围核验.json')
    summary.update(before=m.read(before)['local_return_pct'] if before.exists() else '2015-06-08 缺换股目标行情',after=v['local_return_pct'])
    overview[key]=summary
(stage/'抽样范围交叉核验.json').write_text(json.dumps(overview,ensure_ascii=False,indent=2))
print('已发布四个同底座的实测',flush=True)
cf=importlib.import_module('核验价值策略剩余归因')
reg=next(r for r in m.score['sample300'] if r['case']=='R4_04_VALUE_BLEND')
cf.run('样本300','样本300',reg,univ)
