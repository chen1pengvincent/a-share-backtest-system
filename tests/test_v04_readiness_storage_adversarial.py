"""Independent storage counterexamples; synthetic tests do not prove real coverage."""
from copy import deepcopy
from pathlib import Path
import csv
import hashlib
import io
import json

import pytest

from lqw import v04_service as service
from lqw import v04_streaming as streaming
from lqw import worker
from lqw.contracts import ResearchBlocked
from lqw.detail_store import DetailError, DetailReader, DetailSink
from lqw.store import Store, canonical, digest
from lqw.v04_inputs import Dataset
from lqw.v04_objects import read_object, write_object
from lqw.v04_research import factor_study
from lqw.v04_result_rows import csv_rows, export_json, table_page


def _study(dataset, *, first=21, last=55):
    study = deepcopy(service.templates()["study_template"])
    study.update(start_date=dataset.calendar[first], end_date=dataset.calendar[last])
    study["label"] = {"horizon": 2, "as_of": dataset.calendar[-1], "definition": "next_open_raw_close"}
    return study


def _factor():
    return {"name": "independent-close", "kind": "field", "field": "close", "window": 1, "price_basis": "raw"}


def _task(store, payload):
    task = store.enqueue("v04_research", payload)
    assert store.claim("independent-storage-audit")["id"] == task["id"]
    return store.task(task["id"])


def test_cancellation_cannot_spawn_priority_retry_when_daily_work_arrives(tmp_path, monkeypatch):
    store = Store(tmp_path)
    task = _task(store, {"type": "factor"})
    store.cancel(task["id"])
    store.enqueue("v04_daily", {"date": "2023-01-03"})

    class Child:
        stopped = False

        def poll(self):
            return 0 if self.stopped else None

    child = Child()
    monkeypatch.setattr(worker, "_stop_child", lambda value: setattr(value, "stopped", True))
    monkeypatch.setattr(worker, "continuous_seconds", lambda: 100.0)
    worker._monitor(store, task, child, timeout=100, deadline=200.0, poll_seconds=0)
    assert child.stopped and store.task(task["id"])["status"] == "cancelled"
    assert [t["id"] for t in store.tasks() if t["kind"] == "v04_research"] == [task["id"]]


def test_timeout_retry_requires_new_durable_business_progress(tmp_path):
    store = Store(tmp_path)
    dataset = Dataset(service.demo_dataset())
    service.save_dataset(store, dataset.data)
    task = _task(store, {"type": "factor"})
    factor_study(dataset, _factor(), _study(dataset, last=21), detail_store=store, checkpoint_id=task["id"])
    store.publish_result(task["id"], None, status="interrupted", error={"code": "TASK_TIMEOUT"})
    retry = worker._resume_v04_time_slice(store, task)
    assert retry is not None and retry["payload"]["root_task_id"] == task["id"]
    assert store.claim("independent-storage-audit")["id"] == retry["id"]
    store.publish_result(retry["id"], None, status="interrupted", error={"code": "TASK_TIMEOUT"})
    assert worker._resume_v04_time_slice(store, store.task(retry["id"])) is None
    assert len([t for t in store.tasks() if t["kind"] == "v04_research"]) == 2


def test_unicode_object_crosses_parts_without_loss_and_wrong_refs_fail(tmp_path):
    store = Store(tmp_path)
    original = {"date": "2023-01-03", "values": ["汉字🙂" * 30000, "tail"]}
    reference = write_object(store, original)
    assert reference["detail_refs"]["tables"]["object_parts"]["rows"] >= 2
    assert read_object(store.root, reference) == original
    changed = deepcopy(reference)
    changed["detail_refs"]["tables"]["object_parts"]["rows"] -= 1
    with pytest.raises(ResearchBlocked):
        read_object(store.root, changed)
    changed = deepcopy(reference)
    changed["object_bytes"] -= 1
    with pytest.raises(ResearchBlocked):
        read_object(store.root, changed)
    changed = deepcopy(reference)
    changed["object_sha256"] = "0" * 64
    with pytest.raises(ResearchBlocked):
        read_object(store.root, changed)


def test_missing_compressed_chunk_cannot_become_successful_complete_export(tmp_path):
    store = Store(tmp_path)
    sink = DetailSink(store.root / "research-details", compressed=True, rows_per_file=2)
    rows = [{"date": "2023-01-03", "security_id": str(i), "factor_value": str(i)} for i in range(5)]
    for row in rows:
        sink.append("rows", row)
    refs = sink.finish()
    store.publish_detail_files(refs["detail_id"])
    record = {"id": "independent-export", "type": "factor", "result": {
        "rows_are_preview": True, "rows": rows[:2], "row_count": 5, "detail_refs": refs}}
    path = store.root / "research-details" / refs["manifest_id"] / refs["tables"]["rows"]["files"][1]["path"]
    path.unlink()
    with pytest.raises(DetailError):
        table_page(store, record, "rows")
    with pytest.raises(DetailError):
        csv_rows(store, record, "rows")
    with pytest.raises(DetailError):
        json.loads("".join(export_json(store, record)))


def test_late_same_size_compressed_corruption_is_not_hidden_by_first_page(tmp_path):
    store = Store(tmp_path)
    sink = DetailSink(store.root / "research-details", compressed=True, rows_per_file=2)
    for i in range(7):
        sink.append("rows", {"date": "2023-01-03", "security_id": str(i), "value": "x" * 100})
    refs = sink.finish()
    store.publish_detail_files(refs["detail_id"])
    record = {"id": "late-corruption", "type": "factor", "result": {"detail_refs": refs}}
    path = store.root / "research-details" / refs["manifest_id"] / refs["tables"]["rows"]["files"][-1]["path"]
    raw = bytearray(path.read_bytes())
    raw[len(raw) // 2] ^= 1
    path.chmod(0o600)
    path.write_bytes(raw)
    with pytest.raises(DetailError):
        table_page(store, record, "rows", offset=0, limit=1)
    with pytest.raises(DetailError):
        csv_rows(store, record, "rows")


def test_full_filtered_csv_and_json_include_tail_with_different_fields(tmp_path):
    store = Store(tmp_path)
    sink = DetailSink(store.root / "research-details", compressed=True, rows_per_file=97)
    rows = [{"date": "2023-01-03" if i < 250 else "2023-01-04", "security_id": "A" if i % 2 else "B",
             "factor_status": "known", "factor_value": str(i)} for i in range(501)]
    rows[-1]["only_in_last_row"] = {"message": '汉字, "quoted"\nsecond line', "null": None, "zero": 0}
    for row in rows:
        sink.append("rows", row)
    refs = sink.finish()
    store.publish_detail_files(refs["detail_id"])
    record = {"id": "filtered-tail", "type": "factor", "result": {
        "rows": rows[:200], "rows_are_preview": True, "row_count": len(rows), "detail_refs": refs}}
    expected = [r for r in rows if r["security_id"] == "B" and r["date"] == "2023-01-04"]
    page = table_page(store, record, "rows", offset=100, limit=100, security_id="B", day="2023-01-04")
    assert page["total"] == len(expected) and page["rows"] == expected[100:]
    content, count = csv_rows(store, record, "rows", security_id="B", day="2023-01-04")
    decoded = list(csv.DictReader(io.StringIO("".join(content).lstrip("\ufeff"))))
    assert count == len(decoded) == len(expected)
    assert json.loads(decoded[-1]["only_in_last_row"]) == expected[-1]["only_in_last_row"]
    expanded = json.loads("".join(export_json(store, record)))
    assert expanded["result"]["complete_detail_tables"]["rows"] == rows


def test_replay_rows_comparison_reads_after_preview_even_when_ranks_are_unchanged(tmp_path, monkeypatch):
    store = Store(tmp_path)
    dataset = Dataset(service.demo_dataset())
    saved = service.save_dataset(store, dataset.data)
    payload = {"type": "factor", "dataset_id": saved["id"], "factor": _factor(), "study": _study(dataset)}
    task = _task(store, payload)
    before = service.research_task(store, task)
    run_id = store.task(task["id"])["result"]["id"]
    assert before["result"]["row_count"] > 200
    original_day = streaming._factor_day
    preview_last_date = before["result"]["rows"][-1]["date"]

    def changed_late_only(data, factor, study, day):
        rows, conditional, runs = original_day(data, factor, study, day)
        if day > preview_last_date:
            # A constant shift preserves every rank and diagnostic group, yet
            # changes saved factor values outside the first 200-row preview.
            from decimal import Decimal
            for values in (rows, conditional):
                for row in values:
                    if row["factor_status"] == "known":
                        row["factor_value"] = str(Decimal(row["factor_value"]) + 100)
                    if row.get("observed_factor_status") == "known":
                        row["observed_factor_value"] = str(Decimal(row["observed_factor_value"]) + 100)
        return rows, conditional, runs

    monkeypatch.setattr(streaming, "_factor_day", changed_late_only)
    replay_task = _task(store, {**payload, "replay_of": run_id})
    after = service.research_task(store, replay_task)
    assert before["result"]["rows"] == after["result"]["rows"]
    assert before["result"]["diagnostics"] == after["result"]["diagnostics"]
    assert list(streaming.iter_detail_rows(store, before["result"], "rows")) != list(streaming.iter_detail_rows(store, after["result"], "rows"))
    assert after["replay_comparison"]["sections_equal"]["rows"] is False


@pytest.mark.parametrize("operation", ["table", "json_export"])
def test_removed_object_reference_cannot_turn_nonempty_external_decisions_into_empty_table(tmp_path, operation):
    from lqw.v04_objects import DailyRecords
    store = Store(tmp_path)
    daily = DailyRecords(store)
    daily.append({"date": "2023-01-03", "evaluation": {"status": "completed", "state": {},
                  "candidates": [{"security_id": "A", "status": "included"}]}})
    summaries = daily.summaries()
    assert summaries[0]["evaluation"]["row_counts"]["candidates"] == 1
    del summaries[0]["record_ref"]
    record = {"id": "missing-object-reference", "type": "backtest", "result": {
        "daily_details_external": True, "daily": summaries}}
    with pytest.raises((ResearchBlocked, DetailError)):
        if operation == "table":
            table_page(store, record, "candidates")
        else:
            json.loads("".join(export_json(store, record)))


def _rewrite_document(store, identity, mutate):
    with store.connect() as db:
        payload = json.loads(db.execute("SELECT payload FROM documents WHERE id=?", (identity,)).fetchone()[0])
        mutate(payload)
        raw = canonical(payload)
        db.execute("UPDATE documents SET payload=?,payload_sha256=? WHERE id=?", (raw, hashlib.sha256(raw.encode()).hexdigest(), identity))


@pytest.mark.parametrize("operation", ["resume", "migration"])
def test_factor_checkpoint_count_must_match_original_shards_even_with_self_consistent_db_hash(tmp_path, operation):
    from lqw.migration import MigrationError, export_workspace
    store = Store(tmp_path)
    dataset = Dataset(service.demo_dataset())
    service.save_dataset(store, dataset.data)
    study = _study(dataset, last=22)
    factor_study(dataset, _factor(), study, detail_store=store, checkpoint_id="checkpoint-count")
    checkpoint = next(store.iter_documents("v04_factor_step"))
    _rewrite_document(store, checkpoint["id"], lambda value: value.update(row_count=value["row_count"] + 1))
    with pytest.raises((ResearchBlocked, DetailError, MigrationError)):
        if operation == "resume":
            factor_study(dataset, _factor(), study, detail_store=store, checkpoint_id="checkpoint-count")
        else:
            export_workspace(store)


def test_rehashed_reordered_object_fragments_are_rejected(tmp_path):
    store = Store(tmp_path)
    value = {"evidence": "abcdef" * 20000}
    reference = write_object(store, value)
    reader = DetailReader(store.root / "research-details", reference["detail_refs"]["detail_id"])
    rows = list(reader.iter_rows("object_parts"))
    assert len(rows) >= 2
    rows[0], rows[1] = rows[1], rows[0]
    sink = DetailSink(store.root / "research-details", compressed=True)
    for row in rows:
        sink.append("object_parts", row)
    changed = deepcopy(reference)
    changed["detail_refs"] = sink.finish()
    store.publish_detail_files(changed["detail_refs"]["detail_id"])
    with pytest.raises(ResearchBlocked):
        read_object(store.root, changed)
