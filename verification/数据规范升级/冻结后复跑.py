"""用冻结源码运行所有登记组；只接管已存在且源码一致的进程。"""
import concurrent.futures,fcntl,hashlib,importlib,json,os,shutil,subprocess,sys,time
from pathlib import Path
m=importlib.import_module('运行升级实测');p=m.p
snap=p/'冻结实测源码/source'
if not snap.exists():
    snap.parent.mkdir(exist_ok=True)
    tmp=snap.parent/'.stage'
    shutil.copytree(m.src,tmp,ignore=shutil.ignore_patterns('.venv','__pycache__','.pytest_cache','._*','*.npz'),symlinks=True)
    (tmp/'.venv').symlink_to(m.src/'.venv',target_is_directory=True);tmp.rename(snap)
m.inputs=snap/'audit/rebuild/run_backtest.py'
os.environ['LQW_SOURCE']=str(snap)
def inventory(folder):
    frozen=json.loads((folder/'run/code-inventory-run.json').read_bytes())
    for v in frozen:
        k=v['path'];sub=Path(k[7:]) if k.startswith('source/') else Path('audit')/k
        source=m.src if sub.name.startswith('._') else snap
        assert m.sha(source/sub)==v['sha256']
    return m.sha(folder/'run/code-inventory-run.json')
held=m.read(p/'沿用中的同版进程.json');locks=p/'实测锁';locks.mkdir(exist_ok=True)
def execute(job):
    key=job[0];folder=p/'实测'/key
    with (locks/key).open('w') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if key in held:
            inventory(folder)
            while True:
                cmd=subprocess.run(['ps','-p',str(held[key]),'-o','command='],capture_output=True,text=True).stdout
                if str(folder/'run') not in cmd:break
                time.sleep(12)
        m.execute(job)
        if not (folder/'结果.json').exists():raise RuntimeError('运行失败 '+key)
        inventory(folder)
def run_jobs(cases,count):
    with concurrent.futures.ThreadPoolExecutor(max_workers=count) as pool:
        futures={pool.submit(execute,c):c[0] for c in cases}
        for f in concurrent.futures.as_completed(futures):
            try:f.result()
            except Exception as ex:print('CASE_EXCEPTION',futures[f],repr(ex),flush=True)
history=list(m.history())
priority=['F01_BP-1000000','R4_04_VALUE_BLEND-100000','S01_DMA-1000000','R4_01_CHANNEL55-100000','R4_02_RSI2-100000','R4_03_REV5-100000','R4_08_RANGE20-100000']
history.sort(key=lambda x:(priority.index(x[0]) if x[0] in priority else 100,x[0]))
small=list(m.new(['R4_04_VALUE_BLEND','PXVOL10','R4_01_CHANNEL55','R4_03_REV5'],m.b/'样本300',m.l/'sample300.txt'))
small=list(m.new(['IND_01_KDJ_DAILY','IND_02_KDJ_WEEKLY','IND_03_MACD_KDJ_RESONANCE'],m.b/'指标39',p/'指标39股名单.txt'))+small
small.sort(key=lambda x:0 if '300-R4_04' in x[0] else 1)
full=list(m.new(['R4_04_VALUE_BLEND','PXVOL10'],m.b/'发布窗5562'))
# Existing processes already consume three historical slots and one indicator slot.
# Absorb their cases into this queue first so no duplicate backtest is submitted.
history.sort(key=lambda x:x[0] not in held);small.sort(key=lambda x:x[0] not in held)
with concurrent.futures.ThreadPoolExecutor(max_workers=3) as parents:
    futures=[parents.submit(run_jobs,cs,n) for cs,n in [(full,1),(small,3),(history,4)]]
    for f in futures:f.result()
