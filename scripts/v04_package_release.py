"""Save the reviewed local artifact, without credentials or live workspace files."""
from pathlib import Path
import argparse
import hashlib
import io
import json
import os
import sys
import tarfile
import tempfile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from lqw.build_info import build_identity
from lqw.store import utcnow


def digest_file(path):
    h=hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''):h.update(block)
    return h.hexdigest()


def record(path):
    if path.is_symlink():raise RuntimeError('交付清单不接受符号链接：'+str(path))
    return {'path':path.relative_to(ROOT).as_posix(),'bytes':path.stat().st_size,'sha256':digest_file(path)}


def atomic_write(path, content):
    temporary=None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent,prefix='.'+path.name+'-',delete=False) as out:
            temporary=Path(out.name);out.write(content);out.flush();os.fsync(out.fileno())
        os.replace(temporary,path)
    finally:
        if temporary is not None:temporary.unlink(missing_ok=True)


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--runtime-only',action='store_true');args=parser.parse_args()
    destination=ROOT/'releases/v04-delivery-20261023';destination.mkdir(parents=True,exist_ok=True)
    build=build_identity()
    runtime_paths=[ROOT/name for name in build['files']]
    runtime_paths += sorted(p for p in (ROOT/'web/dist').rglob('*') if p.is_file())
    if not (ROOT/'web/dist/index.html').is_file():raise RuntimeError('先构建界面')
    runtime={'version':'0.4.0','created_at':utcnow(),'build_identity':build,
        'runtime_files':[record(p) for p in sorted(set(runtime_paths))],
        'workspace':'workspaces/v04-delivery-20261023','entry':'打开v0.4研究工作台.command',
        'scope':'Reviewed source startup on this Mac; no installer or credential migration.'}
    runtime_path=destination/'runtime-manifest.json'
    runtime_bytes=(json.dumps(runtime,ensure_ascii=False,indent=2)+'\n').encode()
    if args.runtime_only:
        if build_identity()['source_sha256']!=build['source_sha256']:raise RuntimeError('建立运行清单时源码改变')
        for item in runtime['runtime_files']:
            if digest_file(ROOT/item['path'])!=item['sha256']:raise RuntimeError('建立运行清单时文件改变：'+item['path'])
        atomic_write(runtime_path,runtime_bytes)
        print(json.dumps({'runtime_files':len(runtime['runtime_files']),'source_sha256':build['source_sha256']}));return
    selected=set(runtime_paths)
    for directory in ('lqw','tests','scripts','web/src','web/scripts','docs'):
        for path in (ROOT/directory).rglob('*'):
            if path.is_file() and '__pycache__' not in path.parts and path.suffix not in {'.pyc','.pyo'}:
                selected.add(path)
    for name in ('README.md','pyproject.toml','requirements.lock','requirements.in','web/package.json',
                 'web/package-lock.json','web/vite.config.js','web/index.html','打开v0.4研究工作台.command'):
        path=ROOT/name
        if path.is_file():selected.add(path)
    # Ship the compact final verification evidence with the source. Large saved
    # study inputs/results remain in the separately verified workspace backup.
    evidence=ROOT/'evidence/v04'
    for name in ('full-regression-v5-final.json','full-regression-v5-final.log',
                 'independent-v5-final.json','independent-v5-final.log','doctor-final-v5.json',
                 'v5-source-preservation-independent.json'):
        path=evidence/name
        if not path.is_file():raise RuntimeError('缺少最终核验证据：'+name)
        selected.add(path)
    selected.update(evidence.glob('*.py'))
    for name in ('full-dataset-capacity-v2','python-full-scope-capacity-v2','workspace-restore-v5'):
        selected.update(path for path in (evidence/name).iterdir() if path.is_file() and path.suffix in {'.json','.log','.md'})
    selected.update(evidence/'final-studies-v5'/name for name in ('summary.json','execution.log'))
    records=[record(p) for p in sorted(selected)]
    runtime_relative=runtime_path.relative_to(ROOT).as_posix()
    records.append({'path':runtime_relative,'bytes':len(runtime_bytes),'sha256':hashlib.sha256(runtime_bytes).hexdigest()})
    temporary=None
    try:
        with tempfile.NamedTemporaryFile(dir=destination,prefix='.source-and-docs-',suffix='.tar.gz',delete=False) as out:
            temporary=Path(out.name)
        with tarfile.open(temporary,'w:gz') as output:
            for item in records:
                if item['path']==runtime_relative:
                    member=tarfile.TarInfo(runtime_relative);member.size=len(runtime_bytes);member.mode=0o600
                    output.addfile(member,io.BytesIO(runtime_bytes))
                else:output.add(ROOT/item['path'],arcname=item['path'],recursive=False)
        if build_identity()['source_sha256']!=build['source_sha256']:raise RuntimeError('打包中业务源码改变，不能发布清单')
        for item in records:
            if item['path']!=runtime_relative and digest_file(ROOT/item['path'])!=item['sha256']:
                raise RuntimeError('打包中文件改变：'+item['path'])
        with tarfile.open(temporary,'r:gz') as archive_check:
            members=archive_check.getmembers()
            if len(members)!=len(records) or len({m.name for m in members})!=len(records):raise RuntimeError('归档成员不完整或重复')
            expected={item['path']:item for item in records}
            for member in members:
                item=expected.get(member.name)
                if item is None or not member.isfile() or member.size!=item['bytes']:raise RuntimeError('归档成员不匹配')
                hasher=hashlib.sha256()
                with archive_check.extractfile(member) as source:
                    for block in iter(lambda:source.read(1024*1024),b''):hasher.update(block)
                if hasher.hexdigest()!=item['sha256']:raise RuntimeError('归档内容不匹配：'+member.name)
        archive_sha=digest_file(temporary)
        archive=destination/('source-and-docs-'+archive_sha[:16]+'.tar.gz')
        if archive.exists() and digest_file(archive)!=archive_sha:raise RuntimeError('归档文件身份冲突')
        if not archive.exists():os.replace(temporary,archive)
    finally:
        if temporary is not None:temporary.unlink(missing_ok=True)
    manifest={'created_at':utcnow(),'version':'0.4.0','source_sha256':build['source_sha256'],
        'archive':{'path':archive.name,'bytes':archive.stat().st_size,'sha256':digest_file(archive)},
        'files':records,'excludes':['credentials','sessions','live workspaces','Python runtime','node_modules'],
        'workspace_backup':'See independently verified workspace export referenced by DELIVERY.md.'}
    atomic_write(runtime_path,runtime_bytes)
    atomic_write(destination/'source-manifest.json',(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n').encode())
    print(json.dumps({'files':len(records),**manifest['archive']},ensure_ascii=False))


if __name__=='__main__':main()
