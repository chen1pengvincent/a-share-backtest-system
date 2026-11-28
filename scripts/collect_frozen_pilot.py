"""One bounded collection of the frozen case; no research/evidence self-grants."""
from contextlib import closing
import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3

from lqw.data import TushareClient, canonical
from lqw.ingestion import collect_raw, _config, _validate_request_scope
from lqw.research_scope import make_scope, expected_spec
from lqw.security import Keychain, CredentialError
from lqw.store import Store

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "evidence/real-pilot-20261011"
WORKSPACE = ROOT / "workspaces/real-pilot-cn-first-bank-2025"
PRIOR = ROOT / "workspaces/round2-real-data"
PLAN_SHA = "a21b498d730f3cf8644216acb70c24c9ee2ed60d9fa5cafa265fc155a9cdf033"
JOB = "collect-" + hashlib.sha256(PLAN_SHA.encode()).hexdigest()[:32]


def now():
    return datetime.now(timezone.utc).isoformat()


def new_json(path, value):
    with path.open("xb") as handle:
        handle.write(canonical(value)); handle.flush(); os.fsync(handle.fileno())
    descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


class ExistingCredentialReference:
    def meta(self, key, default=None):
        if key not in {"credentials_require_setup", "credential_tushare", "instance_id"}:
            raise ValueError("CREDENTIAL_REFERENCE_SCOPE")
        with closing(sqlite3.connect((PRIOR / "workspace.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default


class BudgetedClient:
    def __init__(self, client, cfg, journal, maximum):
        self.client, self.cfg, self.journal, self.maximum = client, cfg, journal, maximum
        self._attempts = client._attempts
        self.halted = False

    def request(self, api, params, *, limit):
        _validate_request_scope({"api": api, "params": params}, self.cfg)
        number = len(list(self.journal.glob("attempt-*.json"))) + 1
        if number > self.maximum or self.halted:
            self.halted = True
            return {"status": "client_error", "accepted": False, "rows": []}
        request = {"api": api, "params": params, "limit": limit}
        new_json(self.journal / f"attempt-{number:03}.json", {
            "ordinal": number, "began_at": now(), "request": request, "plan_sha256": PLAN_SHA,
            "meaning": "写入后即占尝试预算；不确定是否已达供应商也不返还"})
        try:
            result = self.client.request(api, params, limit=limit)
        except Exception:
            self.halted = True
            new_json(self.journal / f"outcome-{number:03}.json", {"status": "unknown_interrupted_or_client_error", "finished_at": now()})
            raise
        new_json(self.journal / f"outcome-{number:03}.json", {"result": result, "finished_at": now()})
        if result.get("accepted") is not True:
            self.halted = True
        print(json.dumps({"attempt": number, "api": api, "status": result.get("status"), "rows": result.get("row_count"), "at_limit": result.get("at_limit")}), flush=True)
        return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--resume-after-local-error", action="store_true")
    args = parser.parse_args()
    raw = (OUTPUT / "research-plan-v1.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != PLAN_SHA:
        raise RuntimeError("FROZEN_PLAN_CHANGED")
    plan = json.loads(raw)
    scope = make_scope(plan)
    cfg = _config({"start_date": plan["dates"]["raw_start"], "end_date": plan["dates"]["raw_end"],
        "benchmark_codes": ["000300.SH"], "datasets": ["daily", "adj_factor", "stk_limit", "suspend_d", "index_daily", "namechange", "dividend"],
        "research_scope": scope})
    journal = OUTPUT / "tushare-journal"
    journal.mkdir(exist_ok=True)
    with (journal / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        started = (OUTPUT / "collection-start.json").exists()
        if started:
            if (not args.resume_after_local_error or list(journal.glob("attempt-*.json"))
                    or (OUTPUT / "collection-result.json").exists()
                    or (OUTPUT / "collection-local-error-resume.json").exists()):
                raise RuntimeError("COLLECTION_ALREADY_ATTEMPTED_INSPECT_RECEIPTS_BEFORE_ANY_RESUME")
            previous = json.loads((OUTPUT / "collection-start.json").read_bytes())
            if previous["plan_sha256"] != PLAN_SHA or previous["job_id"] != JOB:
                raise RuntimeError("PREVIOUS_COLLECTION_PLAN_MISMATCH")
            new_json(OUTPUT / "collection-local-error-resume.json", {"recorded_at": now(), "plan_sha256": PLAN_SHA,
                "reason": "预算包装器未转交_attempts属性，被COLLECT_SINGLE_ATTEMPT_CLIENT_REQUIRED在请求前拒绝；修正包装器，无生产保护变更。",
                "prior_network_attempts": 0, "same_attempt_cap": 32, "prior_start_receipt_preserved": True})
        free = shutil.disk_usage(ROOT).free
        if free < plan["resources"]["temporary_storage_budget_bytes"]:
            raise RuntimeError("PILOT_DISK_BUDGET_INSUFFICIENT")
        preflight = {"recorded_at": now(), "plan_sha256": PLAN_SHA, "config": cfg,
            "base_request_estimate": {"calendar": 4, "all_status_single_code_master": 5, "dated_market_and_index": 10, "namechange_and_dividend": 2, "total": 21},
            "new_attempt_hard_cap": 32, "raw_storage_estimate_bytes": 20000000, "temporary_budget_bytes": 200000000,
            "free_disk_bytes": free, "minimum_interval_seconds": 1.25,
            "permission_basis": "用户2026-10-11必要采集授权；沿用既有Tushare账户、不购买服务；旧100+20是已结束任务边界，账本不重置。",
            "permission_or_quota_check": "首个必要请求即能力检查；任一未接受结果停止，不盲目探测所有接口。",
            "existing_raw_reuse": "旧2024年1月样本和2026-09-30单日、其他证券边界数据不覆盖本例；不把不同证券/日期/请求响应改写为当前资料。既有来源底稿保留作历史范围参考。",
            "vendor_balance_claimed": False, "new_service_purchase": False, "wind_calls": 0, "deepseek_calls": 0,
            "human_review_created": False, "backtests_executed": 0}
        if not started:
            new_json(OUTPUT / "collection-preflight.json", preflight)
            new_json(OUTPUT / "collection-start.json", {"started_at": now(), "plan_sha256": PLAN_SHA, "job_id": JOB})
        store = Store(WORKSPACE)
        store.set_meta("credentials_require_setup", True)
        settings = store.meta("settings")
        settings.update(schedule_enabled=False, auto_ai_enabled=False)
        store.set_meta("settings", settings)
        existing = [item for item in store.iter_documents("strategy") if item["spec"] == expected_spec(scope)]
        strategy = existing[0] if existing else store.add_document("strategy", {"name": "已冻结个案：000001／2025／MA20／股息税前", "description": "只有声明范围的真实资料经六类证据及本人来源审查通过后才可运行；当前尚未就绪。", "spec": expected_spec(scope)})
        try:
            token = Keychain(ExistingCredentialReference()).get()
        except CredentialError as exc:
            new_json(OUTPUT / "collection-result.json", {"status": "credential_blocked", "code": exc.code, "attempts": 0, "finished_at": now(), "plan_sha256": PLAN_SHA})
            print(json.dumps({"status": "credential_blocked", "code": exc.code, "attempts": 0})); return
        with TushareClient(token, max_attempts=1, min_interval=1.25) as client:
            bounded = BudgetedClient(client, cfg, journal, 32)
            output = collect_raw(store, cfg, client=bounded, job_id=JOB, max_requests=32, cancel=lambda: bounded.halted)
        if output.get("manifest_id"):
            store.publish_collection(output["manifest_id"])
        report = {"schema_version": "lqw-pilot-raw-collection-v1", "finished_at": now(), "plan_sha256": PLAN_SHA,
            "workspace": str(WORKSPACE), "strategy_id": strategy["id"], "new_http_attempts": len(list(journal.glob("attempt-*.json"))),
            "attempt_cap": 32, "collection": output, "historical_evidence_verified": False, "human_review_created": False,
            "backtests_executed": 0, "deepseek_calls": 0, "wind_calls": 0}
        new_json(OUTPUT / "collection-result.json", report)
        print(json.dumps({"status": output["status"], "collection_id": output.get("collection_id"), "attempts": report["new_http_attempts"], "strategy_id": strategy["id"]}), flush=True)


if __name__ == "__main__":
    main()
