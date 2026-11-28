"""Install the tested fixed bundle; preserve the former app and manual workspace."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import signal
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from lqw.store import Store,digest
from scripts.attended_system_checks import snapshot

EV=ROOT/'evidence/round2'
SOURCE='43c101cc444863dbd1016965505f7fa87e17f38389ed7f1ecd086d9262373043'
APP=Path('/Applications/Local Quant Workbench.app')


def sha(path): return hashlib.sha256(path.read_bytes()).hexdigest()
def read(path): return json.loads(path.read_text())
def write(path,value): path.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n')
def inventory(path):
    return {p.relative_to(path).as_posix(): ({'link':os.readlink(p)} if p.is_symlink() else
            {'bytes':p.stat().st_size,'sha256':sha(p)}) for p in sorted(path.rglob('*')) if p.is_symlink() or p.is_file()}
def signed(path): subprocess.run(['/usr/bin/codesign','--verify','--deep','--strict',str(path)],check=True,capture_output=True)
def alive(pid):
    result=subprocess.run(['/bin/ps','-p',str(pid),'-o','stat='],capture_output=True,text=True)
    return result.returncode==0 and not result.stdout.strip().startswith('Z')


def main():
    assert not (EV/'ai-lock-fixed-app-install.json').exists()
    built=ROOT/'dist/Local Quant Workbench.app'
    current=read(built/'Contents/Resources/build-manifest.json')
    old=read(APP/'Contents/Resources/build-manifest.json')
    assert current['source_sha256']==SOURCE and old['source_sha256']=='00492fdf2d19f47de93f2c053b38c0ebc3e22392bd05530c4402b5ff39b5dc01'
    assert sorted(k for k in old['files'] if old['files'][k]!=current['files'][k])==['lqw/ai.py','lqw/ai_budget.py']
    assert old['frontend_files']==current['frontend_files']
    assert sha(APP/'Contents/MacOS/LocalQuantWorkbench')=='ce3814ab7edbd8faa8439adfebae9b5ff4b8323358e307d25dee224223659fc8'
    for name in ('ai-lock-bundle-smoke.json','ai-lock-frozen-contention.json','offline-bundle-smoke.json','offline-enforcement.json','strategy-semantic-frozen-check.json'):
        data=read(EV/name)
        assert data['status']=='passed' and data.get('source_sha256',data.get('expected_source_sha256'))==SOURCE
    fixture=read(EV/'attended-fixture-preparation.json'); store=Store(Path(fixture['workspace']))
    before=snapshot(store)
    assert not any(t['status'] in {'queued','running'} for t in store.tasks())
    assert before['settings']['ai_enabled'] is before['settings']['schedule_enabled'] is False
    service=read(store.root/'.service.json'); pid=service['pid']
    command=subprocess.check_output(['/bin/ps','-p',str(pid),'-o','command='],text=True).strip()
    assert command.startswith(str(APP/'Contents/MacOS/LocalQuantWorkbench')) and str(store.root) in command
    children=subprocess.run(['/usr/bin/pgrep','-P',str(pid)],capture_output=True,text=True)
    child_pids=[int(x) for x in children.stdout.split()]
    task=store.enqueue('export',{})
    for _ in range(200):
        completed=store.task(task['id'])
        if completed['status'] not in {'queued','running'}: break
        time.sleep(.1)
    assert completed['status']=='succeeded'
    backup=completed['result']; assert sha(Path(backup['path']))==backup['sha256']
    signed(built); expected=inventory(built)
    stage=APP.with_name('.LocalQuantWorkbench-43c101cc-staged.app'); assert not stage.exists()
    subprocess.run(['/usr/bin/ditto',str(built),str(stage)],check=True)
    signed(stage); assert inventory(stage)==expected
    os.kill(pid,signal.SIGTERM)
    for _ in range(200):
        if not any(alive(p) for p in [pid,*child_pids]): break
        time.sleep(.1)
    assert not any(alive(p) for p in [pid,*child_pids])
    retained=ROOT/'releases/0.2.0-before-ai-lock-fix/installed-app-004.app'; assert not retained.exists()
    APP.rename(retained)
    try: stage.rename(APP)
    except BaseException:
        retained.rename(APP)
        raise
    signed(APP); assert inventory(APP)==expected
    dmg=ROOT/'dist/Local-Quant-Workbench-0.2.0-arm64.dmg'
    attached=plistlib.loads(subprocess.check_output(['/usr/bin/hdiutil','attach','-readonly','-nobrowse','-plist',str(dmg)]))
    mount=next(Path(e['mount-point']) for e in attached['system-entities'] if 'mount-point' in e)
    try:
        assert inventory(mount/APP.name)==expected
        signed(mount/APP.name)
    finally:
        subprocess.run(['/usr/bin/hdiutil','detach',str(mount)],check=True,capture_output=True)
    exe=APP/'Contents/MacOS/LocalQuantWorkbench'; exe_sha=sha(exe)
    identity=subprocess.run(['/usr/bin/codesign','-d','-r-','--verbose=4',str(APP)],capture_output=True,text=True,check=True)
    cdhash=re.search(r'^CDHash=([a-f0-9]+)$',identity.stderr,re.M).group(1)
    manifest_sha=sha(APP/'Contents/Resources/build-manifest.json')
    report={'schema':'lqw-ai-lock-installed-app-v1','status':'installed_verified',
        'checked_at_utc':datetime.now(timezone.utc).isoformat(),'app_path':str(APP),'source_sha256':SOURCE,
        'app_manifest_sha256':manifest_sha,'executable_sha256':exe_sha,'cdhash':cdhash,
        'inventory_sha256':digest(expected),'built_staged_installed_equal':True,'signature_verified':True,
        'previous_app_retained':str(retained),'old_parent_and_worker_exited':True,
        'workspace_backup':{k:backup[k] for k in ('path','sha256','bytes')},
        'dmg_sha256':sha(dmg),'dmg_bytes':dmg.stat().st_size,'three_way_file_inventory_equal':True,
        'readonly_mount':True,'volume_detached':True,'gatekeeper_or_quarantine_modified':False,
        'before':before,'new_model_requests':0}
    after=snapshot(store)
    assert all(before[k]==after[k] for k in ('documents','files','budget_sha256','attempts_sha256','settings'))
    report.update(after=after,prior_records_and_budget_unchanged=True)
    write(EV/'ai-lock-fixed-app-install.json',report)
    # Same manual workspace preserves both failed attempts and original AI draft.
    fixture.update(previous_source_sha256=old['source_sha256'],source_sha256=SOURCE,
        checked_at_utc=report['checked_at_utc'],same_workspace_retained=True,
        manual_run_source_sha256=old['source_sha256'],current_backup=report['workspace_backup'])
    write(EV/'attended-fixture-preparation.json',fixture)
    command_path=ROOT/'打开本机验收.command'
    command_path.write_text(command_path.read_text().replace('ce3814ab7edbd8faa8439adfebae9b5ff4b8323358e307d25dee224223659fc8',exe_sha))
    subprocess.run(['/bin/zsh','-n',str(command_path)],check=True)
    with (ROOT/'.acceptance-state/ai-lock-fixed-service.log').open('ab') as log:
        proc=subprocess.Popen([str(exe),'--workspace',str(store.root),'--port','56458','--no-browser'],
            cwd=ROOT,stdin=subprocess.DEVNULL,stdout=log,stderr=log,start_new_session=True)
    for _ in range(100):
        if (store.root/'.service.json').exists() and read(store.root/'.service.json')['pid']==proc.pid: break
        assert proc.poll() is None
        time.sleep(.1)
    assert read(store.root/'.service.json')['pid']==proc.pid
    write(EV/'ai-lock-fixed-service.json',{'status':'started','pid':proc.pid,'workspace':str(store.root),
        'source_sha256':SOURCE,'host':'127.0.0.1:56458','browser_accessed':False,'no_browser':True})
    print(json.dumps({k:report[k] for k in ('status','source_sha256','app_manifest_sha256','executable_sha256','cdhash','dmg_sha256')}))


if __name__=='__main__': main()
