"""Make retained evidence originals travel with an existing dataset copy.

Only the evidence index and auxiliary manifest change. Four economic input
files remain byte-identical. Never run against a dataset used by a running job.
"""
import argparse
from datetime import datetime,timezone
import hashlib
import json
from pathlib import Path
import shutil


def sha(path):
    with path.open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()


def pack(root):
    root=root.resolve();manifest_path=root/'manifest.json';manifest=json.loads(manifest_path.read_text());index_path=root/manifest['evidence_index'];original_index=index_path.read_bytes();payload=json.loads(original_index)
    if payload.get('path_base')=='index_directory':raise ValueError('This dataset is already portable.')
    before={name:sha(root/name) for name in ('meta.json','bars.npz','day_index.npz','corporate.json')};copied={}
    for record in payload['records']:
        original=Path(record['local_path']);identity=record['sha256']
        if identity not in copied:
            assert original.is_file() and sha(original)==identity,str(original)
            relative='evidence-pack/'+identity+(original.suffix if len(original.suffix)<=8 else '.bin');target=root/relative;target.parent.mkdir(exist_ok=True)
            if not target.exists():shutil.copy2(original,target)
            assert sha(target)==identity
            manifest['files_sha256'][relative]=identity;copied[identity]=relative
        record['local_path']=copied[identity]
    payload['path_base']='index_directory'
    old=root/'provenance/evidence-index-before-portable.json';old.parent.mkdir(exist_ok=True);old.write_bytes(original_index);manifest['files_sha256'][str(old.relative_to(root))]=sha(old)
    index_path.write_text(json.dumps(payload,ensure_ascii=False,indent=2)+'\n');manifest['files_sha256'][manifest['evidence_index']]=sha(index_path)
    report={'schema':'portable-evidence-pack-v1','packed_at':datetime.now(timezone.utc).isoformat(),'original_index_sha256':hashlib.sha256(original_index).hexdigest(),'portable_index_sha256':sha(index_path),'records':len(payload['records']),'unique_originals':len(copied),'original_bytes':sum((root/p).stat().st_size for p in copied.values()),'economic_input_sha256':before,'meaning':'Only source locations changed; evidence bytes, identities, publication times, verified claims and economic inputs are unchanged.'}
    receipt=root/'portable-evidence.json';receipt.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n');manifest['files_sha256'][receipt.name]=sha(receipt)
    assert before=={name:sha(root/name) for name in before}
    manifest_path.write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n');return report


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('data',type=Path);a=p.parse_args();print(json.dumps(pack(a.data),ensure_ascii=False))
