"""Independent counterexamples for complete report shards and report-only resume."""
from copy import deepcopy
import json

import pytest

from lqw import v04_service as service
from lqw.contracts import ResearchBlocked
from lqw.detail_store import DetailError, DetailReader
from lqw.store import Store
from lqw.v04_inputs import Dataset
from lqw.v04_research import factor_study
from lqw.v04_result_rows import export_json, table_page


def _factor_report(tmp_path):
    store = Store(tmp_path)
    dataset = Dataset(service.demo_dataset())
    saved = service.save_dataset(store, dataset.data)
    study = deepcopy(service.templates()["study_template"])
    study.update(start_date=dataset.calendar[21], end_date=dataset.calendar[23])
    factor = {"name": "audit-close", "kind": "field", "field": "close", "window": 1, "price_basis": "raw"}
    result = factor_study(dataset, factor, study, detail_store=store, checkpoint_id="independent-report")
    return store, {"id": "independent-report", "type": "factor", "dataset_id": saved["id"], "request": {"study": study}, "result": result}


def test_json_export_must_verify_all_requested_dates_even_when_counts_are_rewritten(tmp_path):
    store, report = _factor_report(tmp_path)
    result = report["result"]
    removed = result["daily_details"].pop(1)
    reader = DetailReader(store.root / "research-details", removed["detail_refs"]["detail_id"])
    result["row_count"] -= reader.tables["rows"]["rows"]
    result["coverage"]["expected"] -= reader.tables["coverage"]["rows"]
    for name in (result.get("label_split") or {}).get("row_counts", {}):
        result["label_split"]["row_counts"][name] -= reader.tables.get("split_" + name, {}).get("rows", 0)
    # Both the first-page UI and full JSON export promise the original request.
    with pytest.raises((ResearchBlocked, DetailError)):
        table_page(store, report, "rows")
    with pytest.raises((ResearchBlocked, DetailError)):
        json.loads("".join(export_json(store, report)))


@pytest.mark.parametrize("operation", ["table", "json_export"])
def test_valid_file_references_cannot_be_moved_between_report_dates(tmp_path, operation):
    store, report = _factor_report(tmp_path)
    first, second = report["result"]["daily_details"][:2]
    first["detail_refs"], second["detail_refs"] = second["detail_refs"], first["detail_refs"]
    # Files and aggregate counts are individually valid; their date bindings are not.
    with pytest.raises((ResearchBlocked, DetailError)):
        if operation == "table":
            table_page(store, report, "rows")
        else:
            json.loads("".join(export_json(store, report)))


def test_only_report_progress_can_resume_but_a_second_timeout_without_progress_cannot(tmp_path, monkeypatch):
    from lqw import v04_postprocess as postprocess, v04_execution as execution, worker
    store = Store(tmp_path)
    dataset = Dataset(service.demo_dataset())
    service.save_dataset(store, dataset.data)
    study = deepcopy(service.templates()["study_template"])
    study.update(start_date=dataset.calendar[21], end_date=dataset.calendar[23])
    strategy = service.save_strategy(store, service.templates()["momentum"])
    task = store.enqueue("v04_research", {"type": "backtest"})
    assert store.claim("independent-report-resume")["id"] == task["id"]
    account_id = "v04-research-" + task["id"]
    original_summary = postprocess.backtest_summary_streaming

    def stop_before_reports(*args, **kwargs):
        raise RuntimeError("account complete; report work not started")

    monkeypatch.setattr(postprocess, "backtest_summary_streaming", stop_before_reports)
    def run():
        return service.backtest(store, dataset, strategy["definition"], study, account_id=account_id, stream_details=True)
    with pytest.raises(RuntimeError, match="account complete"):
        run()
    account = execution.get_account(store, account_id)
    account_steps = list(store.iter_documents("v04_backtest_step"))
    assert account_steps and not list(store.iter_documents("v04_backtest_report_step"))
    store.publish_result(task["id"], None, status="interrupted", error={"code": "TASK_TIMEOUT"})
    first_retry = worker._resume_v04_time_slice(store, store.task(task["id"]))
    assert first_retry and store.claim("independent-report-resume")["id"] == first_retry["id"]
    monkeypatch.setattr(postprocess, "backtest_summary_streaming", original_summary)
    original_validate = postprocess.validate_summary_checkpoint
    calls = []
    def stop_after_one_new_report(*args, **kwargs):
        result = original_validate(*args, **kwargs)
        calls.append(1)
        raise RuntimeError("one new durable report day")
    monkeypatch.setattr(postprocess, "validate_summary_checkpoint", stop_after_one_new_report)
    with pytest.raises(RuntimeError, match="one new durable"):
        run()
    assert execution.get_account(store, account_id) == account
    assert list(store.iter_documents("v04_backtest_step")) == account_steps
    assert len(list(store.iter_documents("v04_backtest_report_step"))) == 1
    assert not list(store.iter_documents("v04_layer_step"))
    store.publish_result(first_retry["id"], None, status="interrupted", error={"code": "TASK_TIMEOUT"})
    second_retry = worker._resume_v04_time_slice(store, store.task(first_retry["id"]))
    assert second_retry and store.claim("independent-report-resume")["id"] == second_retry["id"]
    store.publish_result(second_retry["id"], None, status="interrupted", error={"code": "TASK_TIMEOUT"})
    assert worker._resume_v04_time_slice(store, store.task(second_retry["id"])) is None
