"""An evicted decoded object may reuse only an exact prior byte validation."""
import os
import sqlite3

import pytest

from lqw.contracts import ResearchBlocked
from lqw.v04_inputs import Dataset,input_manifest
from lqw import v04_partitioned as storage


def build(tmp_path, securities=3):
    days=["2023-01-03","2023-01-04","2023-01-05"]
    raw={"evidence_kind":"synthetic","calendar":days,
         "securities":[{"security_id":f"S{i}","market":"SSE","membership_status":"known","list_date":"2000-01-01"} for i in range(securities)],
         "bars":[{"security_id":f"S{i}","date":on,"open":"10","high":"20","low":"9","close":str(10+i),
                  "suspended":False,"st":False,"delisting":False,"adj_factor":"1"} for on in days for i in range(securities)]}
    memory=Dataset(raw);path=tmp_path/"cached.sqlite"
    saved=storage.write_partitioned(path,raw,iter(memory.data["bars"]))
    return memory,path,saved


def open_saved(path,saved):
    return storage.open_registered_partitioned(path,expected_sha256=saved["file_sha256"],
        expected_identity=saved["identity"],validation_proof=saved["validation_proof"])


def test_byte_validation_survives_decoded_eviction_and_keeps_complete_context(tmp_path,monkeypatch):
    memory,path,saved=build(tmp_path)
    monkeypatch.setattr(storage,"DECODED_CACHE_BYTES",1)
    data=open_saved(path,saved)
    first=data.context("2023-01-04",history_window=2)
    count=data.statistics["validated_rows"]
    assert count==len(memory.data["bars"]) and not data._cache
    second=data.context("2023-01-05",history_window=2)
    expected=memory.context("2023-01-05",history_window=2)
    assert second==expected and input_manifest(second)==input_manifest(expected)
    assert data.statistics["validated_rows"]==count
    assert data.statistics["validation_cache_hits"]>0
    assert first==memory.context("2023-01-04",history_window=2)
    data.close()


def test_validation_cache_eviction_rechecks_every_row_and_force_discards_both_caches(tmp_path,monkeypatch):
    _,path,saved=build(tmp_path)
    monkeypatch.setattr(storage,"DECODED_CACHE_BYTES",1)
    monkeypatch.setattr(storage,"MAX_VALIDATED_CHUNKS",2)
    data=open_saved(path,saved)
    for sid in ("S0","S1","S2"):
        data.at(sid,"2023-01-05")
    assert len(data._validated_chunks)==2 and data.statistics["validated_rows"]==9
    data.at("S0","2023-01-05")
    assert data.statistics["validated_rows"]==12
    before=data.statistics["validated_rows"]
    data.verify(force=True)
    assert data.statistics["validated_rows"]==before+9
    data.close()


def test_modified_file_cannot_reuse_warmed_content_validation_even_with_old_mtime(tmp_path,monkeypatch):
    _,path,saved=build(tmp_path)
    monkeypatch.setattr(storage,"DECODED_CACHE_BYTES",1)
    data=open_saved(path,saved);data.at("S0","2023-01-05")
    old=path.stat();path.chmod(0o600)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE chunks SET sha256=? WHERE id=(SELECT min(id) FROM chunks)",("0"*64,))
    os.utime(path,ns=(old.st_atime_ns,old.st_mtime_ns))
    with pytest.raises(ResearchBlocked,match="发生变化"):
        data.at("S0","2023-01-05")
    data.close()


def test_new_reader_and_review_view_do_not_inherit_mutable_validation_cache(tmp_path,monkeypatch):
    _,path,saved=build(tmp_path)
    monkeypatch.setattr(storage,"DECODED_CACHE_BYTES",1)
    first=open_saved(path,saved);first.at("S0","2023-01-05")
    again=open_saved(path,saved)
    assert not again._validated_chunks and again.statistics["validated_rows"]==0
    again.at("S0","2023-01-05")
    assert again.statistics["validated_rows"]==3
    reviewed=first.with_reviews([{"security_ids":["S0"],"dates":["2023-01-05"],"fields":["close"]}])
    assert not reviewed._validated_chunks and reviewed._validated_chunks is not first._validated_chunks
    assert reviewed.at("S0","2023-01-05")["close"] is None
    assert first.at("S0","2023-01-05")["close"]=="10"
    reviewed.close();again.close();first.close()
