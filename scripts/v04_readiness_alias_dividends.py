"""Complete independently reviewed historical dividend query addresses.

This is four bounded requests in the existing programme and ledger.  It never
changes security membership, original response labels, or event economics.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lqw import multiyear_provider as provider
from lqw.security import Keychain
from lqw.store import Store

BASE = ROOT / "evidence/v04-readiness"
REVIEW = BASE / "full-dividend-coverage-independent-v1/reviewed-request-plan.json"
REVIEW_SHA = "c85dd0f56ec34bb3f6d82d7cc1584215fd16278a4950b1243dcef54b579da0b9"
CALLS = REVIEW.with_name("requests.json")
CALLS_SHA = "ae2c4a14eb93fae74f060ff00f7642abca678ccdd6618a3366aa9c2c5b19af6a"
OUT = BASE / "alias-dividend-originals-v1"
CODES = {"000022.SZ", "000043.SZ", "300114.SZ", "601313.SH"}
FIELDS = "ts_code,end_date,ann_date,div_proc,stk_div,stk_bo_rate,stk_co_rate,cash_div_tax,record_date,ex_date,pay_date,div_listdate,imp_ann_date"


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save(path, value):
    provider.atomic(path, provider.canonical(value))


def main():
    if sha(REVIEW) != REVIEW_SHA or sha(CALLS) != CALLS_SHA:
        raise ValueError("独立公司行为请求审查或清单已变化")
    review, calls = json.loads(REVIEW.read_text()), json.loads(CALLS.read_text())
    if (review["same_shared_ledger_required"] != str(provider.ledger_root() / "budget.sqlite3")
            or review["tushare_cap_unchanged"] != 30000 or review["request_count"] != 4
            or len(calls) != 4 or {call["params"]["ts_code"] for call in calls} != CODES):
        raise ValueError("补采超出已审地址或原总账约束")
    for item in [review["qualification"], *review["source_indexes"], *review["artifacts"].values()]:
        if sha(ROOT / item["path"]) != item["sha256"]:
            raise ValueError("独立审查依赖原件发生变化")
    for call in calls:
        if (set(call) != {"api", "params", "fields", "limit"} or call["api"] != "dividend"
                or set(call["params"]) != {"ts_code"} or call["fields"] != FIELDS or call["limit"] != 2000):
            raise ValueError("请求接口、字段或完整响应边界不一致")
    for folder in ("supplemental-originals", "price-factor-followup-originals-v2"):
        progress = json.loads((BASE / folder / "progress.json").read_text())
        if progress["status"] != "queue_finished" or progress["failures"]:
            raise ValueError("先前采集队列未完整结束，不可并发采集")
    OUT.mkdir(exist_ok=True)
    plan = {"review_path": str(REVIEW), "review_sha256": REVIEW_SHA, "calls_sha256": CALLS_SHA,
        "calls": calls, "ledger": str(provider.ledger_root() / "budget.sqlite3"), "request_policy_unchanged": True}
    plan_path = OUT / "collection-plan.json"
    if plan_path.exists():
        if plan_path.read_bytes() != provider.canonical(plan):
            raise ValueError("已保存的补采计划不一致")
    else:
        with plan_path.open("xb") as stream:
            stream.write(provider.canonical(plan))
    index = OUT / "source-index.json"
    sources = json.loads(index.read_text()) if index.exists() else []
    for entry in sources:
        if sha(entry["body_path"]) != entry["body_sha256"] or sha(entry["receipt_path"]) != entry["receipt_sha256"]:
            raise ValueError("已保存补采原件不一致")
    complete = {entry["params"]["ts_code"] for entry in sources
        if entry["accepted"] and not entry["at_limit"] and not entry["wire_has_more"]}
    keychain = Keychain(Store(ROOT / "workspaces/v04-delivery-20261023"))
    for call in calls:
        if call["params"]["ts_code"] in complete:
            continue
        try:
            receipt = provider.request_tushare(keychain.get, {k:v for k,v in call.items() if k != "fields"},
                OUT, fields={"dividend": FIELDS})
        except Exception as error:
            save(OUT / "progress.json", {"status":"stopped", "at":provider.now(),
                "failures":[{"request":call,"type":type(error).__name__,"message":str(error)}]})
            raise
        result = receipt["result"]
        receipt_path = OUT / (provider.digest(provider.canonical(receipt["call"])) + ".json")
        body = OUT / receipt["body_path"]
        if sha(body) != receipt["body_sha256"]:
            raise ValueError("新取得原件摘要不一致")
        entry = {"id":receipt["id"],"api":"dividend","params":call["params"],
            "body_path":str(body),"body_sha256":receipt["body_sha256"],
            "receipt_path":str(receipt_path),"receipt_sha256":sha(receipt_path),
            "captured_at":receipt["finished_at"],"row_count":len(result.get("rows", [])),
            "accepted":result.get("accepted",False),"at_limit":result.get("at_limit",False),
            "wire_has_more":result.get("wire_has_more",False),"selected_for_availability":False,
            "availability_disposition":"reviewed_historical_stock_address_company_original_not_signal_visible"}
        sources.append(entry)
        save(index, sources)
        valid = entry["accepted"] and not entry["at_limit"] and not entry["wire_has_more"]
        if valid:
            complete.add(call["params"]["ts_code"])
        progress = {"status":"running" if valid else "stopped", "at":provider.now(),
            "planned":4,"accepted_sources":len(complete),"failures":[] if valid else [{"request":call,"receipt":str(receipt_path)}]}
        save(OUT / "progress.json", progress)
        print(json.dumps(progress, ensure_ascii=False), flush=True)
        if not valid:
            raise ValueError("响应不完整，保存失败后须重新审查，不能静默继续")
    final = {"status":"queue_finished","at":provider.now(),"planned":4,"accepted_sources":len(complete),"failures":[]}
    save(OUT / "progress.json", final)
    print(json.dumps(final, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
