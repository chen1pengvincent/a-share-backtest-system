from copy import deepcopy
import hashlib

import pytest

from lqw.contracts import ResearchBlocked
from lqw.detail_store import DetailSink, DetailReader, DetailError
from lqw.store import Store
from lqw.v04_inputs import Dataset
from lqw.v04_service import demo_dataset, templates, save_partitioned_dataset, load_dataset, save_dataset
from lqw.v04_research import factor_study
from lqw.v04_streaming import iter_detail_rows
from lqw.migration import export_workspace, import_workspace
from lqw import v04_service as service
from lqw.v04_objects import iter_daily_records, read_object
from lqw.v04_result_rows import table_page, csv_rows, export_json
import csv
import io
import json


def materialize_diagnostics(store, result, value, kind):
    output = deepcopy(value)
    groups = list(iter_detail_rows(store, result, "group_members"))
    for day in output["daily"]:
        for group in day["groups"]:
            if "members_table" in group:
                group.pop("members_table")
                group.pop("members_diagnostic")
                group["members"] = [r["security_id"] for r in groups if r["diagnostic"] == kind
                                    and r["date"] == day["date"] and r["group"] == group["group"]]
    return output


def without_observed_commit_time(value):
    if isinstance(value, dict):
        return {key: without_observed_commit_time(item) for key,item in value.items()
                if key not in {"calculation_completed_at", "proof_recorded_at", "plan_sha256"}}
    if isinstance(value, list):
        return [without_observed_commit_time(item) for item in value]
    return value


def test_compressed_details_are_deterministic_bounded_and_detect_corruption(tmp_path):
    rows = [{"date": "2023-01-03", "security_id": str(i), "text": "测试证据"*40} for i in range(1000)]
    identities = []
    for _ in range(2):
        sink = DetailSink(tmp_path, compressed=True, rows_per_file=211)
        for row in rows:
            sink.append("rows", row)
        refs = sink.finish()
        identities.append(refs["detail_id"])
        reader = DetailReader(tmp_path, refs["detail_id"])
        assert list(reader.iter_rows("rows")) == rows
        assert sum(item["bytes"] for item in reader.tables["rows"]["files"]) < 10000
    assert identities[0] == identities[1]
    path = reader.directory / reader.tables["rows"]["files"][0]["path"]
    path.chmod(0o600)
    raw = bytearray(path.read_bytes())
    raw[len(raw)//2] ^= 1
    path.write_bytes(raw)
    with pytest.raises(DetailError):
        reader.verify()


def test_factor_every_row_diagnostic_and_split_equals_in_memory_after_resume(tmp_path):
    store = Store(tmp_path / "work")
    data = demo_dataset()
    # Preserve unknown membership and immature labels in the primary denominator.
    data["securities"][0]["membership_status"] = "unknown"
    dataset = Dataset(data)
    registration = save_dataset(store, data)
    template = templates()
    study = template["study_template"]
    study.update(start_date=dataset.calendar[21], end_date=dataset.calendar[55],
                 split={"train_end": dataset.calendar[40], "validation_start": dataset.calendar[42]})
    study["label"] = {"horizon": 4, "definition": "next_open_raw_close", "as_of": dataset.calendar[54]}
    expected = factor_study(dataset, template["factor"], study)
    calls = []
    def interrupt(progress):
        calls.append(progress)
        if len(calls) == 5:
            raise RuntimeError("simulated restart after durable day checkpoint")
    with pytest.raises(RuntimeError):
        factor_study(dataset, template["factor"], study, detail_store=store, checkpoint_id="same-run", progress=interrupt)
    assert len(list(store.iter_documents("v04_factor_step"))) == 5
    reopened = Store(store.root)
    result = factor_study(load_dataset(reopened, registration["id"]), template["factor"], study,
                          detail_store=reopened, checkpoint_id="same-run")
    assert list(iter_detail_rows(reopened, result, "rows")) == expected["rows"]
    assert len(result["rows"]) == 200 < result["row_count"]
    assert list(iter_detail_rows(reopened, result, "coverage")) == expected["coverage"]["rows"]
    assert materialize_diagnostics(reopened, result, result["diagnostics"], "main") == expected["diagnostics"]
    assert materialize_diagnostics(reopened, result, result["conditional_observation_diagnostics"]["result"], "conditional") == expected["conditional_observation_diagnostics"]["result"]
    for name in ("training", "purged_overlap", "validation"):
        assert list(iter_detail_rows(reopened, result, "split_" + name)) == expected["label_split"][name]
    for name in ("training", "validation"):
        assert materialize_diagnostics(reopened, result, result["label_split"][name + "_diagnostics"], name) == expected["label_split"][name + "_diagnostics"]
    for key in ("status", "rank_stability", "full_declared_scope_complete", "scope_evidence_missing", "labels_complete", "daily_factor_values_available"):
        assert result[key] == expected[key]


def test_partitioned_service_preserves_identity_and_migrates(tmp_path):
    source = Store(tmp_path / "source")
    data = Dataset(demo_dataset())
    saved = save_partitioned_dataset(source, {k:v for k,v in data.data.items() if k != "bars"}, iter(data.data["bars"]))
    assert saved["dataset_sha256"] == data.identity
    loaded = load_dataset(source, saved["id"])
    assert loaded.context(data.calendar[40]) == data.context(data.calendar[40])
    loaded.close()
    assert save_dataset(source, demo_dataset()) == source.get_document(saved["id"])
    exported = export_workspace(source)
    imported = import_workspace(exported["path"], tmp_path / "restored")
    restored = Store(imported["path"])
    loaded = load_dataset(restored, saved["id"])
    assert loaded.identity == data.identity
    assert loaded.context(data.calendar[40]) == data.context(data.calendar[40])
    loaded.close()


def test_external_backtest_full_decisions_fills_and_layer_labels_match_and_restore(tmp_path):
    data = Dataset(demo_dataset())
    study = templates()["study_template"] | {"end_date": data.calendar[29],
        "split": {"train_end": data.calendar[25], "validation_start": data.calendar[27]}}
    spec = templates()["momentum"]
    spec["factor_layers"] = [{"factor": {"name": "price", "kind": "field", "field": "close", "window": 1, "price_basis": "raw"}, "uses": ["display"]}]
    stores = [Store(tmp_path / name) for name in ("inline", "external")]
    results = []
    for store, external in zip(stores, (False, True)):
        service.save_dataset(store, data.data)
        strategy = service.save_strategy(store, spec)
        result = service.backtest(store, data, strategy["definition"], study, account_id="same", initial_cash="10000", stream_details=external)
        results.append(result)
    inline, external = results
    assert without_observed_commit_time(list(iter_daily_records(stores[1], external))) == without_observed_commit_time(inline["daily"])
    for key in ("status", "economic_account", "fills", "metrics", "time_validation"):
        assert external[key] == inline[key]
    assert list(iter_detail_rows(stores[1], external, "coverage")) == inline["coverage"]["rows"]
    old, new = inline["strategy_factor_diagnostics"][0], external["strategy_factor_diagnostics"][0]
    assert list(iter_detail_rows(stores[1], new, "rows")) == old["rows"]
    assert materialize_diagnostics(stores[1], new, new["base_hit_diagnostics"], "base") == old["base_hit_diagnostics"]
    assert materialize_diagnostics(stores[1], new, new["retained_diagnostics"], "retained") == old["retained_diagnostics"]
    exported = export_workspace(stores[1])
    imported = import_workspace(exported["path"], tmp_path / "backtest-restored")
    restored = Store(imported["path"])
    assert list(iter_daily_records(restored, external)) == list(iter_daily_records(stores[1], external))
    record = {"id": "layer-report", "type": "backtest", "result": external}
    full_layer = list(iter_detail_rows(stores[1], new, "rows"))
    page = table_page(stores[1], record, "rows", layer_index=0, offset=2, limit=3)
    assert page["rows"] == full_layer[2:5] and page["total"] == len(full_layer)
    content, count = csv_rows(stores[1], record, "rows", layer_index=0)
    assert count == len(full_layer) == len(list(csv.DictReader(io.StringIO("".join(content).lstrip("\ufeff")))))


def test_report_and_layer_progress_resume_after_account_already_finished(tmp_path, monkeypatch):
    from lqw import v04_postprocess as postprocess, v04_streaming as streaming, worker
    from lqw import v04_execution as execution
    store = Store(tmp_path)
    data = Dataset(demo_dataset())
    service.save_dataset(store, data.data)
    study = templates()["study_template"] | {"end_date": data.calendar[28]}
    spec = templates()["momentum"]
    spec["factor_layers"] = [{"factor": {"name": "price", "kind": "field", "field": "close", "window": 1, "price_basis": "raw"}, "uses": ["display"]}]
    strategy = service.save_strategy(store, spec)
    task = store.enqueue("v04_research", {"type": "backtest"})
    store.claim("report-resume-test")
    account_id = "v04-research-" + task["id"]
    calls = []
    original = postprocess.validate_summary_checkpoint
    def stop_in_report(root, saved, **kwargs):
        result = original(root, saved, **kwargs)
        calls.append(saved["date"])
        if len(calls) == 2:
            raise RuntimeError("interruption after completed report day")
        return result
    monkeypatch.setattr(postprocess, "validate_summary_checkpoint", stop_in_report)
    def run():
        return service.backtest(store, data, strategy["definition"], study, account_id=account_id, stream_details=True)
    with pytest.raises(RuntimeError):
        run()
    account = execution.get_account(store, account_id)
    assert len(list(store.iter_documents("v04_backtest_report_step"))) == 2
    store.publish_result(task["id"], None, status="interrupted", error={"code": "TASK_TIMEOUT"})
    first_retry = worker._resume_v04_time_slice(store, store.task(task["id"]))
    assert first_retry and store.claim("report-resume-test")["id"] == first_retry["id"]
    monkeypatch.setattr(postprocess, "validate_summary_checkpoint", original)
    original_labels = streaming.label_rows
    label_calls = []
    def stop_in_labels(*args, **kwargs):
        label_calls.extend(args[1])
        if len(label_calls) == 2:
            raise RuntimeError("interruption after first layer diagnostic day")
        return original_labels(*args, **kwargs)
    monkeypatch.setattr(streaming, "label_rows", stop_in_labels)
    with pytest.raises(RuntimeError):
        run()
    assert execution.get_account(store, account_id) == account
    assert len(list(store.iter_documents("v04_layer_step"))) == 1
    store.publish_result(first_retry["id"], None, status="interrupted", error={"code": "TASK_TIMEOUT"})
    second_retry = worker._resume_v04_time_slice(store, store.task(first_retry["id"]))
    assert second_retry and store.claim("report-resume-test")["id"] == second_retry["id"]
    resumed_dates = []
    def resumed_labels(*args, **kwargs):
        resumed_dates.extend(args[1])
        return original_labels(*args, **kwargs)
    monkeypatch.setattr(streaming, "label_rows", resumed_labels)
    output = run()
    assert label_calls[0] not in resumed_dates
    assert execution.get_account(store, account_id) == account
    assert output["strategy_factor_diagnostics"][0]["row_count"] > 0
    assert len(list(iter_detail_rows(store, output, "coverage"))) == output["coverage"]["expected"]


def test_complete_rows_csv_json_and_paging_never_export_only_preview(tmp_path):
    store = Store(tmp_path / "rows")
    template = templates()
    dataset = Dataset(template["demo_dataset"])
    service.save_dataset(store, dataset.data)
    study = template["study_template"] | {"end_date": dataset.calendar[55]}
    result = factor_study(dataset, template["factor"], study, detail_store=store, checkpoint_id="rows")
    record = {"id": "test-run", "type": "factor", "dataset_id": dataset.identity, "result": result, "request": {"study": study}}
    page = table_page(store, record, "rows", offset=199, limit=17)
    full = list(iter_detail_rows(store, result, "rows"))
    assert page["total"] == len(full) > 200 and page["rows"] == full[199:216]
    content, count = csv_rows(store, record, "rows")
    exported = list(csv.DictReader(io.StringIO("".join(content).lstrip("\ufeff"))))
    assert count == len(exported) == len(full)
    assert exported[-1]["date"] == full[-1]["date"]
    whole = json.loads("".join(export_json(store, record)))
    expanded = [row for day in whole["result"]["daily_details"] for row in day["complete_detail_tables"]["rows"]]
    assert expanded == full
