"""Exact business snapshots, strict references, and the original transactions."""
import base64
from copy import deepcopy
from datetime import datetime
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3

import pytest

from lqw import v04_account_storage as codec, v04_execution as execution
from lqw import v04_runtime_history as history, v04_corporate as corporate, v04_service as service
from lqw.contracts import ResearchBlocked
from lqw.migration import _validate_db, export_workspace, import_workspace, MigrationError
from lqw.store import Store, StoreError, canonical, digest
from lqw.v04_document_graph import DocumentGraph
from test_v04_corporate_actions import account, action, dataset, check_journal
from test_v04_execution import T, E, NEXT, lot, config


def right():
    return {"action": {"event_id": "distribution", "source_refs": ["original"]},
            "registration": {"quantity": 100, "zero_opening_event_ids": ["opening-" + str(i) for i in range(500)]},
            "paid": False}


def body(kind="v04_account_event", owner="account", key="distribution"):
    state = {"account_id": owner, "cash": "100.00", "corporate_rights": {key: right()}}
    if kind == "v04_account_event":
        return {"account_id": owner, "sequence": 1, "state": state}
    if kind == "v04_execution_operation":
        return {"account_id": owner, "result": {"account": state}}
    return {"session_id": "session", "date": T, "execution": {"account": state}}


def insert(db, identity, kind, value):
    raw = value if isinstance(value, str) else canonical(value)
    db.execute("INSERT INTO documents VALUES(?,?,?,?,?)", (identity, kind, "now", raw, hashlib.sha256(raw.encode()).hexdigest()))


def physical(store, identity):
    with store.connect() as db:
        return json.loads(db.execute("SELECT payload FROM documents WHERE id=?", (identity,)).fetchone()[0])


def replace(store, identity, value):
    raw = value if isinstance(value, str) else canonical(value)
    with store.connect() as db:
        db.execute("UPDATE documents SET payload=?,payload_sha256=? WHERE id=?", (raw, hashlib.sha256(raw.encode()).hexdigest(), identity))


def ref_in(value, kind="v04_account_event"):
    for key in codec.PATHS[kind]:
        value = value[key]
    return value["corporate_rights"]["distribution"]


def test_all_three_paths_share_complete_values_and_return_independent_copies(tmp_path):
    store = Store(tmp_path)
    for i, kind in enumerate(codec.PATHS):
        value = body(kind)
        created = store.add_document(kind, value, str(i))
        assert {k: v for k, v in created.items() if k not in {"id", "kind", "created_at"}} == value
        packed = physical(store, str(i))
        assert packed["_account_storage"]["expanded_sha256"] == digest(value)
        assert packed["_account_storage"]["expanded_bytes"] == len(canonical(value).encode())
        assert len(canonical(packed)) < len(canonical(value)) / 5
    assert len(store.documents(codec.COMPONENT_KIND)) == 1
    first = store.get_document("0")
    first["state"]["corporate_rights"]["distribution"]["registration"]["zero_opening_event_ids"].append("mutation")
    assert store.get_document("0")["state"] == body()["state"]
    store.add_document("v04_account_event", body(owner="other"), "other")
    store.add_document("v04_account_event", body(key="other-key"), "other-key")
    changed = body(); changed["state"]["corporate_rights"]["distribution"]["paid"] = True
    store.add_document("v04_account_event", changed, "changed")
    assert len(store.documents(codec.COMPONENT_KIND)) == 4


def test_existing_inline_retry_writes_nothing_and_preserves_identity(tmp_path):
    store = Store(tmp_path); value = body()
    with store.connect() as db:
        insert(db, "legacy", "v04_account_event", value)
    store.add_document("v04_account_event", value, "legacy")
    with store.connect() as db:
        execution._write(db, "legacy", "v04_account_event", value, datetime.now(execution.ZONE))
    assert physical(store, "legacy") == value
    assert not store.documents(codec.COMPONENT_KIND)
    created = store.add_document("v04_account_event", value)
    assert created["id"] == "v04_account_event-" + digest(value)[:24]
    with pytest.raises(StoreError): store.add_document("v04_account_event", body(owner="other"), "legacy")
    assert len(store.documents(codec.COMPONENT_KIND)) == 1


def test_component_and_parent_share_transaction_and_existing_component_is_checked(tmp_path):
    store = Store(tmp_path)
    with pytest.raises(RuntimeError), store.connect() as db:
        execution._write(db, "rolled-back", "v04_account_event", body(), datetime.now(execution.ZONE))
        raise RuntimeError("crash before commit")
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM documents").fetchone()[0] == 0
    store.add_document("v04_account_event", body(), "first")
    component = ref_in(physical(store, "first"))["id"]
    corrupt = physical(store, component); corrupt["data"] = "!"
    replace(store, component, corrupt)
    with pytest.raises(StoreError): store.add_document("v04_account_event", body(), "second")
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM documents WHERE id='second'").fetchone()[0] == 0


def test_parent_insert_failure_leaves_no_orphan_components(tmp_path):
    store = Store(tmp_path)
    with store.connect() as db:
        db.execute("CREATE TRIGGER reject_parent BEFORE INSERT ON documents WHEN new.id='parent' "
                   "BEGIN SELECT RAISE(ABORT,'injected parent failure'); END")
    with pytest.raises(sqlite3.IntegrityError, match="injected parent failure"):
        store.add_document("v04_account_event", body(), "parent")
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM documents").fetchone()[0] == 0


@pytest.mark.parametrize("mutation", ["missing", "kind", "account", "key", "physical_sha", "size", "bool_size", "hash", "version", "encoding", "extra", "truncated", "trailing", "concatenated", "base64"])
def test_component_poisoning_is_rejected_even_with_new_outer_hash(tmp_path, mutation):
    store = Store(tmp_path); store.add_document("v04_account_event", body(), "parent")
    component_id = ref_in(physical(store, "parent"))["id"]
    value = physical(store, component_id)
    if mutation in {"missing", "kind", "physical_sha"}:
        with store.connect() as db:
            if mutation == "missing": db.execute("DELETE FROM documents WHERE id=?", (component_id,))
            elif mutation == "kind": db.execute("UPDATE documents SET kind='v04_wrong' WHERE id=?", (component_id,))
            else: db.execute("UPDATE documents SET payload_sha256=? WHERE id=?", ("0" * 64, component_id))
    else:
        if mutation == "account": value["account_id"] = "other"
        elif mutation == "key": value["event_key"] = "other"
        elif mutation == "size": value["expanded_bytes"] += 1
        elif mutation == "bool_size": value["expanded_bytes"] = True
        elif mutation == "hash": value["expanded_sha256"] = "0" * 64
        elif mutation == "version": value["_account_right_component"] = "future"
        elif mutation == "encoding": value["encoding"] = "zip"
        elif mutation == "extra": value["extra"] = 1
        elif mutation == "base64": value["data"] = "!"
        else:
            compressed = base64.b64decode(value["data"])
            compressed = compressed[:-1] if mutation == "truncated" else compressed + (b"junk" if mutation == "trailing" else gzip.compress(b"{}"))
            value["data"] = base64.b64encode(compressed).decode()
        replace(store, component_id, value)
    with pytest.raises(StoreError): store.get_document("parent")
    with store.connect() as db, pytest.raises(ResearchBlocked): execution._read(db, "parent")
    with pytest.raises(MigrationError): _validate_db(store.path)


@pytest.mark.parametrize("mutation", ["marker_missing", "marker_extra", "marker_version", "parent_hash", "parent_size", "metadata", "ref_extra", "ref_hash", "ref_account", "ref_key", "ref_version", "ref_size", "inline_mixed", "nested_marker", "duplicate"])
def test_parent_and_reference_poisoning_fails_before_graph_selection(tmp_path, mutation):
    store = Store(tmp_path); store.add_document("v04_account_event", body(), "parent")
    value = physical(store, "parent"); ref = ref_in(value)
    if mutation == "marker_missing": del value["_account_storage"]
    elif mutation == "marker_extra": value["_account_storage"]["extra"] = 1
    elif mutation == "marker_version": value["_account_storage"]["format"] = "future"
    elif mutation == "parent_hash": value["_account_storage"]["expanded_sha256"] = "0" * 64
    elif mutation == "parent_size": value["_account_storage"]["expanded_bytes"] = codec.MAX_ACCOUNT_BYTES + 1
    elif mutation == "metadata": value["sequence"] += 1
    elif mutation == "ref_extra": ref["extra"] = 1
    elif mutation == "ref_hash": ref["expanded_sha256"] = "0" * 64
    elif mutation == "ref_account": value["account_id"] = value["state"]["account_id"] = "other"
    elif mutation == "ref_key": value["state"]["corporate_rights"]["other"] = value["state"]["corporate_rights"].pop("distribution")
    elif mutation == "ref_version": ref["_account_right_ref"] = "future"
    elif mutation == "ref_size": ref["expanded_bytes"] = 0
    elif mutation == "inline_mixed": value["state"]["corporate_rights"]["distribution"] = right()
    elif mutation == "nested_marker": value["state"]["corporate_rights"]["distribution"] = {"_account_right_ref": "hidden"}
    elif mutation == "duplicate": value = canonical(value)[:-1] + ',"sequence":1}'
    replace(store, "parent", value)
    with pytest.raises(StoreError): store.get_document("parent")
    with store.connect() as db, pytest.raises(codec.AccountStorageError):
        graph = DocumentGraph(db)
        graph.register("parent", "v04_account_event", value if isinstance(value, dict) else codec._loads(value))


@pytest.mark.parametrize("raw", [b'{"x":1,"x":1}', b'{"x":NaN}', b'{"x":1e999}', b'[]', b'{"x": 1}', b'{"_account_right_ref":"x"}'])
def test_rehashed_component_body_cannot_hide_recursive_or_invalid_json(tmp_path, raw):
    store = Store(tmp_path); sha = hashlib.sha256(raw).hexdigest()
    identity = codec._identity("account", "distribution", sha)
    packed = {"_account_right_component": codec.COMPONENT_FORMAT, "account_id": "account", "event_key": "distribution",
              "encoding": "gzip+base64", "expanded_bytes": len(raw), "expanded_sha256": sha,
              "data": base64.b64encode(gzip.compress(raw, mtime=0)).decode()}
    with store.connect() as db: insert(db, identity, codec.COMPONENT_KIND, packed)
    with pytest.raises(StoreError): store.get_document(identity)


def test_graph_charges_expansion_and_cross_kind_and_credentials_are_visible(tmp_path):
    store = Store(tmp_path); store.add_document("v04_account_event", body(), "parent")
    packed = physical(store, "parent")
    with store.connect() as db:
        graph = DocumentGraph(db, max_cache_bytes=1000)
        graph.register("parent", "v04_account_event", packed)
        assert graph["parent"] == ("v04_account_event", body())
        assert not graph.cache and graph.cache_bytes == 0
        insert(db, "ordinary", "v04_other", packed)
    assert store.get_document("ordinary")["_account_storage"] == packed["_account_storage"]
    secret = body(); secret["state"]["corporate_rights"]["distribution"]["password"] = "test-sentinel"
    other = Store(tmp_path / "secret")
    other.add_document("v04_account_event", secret, "secret")
    with pytest.raises(MigrationError, match="凭据字段"): _validate_db(other.path)


def test_component_graph_cache_includes_its_returned_wrapper(tmp_path):
    store = Store(tmp_path); store.add_document("v04_account_event", body(), "parent")
    identity = ref_in(physical(store, "parent"))["id"]
    packed = physical(store, identity)
    with store.connect() as db:
        graph = DocumentGraph(db, max_cache_bytes=packed["expanded_bytes"])
        graph.register(identity, codec.COMPONENT_KIND, packed)
        assert graph[identity][1]["value"] == right()
        assert not graph.cache and graph.cache_bytes == 0


def test_runtime_history_checks_compact_parent_before_using_dates(tmp_path):
    history._indexes.clear()
    store = Store(tmp_path); account(store)
    item = action(); corporate.process(store, dataset([item]), "account", T, phase="after_close")
    expected = history.account_events(store, "account")
    assert expected[-1]["state"]["corporate_rights"]
    tip = expected[-1]["state"]["last_event_id"]
    packed = physical(store, tip); packed["state"]["latest_balance_date"] = "2020-01-01"
    replace(store, tip, packed); history._indexes.clear()
    with pytest.raises(ResearchBlocked): history.account_events(store, "account")


def test_mixed_legacy_component_export_restore_continue_and_export_again(tmp_path):
    store = Store(tmp_path / "source")
    strategy = service.save_strategy(store, service.templates()["momentum"])
    execution.create_account(store, account_id="account", initial_cash="0", initial_lots=[{**lot(version=strategy["version"]), "exit_version": strategy["version"]}],
                             execution_config=config(), strategy_family_id=strategy["definition"]["family_id"],
                             corporate_policy={"tax_profile": "cn_individual_a_share"})
    item = action(); data = dataset([item])
    corporate.process(store, data, "account", T, phase="after_close")
    # Keep one real historical right snapshot inline and retain the new ones.
    events = store.documents("v04_account_event")
    newest = events[0]
    complete = {k: v for k, v in newest.items() if k not in {"id", "kind", "created_at"}}
    replace(store, newest["id"], complete)
    corporate.process(store, data, "account", E, phase="before_open")
    assert check_journal(store)["status"] == "verified"
    expected = execution.get_account(store, "account")
    restored = Store(import_workspace(Path(export_workspace(store)["path"]), tmp_path / "first")["path"])
    assert execution.get_account(restored, "account") == expected
    corporate.process(restored, data, "account", NEXT, phase="after_close")
    final = execution.get_account(restored, "account")
    assert final["cash"] == "100.00" and check_journal(restored)["status"] == "verified"
    second = Store(import_workspace(Path(export_workspace(restored)["path"]), tmp_path / "second")["path"])
    assert execution.get_account(second, "account") == final
    assert check_journal(second)["status"] == "verified"


def test_unrelated_nested_business_names_remain_ordinary_fields(tmp_path):
    store = Store(tmp_path)
    custom = {"_account_storage": "custom business state", "_account_right_ref": {"id": "custom"}}
    for kind in ("v04_run", "v04_plan", "v04_account_event"):
        value = {"custom": custom}
        if kind in codec.PATHS:
            value.update(body(kind))
            value["state"]["corporate_rights"]["distribution"]["custom"] = deepcopy(custom)
        result = store.add_document(kind, value, kind)
        assert result["custom"] == custom
        if kind in codec.PATHS:
            assert result["state"]["corporate_rights"]["distribution"]["custom"] == custom


def test_full_parent_size_checked_before_component_access(tmp_path):
    store = Store(tmp_path); store.add_document("v04_account_event", body(), "parent")
    packed = physical(store, "parent")
    packed["unbound_padding"] = "x" * 100
    class NoLookup:
        def execute(self, *args):
            raise AssertionError("component lookup must follow exact parent expansion bound")
    with pytest.raises(codec.AccountStorageError):
        codec.decode_account(NoLookup(), "v04_account_event", packed, "parent")


def test_unrelated_root_business_names_are_preserved(tmp_path):
    store = Store(tmp_path)
    value = {"_account_storage": "user-defined", "_account_right_ref": {"id": "user-value"}}
    result = store.add_document("v04_python_custom_state", value, "ordinary")
    assert result["_account_storage"] == value["_account_storage"]
    assert result["_account_right_ref"] == value["_account_right_ref"]


@pytest.mark.parametrize("key,custom", [
    ("_account_storage", {"business_note": "ordinary"}),
    ("_account_storage", {"expanded_bytes": 1}),
    ("_account_right_component", {"expanded_bytes": 1}),
])
def test_graph_and_migration_keep_unrelated_root_names_and_actual_cache_size(tmp_path, key, custom):
    store = Store(tmp_path)
    value = {key: custom, "ordinary_data": "x" * 100000}
    store.add_document("v04_custom", value, "ordinary")
    with store.connect() as db:
        graph = DocumentGraph(db, max_cache_bytes=2048)
        graph.register("ordinary", "v04_custom", value)
        assert graph["ordinary"] == ("v04_custom", value)
        assert graph.cache_bytes == 0 and not graph.cache
    _validate_db(store.path)


@pytest.mark.parametrize("key", ["_account_right_ref", "_account_right_component", "_account_storage"])
@pytest.mark.parametrize("nested", [False, True])
def test_runtime_gate_matches_full_reader_for_all_right_protocol_roots(tmp_path, key, nested):
    history._indexes.clear()
    store = Store(tmp_path); initial = account(store)
    identity = initial["last_event_id"]
    value = physical(store, identity)
    custom = {key: "ordinary-if-nested"}
    right_value = {"custom": custom} if nested else custom
    value["state"]["corporate_rights"] = {"distribution": right_value}
    replace(store, identity, value)
    if nested:
        with store.connect() as db:
            assert execution._read(db, identity)["state"]["corporate_rights"]["distribution"] == right_value
        assert history.account_events(store, "account")[0]["state"]["corporate_rights"]["distribution"] == right_value
    else:
        with store.connect() as db, pytest.raises(ResearchBlocked):
            execution._read(db, identity)
        with pytest.raises(ResearchBlocked): history.account_events(store, "account")
    history._indexes.clear()
