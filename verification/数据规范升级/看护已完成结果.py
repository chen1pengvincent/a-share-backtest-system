"""完成的组合即写入成绩单，磁盘紧张时对本轮已关闭的中间数据库无损压缩。"""
import gzip,hashlib,json,os,shutil,subprocess,sys,time
from pathlib import Path
p=Path(__file__).resolve().parent
def file_sha(f):
    with f.open('rb') as s:return hashlib.file_digest(s,'sha256').hexdigest()
def compress(file):
    target=file.with_suffix(file.suffix+'.gz')
    tmp=target.with_suffix('.part');old=file.stat()
    h=file_sha(file)
    with file.open('rb') as src,tmp.open('wb') as raw,gzip.GzipFile(fileobj=raw,mode='wb',compresslevel=1,mtime=0) as out:
        shutil.copyfileobj(src,out,1024*1024)
    with gzip.open(tmp,'rb') as s:assert hashlib.file_digest(s,'sha256').hexdigest()==h
    after=file.stat();assert old.st_size==after.st_size and old.st_mtime_ns==after.st_mtime_ns
    os.replace(tmp,target)
    receipt=target.with_suffix('.gz.sha256.json')
    receipt.write_text(json.dumps(dict(uncompressed=h,bytes=old.st_size,gzip=file_sha(target),restore_as=file.name)))
    file.unlink()
def compact():
    free=lambda:shutil.disk_usage(p).free/2**30
    if free()>13:return
    roots=list((p/'源码校验中止记录').glob('*/run'))+[f.parent/'run' for f in (p/'实测').glob('*/结果.json')]
    # Checkpoints are scratch copies. Output journals referenced by run_manifest remain byte-for-byte available.
    files=[file for d in roots for file in (d/'checkpoints').glob('*/workspace.sqlite3')]
    files+= [f for d in roots for f in (d/'account-workspace').glob('*/workspace.sqlite3')]
    for file in files:
        if free()>18:break
        if file.is_file() and file.stat().st_size>512*1024:compress(file)
last=-1
while True:
    count=sum(not f.parent.name.startswith('价值归因-') for f in (p/'实测').glob('*/结果.json'))
    certs=len(list((p/'价值归因').glob('*回执.json')))
    scope=(p/'抽样修订/抽样范围交叉核验.json').is_file()
    if (count,certs,scope)!=last:
        check=p/'实测/全市场-R4_04_VALUE_BLEND/结果.json'
        if check.exists() and json.loads((p/'全市场候选PB核验.json').read_bytes())['eligible_source']!='升级后实际决策':
            subprocess.run([sys.executable,str(p/'核验全市场候选覆盖.py')],check=True)
        result=subprocess.run([sys.executable,str(p/'生成升级报告.py')])
        if result.returncode==0:last=(count,certs,scope)
    compact()
    if (p/'完整对比结果.json').is_file() and count==43:break
    time.sleep(45)
