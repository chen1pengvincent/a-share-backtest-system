"""Back up the complete portable daily workspace while its service is closed."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import sys
import tempfile
import zipfile

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
from lqw.migration import export_workspace, import_workspace
from lqw.store import Store


def digest(path):
    value=hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''):value.update(block)
    return value.hexdigest()


@contextmanager
def stopped(root):
    workspace=root/'workspace';workspace.mkdir(exist_ok=True)
    with (workspace/'.daily-service.lock').open('a+') as handle:
        try:fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise RuntimeError('工作台仍在运行。请先双击“停止工作台”，再备份。') from None
        yield workspace


def backup(root, destination):
    root=root.resolve();destination=destination.resolve()
    if destination.exists() or destination.is_relative_to(root):raise ValueError('备份请保存到系统文件夹之外的新文件。')
    with stopped(root) as workspace:
        core=Path(export_workspace(Store(workspace))['path'])
        selected={'workspace/application.lqw.zip':core}
        for folder in ('source','data','evidence'):
            for path in (root/folder).rglob('*'):
                relative=path.relative_to(root)
                if any(p in {'.runtime','.venv','node_modules','__pycache__','.git','.pytest_cache','exports','workspaces'} for p in relative.parts):continue
                if path.is_file() and not path.is_symlink() and path.suffix!='.pyc':selected[relative.as_posix()]=path
        for path in root.iterdir():
            if path.is_file() and not path.name.startswith('.'):selected[path.name]=path
        for path in (workspace/'daily-backtests').rglob('*'):
            if path.is_file() and not path.is_symlink():selected[path.relative_to(root).as_posix()]=path
        records=[{'path':name,'bytes':path.stat().st_size,'sha256':digest(path)} for name,path in sorted(selected.items())]
        manifest={'schema':'daily-system-backup-1','created_at':datetime.now(timezone.utc).isoformat(),'original_root':str(root),
                  'credentials_included':False,'files':records,'runtime':'rebuild offline from included verified vendor materials'}
        destination.parent.mkdir(parents=True,exist_ok=True);temporary=destination.with_suffix(destination.suffix+'.partial')
        try:
            with zipfile.ZipFile(temporary,'x',compression=zipfile.ZIP_DEFLATED,compresslevel=1,allowZip64=True) as archive:
                for record in records:archive.write(selected[record['path']],record['path'])
                archive.writestr('system-manifest.json',json.dumps(manifest,ensure_ascii=False,indent=2))
            with zipfile.ZipFile(temporary) as archive:
                for record in records:
                    with archive.open(record['path']) as stream:
                        value=hashlib.file_digest(stream,'sha256').hexdigest()
                    if value!=record['sha256']:raise RuntimeError('备份期间文件发生变化，请在任务停止后重试。')
            temporary.replace(destination)
        finally:temporary.unlink(missing_ok=True)
    return {'path':str(destination),'bytes':destination.stat().st_size,'sha256':digest(destination),'files':len(records)}


def restore(archive_path, destination):
    destination=destination.resolve()
    if destination.exists():raise ValueError('恢复位置已经存在，请选一个新文件夹。')
    destination.parent.mkdir(parents=True,exist_ok=True)
    scratch=Path(tempfile.mkdtemp(prefix='.daily-restore-',dir=destination.parent))
    try:
        with zipfile.ZipFile(archive_path) as archive:
            manifest=json.loads(archive.read('system-manifest.json'))
            if manifest.get('schema')!='daily-system-backup-1' or manifest.get('credentials_included') is not False:raise ValueError('不是完整系统备份。')
            records=manifest['files'];names=[r['path'] for r in records]
            if len(set(names))!=len(names) or set(archive.namelist())!=set(names)|{'system-manifest.json'}:raise ValueError('备份目录与清单不一致。')
            for record in records:
                name=PurePosixPath(record['path'])
                if name.is_absolute() or '..' in name.parts or '\\' in record['path']:raise ValueError('备份包含无效路径。')
                target=scratch/record['path'];target.parent.mkdir(parents=True,exist_ok=True)
                with archive.open(record['path']) as stream,target.open('xb') as output:shutil.copyfileobj(stream,output)
                if target.stat().st_size!=record['bytes'] or digest(target)!=record['sha256']:raise ValueError('备份内容校验失败。')
        original=scratch/'workspace';core=original/'application.lqw.zip'
        imported=import_workspace(core,scratch/'restored-application')
        restored=Path(imported['path'])
        if (original/'daily-backtests').exists():shutil.move(str(original/'daily-backtests'),restored/'daily-backtests')
        shutil.rmtree(original);shutil.move(str(restored),original);shutil.rmtree(scratch/'restored-application')
        old=manifest['original_root']
        for path in (original/'daily-backtests').glob('*/job.json'):
            job=json.loads(path.read_text());command=job.get('command',[])
            moved=[str(destination)+x[len(old):] if isinstance(x,str) and x.startswith(old+'/') else x for x in command]
            if moved!=command:job['original_command_before_restore']=command;job['command']=moved;path.write_text(json.dumps(job,ensure_ascii=False,indent=2))
        for path in scratch.glob('*.command'):path.chmod(0o755)
        (scratch/'恢复记录.json').write_text(json.dumps({'archive':str(archive_path.resolve()),'archive_sha256':digest(archive_path),'verified_files':len(records),'restored_at':datetime.now(timezone.utc).isoformat(),'runtime_install_required':True},ensure_ascii=False,indent=2))
        scratch.replace(destination)
    finally:
        if scratch.exists():shutil.rmtree(scratch)
    return {'path':str(destination),'verified_files':len(records),'next':'双击安装运行环境，然后打开工作台。'}


def main():
    parser=argparse.ArgumentParser();commands=parser.add_subparsers(dest='action',required=True)
    first=commands.add_parser('backup');first.add_argument('--root',type=Path,required=True);first.add_argument('--out',type=Path,required=True)
    second=commands.add_parser('restore');second.add_argument('--archive',type=Path,required=True);second.add_argument('--out',type=Path,required=True)
    args=parser.parse_args()
    result=backup(args.root,args.out) if args.action=='backup' else restore(args.archive,args.out)
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__':main()
