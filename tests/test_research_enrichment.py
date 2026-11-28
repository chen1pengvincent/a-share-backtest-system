import gzip
import hashlib
import json
from pathlib import Path
import sys

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from enrich_research_dataset import Archive, enrich, request_id
from lqw.data import API_FIELDS, canonical
from lqw.data_integrity import sha256
from lqw.research_fields import DAILY_BASIC_API_FIELDS
from test_data_integrity import make_fixture


def archive_fixture(root, calendar):
    root.mkdir()
    (root / "receipts").mkdir()
    (root / "raw").mkdir()
    requests, results = [], []
    def retain(api, params, fields, rows):
        request = {"api": api, "params": params, "fields": fields, "limit": 6000}
        raw = canonical({"code": 0, "data": {"fields": fields.split(","),
                        "items": [[row.get(key) for key in fields.split(",")] for row in rows]}})
        digest = hashlib.sha256(raw).hexdigest()
        relative = "raw/" + digest + ".json.gz"
        (root / relative).write_bytes(gzip.compress(raw, mtime=0))
        full_rows = [{key: row.get(key) for key in fields.split(",")} for row in rows]
        result = {"accepted": True, "at_limit": False, "row_count": len(rows), "response_sha256": digest,
                  "rows_sha256": hashlib.sha256(canonical(full_rows)).hexdigest()}
        receipt = {"request": request, "result": result, "retrieved_at": "2026-11-14T01:00:00Z",
                   "bodies": [{"sha256": digest, "file": relative}]}
        (root / "receipts" / (request_id(request) + ".json")).write_text(json.dumps(receipt))
        requests.append(request)
        results.append({"request_id": request_id(request), "complete": True})
    for day in calendar:
        compact = day.replace("-", "")
        retain("daily_basic", {"trade_date": compact}, DAILY_BASIC_API_FIELDS,
               [{"ts_code": code, "trade_date": compact, "close": 1, "circ_mv": 100,
                 "pb": 2, "total_mv": 1000, "pe_ttm": None} for code in ("000001.SZ", "600000.SH")])
        retain("daily", {"trade_date": compact}, API_FIELDS["daily"],
               [{"ts_code": code, "trade_date": compact, "open": 1, "high": 1, "low": 1,
                 "close": 1, "vol": 1000, "amount": 123.456} for code in ("000001.SZ", "600000.SH")])
    fields = "ts_code,ann_date,f_ann_date,end_date,report_type,total_assets,total_liab,update_flag"
    for period in ("20190331", "20190630", "20190930", "20191231"):
        rows = []
        if period == "20190930":
            for code in ("000001.SZ", "600000.SH"):
                rows.extend([{"ts_code": code, "ann_date": "20191031", "f_ann_date": actual,
                              "end_date": period, "report_type": kind, "total_assets": assets,
                              "total_liab": 30, "update_flag": "1"}
                             for actual, kind, assets in (("20191031", "5", 100), ("20200103", "1", 80))])
        retain("balancesheet_vip", {"period": period}, fields, rows)
    (root / "plan.json").write_text(json.dumps(requests))
    (root / "summary.json").write_text(json.dumps({"results": results}))


def test_real_archive_merge_preserves_core_and_restores_amount_units_and_financial_dates(tmp_path):
    base = tmp_path / "base"
    panel = make_fixture(base)
    source_hash = sha256(base / "bars.npz")
    archive_fixture(tmp_path / "archive", panel.calendar)
    report = enrich(base, tmp_path / "archive", tmp_path / "out")
    assert source_hash == sha256(base / "bars.npz")
    assert report["coverage"]["daily_basic_missing_traded_rows"] == 0
    assert report["coverage"]["amount_missing_traded_rows"] == 0
    with np.load(tmp_path / "out/bars.npz") as actual:
        for name, values in panel.arrays.items():
            if name != "amount":
                np.testing.assert_array_equal(actual[name], values)
        assert (actual["amount"] == 1234560000).all()
        assert (actual["total_mv"] == 10000000).all()
        assert np.isnan(actual["pe_ttm"]).all() and (actual["daily_basic_observed"] == 1).all()
        for i, date in enumerate(actual["date"]):
            assert actual["total_assets"][i] == (100 if panel.calendar[date] < "2020-01-03" else 80)
            assert actual["financial_published_date"][i] <= int(panel.calendar[date].replace("-", ""))
    manifest = json.loads((tmp_path / "out/manifest.json").read_text())
    assert all(sha256(tmp_path / "out" / name) == digest for name, digest in manifest["files_sha256"].items())


def test_modified_original_or_false_completion_is_rejected(tmp_path):
    panel = make_fixture(tmp_path / "base")
    root = tmp_path / "archive"
    archive_fixture(root, panel.calendar)
    summary = json.loads((root / "summary.json").read_text())
    summary["results"][0]["complete"] = False
    (root / "summary.json").write_text(json.dumps(summary))
    with pytest.raises(ValueError, match="Acquisition incomplete"):
        list(Archive(root).observations("daily_basic"))
    summary["results"][0]["complete"] = True
    (root / "summary.json").write_text(json.dumps(summary))
    receipt = json.loads((root / "receipts" / (summary["results"][0]["request_id"] + ".json")).read_text())
    raw = root / receipt["bodies"][0]["file"]
    raw.write_bytes(gzip.compress(b'{"code":1}'))
    with pytest.raises(ValueError, match="checksum differs"):
        list(Archive(root).observations("daily_basic"))
