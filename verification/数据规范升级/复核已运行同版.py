import concurrent.futures,fcntl,importlib,json,time,subprocess
from pathlib import Path
m=importlib.import_module('运行升级实测');p=m.p;snap=p/'冻结实测源码/source'
held=m.read(p/'沿用中的同版进程.json')
cases=list(m.history())+list(m.new(['IND_03_MACD_KDJ_RESONANCE'],m.b/'指标39',p/'指标39股名单.txt'))
def work(job):
    key=job[0];folder=p/'实测'/key
    with (p/'实测锁'/key).open('w') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        inv=m.read(folder/'run/code-inventory-run.json')
        for row in inv:
            k=row['path'];sub=Path(k[7:]) if k.startswith('source/') else Path('audit')/k
            assert m.sha(m.src/sub)==row['sha256']
            if not sub.name.startswith('._'):assert m.sha(snap/sub)==row['sha256']
        while str(folder/'run') in subprocess.run(['ps','-p',str(held[key]),'-o','command='],capture_output=True,text=True).stdout:time.sleep(12)
        m.execute(job)
with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:list(pool.map(work,[c for c in cases if c[0] in held]))
