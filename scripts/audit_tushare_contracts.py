"""Read-only, repeatable checks of the Tushare fields needed by daily research.

Uses the existing HTTPS client and Keychain. Provider bodies and request receipts
are retained; nothing is merged into a production dataset by this command.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lqw.data import API_FIELDS, TushareClient, canonical
from lqw.security import Keychain


FIELDS = {
    **API_FIELDS,
    "daily_basic": API_FIELDS["daily_basic"] + ",turnover_rate,pe_ttm,pb,circ_mv,total_mv",
    "income": "ts_code,ann_date,f_ann_date,end_date,report_type,comp_type,basic_eps,total_revenue,n_income_attr_p,update_flag",
    "balancesheet": "ts_code,ann_date,f_ann_date,end_date,report_type,comp_type,total_assets,total_liab,total_hldr_eqy_inc_min_int,update_flag",
    "cashflow": "ts_code,ann_date,f_ann_date,end_date,report_type,comp_type,n_cashflow_act,update_flag",
    "fina_indicator": "ts_code,ann_date,end_date,eps,roe,update_flag",
    "disclosure_date": "ts_code,ann_date,end_date,pre_date,actual_date,modify_date",
    "anns_d": "ann_date,ts_code,name,title,url,rec_time",
    "stk_premarket": "trade_date,ts_code,total_share,float_share,pre_close,up_limit,down_limit",
    "st": "ts_code,name,pub_date,imp_date,st_type,st_reason,st_explain",
    "suspend": "ts_code,suspend_date,resume_date,ann_date,suspend_reason,reason_type",
}
for _api in ("income", "balancesheet", "cashflow", "fina_indicator"):
    FIELDS[_api + "_vip"] = FIELDS[_api]


class CredentialReference:
    def __init__(self, workspace):
        self.database = Path(workspace) / "workspace.sqlite3"

    def meta(self, key, default=None):
        with sqlite3.connect(self.database.resolve().as_uri() + "?mode=ro", uri=True) as db:
            row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default


def plan():
    cases = []

    def add(name, api, params, limit):
        cases.append({"id": name, "api": api, "params": params, "limit": limit,
                      "fields": FIELDS[api]})

    add("calendar-2012", "trade_cal", {"exchange": "SSE", "start_date": "20120101", "end_date": "20120110"}, 100)
    add("delisted", "stock_basic", {"exchange": "", "list_status": "D"}, 6000)
    for day in ("20120104", "20180502"):
        add("historical-list-" + day, "bak_basic", {"trade_date": day}, 7000)
        add("st-daily-" + day, "stock_st", {"trade_date": day}, 1000)
    add("st-events", "st", {"ts_code": "600518.SH"}, 1000)
    add("premarket", "stk_premarket", {"ts_code": "600000.SH", "trade_date": "20261009"}, 100)
    for symbol, period in (("600000.SH", "20111231"), ("600000.SH", "20251231"),
                           ("600518.SH", "20171231"), ("600518.SH", "20181231")):
        add("income-" + symbol + "-" + period, "income", {"ts_code": symbol, "period": period}, 1000)
    for api in ("balancesheet", "cashflow"):
        add(api + "-restatement", api, {"ts_code": "600518.SH", "period": "20181231"}, 1000)
    for api in ("income", "balancesheet", "cashflow", "fina_indicator"):
        add(api + "-vip", api + "_vip", {"ts_code": "600000.SH", "period": "20181231"}, 100)
    add("income-vip-quarter", "income_vip", {"period": "20111231", "report_type": "1"}, 10000)
    add("financial-indicators", "fina_indicator", {"ts_code": "600000.SH", "period": "20181231"}, 100)
    add("financial-date-filter", "fina_indicator", {"ts_code": "600000.SH", "start_date": "20180101", "end_date": "20181231"}, 100)
    add("disclosure", "disclosure_date", {"ts_code": "600518.SH", "end_date": "20181231"}, 6000)
    add("announcements", "anns_d", {"ts_code": "600518.SH", "start_date": "20190429", "end_date": "20190502"}, 2000)
    for symbol in ("300262.SZ", "000008.SZ", "300189.SZ", "603101.SH", "600699.SH", "600000.SH"):
        add("dividend-" + symbol, "dividend", {"ts_code": symbol}, 2000)
    for api, cap in (("daily", 6000), ("suspend_d", 5000)):
        add("suspension-conflict-" + api, api, {"ts_code": "300326.SZ", "trade_date": "20120613"}, cap)
    for api, cap in (("daily", 6000), ("adj_factor", 6000), ("stk_limit", 5800), ("daily_basic", 6000)):
        add("factor-event-" + api, api, {"ts_code": "000823.SZ", "start_date": "20240617", "end_date": "20240621"}, cap)
    # Overlapping requests test the data retrieval contract without assuming
    # response order. The repeated historic window also checks short-term stability.
    for suffix, start, end in (("whole", "20120101", "20261009"),
                               ("early", "20120101", "20181231"),
                               ("late", "20190101", "20261009"),
                               ("repeat", "20120101", "20261009")):
        add("daily-" + suffix, "daily", {"ts_code": "600240.SH", "start_date": start, "end_date": end}, 6000)
    return cases


def summarize(receipts):
    by_id = {r["case"]["id"]: r for r in receipts}
    summary = {"requests": len(receipts), "statuses": dict(Counter(r["result"]["status"] for r in receipts)),
               "truncation_candidates": [r["case"]["id"] for r in receipts if r["result"].get("at_limit")],
               "checks": {}, "financial_versions": [], "implemented_dividends_with_nulls": []}

    def bag(name):
        result = by_id[name]["result"]
        if not result["accepted"] or result.get("at_limit"):
            return None
        return Counter(canonical(row) for row in result["rows"])

    if all(name in by_id for name in ("daily-whole", "daily-early", "daily-late", "daily-repeat")):
        whole, early, late, repeat = [bag("daily-" + x) for x in ("whole", "early", "late", "repeat")]
        if all(x is not None for x in (whole, early, late, repeat)):
            summary["checks"]["whole_equals_disjoint_windows"] = whole == early + late
            summary["checks"]["repeat_same_rows"] = whole == repeat
    for receipt in receipts:
        case, result = receipt["case"], receipt["result"]
        rows = result.get("rows", [])
        if case["api"] in {"income", "balancesheet", "cashflow"}:
            summary["financial_versions"].append({"case": case["id"], "rows": len(rows),
                "report_types": dict(Counter(str(r.get("report_type")) for r in rows)),
                "announcement_dates": sorted({r["ann_date"] for r in rows if r.get("ann_date")}),
                "actual_announcement_dates": sorted({r["f_ann_date"] for r in rows if r.get("f_ann_date")}),
                "missing_actual_dates": sum(r.get("f_ann_date") is None for r in rows)})
        if case["api"] == "dividend":
            for row in rows:
                if row["div_proc"] != "实施" or not "20120101" <= (row.get("ex_date") or "") <= "20261009":
                    continue
                required = ["cash_div_tax", "stk_div", "record_date", "ex_date", "imp_ann_date"]
                if row.get("cash_div_tax") is not None and row["cash_div_tax"] > 0:
                    required.append("pay_date")
                if row.get("stk_div") is not None and row["stk_div"] > 0:
                    required.append("div_listdate")
                missing = [field for field in required if row.get(field) is None]
                if missing:
                    summary["implemented_dividends_with_nulls"].append({"case": case["id"], "row": row, "missing": missing})
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True, type=Path, help="Existing workspace with Tushare Keychain reference")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--cases", type=Path, help="Optional retained list of api/params/limit requests")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    rawdir = args.out / "raw"
    rawdir.mkdir(exist_ok=True)
    cases = plan() if args.cases is None else [
        {**row, "id": row.get("id") or hashlib.sha256(canonical(row)).hexdigest(),
         "fields": FIELDS[row["api"]]} for row in json.loads(args.cases.read_text())]
    if len(cases) > 300:
        raise ValueError("单轮探测不得超过 300 个请求")
    receipts = []
    active_bodies = []

    def sink(raw, metadata):
        digest = hashlib.sha256(raw).hexdigest()
        (rawdir / (digest + ".json")).write_bytes(raw)
        active_bodies.append({"sha256": digest, "file": "raw/" + digest + ".json", **metadata})

    token = Keychain(CredentialReference(args.workspace)).get()
    with TushareClient(token, field_contract=FIELDS, raw_sink=sink, min_interval=1.1, max_attempts=2) as client:
        for case in cases:
            target = args.out / (case["id"] + ".json")
            if target.is_file():
                receipt = json.loads(target.read_text())
                if receipt["case"] != case:
                    raise ValueError("Existing observation uses a different request; choose a new output directory")
                for body in receipt["bodies"]:
                    if hashlib.sha256((args.out / body["file"]).read_bytes()).hexdigest() != body["sha256"]:
                        raise ValueError("Existing provider body differs from its recorded hash")
            else:
                active_bodies.clear()
                start = time.monotonic()
                result = client.request(case["api"], case["params"], limit=case["limit"])
                receipt = {"case": case, "retrieved_at": datetime.now(timezone.utc).isoformat(),
                           "seconds": round(time.monotonic() - start, 4), "result": result,
                           "bodies": list(active_bodies)}
                target.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
            receipts.append(receipt)
            result = receipt["result"]
            print(json.dumps({"case": case["id"], "status": result["status"], "rows": result["row_count"],
                              "at_limit": result.get("at_limit", False)}, ensure_ascii=False), flush=True)
            if result["status"] in {"credential_invalid", "rate_limited"}:
                break
    summary = summarize(receipts)
    (args.out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"requests": summary["requests"], "statuses": summary["statuses"], "checks": summary["checks"]}))
    return 0 if len(receipts) == len(cases) and all(r["result"]["accepted"] for r in receipts) else 2


if __name__ == "__main__":
    raise SystemExit(main())
