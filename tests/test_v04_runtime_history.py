"""Runtime metadata views preserve the old list semantics and source bindings."""
from copy import deepcopy
from datetime import datetime
import hashlib
import json
from pathlib import Path
import random
import sqlite3
import time

import pytest

from lqw.contracts import ResearchBlocked
from lqw.store import Store, canonical
from lqw import v04_execution as execution
from lqw import v04_runtime_history as history
from lqw.v04_corporate import registration_from_events
from test_v04_execution import account, lot
from test_v04_document_graph import baseline_context


@pytest.fixture(autouse=True)
def clear_indexes():
    history._indexes.clear()
    yield
    history._indexes.clear()


def append(store, *, balance=None, opening=None, shares=None, fills=None, padding=None, db=None):
    def write(connection):
        state = execution._account(connection, "account")
        state["latest_balance_date"] = balance
        state.setdefault("tax_lots", [])
        state.setdefault("tax_days", {})
        if padding is not None:
            state["capacity_probe"] = padding
        kind, details = "test_balance", {}
        if opening:
            kind, details = "opening_execution", {"execute_date": opening, "fills": deepcopy(fills or [])}
        elif shares:
            kind, details = "corporate_event", {"event": {"kind": "corporate_action_stage", "stage": "shares", "action": {"ex_date": shares}}}
        return execution._append(connection, state, kind, "test-" + str(state["revision"] + 1), details,
                                 datetime.now(execution.ZONE))
    if db is not None:
        return write(db)
    with store.connect() as connection:
        return write(connection)


def old_events(store):
    prefix = execution._prefix("account")
    with store.connect() as db:
        return [execution._read(db, row[0], "v04_account_event") for row in db.execute(
            "SELECT id FROM documents WHERE id>=? AND id<? ORDER BY id", (prefix, prefix + "~"))]


def test_exact_registration_context_with_nonmonotonic_dates_and_slices(tmp_path):
    store = Store(tmp_path)
    account(store, lots=[lot()])
    rng = random.Random(830)
    days = ["2026-10-20", "2026-10-22", "2026-10-26"]
    for i in range(1, 19):
        opts = {"balance": rng.choice([None, *days])}
        if i % 3 == 0:
            opts["opening"] = rng.choice(days)
        elif i % 4 == 0:
            opts["shares"] = rng.choice(days)
        append(store, **opts)
    expected, full = old_events(store), history.account_events(store, "account")
    assert list(full) == expected
    assert full == expected and expected == full
    assert full != {}
    for end in (1, 7, len(expected)):
        for selector in (slice(None), slice(1, None, 2), slice(None, None, -1)):
            view = full[:end][selector]
            selected = sorted(expected[:end][selector], key=lambda item: item["sequence"])
            assert list(view) == selected
            if not selected:
                continue
            for day in ["2026-10-19", *days]:
                context = view.registration_context("account", day)
                context["economic_events"] = list(context["economic_events"])
                assert context == baseline_context(selected, day)
                assert registration_from_events(view, "account", "A", day) == registration_from_events(selected, "account", "A", day)
    assert full._index.metadata_reads == len(expected)
    with pytest.raises(ResearchBlocked):
        full.registration_context("different-account", days[0])


def test_fixed_tip_date_index_incremental_and_multiple_stores(tmp_path):
    store = Store(tmp_path)
    account(store)
    append(store, balance="2026-10-26", opening="2026-10-22", fills=[{"order_id": "old"}])
    before = history.account_events(store, "account")
    original_tip = before[-1]
    append(store, balance="2026-10-21", opening="2026-10-22", fills=[{"order_id": "new"}])
    append(store, balance="2026-10-23", opening="2026-10-23")
    after = history.account_events(Store(tmp_path), "account")
    assert before._index is after._index
    assert len(before) == 2 and len(after) == 4 and before[-1] == original_tip
    assert before.tax_fills("2026-10-22") == [{"order_id": "old"}]
    assert after.tax_fills("2026-10-22") == [{"order_id": "old"}, {"order_id": "new"}]
    assert before.opening_dates(None, "2026-10-30") == ["2026-10-22"]
    assert after.opening_dates("2026-10-22", "2026-10-23") == ["2026-10-23"]
    assert after.registration_context("account", "2026-10-22")["selected"]["sequence"] == 2
    assert after._index.metadata_reads == 4
    assert history.account_events(store, "account")._index.metadata_reads == 4
    changed = after[-1]
    changed["state"]["cash"] = "corrupt-caller-copy"
    assert after[-1]["state"]["cash"] != changed["state"]["cash"]


@pytest.mark.parametrize("change", ["delete-middle", "delete-tip", "rewrite-with-sha", "change-kind"])
def test_captured_source_fingerprint_rejects_changes(tmp_path, change):
    store = Store(tmp_path)
    account(store)
    append(store, balance="2026-10-21")
    append(store, balance="2026-10-22")
    view = history.account_events(store, "account")
    target = view.ids[-1 if change == "delete-tip" else 1]
    with store.connect() as db:
        if change.startswith("delete"):
            db.execute("DELETE FROM documents WHERE id=?", (target,))
        elif change == "change-kind":
            db.execute("UPDATE documents SET kind='other' WHERE id=?", (target,))
        else:
            value = execution._read(db, target)
            value["state"]["cash"] = "999"
            raw = canonical(value)
            db.execute("UPDATE documents SET payload=?,payload_sha256=? WHERE id=?", (raw, hashlib.sha256(raw.encode()).hexdigest(), target))
    for _ in range(2):
        with pytest.raises(ResearchBlocked) as failure:
            history.account_events(store, "account")
        assert failure.value.code == "v04_runtime_history_source_changed"
    with pytest.raises(ResearchBlocked):
        view[-1 if change == "delete-tip" else 1]


def test_payload_change_without_sha_cannot_change_previously_verified_selection(tmp_path):
    store = Store(tmp_path)
    account(store)
    append(store, balance="2026-10-21", opening="2026-10-21")
    original = history.account_events(store, "account")
    with store.connect() as db:
        value = execution._read(db, original.ids[1])
        value["state"]["latest_balance_date"] = "2026-10-29"
        value["details"]["execute_date"] = "2026-10-29"
        db.execute("UPDATE documents SET payload=? WHERE id=?", (canonical(value), original.ids[1]))
    # The compact fingerprint is deliberately not a full-payload rescan.
    later = history.account_events(store, "account")
    assert later.opening_dates(None, "2026-10-21") == ["2026-10-21"]
    with pytest.raises(ResearchBlocked):
        later.registration_context("account", "2026-10-21")
    with pytest.raises(ResearchBlocked):
        later.tax_fills("2026-10-21")


def test_initial_bad_sha_and_duplicate_selection_keys_fail_closed(tmp_path):
    for suffix, duplicate in (("bad-sha", False), ("duplicate", True)):
        store = Store(tmp_path / suffix)
        account(store)
        prefix = execution._prefix("account")
        with store.connect() as db:
            identity, raw = db.execute("SELECT id,payload FROM documents WHERE id>=? AND id<?", (prefix, prefix + "~")).fetchone()
            if duplicate:
                raw = raw.replace('"event_type":"account_created"', '"event_type":"opening_execution","event_type":"account_created"')
                db.execute("UPDATE documents SET payload=?,payload_sha256=? WHERE id=?", (raw, hashlib.sha256(raw.encode()).hexdigest(), identity))
            else:
                db.execute("UPDATE documents SET payload=payload || ' ' WHERE id=?", (identity,))
        with pytest.raises(ResearchBlocked):
            history.account_events(store, "account")


def test_sequence_rollback_or_unlinked_append_rejected(tmp_path):
    store = Store(tmp_path)
    account(store)
    view = history.account_events(store, "account")
    state = append(store)
    target = state["last_event_id"]
    with store.connect() as db:
        value = execution._read(db, target)
        value["sequence"] = value["state"]["revision"] = 0
        raw = canonical(value)
        db.execute("UPDATE documents SET payload=?,payload_sha256=? WHERE id=?", (raw, hashlib.sha256(raw.encode()).hexdigest(), target))
    with pytest.raises(ResearchBlocked):
        history.account_events(store, "account")
    assert len(view) == 1


def test_borrowed_transaction_uncommitted_view_commit_close_and_rollback(tmp_path):
    store = Store(tmp_path)
    account(store)
    shared = history.account_events(store, "account")
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        append(store, balance="2026-10-21", db=db)
        committed = history.account_events(store, "account", db=db)
        assert len(committed) == 2 and len(shared) == 1
        assert committed[-1]["state"]["latest_balance_date"] == "2026-10-21"
        assert committed._index is not shared._index
    assert committed[-1]["sequence"] == 1  # caller connection is closed
    fresh = history.account_events(store, "account")
    assert fresh._index is shared._index and len(fresh) == 2
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        append(store, balance="2026-10-22", db=db)
        rolled = history.account_events(store, "account", db=db)
        assert len(rolled) == 3
        db.rollback()
    assert len(history.account_events(store, "account")) == 2
    with pytest.raises(ResearchBlocked):
        rolled[-1]


def test_foreign_connection_and_replaced_file_rejected(tmp_path):
    store = Store(tmp_path / "a")
    other = Store(tmp_path / "b")
    account(store)
    account(other)
    view = history.account_events(store, "account")
    with other.connect() as db, pytest.raises(ResearchBlocked):
        history.account_events(store, "account", db=db)
    original = store.path.with_suffix(".saved")
    store.path.rename(original)
    store.path.write_bytes(other.path.read_bytes())
    with pytest.raises(ResearchBlocked):
        view[0]


def test_large_payloads_have_no_full_decode_on_build_or_repeat(tmp_path, monkeypatch):
    store = Store(tmp_path)
    account(store)
    padding = "x" * (512 * 1024)
    for i in range(24):
        append(store, balance="2026-10-23", padding=padding)
    calls = []
    original_read = execution._read
    def counted(*args, **kwargs):
        calls.append(args[1])
        return original_read(*args, **kwargs)
    monkeypatch.setattr(execution, "_read", counted)
    start = time.perf_counter()
    view = history.account_events(store, "account")
    initial = time.perf_counter() - start
    assert calls == [] and view._index.metadata_reads == 25
    before = view._index.metadata_reads
    start = time.perf_counter()
    for _ in range(40):
        newer = history.account_events(store, "account")
        assert newer._index is view._index
    repeat = time.perf_counter() - start
    assert calls == [] and view._index.metadata_reads == before
    result = view.registration_context("account", "2026-10-21")
    assert list(result["economic_events"]) == [] and len(calls) == 3
    assert view._index.owned_bytes < 100_000
    print({"initial_seconds": initial, "repeat_40_seconds": repeat, "payload_bytes_lower_bound": len(padding) * 24,
           "metadata_bytes": view._index.owned_bytes, "full_document_decodes": len(calls)})


def test_index_capacity_fails_closed_and_shared_registry_is_bounded(tmp_path, monkeypatch):
    store = Store(tmp_path)
    account(store)
    monkeypatch.setattr(history, "MAX_INDEX_ENTRIES", 1)
    first = history.account_events(store, "account")
    append(store)
    with pytest.raises(ResearchBlocked):
        history.account_events(store, "account")
    assert len(first._index.records) == 1
    history._indexes.clear()
    monkeypatch.setattr(history, "MAX_INDEX_ENTRIES", 250_000)
    monkeypatch.setattr(history, "MAX_INDEX_BYTES", 1)
    with pytest.raises(ResearchBlocked):
        history.account_events(store, "account")
    monkeypatch.setattr(history, "MAX_INDEX_BYTES", 64 * 1024**2)
    monkeypatch.setattr(history, "MAX_SHARED_INDEXES", 2)
    for i in range(4):
        value = Store(tmp_path / str(i))
        account(value)
        history.account_events(value, "account")
    assert len(history._indexes) == 2


def test_repeated_byte_capacity_failure_does_not_grow_shared_index(tmp_path, monkeypatch):
    store = Store(tmp_path)
    account(store)
    view = history.account_events(store, "account")
    original_bytes = view._index.owned_bytes
    monkeypatch.setattr(history, "MAX_INDEX_BYTES", original_bytes + 100)
    append(store)
    for _ in range(2):
        with pytest.raises(ResearchBlocked) as failure:
            history.account_events(store, "account")
        assert failure.value.code == "v04_runtime_history_capacity"
        assert len(view._index.records) == 1
        assert view._index.owned_bytes <= history.MAX_INDEX_BYTES
    assert view[0]["sequence"] == 0
