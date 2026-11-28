"""Collect the reviewed first market-gap diagnoses under the existing ledger.

The primary queue must finish first. Deferred factor and suspension questions
are deliberately absent from this fixed first batch and remain in the audit.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lqw import multiyear_provider as provider
from lqw.data import API_FIELDS
from lqw.store import Store
from lqw.security import Keychain

BASE = ROOT / "evidence/v04-readiness"
AUDIT = BASE / "price-factor-followup-independent-v2/alias-reviewed-final-request-plan.json"
AUDIT_SHA = "1188f3812df254ec44f226d7501ba4ca61cb3f09b785b3e517f57f6cdbec8745"
CALLS_SHA = "12d9626f0d2ff1bb1ee9e77ca3dc55fdb2f0ee05f09eafdd84732fd9fb0c095c"
OUT = BASE / "price-factor-followup-originals-v2"
PRIORITIES = {"first_diagnosis", "cross_alias_factor_precision"}
APIS = {"daily", "adj_factor", "suspend_d"}
LIMITS = {"daily": 6000, "adj_factor": 6000, "suspend_d": 5000}


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save(path, value):
    provider.atomic(Path(path), provider.canonical(value))


def reviewed_requests():
    if sha(AUDIT) != AUDIT_SHA:
        raise ValueError("已审补采计划发生变化，须核对新版本，不能静默替换")
    audit = json.loads(AUDIT.read_text())
    source = ROOT / audit["source_audit"]["path"]
    if sha(source) != audit["source_audit"]["sha256"]:
        raise ValueError("缺口审查原报告发生变化")
    calls_path = ROOT / audit["primary_plus_alias_factor_calls"]["path"]
    if (sha(calls_path) != CALLS_SHA or audit["primary_plus_alias_factor_calls"]["sha256"] != CALLS_SHA
            or audit["same_shared_ledger_required"] != str(provider.ledger_root() / "budget.sqlite3")
            or audit["tushare_cap_unchanged"] != 30000):
        raise ValueError("官方换码审定后的补采清单或账本约束发生变化")
    final_calls = json.loads(calls_path.read_text())
    selected, keys = [], set()
    for item in audit["requests"]:
        if not PRIORITIES.intersection(item["review_priorities"]):
            continue
        request = item["request"]
        api, params = request["api"], request["params"]
        if (api not in APIS or request["fields"] != API_FIELDS[api] or request["limit"] != LIMITS[api]
                or set(params) != {"ts_code", "start_date", "end_date"}
                or not re.fullmatch(r"\d{6}\.(?:SZ|SH)", params["ts_code"])
                or not "20120101" <= params["start_date"] <= params["end_date"] <= "20260930"
                or not 1 <= item["target_trading_dates"] <= 6000
                or item["alias_review_applied"] is not True):
            raise ValueError("补采请求超出已审证券、接口、日期或响应边界")
        key = provider.digest(provider.canonical(request))
        if key in keys:
            raise ValueError("补采请求重复")
        keys.add(key)
        selected.append({"request": request, "review_priorities": item["review_priorities"],
            "reasons": item["reason"], "target_dates": item["target_dates"]})
    if len(selected) != 159 or [item["request"] for item in selected] != final_calls:
        raise ValueError("首批诊断请求数量与独立审查不一致")
    return selected


def prepare():
    selected = reviewed_requests()
    plan = {"schema": "v04-reviewed-gap-collection-1", "audit_path": str(AUDIT), "audit_sha256": AUDIT_SHA,
        "calls_sha256": CALLS_SHA,
        "calls": selected, "request_count": len(selected), "api_counts": {api:sum(item["request"]["api"] == api for item in selected) for api in sorted(APIS)},
        "ledger": str(provider.ledger_root() / "budget.sqlite3"), "request_policy_unchanged": True,
        "automatic_followup": False, "deferred_questions_remain_in_audit": True}
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / "collection-plan.json"
    if path.exists():
        if path.read_bytes() != provider.canonical(plan):
            raise ValueError("已保存补采计划与当前计划不一致")
    else:
        with path.open("xb") as stream:
            stream.write(provider.canonical(plan))
    return plan


def collect(max_new=None):
    plan = prepare()
    primary = json.loads((BASE / "supplemental-originals/progress.json").read_text())
    if primary["status"] != "queue_finished" or primary.get("failures"):
        raise ValueError("主补采尚未完整结束；不能并发启动补充诊断请求")
    path = OUT / "source-index.json"
    sources = json.loads(path.read_text()) if path.exists() else []
    for entry in sources:
        if sha(entry["body_path"]) != entry["body_sha256"] or sha(entry["receipt_path"]) != entry["receipt_sha256"]:
            raise ValueError("补采已保存原件发生变化")
    keys = {(item["api"], provider.canonical(item["params"])) for item in sources if item["accepted"] and not item["at_limit"] and not item["wire_has_more"]}
    keychain = Keychain(Store(ROOT / "workspaces/v04-delivery-20261023"))
    sent, started = 0, time.monotonic()
    progress = {"status": "running", "planned": len(plan["calls"]), "accepted_sources": len(keys), "sent_this_process": 0, "failures": []}
    for number, item in enumerate(plan["calls"]):
        request = item["request"]
        key = (request["api"], provider.canonical(request["params"]))
        if key in keys:
            continue
        if max_new is not None and sent >= max_new:
            break
        folder = OUT / request["api"]
        try:
            receipt = provider.request_tushare(keychain.get, {k:v for k,v in request.items() if k != "fields"}, folder, fields=API_FIELDS)
        except Exception as error:
            progress.update(status="stopped", at=provider.now(), failures=[{"request":request, "type":type(error).__name__, "message":str(error)}])
            save(OUT / "progress.json", progress)
            raise
        sent += 1
        result = receipt["result"]
        receipt_path = folder / (provider.digest(provider.canonical(receipt["call"])) + ".json")
        body_path = folder / receipt["body_path"]
        entry = {"id":receipt["id"], "api":request["api"], "params":request["params"],
            "body_path":str(body_path), "body_sha256":receipt["body_sha256"],
            "receipt_path":str(receipt_path), "receipt_sha256":sha(receipt_path), "captured_at":receipt["finished_at"],
            "row_count":len(result.get("rows", [])), "accepted":result.get("accepted", False), "at_limit":result.get("at_limit", False),
            "wire_has_more":result.get("wire_has_more", False), "selected_for_availability":False,
            "availability_disposition":"reviewed_market_gap_diagnosis_historical_latest_series_not_signal_visible",
            "diagnostic_plan_sha256":sha(OUT / "collection-plan.json")}
        if sha(body_path) != entry["body_sha256"]:
            raise ValueError("新取得原件摘要不一致")
        sources.append(entry)
        save(path, sources)
        valid = entry["accepted"] and not entry["at_limit"] and not entry["wire_has_more"]
        if valid:
            keys.add(key)
        progress.update(scanned=number+1, sent_this_process=sent, accepted_sources=len(keys),
            elapsed_seconds=time.monotonic()-started, at=provider.now(), current_api=request["api"])
        if not valid:
            progress.update(status="stopped", failures=[{"request":request, "status":result.get("status"), "receipt":str(receipt_path)}])
        save(OUT / "progress.json", progress)
        print(json.dumps(progress, ensure_ascii=False), flush=True)
        if not valid:
            raise ValueError("响应未被完整接受；保留失败原件，先复核再决定如何细分")
    progress.update(status="queue_finished" if len(keys) == len(plan["calls"]) else "checkpoint", at=provider.now())
    save(OUT / "progress.json", progress)
    return progress


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "collect"])
    parser.add_argument("--max-new", type=int)
    args = parser.parse_args()
    if args.max_new is not None and args.max_new < 1:
        parser.error("max-new must be positive")
    result = prepare() if args.action == "prepare" else collect(args.max_new)
    print(json.dumps({key: value for key,value in result.items() if key != "calls"}, ensure_ascii=False), flush=True)
