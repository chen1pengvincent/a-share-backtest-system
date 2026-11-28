"""A separate frozen seed receipt must not disappear behind a later bulk ledger."""
import hashlib
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rebuild"))
from enrich_dataset_provenance import dividend_rows


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def seed(tmp_path):
    dataset = tmp_path / "inputs/version/dataset.sqlite"
    source = {"api": "dividend", "body_path": "originals/body.bin", "receipt_path": "originals/receipt.json",
              "params": {"ts_code": "000001.SZ"}, "acquired_at": "2026-10-24T03:22:11+00:00"}
    source["body_sha256"] = write_json(tmp_path / source["body_path"], {"code": 0, "data": {
        "fields": ["ts_code", "div_proc", "record_date", "ex_date", "imp_ann_date", "cash_div_tax", "stk_div"],
        "items": [["000001.SZ", "实施", "20250611", "20250612", "20250605", .362, 0.0]]}})
    source["receipt_sha256"] = write_json(tmp_path / source["receipt_path"], {
        "api": "dividend", "status": "accepted", "request": source["params"], "raw_sha256": source["body_sha256"]})
    return dataset, source


def test_retained_seed_is_loaded_when_bulk_ledger_does_not_contain_it(tmp_path):
    dataset, source = seed(tmp_path)
    rows, count = dividend_rows(tmp_path / "ledger", source_manifest=[source], dataset=dataset)
    assert count == 1
    row = rows["000001.SZ", "2025-06-11", "2025-06-12"][0]
    assert row["row"]["imp_ann_date"] == "20250605"
    assert row["body_sha256"] == source["body_sha256"]
    assert row["receipt_path"] == str(tmp_path / source["receipt_path"])


@pytest.mark.parametrize("changed", ["body", "receipt"])
def test_retained_original_hash_mismatch_is_rejected(tmp_path, changed):
    dataset, source = seed(tmp_path)
    (tmp_path / source[changed + "_path"]).write_text("{}")
    with pytest.raises(ValueError, match="摘要不符"):
        dividend_rows(tmp_path / "ledger", source_manifest=[source], dataset=dataset)


def test_receipt_bound_to_other_request_is_rejected(tmp_path):
    dataset, source = seed(tmp_path)
    source["receipt_sha256"] = write_json(tmp_path / source["receipt_path"], {
        "api": "dividend", "status": "accepted", "request": {"ts_code": "600000.SH"}, "raw_sha256": source["body_sha256"]})
    with pytest.raises(ValueError, match="请求不一致"):
        dividend_rows(tmp_path / "ledger", source_manifest=[source], dataset=dataset)


def test_batch_receipt_selects_only_matching_accepted_response(tmp_path):
    dataset, source = seed(tmp_path)
    source["receipt_sha256"] = write_json(tmp_path / source["receipt_path"], [
        {"accepted": True, "request": {"api": "dividend", "params": {"ts_code": "600000.SH"}}, "raw_sha256": "other"},
        {"accepted": True, "request": {"api": "dividend", "params": source["params"]}, "raw_sha256": source["body_sha256"]}])
    rows, count = dividend_rows(tmp_path / "ledger", source_manifest=[source], dataset=dataset)
    assert count == 1
    assert rows["000001.SZ", "2025-06-11", "2025-06-12"][0]["row"]["imp_ann_date"] == "20250605"


def test_same_body_in_bulk_and_retained_manifest_is_not_double_counted(tmp_path):
    dataset, source = seed(tmp_path)
    ledger = tmp_path / "ledger"
    body = ledger / "bodies/one.bin"
    body.parent.mkdir(parents=True)
    body.write_bytes((tmp_path / source["body_path"]).read_bytes())
    write_json(ledger / "receipts/1.json", {"call": {"api": "dividend"}, "status": "accepted",
        "body_path": "bodies/one.bin", "body_sha256": source["body_sha256"], "finished_at": source["acquired_at"]})
    rows, count = dividend_rows(ledger, source_manifest=[source], dataset=dataset)
    assert count == 1
    assert len(rows["000001.SZ", "2025-06-11", "2025-06-12"]) == 1
