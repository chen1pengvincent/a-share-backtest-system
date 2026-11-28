"""Synthetic software counterexamples; none of these files certify market facts."""
import copy
import hashlib
import json
from datetime import date, timedelta

import pytest

from lqw.data import canonical, open_snapshot
from lqw.engine import run_backtest
from lqw.contracts import ResearchBlocked
from lqw.evidence import EvidenceError, publish_normalization, require_snapshot_review, import_pack
from lqw.ingestion import collect_raw, validate_collection, _config, IngestionError
from lqw.normalization import normalize_collections, NormalizationError
from lqw.research_scope import make_scope, checked_scope, expected_spec, ScopeError
from lqw.store import Store
from test_ingestion import Vendor, vendor_rows, response
from test_normalization import evidence_pack, register_test_review


SID = "TEST-SZSE"
CODE = "000001.SZ"


@pytest.fixture(autouse=True)
def no_real_wait_in_mock_transport_tests(monkeypatch):
    monkeypatch.setattr("lqw.ingestion.time.sleep", lambda _: None)


def plan():
    # This compressed synthetic interval tests boundaries, not annual evidence.
    return {"schema_version": "lqw-real-pilot-plan-v1", "id": "synthetic-frozen-case",
        "selection": {"scope_kind": "fixed_historical_case", "rule": "synthetic test, not a market selection",
            "no_substitution": True, "retain_all_in_scope_delistings_suspensions_code_changes_and_successor_entitlements": True,
            "not_a_representative_market_sample": True, "security_ids": [SID], "vendor_codes": [CODE]},
        "dates": {"raw_start": "2024-01-02", "raw_end": "2024-01-05", "warmup_start": "2024-01-02",
            "warmup_end": "2024-01-03", "evaluation_start": "2024-01-04", "evaluation_end": "2024-01-05", "timezone": "Asia/Shanghai"},
        "strategy": {"kind": "moving_average", "weights": {SID: "0.95"}, "lookback": 2, "price_basis": "raw"},
        "account": {"initial_cash": "1000000", "commission_rate": "0.0003", "minimum_commission": "5",
            "slippage_bps": "10", "max_participation": "0.01", "corporate_action_policy": {"rights_issue": "decline"}},
        "signal_contract": {"decision_time": "21:30"},
        "benchmarks": [{"code": "000300.SH", "kind": "price_index"}],
        "data_acceptance": {"human_review_required": True, "no_download_time_as_historical_publication": True},
        "resources": {"new_batch_http_attempt_cap": 32, "transport_attempts_per_request": 1,
            "max_parallel_requests": 1, "stop_on_rate_limit_or_permission_denial": True,
            "minimum_request_interval_seconds": "0.35"}}


def config(value=None):
    value = plan() if value is None else value
    return {"start_date": value["dates"]["raw_start"], "end_date": value["dates"]["raw_end"],
            "benchmark_codes": ["000300.SH"], "research_scope": make_scope(value)}


def scoped_vendor(override=None):
    def adapt(payload, number):
        if override is not None:
            special = override(payload, number)
            if special is not None:
                return special
        api, params = payload["api_name"], payload["params"]
        if api in {"daily", "adj_factor", "stk_limit", "index_daily"} and "start_date" in params:
            start = date.fromisoformat(params["start_date"][:4] + "-" + params["start_date"][4:6] + "-" + params["start_date"][6:])
            end = date.fromisoformat(params["end_date"][:4] + "-" + params["end_date"][4:6] + "-" + params["end_date"][6:])
            return response(api, [vendor_rows(api, {"ts_code": params["ts_code"], "trade_date": (start + timedelta(days=i)).strftime("%Y%m%d")})[0]
                                  for i in range((end - start).days + 1)])
    return Vendor(adapt)


def collect(tmp_path, value=None, vendor=None):
    store = Store(tmp_path)
    cfg = config(value)
    vendor = scoped_vendor() if vendor is None else vendor
    with vendor.client() as client:
        result = collect_raw(store, cfg, client=client, max_requests=32)
    store.publish_collection(result["manifest_id"])
    return store, cfg, vendor, result


def pack_for_case(store, cfg):
    pack = evidence_pack(store)
    # Reuse declared synthetic source fixtures, restricting all facts explicitly.
    original_sid = next(row["security_id"] for row in pack["aliases"] if row["code"] == CODE)
    assert original_sid == SID
    pack["research_scope"] = cfg["research_scope"]
    for table in ("securities", "aliases", "states", "corporate_action_coverage", "publications"):
        pack[table] = [row for row in pack[table] if row.get("security_id") == SID]
    pack["identity_coverage"].update(security_ids=[SID], end_date="2024-01-05")
    pack["calendar"]["exchanges"] = ["SSE", "SZSE"]
    pack["calendar"]["trading_dates"] = ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05"]
    for row in pack["corporate_action_coverage"]:
        row["end_date"] = "2024-01-05"
    # Add two more dates by copying synthetic facts with their exact value hash.
    from lqw.normalization import publication_value_hash
    originals = [copy.deepcopy(row) for row in pack["publications"] if row["date"] == "2024-01-03"]
    for day in ("2024-01-04", "2024-01-05"):
        for old in originals:
            item = copy.deepcopy(old)
            item["date"] = day
            item["known_at"] = item["known_at"].replace("2024-01-03", day)
            origin = next(row for row in pack["sources"] if row["id"] == item["source_refs"][0])
            source = copy.deepcopy(origin)
            source["id"] += "-" + day
            source["published_at"] = item["known_at"]
            raw = canonical({"synthetic": True, "id": source["id"], "published_at": item["known_at"]})
            path = store.root / "evidence-sources" / (source["id"] + ".json")
            path.write_bytes(raw)
            source.update(path=path.relative_to(store.root).as_posix(), sha256=hashlib.sha256(raw).hexdigest())
            pack["sources"].append(source)
            item["source_refs"] = [source["id"]]
            if item["field"] == "raw_prices":
                value = vendor_rows("daily", {"ts_code": CODE, "trade_date": day.replace("-", "")})[0]
            elif item["field"] == "price_limits":
                value = vendor_rows("stk_limit", {"ts_code": CODE, "trade_date": day.replace("-", "")})[0]
            else:
                value = {"board": "SZSE", "suspended": False, "state": "normal"}
            item["value_sha256"] = publication_value_hash(day, SID, item["field"], value)
            pack["publications"].append(item)
    return pack


def test_bounded_requests_include_all_master_statuses_and_resume_without_network(tmp_path):
    store, cfg, vendor, result = collect(tmp_path)
    assert result["status"] == "completed"
    manifest = validate_collection(store.root, result["manifest_id"])
    assert manifest["metadata"]["planner_version"] == "frozen-case-coverage-v1"
    master = [call for call in vendor.calls if call["api_name"] == "stock_basic"]
    assert len(master) == 5 and {call["params"]["list_status"] for call in master} == {"L", "D", "P", "G", "UN"}
    assert all(call["params"]["ts_code"] == CODE for call in master)
    assert all(call["params"].get("ts_code") in {CODE, "000300.SH"} for call in vendor.calls if call["api_name"] != "trade_cal")
    before = len(vendor.calls)
    with vendor.client() as client:
        again = collect_raw(store, client=client, job_id=manifest["metadata"]["job_id"])
    assert len(vendor.calls) == before and again["manifest_id"] == result["manifest_id"]


@pytest.mark.parametrize("mutation", [
    lambda c: c["research_scope"]["plan"]["selection"]["security_ids"].append("OTHER"),
    lambda c: c.update(start_date="2024-01-03"),
    lambda c: c.update(benchmark_codes=["000001.SH"]),
    lambda c: c.update(research_scope=None),
])
def test_changed_plan_or_collection_scope_rejected_before_request(mutation):
    cfg = config(); mutation(cfg)
    with pytest.raises((IngestionError, ScopeError)):
        _config(cfg)


def test_unexpected_stock_not_filtered_into_success(tmp_path):
    def bad(payload, _):
        if payload["api_name"] == "stock_basic" and payload["params"]["list_status"] == "L":
            rows = vendor_rows("stock_basic", payload["params"])
            rows[0]["ts_code"] = "000002.SZ"
            return response("stock_basic", rows)
    _, _, vendor, result = collect(tmp_path, vendor=scoped_vendor(bad))
    assert result["status"] == "blocked"
    assert not any(call["api_name"] == "daily" for call in vendor.calls)
    assert "RAW_SECURITY_OUT_OF_SCOPE" in result["quality"]["issues"]


def test_raw_scope_without_evidence_still_produces_gaps_and_never_grants_review(tmp_path):
    store, _, _, raw = collect(tmp_path)
    result = normalize_collections(store, [raw["collection_id"]])
    assert result["status"] == "blocked" and result["snapshot_id"] is None
    assert result["report"]["scope"]["universe"] == "frozen_historical_case_not_full_market"
    assert not store.meta("evidence_reviews", {})


def test_exact_case_propagates_and_warmup_is_not_evaluation(tmp_path):
    store, cfg, _, raw = collect(tmp_path)
    pack = pack_for_case(store, cfg)
    unreviewed = normalize_collections(store, [raw["collection_id"]], evidence_pack=pack)
    assert unreviewed["snapshot_id"] is None
    path = store.root / "synthetic-case-evidence.json"
    path.write_bytes(canonical(pack))
    identity = import_pack(store, path)["id"]
    from test_evidence import approve
    approve(store, identity)  # Explicitly synthetic test helper; never real data.
    result = normalize_collections(store, [raw["collection_id"]], evidence_pack_id=identity)
    assert result["status"] == "completed", result["report"]["issues"]
    assert result["report"]["frozen_case_warmup"] == {SID: 2}
    publish_normalization(store, result)
    reader = open_snapshot(store.root / "snapshots", result["snapshot_id"])
    assert reader.metadata["research_scope"] == cfg["research_scope"]
    doc = store.get_document(result["snapshot_id"])
    assert doc["research_scope"] == cfg["research_scope"]
    require_snapshot_review(store, reader, purpose="backtest")
    with pytest.raises(EvidenceError, match="固定回测"):
        require_snapshot_review(store, reader, purpose="rolling")
    spec = expected_spec(cfg["research_scope"])
    actual = run_backtest(spec, reader)
    assert [row["date"] for row in actual["equity_curve"]] == ["2024-01-04", "2024-01-05"]
    assert actual["cash_reference"]["cumulative_return"] == "0"
    assert len(actual["slippage_sensitivity"]) == 2
    for key, value in (("start_date", "2024-01-02"), ("slippage_bps", "0"), ("initial_cash", "1")):
        with pytest.raises(ResearchBlocked, match="已冻结"):
            run_backtest({**spec, key: value}, reader)
    changed = copy.deepcopy(spec); changed["strategy"]["lookback"] = 3
    with pytest.raises(ResearchBlocked, match="已冻结"):
        run_backtest(changed, reader)


def test_fully_rehashed_different_plan_cannot_borrow_collection_or_review(tmp_path):
    store, cfg, _, raw = collect(tmp_path)
    pack = pack_for_case(store, cfg)
    changed = copy.deepcopy(cfg["research_scope"]["plan"])
    changed["strategy"]["lookback"] = 3
    pack["research_scope"] = make_scope(changed)
    with pytest.raises(NormalizationError, match="COLLECTION_EVIDENCE_MISMATCH"):
        normalize_collections(store, [raw["collection_id"]], evidence_pack=pack)


def test_missing_historical_publication_prevents_warmup_acceptance(tmp_path):
    store, cfg, _, raw = collect(tmp_path)
    pack = pack_for_case(store, cfg)
    pack["publications"] = [item for item in pack["publications"] if not (item["date"] == "2024-01-02" and item["field"] == "raw_prices")]
    identity = register_test_review(store, pack)
    result = normalize_collections(store, [raw["collection_id"]], evidence_pack_id=identity)
    assert result["snapshot_id"] is None
    assert {row["code"] for row in result["report"]["issues"]} >= {"FROZEN_CASE_WARMUP_INCOMPLETE", "HISTORICAL_PUBLICATION_OR_VINTAGE_MISSING"}


def test_frozen_cap_survives_new_button_press_retry_and_portable_restore(tmp_path):
    import shutil
    value = plan(); value["resources"]["new_batch_http_attempt_cap"] = 1
    store, cfg, vendor, result = collect(tmp_path, value)
    assert len(vendor.calls) == 1 and result["status"] == "blocked"
    assert "FROZEN_CASE_REQUEST_BUDGET_EXHAUSTED" in result["quality"]["issues"]
    shutil.rmtree(store.root / ".ingestion-staging")  # migration excludes live journals
    with vendor.client() as client:
        again = collect_raw(store, cfg, client=client, max_requests=999)
        assert again["http_attempts_this_run"] == 0
        with pytest.raises(IngestionError, match="NEW_PLAN"):
            collect_raw(store, client=client, job_id=result["job_id"], retry_failed=True)
        with pytest.raises(IngestionError, match="JOB_MISMATCH"):
            collect_raw(store, cfg, client=client, job_id="collect-" + "a" * 32)
    assert len(vendor.calls) == 1


def test_rate_limit_halts_whole_scope_persistently(tmp_path):
    import httpx
    vendor = scoped_vendor(lambda _p, n: httpx.Response(429) if n == 1 else None)
    store, cfg, vendor, result = collect(tmp_path, vendor=vendor)
    assert len(vendor.calls) == 1 and result["status"] == "blocked"
    with vendor.client() as client:
        again = collect_raw(store, cfg, client=client)
    assert len(vendor.calls) == 1 and again["http_attempts_this_run"] == 0


def test_frozen_interval_applies_even_if_transport_has_zero_interval(tmp_path, monkeypatch):
    sleeps = []
    monkeypatch.setattr("lqw.ingestion.time.sleep", sleeps.append)
    value = plan(); value["resources"]["minimum_request_interval_seconds"] = "1.25"
    collect(tmp_path, value)
    assert sleeps and all(1 < interval <= 1.25 for interval in sleeps)


def test_scope_loss_during_migration_and_statistical_worker_rejected(tmp_path, monkeypatch):
    from lqw.migration import _validate_workspace, MigrationError
    from lqw.worker import _research
    store, cfg, _, raw = collect(tmp_path)
    pack = pack_for_case(store, cfg)
    path = store.root / "synthetic-case-evidence.json"
    path.write_bytes(canonical(pack))
    identity = import_pack(store, path)["id"]
    from test_evidence import approve
    approve(store, identity)
    result = normalize_collections(store, [raw["collection_id"]], evidence_pack_id=identity)
    publish_normalization(store, result)
    strategy = store.add_document("strategy", {"spec": expected_spec(cfg["research_scope"]), "name": "synthetic"})
    baseline = store.add_document("run", {"run_kind": "backtest", "strategy_id": strategy["id"], "snapshot_id": result["snapshot_id"], "ordinal": 1})
    candidate = store.add_document("run", {"run_kind": "backtest", "strategy_id": strategy["id"], "snapshot_id": result["snapshot_id"], "ordinal": 2})
    monkeypatch.setattr("lqw.worker.compare_returns", lambda *_: pytest.fail("must reject before statistics"))
    with pytest.raises(EvidenceError, match="固定回测"):
        _research(store, {"payload": {"baseline_run_id": baseline["id"], "candidate_run_ids": [candidate["id"]]}})
    for replacement in ("missing", None, make_scope({**cfg["research_scope"]["plan"], "id": "other-plan"})):
        with store.connect() as db:
            payload = json.loads(db.execute("SELECT payload FROM documents WHERE id=?", (result["snapshot_id"],)).fetchone()[0])
            if replacement == "missing":
                payload.pop("research_scope")
            else:
                payload["research_scope"] = replacement
            encoded = canonical(payload).decode()
            db.execute("UPDATE documents SET payload=?,payload_sha256=? WHERE id=?",
                       (encoded, hashlib.sha256(encoded.encode()).hexdigest(), result["snapshot_id"]))
        with pytest.raises(MigrationError, match="元数据与文件清单不一致"):
            _validate_workspace(store.root, store.root / "workspace.sqlite3")


def test_unknown_attempt_must_be_sealed_and_import_cannot_spend_old_budget(tmp_path):
    from lqw.ingestion import seal_checkpoint
    from lqw.migration import export_workspace, import_workspace, MigrationError
    class Interrupted(BaseException):
        pass
    def interrupt(_payload, number):
        if number == 2:
            raise Interrupted()
    value = plan(); value["resources"]["new_batch_http_attempt_cap"] = 2
    store = Store(tmp_path / "original"); cfg = config(value); vendor = scoped_vendor(interrupt)
    with vendor.client() as client:
        first = collect_raw(store, cfg, client=client, max_requests=1)
        store.publish_collection(first["manifest_id"])
        with pytest.raises(Interrupted):
            collect_raw(store, client=client, job_id=first["job_id"], max_requests=1)
    assert len(vendor.calls) == 2
    with pytest.raises(MigrationError, match="尚未归档"):
        export_workspace(store)
    sealed = seal_checkpoint(store, first["job_id"])
    assert sealed["http_attempts_this_run"] == 0
    store.publish_collection(sealed["manifest_id"])
    bundle = export_workspace(store)
    imported = import_workspace(bundle["path"], tmp_path / "imports")
    migrated = Store(imported["path"])
    with vendor.client() as client:
        with pytest.raises(IngestionError, match="IMPORTED_READ_ONLY"):
            collect_raw(migrated, client=client, job_id=first["job_id"])
    assert len(vendor.calls) == 2
