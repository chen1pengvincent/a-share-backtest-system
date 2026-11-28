"""Lossless fixed-path day storage, including independent legacy wire bytes."""
from copy import deepcopy
import hashlib
import json

import pytest

from lqw.contracts import ResearchBlocked
from lqw.detail_store import DetailReader, DetailSink
from lqw.store import Store, canonical
from lqw import v04_objects as objects
from lqw.v04_result_rows import export_json


def sample():
    manifest = {"id": "manifest", "sources": [{"id": str(index), "evidence": "原始证明🙂" * 50}
                                                for index in range(200)]}
    return {"date": "2012-12-14", "input_manifest": manifest,
            "draft": {"input_manifest": deepcopy(manifest), "request": {"input_manifest": deepcopy(manifest)}},
            "publication": {"input_manifest": deepcopy(manifest), "request": {"input_manifest": deepcopy(manifest)}},
            "evaluation": {"status": "completed", "state": {"preserve": [1, "01", None]}}}


def original_identity(value):
    raw = canonical(value).encode("utf-8")
    return {"object_bytes": len(raw), "object_sha256": hashlib.sha256(raw).hexdigest()}


def store_wire(store, value, *, complete=None):
    """Write canonical pieces directly, independently of the product writer."""
    raw = canonical(value)
    sink = DetailSink(store.root / "research-details", compressed=True)
    for index, start in enumerate(range(0, len(raw), 64 * 1024)):
        sink.append("object_parts", {"index": index, "text": raw[start:start + 64 * 1024]})
    refs = sink.finish()
    store.publish_detail_files(refs["detail_id"])
    if complete is None:
        return {"format": "v04-day-object-1", **original_identity(value), "detail_refs": refs}
    physical = original_identity(value)
    return {"format": "v04-day-object-2", **original_identity(complete), "detail_refs": refs,
            "stored_object_bytes": physical["object_bytes"], "stored_object_sha256": physical["object_sha256"]}


def stored_body(store, reference):
    reader = DetailReader(store.root / "research-details", reference["detail_refs"]["detail_id"])
    return json.loads("".join(row["text"] for row in reader.iter_rows("object_parts")))


def test_five_copies_restore_exactly_and_are_independently_mutable(tmp_path):
    store = Store(tmp_path)
    full = sample()
    before = canonical(full)
    reference = objects.write_object(store, full)
    assert reference["format"] == "v04-day-object-2"
    assert reference["stored_object_bytes"] < reference["object_bytes"] / 4
    assert {key: reference[key] for key in original_identity(full)} == original_identity(full)
    assert canonical(full) == before
    result = objects.read_object(store.root, reference)
    assert canonical(result) == before
    result["draft"]["request"]["input_manifest"]["sources"][0]["id"] = "changed"
    assert result["input_manifest"]["sources"][0]["id"] == "0"
    assert result["draft"]["input_manifest"]["sources"][0]["id"] == "0"
    assert result["publication"]["request"]["input_manifest"]["sources"][0]["id"] == "0"
    assert canonical(objects.read_object(store.root, reference)) == before


def test_different_values_and_equal_values_outside_known_paths_are_not_shared(tmp_path):
    store = Store(tmp_path)
    full = sample()
    full["input_manifest"]["number"] = 1
    for section in ("draft", "publication"):
        full[section]["input_manifest"]["number"] = 1
        full[section]["request"]["input_manifest"]["number"] = 1
    # Python equality considers 1 == 1.0. The storage contract is exact JSON.
    full["draft"]["input_manifest"]["number"] = 1.0
    full["unrelated"] = {"input_manifest": deepcopy(full["input_manifest"])}
    reference = objects.write_object(store, full)
    physical = stored_body(store, reference)
    assert ["draft", "input_manifest"] not in physical["manifest_paths"]
    assert physical["body"]["unrelated"] == full["unrelated"]
    assert canonical(objects.read_object(store.root, reference)) == canonical(full)


def test_legacy_small_and_new_objects_mix_without_loss_in_json_export(tmp_path):
    store = Store(tmp_path)
    full = sample()
    legacy = store_wire(store, full)
    current = objects.write_object(store, full)
    small = objects.write_object(store, {"input_manifest": {"id": "small"}, "draft": {"input_manifest": {"id": "small"}}})
    assert small["format"] == "v04-day-object-1"
    for reference in (legacy, current):
        assert canonical(objects.read_object(store.root, reference)) == canonical(full)
        exported = json.loads("".join(export_json(store, reference)))
        assert canonical(exported["complete_object"]) == canonical(full)
        assert "complete_detail_tables" not in exported
        assert {key: exported[key] for key in reference} == reference


@pytest.mark.parametrize("mutation", [
    lambda body: body["manifest_paths"].append(body["manifest_paths"][0]),
    lambda body: body.update(manifest_paths=[]),
    lambda body: body.update(manifest_paths=[["unrelated", "input_manifest"]]),
    lambda body: body["manifest_paths"].reverse(),
    lambda body: body.update(schema="unknown"),
    lambda body: body.update(extra=True),
    lambda body: body["body"]["draft"].update(input_manifest={}),
    lambda body: body["body"]["draft"].pop("input_manifest"),
    lambda body: body["body"].update(input_manifest=[]),
    lambda body: body["body"]["input_manifest"]["sources"][0].update(id="forged"),
])
def test_resigned_physical_bytes_cannot_hide_shared_manifest_corruption(tmp_path, mutation):
    store = Store(tmp_path)
    full = sample()
    reference = objects.write_object(store, full)
    packed = stored_body(store, reference)
    mutation(packed)
    forged = store_wire(store, packed, complete=full)
    with pytest.raises(ResearchBlocked):
        objects.read_object(store.root, forged)


@pytest.mark.parametrize("field,value", [
    ("object_bytes", 1), ("object_bytes", True), ("object_sha256", "0" * 64),
    ("stored_object_bytes", 1), ("stored_object_bytes", True), ("stored_object_sha256", "0" * 64),
    ("format", "v04-day-object-999"), ("format", []),
])
def test_reference_hashes_and_both_size_limits_are_checked(tmp_path, field, value):
    store = Store(tmp_path)
    reference = objects.write_object(store, sample())
    reference[field] = value
    with pytest.raises(ResearchBlocked):
        objects.read_object(store.root, reference)


def test_expansion_size_is_checked_before_allocating_copies(tmp_path, monkeypatch):
    store = Store(tmp_path)
    reference = objects.write_object(store, sample())
    reference["object_bytes"] -= 1
    def forbidden_copy(_):
        raise AssertionError("copy attempted before expansion size validation")
    monkeypatch.setattr(objects, "deepcopy", forbidden_copy)
    with pytest.raises(ResearchBlocked):
        objects.read_object(store.root, reference)


def test_missing_external_shard_blocks_full_export(tmp_path):
    store = Store(tmp_path)
    reference = objects.write_object(store, sample())
    refs = reference["detail_refs"]
    shard = refs["tables"]["object_parts"]["files"][0]["path"]
    (store.root / "research-details" / refs["manifest_id"] / shard).unlink()
    with pytest.raises(ValueError):
        "".join(export_json(store, reference))


def test_mixed_format_checkpoint_export_restore_resumes_same_account_once(tmp_path, monkeypatch):
    from lqw import v04_execution as execution, v04_service as service
    from lqw.migration import export_workspace, import_workspace
    from test_v04_adversarial import service_fixture, momentum, research_registration

    source = service_fixture(count=8)
    study = research_registration(source)
    study.update(start_date=source["calendar"][2], end_date=source["calendar"][4],
                 execution_observation_end=source["calendar"][5])
    store = Store(tmp_path / "original")
    saved = service.save_dataset(store, source)
    strategy = service.save_strategy(store, momentum())
    dataset = service.load_dataset(store, saved["id"])
    # A small, valid business fixture exercises the new format; the production
    # threshold is an encoding choice, not part of the read contract.
    monkeypatch.setattr(objects, "MIN_SHARED_MANIFEST_BYTES", 1)
    original_writer = objects.write_object
    written = []
    def mixed_writer(target, value):
        reference = store_wire(target, value) if not written else original_writer(target, value)
        written.append(reference["format"])
        return reference
    monkeypatch.setattr(objects, "write_object", mixed_writer)
    original_add = store.add_document
    stopped = False
    def interrupt(kind, value, document_id=None):
        nonlocal stopped
        result = original_add(kind, value, document_id)
        if not stopped and kind == "v04_backtest_step":
            stopped = True
            raise RuntimeError("after complete checkpoint")
        return result
    monkeypatch.setattr(store, "add_document", interrupt)
    with pytest.raises(RuntimeError, match="complete checkpoint"):
        service.backtest(store, dataset, strategy["definition"], study, account_id="mixed", stream_details=True)
    monkeypatch.setattr(store, "add_document", original_add)
    monkeypatch.setattr(objects, "write_object", original_writer)
    assert written == ["v04-day-object-1", "v04-day-object-2"]
    restored = Store(import_workspace(export_workspace(store)["path"], tmp_path / "restored")["path"])
    result = service.backtest(restored, service.load_dataset(restored, saved["id"]), strategy["definition"],
                              study, account_id="mixed", stream_details=True)
    assert all(row["record_ref"]["format"] == "v04-day-object-2" for row in result["daily"])
    before = execution.get_account(restored, "mixed")
    repeated = service.backtest(restored, service.load_dataset(restored, saved["id"]), strategy["definition"],
                                study, account_id="mixed", stream_details=True)
    assert execution.get_account(restored, "mixed") == before
    assert repeated["fills"] == result["fills"]
    final = Store(import_workspace(export_workspace(restored)["path"], tmp_path / "final")["path"])
    assert execution.get_account(final, "mixed") == before
    assert list(objects.iter_daily_records(final, result)) == list(objects.iter_daily_records(restored, result))
