import csv
import io
import json
from decimal import Decimal
from zipfile import ZipFile

import pytest

from lqw.detail_store import DetailSink
from lqw.engine import run_backtest
from lqw.research_report_observations import write_observation_evidence
from lqw.research_runs_market import observe
from lqw.store import Store
from lqw.v04_inputs import Dataset
from lqw import v04_execution, v04_service as v04
from scripts import run_factor_study
from test_data_integrity import make_fixture
from test_engine import DAYS, snapshot, spec
from test_v04_backtest_terminal_signal import inputs, momentum


def bundle(store, kind, record, **kwargs):
    buf = io.BytesIO()
    with ZipFile(buf, "w") as z:
        info = write_observation_evidence(z, store, kind, record, prefix="证据", **kwargs)
    with ZipFile(buf) as z:
        files = {f["kind"]: z.read(f["path"]) for f in info["files"]}
        assert set(z.namelist()) == {f["path"] for f in info["files"]}
    return info, files


def sheet(files, name):
    return [json.loads(r["全部字段（JSON）"]) for r in csv.DictReader(io.StringIO(files[name].decode("utf-8-sig")))]


def test_factor_reads_all_cli_rows_and_original_group_members(tmp_path):
    data = tmp_path / "data"
    make_fixture(data)
    study = {"question": "q", "hypothesis": "h", "control": "c", "seen_history": "explored",
             "selection_process": "manual", "conclusion_policy": "retain negatives", "scope": "declared_full_shsz",
             "start_date": "2020-01-02", "end_date": "2020-01-06", "groups": 2,
             "label": {"horizon": 2, "as_of": "2020-01-06", "definition": "next_open_raw_close"}}
    factor = {"kind": "field", "field": "close", "window": 1, "price_basis": "raw"}
    (tmp_path / "study.json").write_text(json.dumps(study))
    (tmp_path / "factor.json").write_text(json.dumps(factor))
    directory = tmp_path / "result"
    run_factor_study.main(["--data", str(data), "--factor", str(tmp_path / "factor.json"),
                           "--study", str(tmp_path / "study.json"), "--out", str(directory)])
    info, files = bundle(None, "factor", {"panel": {"data_path": str(data)}}, result_dir=directory)
    actual = sheet(files, "factor_observations")
    original = [json.loads(r) for r in (directory / "factor-rows.jsonl").read_text().splitlines()]
    assert len(actual) == 5
    assert [{k: r[k] for k in original[0]} for r in actual] == original
    assert info["security_ids"] == sorted({r["security_id"] for r in original})
    assert actual[0]["code"] == "000001.SZ"
    assert any(r["label_status"] == "not_mature" for r in actual)


def test_macro_reads_frozen_observation_no_account_or_guessed_prices(tmp_path):
    data = tmp_path / "data"
    make_fixture(data)
    meta = json.loads((data / "meta.json").read_text())
    meta["benchmarks"] = {"CSI300": {"ts_code": "000300.SH", "rows": [
        {"date": "2020-01-02", "close": "3000"}, {"date": "2020-01-06", "close": "3300"}]}}
    (data / "meta.json").write_text(json.dumps(meta))
    period = {"start": "2020-01-02", "end": "2020-01-06"}
    store = Store(tmp_path / "store")
    saved = observe(data, period, ["000001.SZ"], ["CSI300"])
    store.add_document("research_observation", {"run_id": "m", "result": saved}, "m-observation")
    info, files = bundle(store, "macro", {"id": "m", "period": period})
    points = [r for r in sheet(files, "observation_prices") if r["code"] == "CSI300"]
    assert [(r["raw"], r["change"]) for r in points] == [("3000", 0), (None, None), ("3300", .1)]
    assert {r["unit"] for r in sheet(files, "observation_summary")} == {"元", "点"}
    assert "settlements" not in files and any("不产生" in s for s in info["notes"])


@pytest.mark.parametrize("external", [False, True])
def test_v04_actual_settlement_and_frozen_event_chain(tmp_path, external):
    data, study = inputs()
    store = Store(tmp_path / "store")
    strategy = v04.save_strategy(store, momentum())
    dataset = Dataset(data)
    if external:
        saved = v04.save_partitioned_dataset(store, {k:v for k,v in data.items() if k != "bars"}, iter(data["bars"]))
        dataset = v04.load_dataset(store, saved["id"])
    try:
        result = v04.backtest(store, dataset, strategy["definition"], study, account_id="export", initial_cash="10000", stream_details=external)
        row = {"id": "v04", "type": "backtest", "strategy_id": strategy["id"], "result": result, "request": {"study": study}}
        later = v04_execution.configure_account(store, "export", result["account"]["execution_config"],
                    business_event_id="new-config-after-frozen-report", effective_date=data["calendar"][-1])
        info, files = bundle(store, "v04", row)
        actual = sheet(files, "settlements")
        assert len(actual) == 1
        assert actual[0]["fill_id"] == result["fills"][0]["fill_id"]
        assert Decimal(actual[0]["cash_change"]) == Decimal(result["account"]["cash"]) - Decimal("10000")
        events = sheet(files, "ledger_events")
        assert events[0]["event_id"] == result["account"]["last_event_id"]
        assert later["event_id"] not in {e["event_id"] for e in events}
        assert events[-1]["sequence"] == 0
        assert len(events) == result["account"]["revision"] + 1
        assert sheet(files, "security_decisions")
        assert sheet(files, "positions")[-1]["security_id"] in info["security_ids"]
        assert json.loads(files["source"])["result"]["metrics"] == result["metrics"]
    finally:
        if hasattr(dataset, "close"):
            dataset.close()


@pytest.mark.parametrize("external", [False, True])
def test_snapshot_deliveries_match_actual_cash_and_external_portfolio(tmp_path, external):
    data, strategy = snapshot(), spec({DAYS[0]: {"A": ".5"}, DAYS[1]: {}})
    store = Store(tmp_path / "store")
    sink = DetailSink(store.root / "research-details", rows_per_file=2) if external else None
    result = run_backtest(strategy, data, detail_sink=sink)
    info, files = bundle(store, "snapshot", {"id": "r", "run_kind": "backtest", "result": result})
    fills = sheet(files, "settlements")
    assert [r["side"] for r in fills] == ["buy", "sell"]
    assert sum(Decimal(r["cash_change"]) for r in fills) == Decimal(result["equity_curve"][-1]["cash"]) - Decimal(strategy["initial_cash"])
    assert sheet(files, "positions") and info["security_ids"] == ["A"]
    events = sheet(files, "ledger")
    assert len([r for r in events if r["kind"] == "fill"]) == len(fills)
    if external:
        assert json.loads(files["source"])["result"]["complete_detail_tables"]["ledger"] == events


@pytest.mark.parametrize("external", [False, True])
def test_snapshot_label_report_keeps_non_executable_and_immature_rows(tmp_path, external):
    from lqw.labels import build_label_report
    store = Store(tmp_path / "store")
    sink = DetailSink(store.root / "research-details") if external else None
    result = build_label_report(snapshot(), as_of=DAYS[-1], anchor_start=DAYS[0], anchor_end=DAYS[-1],
                                horizons=[1, 3], detail_sink=sink)
    info, files = bundle(store, "snapshot", {"run_kind": "labels", "result": result})
    assert "settlements" not in files
    detail = sheet(files, "labels")
    assert len(detail) == result["rows_count"]
    assert {r["status"] for r in detail} == {"valid", "immature"}
    assert info["security_ids"] == ["A"]


@pytest.mark.parametrize("external", [False, True])
def test_multiyear_snapshot_exports_every_frozen_scenario_separately(tmp_path, external):
    from test_state_admission import inputs as multiyear_inputs
    data, settings = multiyear_inputs(tmp_path)
    store = Store(tmp_path / "reports")
    inline = run_backtest(settings, data)
    result = run_backtest(settings, data, detail_sink=DetailSink(store.root / "research-details", rows_per_file=2)) if external else inline
    assert len(result["derived_scenarios"]) >= 3
    if external:
        assert "derived_details" not in result
    buf = io.BytesIO()
    with ZipFile(buf, "w") as archive:
        manifest = write_observation_evidence(archive, store, "snapshot", {"id": "original", "result": result})
    with ZipFile(buf) as archive:
        for i, meta in enumerate(result["derived_scenarios"], 1):
            sid = meta["scenario_id"]
            folder = f"旧快照/账户1/派生情景/{i}-{sid}/"
            saved = {f["kind"]: archive.read(f["path"]) for f in manifest["files"] if f["path"].startswith(folder)}
            assert json.loads(saved["scenario"]) == meta
            original = inline["derived_details"][sid]
            receipts = sheet(saved, "settlements")
            assert [{k: v for k,v in r.items() if k in expected} for r, expected in zip(receipts, original["fills"], strict=True)] == original["fills"]
            assert sheet(saved, "ledger") == original["ledger"]
            assert sheet(saved, "equity_curve") == original["equity_curve"]
            assert sheet(saved, "positions") == [{"date": r["date"], "security_id": k, "quantity": v}
                                                for r in original["equity_curve"] for k,v in r["positions"].items()]
            assert sheet(saved, "orders") == original["orders"]
            assert sheet(saved, "signals") == original["signals"]
            assert len(receipts) == meta["detail_counts"]["fills"]
            assert len(sheet(saved, "closed_trades")) == meta["detail_counts"]["closed_trades"]
        main_files = {f["kind"]: archive.read(f["path"]) for f in manifest["files"] if "/账户1/" in f["path"] and "派生情景/" not in f["path"]}
        assert sheet(main_files, "ledger") == inline["ledger"]
    assert not manifest["notes"] and manifest["partial"] is False


def test_legacy_scenario_distinguishes_registered_zero_from_unavailable(tmp_path):
    from copy import deepcopy
    from test_state_admission import inputs as multiyear_inputs
    data, settings = multiyear_inputs(tmp_path)
    result = run_backtest(settings, data)
    sid = result["derived_scenarios"][0]["scenario_id"]
    incomplete = deepcopy(result)
    assert incomplete["derived_scenarios"][0]["detail_counts"]["ledger"] > 0
    del incomplete["derived_details"][sid]["ledger"]
    info, _ = bundle(Store(tmp_path / "reports"), "snapshot", {"result": incomplete})
    folder = "派生情景/1-" + sid + "/"
    assert not any(folder in f["path"] and f["kind"] == "ledger" for f in info["files"])
    assert info["partial"] is True
    assert any(sid in n and "账户事件账本" in n for n in info["notes"])
    assert any(folder in f["path"] and f["rows"] == 0 for f in info["files"] if "rows" in f)
