"""Small source-only snapshot under an already reserved delivery stage."""
import argparse
import json
from pathlib import Path
import zipfile

from lqw.data import canonical
from lqw.historical_data import sha_file
from lqw.multiyear_provider import active_storage_stages,ledger,now
from scripts.delivery_resources import BoundedWriter,compressed_bound


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--stage',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();base=Path(__file__).resolve().parents[1]
    stage=json.loads(args.stage.read_bytes());output=args.output.resolve()
    assert output.is_relative_to(base/'evidence/phase1-data-20261012')
    with ledger() as (db,_):
        assert stage['id'] in active_storage_stages(db)
    selected=[]
    for directory in ('lqw','scripts','tests','docs','templates','web/src','web/dist'):
        for path in sorted((base/directory).rglob('*')):
            if path.is_file() and '__pycache__' not in path.parts and path.suffix not in {'.pyc','.pyo'}:
                selected.append((path,'local-quant-workbench/'+path.relative_to(base).as_posix()))
    names=['pyproject.toml','requirements.in','requirements.lock','README.md','LocalQuantWorkbench.spec',
           '启动第1期资料工作台.command','打开多年日频研究.command','web/package.json','web/package-lock.json','web/vite.config.js']
    for name in names:
        path=base/name
        if path.is_file():selected.append((path,'local-quant-workbench/'+name))
    bound,inventory=compressed_bound(selected)
    assert bound<=32*1024**2
    manifest={'created_at':now(),'kind':'source_only_not_a_data_or_runtime_backup','files':inventory,
        'boundary':'Uses this Mac existing runtime and separately retained evidence, workspaces and provider ledger. Original native-v9 archives remain the rollback baseline.'}
    with output.open('xb') as raw:
        with zipfile.ZipFile(BoundedWriter(raw,32*1024**2),'w',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as archive:
            for path,name in selected:archive.write(path,name)
            archive.writestr('SOURCE-MANIFEST.json',canonical(manifest))
    with zipfile.ZipFile(output) as archive:
        assert archive.testzip() is None
        from hashlib import sha256
        for name,ref in inventory.items():
            raw=archive.read(name)
            assert len(raw)==ref['bytes'] and sha256(raw).hexdigest()==ref['sha256']
    report={'status':'passed','path':str(output),'sha256':sha_file(output),'bytes':output.stat().st_size,
        'source_files':len(inventory),'compressed_upper_bound_bytes':bound,'every_member_hash_verified':True,
        'native_v9_archives_overwritten':False,'runtime_or_market_data_copied':False,'manifest':manifest}
    with output.with_suffix('.json').open('xb') as stream:stream.write(canonical(report))
    print(json.dumps({k:v for k,v in report.items() if k!='manifest'},ensure_ascii=False))


if __name__=='__main__':main()
