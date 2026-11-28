"""Read-only daily trace counterexamples: exact order joins and full export."""
from copy import deepcopy
import csv
import io

import pytest

from lqw.store import Store
from lqw import v04_service as service
from lqw.v04_daily_view import read_daily, csv_export, filtered_rows, daily_summary


def saved_daily(store, *, publication=True, count=35):
    rows = [{"security_id": f"S{i:02}", "status": "known" if i % 2 else "missing", "target_weight": "0.01"} for i in range(count)]
    return store.add_document("v04_daily", {"account_id": "A", "date": "2026-02-03", "dataset_id": "saved-data",
        "strategy_id": "saved-strategy", "input_manifest": {"evidence_kind": "synthetic"},
        "evaluation": {"strategy_version": "original-version", "base_hits": rows, "candidate_trace": rows, "candidates": rows},
        "draft": {"orders": [{"order_id": "O", "security_id": "S01", "quantity": 100}],
                  "baseline": {"lots": [{"lot_id": "L", "security_id": "S01"}]}, "excluded": []},
        "publication": {"status": "effective", "orders": [{"order_id": "O", "security_id": "S01", "quantity": 100, "status": "pending"}]} if publication else None,
        "status": "effective" if publication else "late_computed_not_published"}, "daily-view")


def test_daily_execution_links_account_and_order_not_security_or_date(tmp_path):
    store = Store(tmp_path); original = saved_daily(store)
    store.add_document("v04_opening", {"account_id": "A", "execute_date": "2026-02-04", "event_id": "E1",
        "outcomes": [{"order_id": "O", "security_id": "S01", "status": "unknown"},
                     {"order_id": "OTHER", "security_id": "S01", "status": "filled"}], "fills": []}, "open1")
    store.add_document("v04_opening", {"account_id": "A", "execute_date": "2026-02-05", "event_id": "E2",
        "outcomes": [{"order_id": "O", "security_id": "S01", "status": "filled"}],
        "fills": [{"order_id": "O", "security_id": "S01", "quantity": 100, "fill_price": "12"}]}, "open2")
    store.add_document("v04_opening", {"account_id": "B", "execute_date": "2026-02-04",
        "fills": [{"order_id": "O", "security_id": "S01", "quantity": 900}]}, "foreign")
    actual = read_daily(store, original["id"])
    assert [r["status"] for r in actual["trace"]["tables"]["execution_outcomes"]] == ["unknown", "filled"]
    assert [(r["quantity"], r["date"], r["opening_record_id"]) for r in actual["trace"]["tables"]["fills"]] == [(100, "2026-02-05", "open2")]
    assert actual["trace"]["tables"]["orders"][0]["status"] == "pending"
    assert store.get_document(original["id"]) == original


def test_unpublished_draft_cannot_claim_a_fill(tmp_path):
    store = Store(tmp_path); original = saved_daily(store, publication=False)
    store.add_document("v04_opening", {"account_id": "A", "execute_date": "2026-02-04",
        "fills": [{"order_id": "O", "security_id": "S01", "quantity": 100}]}, "opening")
    actual = read_daily(store, original["id"])
    assert len(actual["trace"]["tables"]["draft_orders"]) == 1
    assert actual["trace"]["tables"]["orders"] == actual["trace"]["tables"]["fills"] == []


def test_daily_complete_filtered_export_and_correction_metadata(tmp_path):
    store = Store(tmp_path); original = saved_daily(store)
    store.add_document("v04_correction", {"impact": {"affected_ids": [original["id"]]}}, "review1")
    actual = read_daily(store, original["id"])
    text, count = csv_export(actual, "candidates")
    rows = list(csv.DictReader(io.StringIO(text.lstrip("\ufeff"))))
    assert count == len(rows) == 35 and rows[-1]["security_id"] == "S34"
    assert all(row["review_required"] == "True" and row["correction_ids"] == '["review1"]' for row in rows)
    text, count = csv_export(actual, "candidates", status="known", security_id="S01")
    rows = list(csv.DictReader(io.StringIO(text.lstrip("\ufeff"))))
    assert count == len(rows) == 1 and rows[0]["security_id"] == "S01"
    assert rows[0]["filter_status"] == "known" and rows[0]["filter_security_id"] == "S01"
    assert filtered_rows(actual, "candidates", status="missing", security_id="S01") == []
    with pytest.raises(Exception):
        filtered_rows(actual, "not-a-table")


def test_daily_summary_does_not_send_large_tables_or_claim_full_detail(tmp_path):
    store = Store(tmp_path); original = saved_daily(store, count=5500)
    original["evaluation"]["status"] = "complete"
    original["draft"]["excluded"] = [{"status": "unknown"}, {"status": "rejected"}]
    summary = daily_summary(original)
    assert summary["id"] == original["id"]
    assert summary["evaluation"] == {"status": "complete"}
    assert summary["unknown_constraint_count"] == 1
    assert summary["detail_available"] is True
    assert "draft" not in summary and "trace" not in summary and "publication" not in summary
    assert len(__import__("json").dumps(summary)) < 1000
    assert len(original["evaluation"]["candidate_trace"]) == 5500


def test_daily_chart_keeps_fixed_dataset_and_exact_execution_sources(tmp_path):
    store = Store(tmp_path); raw = service.demo_dataset(); data = service.save_dataset(store, raw)
    day = raw["calendar"][21]
    record = store.add_document("v04_daily", {"account_id": "A", "date": day, "dataset_id": data["id"],
        "evaluation": {"strategy_version": "V", "base_hits": [{"security_id": "DEMO_01", "reason": "saved reason"}]},
        "publication": {"status": "effective", "orders": [{"order_id": "O", "security_id": "DEMO_01"}]}, "draft": {}}, "daily-chart")
    store.add_document("v04_opening", {"account_id": "A", "execute_date": raw["calendar"][22], "event_id": "E",
        "fills": [{"order_id": "O", "security_id": "DEMO_01", "side": "buy", "fill_price": "17", "quantity": 100}]}, "opening")
    latest = deepcopy(raw); latest["name"] = "later alternative"
    for row in latest["bars"]:
        for key in ("open", "high", "low", "close"):
            row[key] = str(float(row[key]) + 100)
    service.save_dataset(store, latest)
    actual = service.chart_data(store, record["id"], "DEMO_01")
    expected = next(r for r in raw["bars"] if r["security_id"] == "DEMO_01" and r["date"] == raw["calendar"][0])
    assert actual["dataset_id"] == data["id"] and actual["rows"][0]["close"] == expected["close"]
    assert actual["signals"] == [{"date": day, "kind": "base_hit", "security_id": "DEMO_01", "reason": "saved reason"}]
    assert actual["fills"][0]["fill_price"] == "17" and actual["fills"][0]["opening_record_id"] == "opening"


def test_daily_authenticated_read_and_csv_export(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from lqw.app import create_app
    from lqw.security import SessionGuard, Keychain
    monkeypatch.setattr(Keychain, "status", lambda _: {"configured": False})
    store = Store(tmp_path); record = saved_daily(store); guard = SessionGuard("127.0.0.1:8765")
    with TestClient(create_app(store, guard, environment={"synthetic": True}), base_url=guard.origin) as client:
        path = f'/api/v1/v04/daily/{record["id"]}'
        assert client.get(path).status_code == 403
        session = client.post("/api/v1/session", json={"nonce": guard.bootstrap_nonce}, headers={"Origin": guard.origin})
        client.headers.update({"Origin": guard.origin, "X-CSRF-Token": session.json()["csrf"]})
        assert client.get(path).json()["trace"]["frozen_order_count"] == 1
        exported = client.get(path + "/export?table=candidates&security_id=S01&status=known")
        assert exported.status_code == 200 and exported.headers["X-Export-Row-Count"] == "1"
        assert len(list(csv.DictReader(io.StringIO(exported.text.lstrip("\ufeff"))))) == 1
