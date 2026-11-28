"""在全市场或抽样槽闲置时接跑排队的历史策略，同一案例始终只运行一次。"""
import concurrent.futures,fcntl,importlib,os,subprocess,time
from pathlib import Path
m=importlib.import_module('运行升级实测');p=m.p
snap=p/'冻结实测源码/source';m.inputs=snap/'audit/rebuild/run_backtest.py';os.environ['LQW_SOURCE']=str(snap)
cases=list(reversed(sorted(m.history(),key=lambda v:v[0])))
def reserve(job):
    key=job[0];folder=p/'实测'/key
    with (p/'实测锁'/key).open('w') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return
        if (folder/'结果.json').is_file():return
        print('接跑',key,flush=True);m.execute(job)
with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
    active={}
    while True:
        active={k:f for k,f in active.items() if not f.done() or f.result()}
        pending=[job for job in cases if not (p/'实测'/job[0]/'结果.json').exists() and job[0] not in active]
        if not pending and not active:break
        commands=subprocess.check_output(['ps','-axo','command='],text=True).splitlines()
        live=sum('Python.app/Contents/MacOS/Python ' in s and 'audit/rebuild/run_backtest.py --data ' in s and str(p/'底座') in s for s in commands)
        live+=sum('Python.app/Contents/MacOS/Python ' in s and 'audit/rebuild/run_backtest.py --data ' in s and str(p/'价值归因') in s for s in commands)
        slots=min(8-live,3-len(active))
        if slots>0:
            for job in pending:
                key=job[0]
                if (p/'实测'/key).exists():continue
                active[key]=pool.submit(reserve,job);slots-=1
                if slots==0:break
        time.sleep(35)
