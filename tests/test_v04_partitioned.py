"""Storage invariants; business oracle cases live in readiness_adversarial."""
from copy import deepcopy
from datetime import date,timedelta
from pathlib import Path
import sqlite3
import os

import pytest

from lqw.contracts import ResearchBlocked
from lqw.v04_inputs import Dataset
from lqw import v04_partitioned as storage


def fixture(count=95,securities=4):
    calendar=[(date(2025,12,1)+timedelta(days=i)).isoformat() for i in range(count)]
    ids=[f"S{i:03d}" for i in range(securities)]
    return {"name":"分区边界和逐行原件", "evidence_kind":"synthetic", "calendar":calendar,
        "securities":[{"security_id":sid,"market":"SSE","board":"MAIN","list_date":calendar[0],"membership_status":"known"} for sid in ids],
        "corporate_actions":[{"event_id":"explicit-event-preserved","security_id":ids[0],"record_date":calendar[30]}],
        "cash_distributions":[],"benchmarks":{"raw-source":{"prices":[]}},
        "bars":[{"security_id":sid,"date":day,"open":str(10+i%4),"high":str(11+i%4),"low":str(9+i%4),"close":str(10+i%4),
                 "suspended":False,"st":False,"delisting":False,"adj_factor":"1","source_ref":f"source:{day}"}
                for day in calendar for i,sid in enumerate(ids)]}


def pair(tmp_path,raw):
    memory=Dataset(raw)
    path=tmp_path/"dataset.sqlite"
    manifest=storage.write_partitioned(path,raw,iter(memory.data["bars"]))
    disk=storage.open_partitioned(path,expected_identity=memory.identity,expected_sha256=manifest["file_sha256"])
    return memory,disk,manifest


def test_streaming_identity_and_nonbar_metadata_are_unchanged(tmp_path):
    raw=fixture()
    raw["a_before_bars"]={"汉字":"\n☃"}
    memory,disk,manifest=pair(tmp_path,raw)
    assert disk.identity==memory.identity
    assert disk.row_count==len(raw["bars"])
    assert list(disk.data["bars"])==memory.data["bars"]
    assert {k:v for k,v in disk.data.items() if k!="bars"}=={k:v for k,v in memory.data.items() if k!="bars"}
    assert manifest["file_bytes"]<manifest["uncompressed_bytes"]
    assert disk.metadata["corporate_actions"]==raw["corporate_actions"]
    disk.close()


def test_explicit_sqlite_byte_budget_fails_atomically_without_partial_dataset(tmp_path):
    raw=fixture(count=40,securities=1)
    raw["large_retained_metadata"]="x"*200000
    target=tmp_path/"limited.sqlite"
    with pytest.raises(ResearchBlocked,match="容量上限"):
        storage.write_partitioned(target,raw,iter(raw["bars"]),max_file_bytes=65536)
    assert not target.exists() and not list(tmp_path.glob(".v04-partition-*"))
    saved=storage.write_partitioned(target,raw,iter(raw["bars"]),max_file_bytes=300000)
    assert 65536<saved["file_bytes"]<=300000


def test_verified_file_cache_reuses_only_unchanged_file_and_expected_identities(tmp_path,monkeypatch):
    raw=fixture(count=40,securities=1)
    memory,disk,manifest=pair(tmp_path,raw)
    path=disk.path
    disk.close()
    original=storage.file_sha256
    calls=[]
    def counted(path):
        calls.append(path)
        return original(path)
    monkeypatch.setattr(storage,"file_sha256",counted)
    again=storage.open_partitioned(path,expected_identity=memory.identity,expected_sha256=manifest["file_sha256"])
    assert not calls and again.statistics["verification_cache_hits"]==1
    assert again.statistics["decoded_rows"]==0
    assert again.at("S000",again.calendar[-1])["close"]=="10"
    assert again.statistics["chunk_reads"]>0  # every newly read block still verifies its SHA
    again.verify(force=True)
    assert len(calls)==1
    again.close()
    with pytest.raises(ResearchBlocked,match="摘要不一致"):
        storage.open_partitioned(path,expected_identity=memory.identity,expected_sha256="0"*64)
    previous=len(calls)
    path.chmod(0o600)
    old=path.stat()
    with sqlite3.connect(path) as db:
        db.execute("UPDATE chunks SET sha256=? WHERE id=0",("0"*64,))
    os.utime(path,ns=(old.st_atime_ns,old.st_mtime_ns))
    with pytest.raises(ResearchBlocked):
        storage.open_partitioned(path,expected_identity=memory.identity,expected_sha256=manifest["file_sha256"])
    assert len(calls)==previous+1  # restored mtime cannot hide changed ctime/content


def test_verified_cache_is_bounded_and_unverified_reads_do_not_seed_it(tmp_path,monkeypatch):
    monkeypatch.setattr(storage,"MAX_VERIFIED_FILES",2)
    with storage._VERIFIED_LOCK:
        storage._VERIFIED_FILES.clear()
    raw=fixture(count=31,securities=1)
    paths=[]
    for i in range(3):
        path=tmp_path/f"part-{i}.sqlite"
        value=storage.write_partitioned(path,raw,iter(raw["bars"]))
        unchecked=storage.open_partitioned(path,verify=False)
        unchecked.close()
        assert len(storage._VERIFIED_FILES)==min(i,2)
        checked=storage.open_partitioned(path,expected_identity=value["identity"],expected_sha256=value["file_sha256"])
        checked.close();paths.append(path)
    assert len(storage._VERIFIED_FILES)==2
    assert all(key[0]!=str(paths[0]) for key in storage._VERIFIED_FILES)


def test_dense_month_fallback_keeps_order_and_bounded_merge(tmp_path,monkeypatch):
    raw=fixture()
    monkeypatch.setattr(storage,"MERGE_WINDOW_BYTES",1)
    memory,disk,_=pair(tmp_path,raw)
    assert list(disk.iter_bars())==memory.data["bars"]
    assert list(disk.iter_bars(start=raw["calendar"][30],end=raw["calendar"][50],securities={"S002"}))==list(memory.iter_bars(start=raw["calendar"][30],end=raw["calendar"][50],securities={"S002"}))
    disk.close()


def test_readers_return_copies_and_reviews_never_rewrite_original(tmp_path):
    memory,disk,manifest=pair(tmp_path,fixture())
    day=disk.calendar[50]
    first=disk.at("S000",day)
    first["close"]="999"
    returned=disk.day_versions(day)
    returned["S000"][0]["open"]="999"
    assert disk.at("S000",day)==memory.at("S000",day)
    reviewed=disk.with_reviews([{"scope":{"security_ids":["S000"],"dates":[day],"fields":["close"]}}])
    assert reviewed.at("S000",day)["close"] is None
    assert reviewed.at("S001",day)==memory.at("S001",day)
    assert disk.at("S000",day)["close"]=="10"
    assert storage.file_sha256(disk.path)==manifest["file_sha256"]
    reviewed.close();disk.close()


def test_streaming_coverage_matches_full_rows_and_counts(tmp_path):
    raw=fixture()
    raw["securities"][-1]["membership_status"]="unknown"
    raw["bars"]=[r for r in raw["bars"] if not (r["security_id"]=="S001" and r["date"]==raw["calendar"][30])]
    memory,disk,_=pair(tmp_path,raw)
    rows=[]
    expected=memory.coverage(memory.calendar)
    actual=disk.coverage(disk.calendar,row_sink=rows.append,include_rows=False)
    assert actual=={**expected,"rows":[]}
    assert rows==expected["rows"]
    disk.close()


@pytest.mark.parametrize("failure",["cancel","reverse","duplicate","number"])
def test_failed_stream_never_publishes_or_leaves_partial_file(tmp_path,failure):
    raw=fixture()
    rows=deepcopy(raw["bars"])
    if failure=="reverse":rows[4],rows[5]=rows[5],rows[4]
    if failure=="duplicate":rows.insert(1,deepcopy(rows[0]))
    if failure=="number":rows[15]["close"]="NaN"
    calls=0
    def cancelled():
        nonlocal calls
        calls+=1
        return failure=="cancel" and calls==20
    with pytest.raises(ResearchBlocked):
        storage.write_partitioned(tmp_path/"dataset.sqlite",raw,iter(rows),cancelled=cancelled)
    assert list(tmp_path.iterdir())==[]


def test_existing_file_and_symlink_are_never_overwritten(tmp_path):
    raw=fixture()
    path=tmp_path/"dataset.sqlite"
    path.write_bytes(b"existing")
    with pytest.raises(ResearchBlocked,match="存在"):
        storage.write_partitioned(path,raw,raw["bars"])
    assert path.read_bytes()==b"existing"
    link=tmp_path/"link"
    link.symlink_to(tmp_path,target_is_directory=True)
    with pytest.raises(ResearchBlocked,match="符号链接"):
        storage.write_partitioned(link/"new.sqlite",raw,raw["bars"])


def test_window_query_does_not_decode_complete_years(tmp_path):
    memory,disk,_=pair(tmp_path,fixture(count=800,securities=5))
    disk._cache.clear();disk._cache_size=0
    disk.statistics["decoded_rows"]=0
    day=disk.calendar[-1]
    assert disk.context(day,history_window=10)==memory.context(day,history_window=10)
    assert disk.statistics["decoded_rows"]<5*65
    assert disk.statistics["peak_cache_estimated_bytes"]<=storage.DECODED_CACHE_BYTES
    disk.close()


def test_cross_chunk_revision_overlap_cannot_change_window_meaning(tmp_path):
    memory,disk,_=pair(tmp_path,fixture())
    path=disk.path;disk.close();path.chmod(0o600)
    with sqlite3.connect(path) as db:
        original=db.execute("SELECT * FROM chunks LIMIT 1").fetchone()
        db.execute("INSERT INTO chunks VALUES(?,?,?,?,?,?,?,?,?)",(999,*original[1:]))
        # Keeping the old semantic identity but changing physical layout is not
        # permitted to split one date's revision group across chunks.
        import json
        header=json.loads(db.execute("SELECT payload FROM header").fetchone()[0])
        header["partition_count"]+=1;header["row_count"]+=original[5];header["uncompressed_bytes"]+=original[6]
        header["static_window_contract"]["row_count"]=header["row_count"]
        db.execute("UPDATE header SET payload=?",(storage._raw(header),))
    with pytest.raises(ResearchBlocked,match="重叠"):
        storage.open_partitioned(path)


def test_indexed_conflict_uses_two_earliest_actual_availability_bounds(tmp_path):
    raw=fixture(count=40,securities=1)
    raw["evidence_kind"]="recorded"
    for row in raw["bars"]:
        row.update(published_at=row["date"]+"T15:00:00+08:00",acquired_at=row["date"]+"T16:00:00+08:00",validated_at=row["date"]+"T16:01:00+08:00")
    first=raw["bars"][0]
    # The middle revision is acquired last. Adjacent-pair-only indexing would
    # incorrectly wait for it, although original and r2 already conflict.
    middle=deepcopy(first)|{"revision":"r1","acquired_at":raw["calendar"][20]+"T16:00:00+08:00","validated_at":raw["calendar"][20]+"T16:01:00+08:00"}
    last=deepcopy(first)|{"revision":"r2","acquired_at":raw["calendar"][1]+"T16:00:00+08:00","validated_at":raw["calendar"][1]+"T16:01:00+08:00"}
    raw["bars"]+=[middle,last]
    memory,disk,_=pair(tmp_path,raw)
    assert memory.history("S000",raw["calendar"][0],1)==disk.history("S000",raw["calendar"][0],1)
    for data in (memory,disk):
        with pytest.raises(ResearchBlocked,match="冲突"):
            data.context(raw["calendar"][5],history_window=1)
    disk.close()
