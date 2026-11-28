"""在逐案独立复读通过后接通正式入口，保留旧签发文件的可复查副本。"""
import fcntl, hashlib, json, os
from pathlib import Path
import shutil

p=Path(__file__).resolve().parent
v=p/'PB修复';old=v/'修复前'

def read(f):return json.loads(f.read_bytes())
def sha(f):
    with f.open('rb') as s:return hashlib.file_digest(s,'sha256').hexdigest()
def symlink(f,target):
    if f.is_symlink() and Path(os.path.abspath(f.parent/os.readlink(f)))==target.absolute():return
    assert target.exists(),target
    temp=f.with_name(f.name+'.pb-new')
    if temp.is_symlink():temp.unlink()
    temp.symlink_to(target);os.replace(temp,f)
def backup_and_link(f,target,backup):
    if f.is_symlink() and f.resolve()==target.resolve():return
    backup.parent.mkdir(parents=True,exist_ok=True)
    if f.exists() or f.is_symlink():
        if backup.exists() or backup.is_symlink():
            assert f.is_file() and backup.is_file() and sha(f)==sha(backup),(f,backup)
        else:f.rename(backup)
    symlink(f,target)
def pin_prior_inputs():
    # Preserve the original input bytes for old control datasets whose links used the active base path.
    for location in (p/'价值归因',p/'抽样修订/底座',p/'底座',old/'底座原目录'):
        if location.is_symlink() or not location.exists():continue
        for parent,dirs,items in os.walk(location,followlinks=False):
            for name in dirs+items:
                f=Path(parent)/name
                if not f.is_symlink():continue
                lexical=Path(os.path.abspath(f.parent/os.readlink(f)))
                if not lexical.is_relative_to(p/'底座'):continue
                pinned=old/'底座'/lexical.relative_to(p/'底座')
                assert pinned.exists() and (not f.is_file() or sha(pinned)==sha(f)),f
                symlink(f,pinned)
def publish():
    audit=read(v/'最终成绩独立复读.json');score=read(v/'完整对比结果.json')
    assert audit['verified']==43 and audit['report_json_sha256']==sha(v/'完整对比结果.json') and audit['report_markdown_sha256']==sha(v/'最终对比报告.md')
    audit_before=read(old/'最终成绩独立复读.json')['cases']
    pin_prior_inputs()
    backup_and_link(p/'底座',v/'底座',old/'底座原目录')
    for name in ('balances.json.gz','balance_index.json','权益负控.json'):
        backup_and_link(p/'索引'/name,v/'索引'/name,old/'索引'/name)
    for key,case in audit['cases'].items():
        if not case['production_rerun']:continue
        backup_and_link(p/'实测'/key,v/'实测'/key,old/'实测'/key)
        sc='全市场' if key.startswith('全市场-') else '样本300' if key.startswith('样本300-') else key
        original=('历史30-'+key if key.startswith('R4_04') else '历史单字段-'+key if key.startswith('F01_BP') else key)
        for alias in set([key,original]):
            n='价值归因-'+alias
            backup_and_link(p/'实测'/n,v/'实测'/('价值归因-'+key),old/'实测'/n)
        for alias in set([key,sc]):
            n=alias+'-归因回执.json'
            backup_and_link(p/'价值归因'/n,v/'价值归因'/(key+'-归因回执.json'),old/'价值归因'/n)
    # Complete the older release's relative results layout. The original 36
    # signed run directories stay in place; each old report row remains navigable.
    for key,case in audit['cases'].items():
        frozen=old/'实测'/key
        if not case['production_rerun']:symlink(frozen,p/'实测'/key)
        assert sha(frozen/'run/run_manifest.json')==audit_before[key]['run_manifest_sha256']
    symlink(p/'价值归因/普通股PB修复',v/'价值归因')
    for n in ('历史缺值示例.json','历史30股选股归因.json'):
        backup_and_link(p/'价值归因'/n,v/'价值归因'/n,old/'价值归因'/n)
    for n in ('财务元数据勘误.json','供应商PB旁证检验.json','精确回测窗覆盖.json','全市场候选PB核验.json','七套底座分母及输入差异.json','正净资产有量日PB覆盖率.json','原提议覆盖率上界.json','四规则宽松数学上界.json','剩余财报补证清单.json','旧锚点逐股核验.json','剩余历史复权空值核验.json'):
        backup_and_link(p/n,v/n,old/n)
    for loc in (p.parent/'TUSHARE_DATA_SPEC.md',p.parents[1]/'股票系统交接包-v3.1.1/docs/TUSHARE_DATA_SPEC.md'):
        if sha(loc)==score['spec_sha256']:continue
        assert sha(loc)==sha(old/'TUSHARE_DATA_SPEC.md')
        t=loc.with_suffix('.pb-new');shutil.copy2(v/'TUSHARE_DATA_SPEC.md',t);os.replace(t,loc)
    for n in ('最终成绩独立复读.json','最终对比报告.md','完整对比结果.json'):
        backup_and_link(p/n,v/n,old/n)
    assert sha(p/'完整对比结果.json')==audit['report_json_sha256']
    for ds,record in score['pb_repair'].items():assert sha(p/'底座'/ds/'manifest.json')==record['new_manifest']
    print('正式底座、回测和报告入口已接通。')
if __name__=='__main__':
    with (v/'发布.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX);publish()
