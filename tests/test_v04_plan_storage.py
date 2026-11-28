"""Storage changes must preserve complete plans and the original transaction."""
from copy import deepcopy
from datetime import datetime
import base64
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3

import pytest

from lqw import v04_execution as execution, v04_plan_storage as codec, v04_service as service
from lqw.contracts import ResearchBlocked
from lqw.migration import MigrationError, export_workspace, import_workspace, _validate_db
from lqw.store import Store, StoreError, canonical, digest
from lqw.v04_document_graph import DocumentGraph
from test_v04_execution import account, draft, buy, Clock, T, E, opening
from test_v04_migration import populated


def body():
    return {"account_id": "account", "execute_date": E, "plan_id": "p",
            "input_manifest": {"sources": [{"id": "original-" + str(i), "note": "资料" * 100} for i in range(1000)]}}


def envelope(raw):
    return {"_plan_storage": codec.FORMAT, "account_id": "account", "execute_date": E,
            "encoding": "gzip+base64", "expanded_bytes": len(raw), "expanded_sha256": hashlib.sha256(raw).hexdigest(),
            "data": base64.b64encode(gzip.compress(raw, mtime=0)).decode()}


def insert(db, identity, kind, value):
    raw = canonical(value)
    db.execute("INSERT INTO documents VALUES(?,?,?,?,?)", (identity, kind, "2026-10-22T00:00:00+08:00", raw, hashlib.sha256(raw.encode()).hexdigest()))


def large_draft(store, *, live=False):
    value = draft(account(store, live=live), [buy()])
    value["request"]["input_manifest"]["annotation"] = "原始输入证据" * 30000
    return value


def test_lossless_deterministic_and_small_inline():
    value = body(); packed = codec.encode_plan(value)
    assert packed == codec.encode_plan(value)
    assert packed["_plan_storage"] == codec.FORMAT
    assert len(canonical(packed)) < len(canonical(value)) / 10
    assert canonical(codec.decode_plan(packed)).encode() == canonical(value).encode()
    assert codec.decode_plan({"old": "inline"}) == {"old": "inline"}
    assert codec.encode_plan({"old": "inline"}) == {"old": "inline"}


@pytest.mark.parametrize("field,value", [
    ("_plan_storage", "future-format"), ("encoding", "zip"), ("account_id", "wrong"),
    ("execute_date", "2026-10-26"), ("expanded_bytes", True), ("expanded_bytes", 0),
    ("expanded_bytes", codec.MAX_PLAN_BYTES + 1), ("expanded_sha256", "0" * 64),
    ("data", "!"), ("extra", "unexpected")])
def test_envelope_rejects_rehashed_tampering(field, value):
    packed = codec.encode_plan(body()); packed[field] = value
    with pytest.raises(codec.PlanStorageError):
        codec.decode_plan(packed)


@pytest.mark.parametrize("mutation", ["short_size", "long_size", "truncated", "trailing", "concatenated", "missing_key"])
def test_bounded_gzip_and_exact_stream(mutation):
    packed = codec.encode_plan(body())
    if mutation == "short_size": packed["expanded_bytes"] = 10
    elif mutation == "long_size": packed["expanded_bytes"] += 1
    elif mutation == "missing_key": del packed["data"]
    else:
        raw = base64.b64decode(packed["data"])
        raw = raw[:-1] if mutation == "truncated" else raw + (b"junk" if mutation == "trailing" else gzip.compress(b"{}"))
        packed["data"] = base64.b64encode(raw).decode()
    with pytest.raises(codec.PlanStorageError): codec.decode_plan(packed)


@pytest.mark.parametrize("raw", [
    b'{"account_id":"account","account_id":"account","execute_date":"2026-10-23"}',
    b'{"account_id":"account","execute_date":"2026-10-23","value":NaN}',
    b'{"account_id":"account","execute_date":"2026-10-23","value":1e999}',
    b'{"account_id": "account", "execute_date": "2026-10-23"}',
    b'[]', b'{"_plan_storage":"nested","account_id":"account","execute_date":"2026-10-23"}',
])
def test_rehashed_noncanonical_or_invalid_json_body(raw):
    with pytest.raises(codec.PlanStorageError): codec.decode_plan(envelope(raw))


def test_duplicate_envelope_fields_rejected_by_public_readers(tmp_path):
    store = Store(tmp_path)
    raw = canonical(codec.encode_plan(body()))
    raw = raw[:-1] + ',"expanded_bytes":' + str(len(canonical(body()).encode())) + '}'
    with store.connect() as db:
        db.execute("INSERT INTO documents VALUES(?,?,?,?,?)", ("p", "v04_plan", "now", raw, hashlib.sha256(raw.encode()).hexdigest()))
    with pytest.raises(StoreError): store.get_document("p")
    with store.connect() as db, pytest.raises(ResearchBlocked): execution._read(db, "p", "v04_plan")


def test_store_and_execution_preserve_legacy_physical_bytes_on_semantic_retry(tmp_path):
    store = Store(tmp_path); value = body()
    with store.connect() as db: insert(db, "p", "v04_plan", value)
    store.add_document("v04_plan", value, "p")
    with store.connect() as db:
        execution._write(db, "p", "v04_plan", value, datetime.fromisoformat(T + "T22:00:00+08:00"))
        raw = db.execute("SELECT payload FROM documents WHERE id='p'").fetchone()[0]
    assert raw == canonical(value)
    assert "_plan_storage" not in store.get_document("p")
    with pytest.raises(StoreError): store.add_document("v04_plan", {**value, "extra": 1}, "p")
    created = store.add_document("v04_plan", value)
    assert created["id"] == "v04_plan-" + digest(value)[:24]
    with store.connect() as db:
        packed = json.loads(db.execute("SELECT payload FROM documents WHERE id=?", (created["id"],)).fetchone()[0])
        assert packed["_plan_storage"] == codec.FORMAT


def test_graph_cache_charges_expanded_bytes(tmp_path):
    store = Store(tmp_path); value = body(); packed = codec.encode_plan(value)
    with store.connect() as db:
        insert(db, "p", "v04_plan", packed)
        graph = DocumentGraph(db, max_cache_bytes=10000)
        graph.register("p", "v04_plan", packed)
        assert list(graph.identities("v04_plan", account_id="account")) == ["p"]
        assert graph["p"] == ("v04_plan", value)
        assert graph.cache_bytes == 0 and not graph.cache


@pytest.mark.parametrize("kind", ["v04_daily", "unrecognized_kind"])
def test_envelope_cannot_hide_in_other_document_types(tmp_path, kind):
    store = Store(tmp_path); packed = codec.encode_plan(body())
    with pytest.raises(StoreError): store.add_document(kind, packed)
    with store.connect() as db: insert(db, "hidden", kind, packed)
    with pytest.raises(StoreError): store.get_document("hidden")
    with pytest.raises(MigrationError): _validate_db(store.path)


def test_compressed_publication_proof_order_fees_and_retry(tmp_path):
    store = Store(tmp_path); prepared = large_draft(store)
    plan = execution.publish_plan(store, prepared, business_event_id="compressed", _runtime=Clock())
    with store.connect() as db:
        raw, physical_sha = db.execute("SELECT payload,payload_sha256 FROM documents WHERE id=?", (plan["plan_id"],)).fetchone()
        complete = execution._read(db, plan["plan_id"], "v04_plan")
    assert json.loads(raw)["_plan_storage"] == codec.FORMAT
    assert physical_sha != plan["commit_proof"]["plan_sha256"] == digest(complete)
    assert execution.publish_plan(store, prepared, business_event_id="compressed", _runtime=Clock()) == plan
    result = execution.execute_open(store, "account", E, opening("A"), business_event_id="opening")
    assert result["account"]["cash"] == "4994.90"
    assert result["fills"][0]["quantity"] == 500
    assert execution.replay_account(store, "account")["account"] == result["account"]


@pytest.mark.parametrize("phase,count", [("before_plan_commit", 0), ("after_plan_commit", 1), ("before_proof_commit", 1)])
def test_compressed_plan_keeps_transaction_and_deadline_recovery(tmp_path, phase, count):
    store = Store(tmp_path); prepared = large_draft(store, live=True)
    with pytest.raises(RuntimeError, match="injected"):
        execution.publish_plan(store, prepared, business_event_id="crash", _runtime=Clock(crash=phase))
    assert len(store.documents("v04_plan")) == count
    if count:
        recovered = execution.recover_publications(store, "account", _runtime=Clock(T + "T23:00:01+08:00"))
        assert recovered[0]["status"] == "expired_unproved"
        assert execution.publish_plan(store, prepared, business_event_id="crash", _runtime=Clock())["status"] == "expired_unproved"


def test_compressed_export_restore_preserves_all_documents(tmp_path, populated, monkeypatch):
    store, *_ = populated
    monkeypatch.setattr(codec, "MIN_COMPRESS_BYTES", 1)
    with store.connect() as db:
        for identity, raw in db.execute("SELECT id,payload FROM documents WHERE kind='v04_plan'").fetchall():
            packed = canonical(codec.encode_plan(json.loads(raw)))
            assert "_plan_storage" in json.loads(packed)
            db.execute("UPDATE documents SET payload=?,payload_sha256=? WHERE id=?", (packed, hashlib.sha256(packed.encode()).hexdigest(), identity))
    expected = store.documents("v04_plan")
    archive = export_workspace(store)
    restored = Store(import_workspace(Path(archive["path"]), tmp_path / "restore")["path"])
    assert restored.documents("v04_plan") == expected


def test_credential_check_sees_expanded_plan(tmp_path):
    store = Store(tmp_path); value = body(); value["password"] = "must-not-pass"
    with store.connect() as db: insert(db, "p", "v04_plan", codec.encode_plan(value))
    with pytest.raises(MigrationError, match="凭据字段"):
        _validate_db(store.path)


def test_impact_streams_nested_references_and_correction_loads_only_current_plan(tmp_path, monkeypatch):
    store = Store(tmp_path)
    original = store.add_document("v04_strategy", {"version": "root-version"}, "root")
    plan = body(); plan["input_manifest"]["nested"] = {"source": "root-version"}
    store.add_document("v04_plan", plan, "p")
    store.add_document("v04_backtest_step", {"plan": "p"}, "step")
    result = service.impact_analysis(store, [original["id"]])
    assert result["affected_ids"] == ["p", "root", "step"]
    assert [item["id"] for item in result["records"]] == ["p", "root", "step"]
    original_iter = store.iter_documents
    def iterator(kind):
        assert kind != "v04_plan", "correction must not enumerate historical plans"
        yield from original_iter(kind)
    monkeypatch.setattr(store, "iter_documents", iterator)
    assert service._correction_targets(store, {"affected_ids": ["p"]}, result) == []
