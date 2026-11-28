"""A registration proof does not grant unregistered or changed data trust."""
from copy import deepcopy
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import zlib

import pytest

from lqw.contracts import ResearchBlocked
from lqw import v04_partitioned as storage
from lqw.v04_inputs import Dataset


def build(tmp_path):
    raw={"name":"registration proof fixture","evidence_kind":"synthetic","calendar":["2023-01-03","2023-01-04"],
         "securities":[{"security_id":"S","market":"SZSE","membership_status":"known","list_date":"2000-01-01"}],
         "bars":[{"security_id":"S","date":day,"open":"10","high":"11","low":"9","close":"10","adj_factor":"1"}
                 for day in ("2023-01-03","2023-01-04")]}
    memory=Dataset(raw)
    path=tmp_path/"registered.sqlite"
    saved=storage.write_partitioned(path,raw,iter(memory.data["bars"]))
    return path,saved,memory


def open_registered(path,saved,proof=None):
    return storage.open_registered_partitioned(path,expected_sha256=saved["file_sha256"],
        expected_identity=saved["identity"],validation_proof=proof if proof is not None else saved["validation_proof"])


def test_writer_proof_keeps_lazy_read_but_validates_rows_when_read(tmp_path,monkeypatch):
    path,saved,memory=build(tmp_path)
    called=[]
    original=storage.normalize_dataset_bar
    def count(*a,**kw):
        called.append(1)
        return original(*a,**kw)
    monkeypatch.setattr(storage,"normalize_dataset_bar",count)
    data=open_registered(path,saved)
    assert not called and data.statistics["decoded_rows"]==0
    assert data.at("S","2023-01-04")==memory.at("S","2023-01-04")
    assert called
    assert data._verified["verification_mode"].startswith("registered_")
    readback=data.export_validation_proof()
    assert readback["method"]=="full_readback" and data._verified["verification_mode"]=="full"
    data.close()


@pytest.mark.parametrize("change",["missing","wrong_file","wrong_identity","wrong_meta","wrong_index","wrong_count"])
def test_missing_or_mismatched_registry_proof_is_rejected(tmp_path,change):
    path,saved,_=build(tmp_path)
    proof=deepcopy(saved["validation_proof"])
    if change=="missing":
        with pytest.raises(ResearchBlocked):
            storage.open_registered_partitioned(path,expected_sha256=saved["file_sha256"],expected_identity=saved["identity"],validation_proof=None)
        return
    key={"wrong_file":"file_sha256","wrong_identity":"logical_sha256","wrong_meta":"metadata_sha256", "wrong_index":"chunk_index_sha256","wrong_count":"row_count"}[change]
    proof[key]=proof[key]+1 if type(proof[key])is int else "0"*64
    with pytest.raises(ResearchBlocked):
        open_registered(path,saved,proof)


def tamper_close(path):
    path.chmod(0o600)
    with sqlite3.connect(path)as db:
        identity,payload=db.execute("SELECT id,payload FROM chunks ORDER BY id LIMIT 1").fetchone()
        rows=json.loads(zlib.decompress(payload))
        rows[0]["close"]="11"
        raw=storage._raw(rows)
        db.execute("UPDATE chunks SET payload=?,sha256=?,raw_bytes=? WHERE id=?",
                   (zlib.compress(raw),__import__("hashlib").sha256(raw).hexdigest(),len(raw),identity))


def test_same_size_edit_and_new_file_hash_cannot_reuse_original_index_proof(tmp_path):
    path,saved,_=build(tmp_path)
    data=open_registered(path,saved);data.close()
    size=path.stat().st_size
    tamper_close(path)
    assert path.stat().st_size==size
    with pytest.raises(ResearchBlocked,match="文件摘要变化"):
        open_registered(path,saved)
    forged=deepcopy(saved)
    forged["file_sha256"]=storage.file_sha256(path)
    forged["validation_proof"]["file_sha256"]=forged["file_sha256"]
    with pytest.raises(ResearchBlocked,match="索引摘要"):
        open_registered(path,forged)


def test_replacement_inode_and_empty_process_cache_require_file_hash_again(tmp_path,monkeypatch):
    path,saved,_=build(tmp_path)
    first=open_registered(path,saved);first.close()
    calls=[];original=storage.file_sha256
    monkeypatch.setattr(storage,"file_sha256",lambda p:(calls.append(str(p)),original(p))[1])
    copy=tmp_path/"replacement.sqlite";copy.write_bytes(path.read_bytes())
    path.chmod(0o600);os.replace(copy,path)
    again=open_registered(path,saved);again.close()
    assert len(calls)==1
    with storage._VERIFIED_LOCK:
        storage._VERIFIED_FILES.clear()
    again=open_registered(path,saved);again.close()
    assert len(calls)==2


def test_metadata_edit_cannot_be_covered_by_only_replacing_file_checksum(tmp_path):
    path,saved,_=build(tmp_path)
    path.chmod(0o600)
    with sqlite3.connect(path)as db:
        value=json.loads(db.execute("SELECT payload FROM header").fetchone()[0])
        value["metadata"]["name"]="different metadata"
        db.execute("UPDATE header SET payload=?",(storage._raw(value),))
    forged=deepcopy(saved);forged["file_sha256"]=storage.file_sha256(path)
    forged["validation_proof"]["file_sha256"]=forged["file_sha256"]
    with pytest.raises(ResearchBlocked,match="元数据或索引摘要"):
        open_registered(path,forged)


def test_unregistered_old_file_needs_full_readback_before_attestation(tmp_path):
    path,saved,_=build(tmp_path)
    path.chmod(0o600)
    with sqlite3.connect(path)as db:
        value=json.loads(db.execute("SELECT payload FROM header").fetchone()[0])
        value.pop("validation_roots")
        db.execute("UPDATE header SET payload=?",(storage._raw(value),))
    checksum=storage.file_sha256(path)
    forged=deepcopy(saved);forged["file_sha256"]=checksum;forged["validation_proof"]["file_sha256"]=checksum
    with pytest.raises(ResearchBlocked,match="旧文件须先完整"):
        open_registered(path,forged)
    data=storage.open_partitioned(path,expected_sha256=checksum,expected_identity=saved["identity"])
    proof=data.export_validation_proof()
    assert proof["method"]=="full_readback" and data.statistics["decoded_rows"]>0
    data.close()
    registered=storage.open_registered_partitioned(path,expected_sha256=checksum,expected_identity=saved["identity"],validation_proof=proof)
    assert registered.statistics["decoded_rows"]==0
    registered.close()


def test_registry_proof_works_after_process_restart_without_cached_trust(tmp_path):
    path,saved,_=build(tmp_path)
    proof=tmp_path/"proof.json";proof.write_text(json.dumps(saved["validation_proof"]))
    code='''import json,sys
from lqw.v04_partitioned import open_registered_partitioned
p=json.load(open(sys.argv[2]));d=open_registered_partitioned(sys.argv[1],expected_sha256=p["file_sha256"],expected_identity=p["logical_sha256"],validation_proof=p)
assert d.statistics["verification_cache_hits"]==0 and d.statistics["decoded_rows"]==0
assert d.at("S","2023-01-04")["close"]=="10"
print("fresh-process-file-and-block-validation-passed")
'''
    result=subprocess.run([sys.executable,"-c",code,str(path),str(proof)],cwd=Path(__file__).parents[1],capture_output=True,text=True,check=True)
    assert "fresh-process-file-and-block-validation-passed" in result.stdout
