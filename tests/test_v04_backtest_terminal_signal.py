from copy import deepcopy

import pytest

from lqw.contracts import ResearchBlocked
from lqw.store import Store
from lqw.v04_inputs import Dataset
from lqw.v04_objects import iter_daily_records
from lqw import v04_service as service, v04_execution as execution
from lqw.v04_research import validate_study
from test_v04_adversarial import service_fixture, momentum, research_registration


def inputs():
    source = service_fixture(count=6)
    study = research_registration(source)
    study.update(start_date=source["calendar"][2], end_date=source["calendar"][2],
                 execution_observation_end=source["calendar"][3])
    return source, study


@pytest.mark.parametrize("external", [False, True])
def test_last_signal_executes_once_next_session_and_no_tail_signal(tmp_path, external):
    source, study = inputs()
    store = Store(tmp_path)
    spec = service.save_strategy(store, momentum())["definition"]
    dataset = Dataset(source)
    if external:
        record = service.save_partitioned_dataset(store, {k:v for k,v in source.items() if k != "bars"}, iter(source["bars"]))
        dataset = service.load_dataset(store, record["id"])
    result = service.backtest(store, dataset, spec, study, account_id="tail", initial_cash="10000", stream_details=external)
    assert [r["date"] for r in iter_daily_records(store, result)] == [study["end_date"]]
    assert len(result["fills"]) == 1 and result["fills"][0]["date"] == study["execution_observation_end"]
    assert result["account"]["cash"] == "8693.00"
    assert result["metrics"]["ending_equity"] == "9993.00"
    assert [r["date"] for r in result["equity_curve"]] == [study["end_date"], study["execution_observation_end"]]
    assert result["timeline"]["decision_end_date"] == study["end_date"]
    assert result["timeline"]["execution_observation_end"] == study["execution_observation_end"]
    assert result["timeline"]["planned_signal_dates"] == 1
    before = execution.get_account(store, "tail")
    second = service.backtest(store, dataset, spec, study, account_id="tail", initial_cash="10000", stream_details=external)
    assert execution.get_account(store, "tail") == before
    assert second["metrics"] == result["metrics"] and second["fills"] == result["fills"]
    if external:
        from lqw.migration import export_workspace, import_workspace
        from lqw.v04_result_rows import table_page
        record = {"id":"tail-run", "type":"backtest", "dataset_id":"v04-dataset-" + dataset.identity,
            "request":{"study":study}, "result":result}
        assert table_page(store, record, "coverage")["total"] == 2
        restored = Store(import_workspace(export_workspace(store)["path"], tmp_path / "restored")["path"])
        assert execution.get_account(restored, "tail") == before
    if hasattr(dataset, "close"):
        dataset.close()


@pytest.mark.parametrize("interruption", ["after_signal_checkpoint", "after_tail_execution"])
def test_terminal_resume_preserves_last_plan_execution_and_account(tmp_path, monkeypatch, interruption):
    source, study = inputs(); dataset = Dataset(source)
    store = Store(tmp_path / "resumed"); spec = service.save_strategy(store, momentum())["definition"]
    original = store.add_document
    interrupted = False
    def stop(kind, value, document_id=None):
        nonlocal interrupted
        selected = study["end_date"] if interruption == "after_signal_checkpoint" else study["execution_observation_end"]
        if kind == "v04_backtest_step" and value["date"] == selected and not interrupted:
            interrupted = True
            if interruption == "after_signal_checkpoint":
                original(kind, value, document_id)
            raise RuntimeError("controlled interruption at terminal boundary")
        return original(kind, value, document_id)
    monkeypatch.setattr(store, "add_document", stop)
    with pytest.raises(RuntimeError, match="controlled interruption"):
        service.backtest(store, dataset, spec, study, account_id="same", initial_cash="10000", stream_details=True)
    monkeypatch.setattr(store, "add_document", original)
    actual = service.backtest(store, dataset, spec, study, account_id="same", initial_cash="10000", stream_details=True)
    fresh = Store(tmp_path / "fresh"); service.save_strategy(fresh, momentum())
    expected = service.backtest(fresh, dataset, spec, study, account_id="same", initial_cash="10000", stream_details=True)
    for key in ("economic_account", "equity_curve", "fills", "metrics", "timeline"):
        assert actual[key] == expected[key]


@pytest.mark.parametrize("tail", ["2026-01-03", "2026-01-05", "2027-01-01"])
def test_wrong_or_missing_next_session_rejected_before_account_write(tmp_path, tail):
    source, study = inputs(); study["execution_observation_end"] = tail
    store = Store(tmp_path)
    with pytest.raises(ResearchBlocked):
        service.backtest(store, Dataset(source), momentum(), study, account_id="invalid")
    assert not store.documents("v04_account_event") and not store.documents("v04_backtest_session")


def test_explicit_tail_is_not_a_factor_label_extension_and_legacy_terminal_day_unchanged(tmp_path):
    source, study = inputs()
    with pytest.raises(ResearchBlocked):
        validate_study(study, "factor")
    legacy = deepcopy(study); legacy.pop("execution_observation_end")
    result = service.backtest(Store(tmp_path), Dataset(source), momentum(), legacy, account_id="legacy")
    assert result["daily"] == [] and result["fills"] == []
    assert [r["date"] for r in result["equity_curve"]] == [study["end_date"]]


def test_account_backtest_cannot_claim_full_market_without_membership_closure(tmp_path):
    source, study = inputs(); study["scope"] = "declared_full_shsz"
    result = service.backtest(Store(tmp_path), Dataset(source), momentum(), study, account_id="full-claim")
    assert result["status"] == "partial" and result["scope_evidence_missing"] is True
    assert result["full_declared_scope_complete"] is False
