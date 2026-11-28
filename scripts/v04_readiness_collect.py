"""Reuse audited originals and supplement the same non-resettable programme."""
from __future__ import annotations
import argparse
from datetime import datetime, timezone, date
import hashlib
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lqw import multiyear_provider as provider
from lqw.store import Store
from lqw.security import Keychain

BASE = ROOT / "evidence/v04-readiness"
OUT = BASE / "supplemental-originals"
INDEX = BASE / "independent-original-inventory/reusable-source-index.json"
FIELDS = {
    "daily_basic": "ts_code,trade_date,close,turnover_rate,turnover_rate_f,volume_ratio,pe,pe_ttm,pb,ps,ps_ttm,dv_ratio,dv_ttm,total_share,float_share,free_share,total_mv,circ_mv",
    "dividend": "ts_code,end_date,ann_date,div_proc,stk_div,stk_bo_rate,stk_co_rate,cash_div,cash_div_tax,record_date,ex_date,pay_date,div_listdate,imp_ann_date",
    "namechange": "ts_code,name,start_date,end_date,ann_date,change_reason",
}


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save(path, value):
    provider.atomic(Path(path), provider.canonical(value))


def reconcile():
    path = BASE / "external-attempts-index.json"
    index = json.loads(path.read_text())
    if index["errors"] or index["unmatched_external_http_attempts"] != sum(x["actual_attempt_count"] for x in index["entries"]):
        raise ValueError("external evidence audit did not close")
    for entry in index["entries"]:
        for field, digest_field in (("receipt_path", "receipt_file_sha256"), ("raw_path", "raw_sha256")):
            if sha(ROOT / entry[field]) != entry[digest_field]:
                raise ValueError("external original changed")
        if entry["actual_attempt_count"] != 1 or entry["matched_shared_ledger_attempt_ids"]:
            raise ValueError("ambiguous or already matched external attempt")
    result = {"audit_path": str(path), "audit_sha256": sha(path), "imported": [], "already_counted": [], "completed_interrupted_imports": []}
    with provider.ledger() as (db, ledger_root):
        db.execute("CREATE TABLE IF NOT EXISTS external_attempt_imports(external_key TEXT PRIMARY KEY,attempt_id INTEGER UNIQUE NOT NULL,audit_sha256 TEXT NOT NULL,receipt_sha256 TEXT NOT NULL)")
        for entry in index["entries"]:
            key = entry["external_attempt_key"]
            fields = entry["fields"] if isinstance(entry["fields"], str) else ",".join(entry["fields"])
            call = {"api": entry["api"], "params": entry["params"], "limit": entry["limit"], "fields": fields,
                    "provider": "tushare", "programme_sha256": provider.PROGRAMME}
            request_key = provider.digest(provider.canonical(call))
            started = datetime.fromisoformat(entry["acquired_at"]).timestamp()
            # This records an already-observed HTTP attempt. It never sends
            # another request, refunds usage, or treats historical end time as
            # a newly measured transport start.
            old = db.execute("SELECT attempt_id,audit_sha256,receipt_sha256 FROM external_attempt_imports WHERE external_key=?", (key,)).fetchone()
            if old:
                if old[1] != result["audit_sha256"] or old[2] != entry["receipt_file_sha256"]:
                    raise ValueError("external attempt audit or receipt changed")
                attempt = old[0]
                reserved = db.execute("SELECT provider,endpoint,request_key,started,status,receipt FROM attempts WHERE id=?", (attempt,)).fetchone()
                if reserved is None or tuple(reserved[:4]) != ("tushare", entry["api"], request_key, started):
                    raise ValueError("external attempt reservation changed")
                relative = "receipts/" + str(attempt) + ".json"
                if reserved[5] is not None and reserved[5] != relative:
                    raise ValueError("external attempt receipt reference changed")
                if (ledger_root / relative).exists():
                    retained = provider.validate_receipt(ledger_root, relative)
                    proof = retained.get("external_reconciliation", {})
                    if (retained.get("call") != call or retained.get("attempt") != attempt
                            or retained.get("body_sha256") != entry["raw_sha256"] or proof.get("entry") != entry
                            or proof.get("audit_sha256") != result["audit_sha256"]):
                        raise ValueError("interrupted external receipt proof changed")
                    # Finish may have written the immutable receipt before its
                    # database commit. Reuse it without changing its timestamp.
                    if reserved[5] is None:
                        db.execute("UPDATE attempts SET status=?,receipt=? WHERE id=? AND receipt IS NULL", (retained["status"], relative, attempt))
                        db.commit(); result["completed_interrupted_imports"].append(attempt)
                    else:
                        result["already_counted"].append(attempt)
                    continue
                if reserved[5] is not None:
                    raise ValueError("retained external receipt is missing")
                result["completed_interrupted_imports"].append(attempt)
            else:
                db.execute("BEGIN IMMEDIATE")
                attempt = db.execute("INSERT INTO attempts(provider,endpoint,request_key,started,status,receipt) VALUES(?,?,?,?,?,?)",
                    ("tushare", entry["api"], request_key, started, "external_audited_" + entry["status"], None)).lastrowid
                db.execute("INSERT INTO external_attempt_imports VALUES(?,?,?,?)", (key, attempt, result["audit_sha256"], entry["receipt_file_sha256"]))
                db.commit()
                result["imported"].append(attempt)
            receipt = {"call": call, "attempt": attempt, "status": "external_audited_" + entry["status"],
                "external_reconciliation": {"entry": entry, "audit_path": str(path), "audit_sha256": result["audit_sha256"],
                    "imported_at": provider.now(), "started_field_basis": "preserved_acquisition_time_not_transport_start"}}
            receipt.update(provider.body_ref(db, ledger_root, (ROOT / entry["raw_path"]).read_bytes()))
            provider.finish(db, ledger_root, attempt, receipt, key=request_key, success=False)
        result["attempt_counts"] = {row[0]: row[1] for row in db.execute("SELECT provider,COUNT(*) FROM attempts GROUP BY provider")}
    report = BASE / "external-attempts-ledger-reconciliation.json"
    if report.exists():
        report = BASE / ("external-attempts-ledger-reconciliation-retry-" + provider.digest(provider.canonical(result)) + ".json")
    if not report.exists():
        with report.open("xb") as stream:
            stream.write(provider.canonical(result))
    elif report.read_bytes() != provider.canonical(result):
        raise ValueError("immutable external reconciliation report changed")
    return result


def external_sources():
    audited = json.loads((BASE / "external-attempts-index.json").read_text())
    return [{"id": entry["external_attempt_key"], "api": entry["api"], "params": entry["params"],
        "body_path": str(ROOT / entry["raw_path"]), "body_sha256": entry["raw_sha256"],
        "receipt_path": str(ROOT / entry["receipt_path"]), "receipt_sha256": entry["receipt_file_sha256"],
        "captured_at": entry["acquired_at"], "row_count": entry["row_count"],
        "accepted": entry["status"] in {"accepted", "accepted_empty"}, "at_limit": bool(entry["row_count"] >= entry["limit"]),
        "wire_has_more": False, "selected_for_availability": False,
        "availability_disposition": "supplemental_original_historical_reconstruction_not_signal_visible"}
        for entry in audited["entries"]]


def plan():
    old = json.loads(INDEX.read_text())
    supplement = external_sources()
    all_sources = old + supplement
    days = sorted({row["params"]["trade_date"] for row in old if row["api"] == "daily" and row["accepted"]
                   and "20120101" <= row["params"].get("trade_date", "") <= "20260930"})
    # Run the predetermined 2023 study sooner; every remaining target year
    # stays in this same complete queue and budget.
    days.sort(key=lambda day: (not day.startswith("2023"), day))
    calls = [{"api": "daily_basic", "params": {"trade_date": day}, "limit": 6000} for day in days]
    codes = json.loads((BASE / "independent-original-inventory/missing-event-request-codes.json").read_text())["dividend"]
    existing = {row["params"].get("ts_code") for row in all_sources if row["api"] == "dividend" and row["accepted"]}
    calls.extend({"api": "dividend", "params": {"ts_code": code}, "limit": 2000} for code in codes if code not in existing)
    # The supplier documents start/end here as announcement-date bounds.
    # Null-announcement initial rows remain an explicit coverage issue.
    for year in range(1990, 2027):
        for month in range(1, 13):
            if year == 2026 and month > 9:
                break
            first = date(year, month, 1)
            following = date(year + (month == 12), 1 if month == 12 else month + 1, 1)
            from datetime import timedelta
            calls.append({"api": "namechange", "params": {"start_date": first.strftime("%Y%m%d"),
                          "end_date": (following-timedelta(days=1)).strftime("%Y%m%d")}, "limit": 6000})
    value = {"schema": "v04-readiness-supplement-plan-1", "created_at": provider.now(), "calls": calls,
        "api_counts": {api: sum(c["api"] == api for c in calls) for api in FIELDS}, "fields": FIELDS,
        "scope": "2012-01-01 through 2026-09-30; 2023 processed first without removing other dates",
        "known_limits": ["namechange null-announcement rows require separate identity evidence", "price/adjustment conflicts and calendar gaps require purpose-specific follow-up", "supplements cannot overwrite previously retained versions"],
        "ledger": str(provider.ledger_root() / "budget.sqlite3"), "request_caps_unchanged": True,
        "remaining_budget_reserved_for_followups": 30000-16459-len(calls)}
    save(BASE / "supplement-plan.json", value)
    OUT.mkdir(parents=True, exist_ok=True)
    if not (OUT / "source-index.json").exists():
        save(OUT / "source-index.json", supplement)
    return value


def collect(max_new=None):
    planned = json.loads((BASE / "supplement-plan.json").read_text())
    if planned["fields"] != FIELDS or planned["request_caps_unchanged"] is not True:
        raise ValueError("collection plan changed")
    from lqw.data import API_FIELDS
    fields = {**API_FIELDS, **FIELDS}
    keychain = Keychain(Store(ROOT / "workspaces/v04-delivery-20261023"))
    index_path = OUT / "source-index.json"
    sources = json.loads(index_path.read_text())
    accepted = {(row["api"], json.dumps(row["params"], sort_keys=True)) for row in sources if row["accepted"] and not row["at_limit"] and not row["wire_has_more"]}
    failures, sent, started = [], 0, time.monotonic()
    for number, request in enumerate(planned["calls"]):
        key = (request["api"], json.dumps(request["params"], sort_keys=True))
        if key in accepted:
            continue
        if max_new is not None and sent >= max_new:
            break
        folder = OUT / request["api"]
        try:
            receipt = provider.request_tushare(keychain.get, request, folder, fields=fields)
        except Exception as exc:
            failures.append({"request": request, "error_type": type(exc).__name__, "error": str(exc)})
            save(OUT / "progress.json", {"status": "stopped", "sent": sent, "failures": failures, "at": provider.now()})
            raise
        sent += 1
        result = receipt["result"]
        call_key = provider.digest(provider.canonical(receipt["call"]))
        receipt_path = folder / (call_key + ".json")
        entry = {"id": receipt["id"], "api": request["api"], "params": request["params"],
            "body_path": str(folder / receipt["body_path"]), "body_sha256": receipt["body_sha256"],
            "receipt_path": str(receipt_path), "receipt_sha256": sha(receipt_path),
            "captured_at": receipt["finished_at"], "row_count": len(result.get("rows", [])),
            "accepted": result.get("accepted", False), "at_limit": result.get("at_limit", False),
            "wire_has_more": result.get("wire_has_more", False), "selected_for_availability": False,
            "availability_disposition": "supplemental_original_historical_reconstruction_not_signal_visible"}
        if Path(entry["body_path"]).exists() and sha(entry["body_path"]) != entry["body_sha256"]:
            raise ValueError("new original hash mismatch")
        sources.append(entry)
        save(index_path, sources)
        if entry["accepted"] and not entry["at_limit"] and not entry["wire_has_more"]:
            accepted.add(key)
        else:
            failures.append({"request": request, "status": result.get("status"), "receipt": str(receipt_path)})
        progress = {"status": "running", "planned": len(planned["calls"]), "scanned": number + 1, "sent_this_process": sent,
            "accepted_sources": len(accepted), "failures": failures, "elapsed_seconds": time.monotonic()-started,
            "at": provider.now(), "current_api": request["api"]}
        save(OUT / "progress.json", progress)
        if sent == 1 or sent % 25 == 0:
            print(json.dumps({k:v for k,v in progress.items() if k != "failures"}, ensure_ascii=False), flush=True)
    progress.update(status="checkpoint" if max_new is not None else "queue_finished", failures=failures)
    save(OUT / "progress.json", progress)
    return progress


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["reconcile", "plan", "collect"])
    parser.add_argument("--max-new", type=int)
    args = parser.parse_args()
    result = reconcile() if args.action == "reconcile" else plan() if args.action == "plan" else collect(args.max_new)
    print(json.dumps({k:v for k,v in result.items() if k not in {"calls", "entries"}}, ensure_ascii=False), flush=True)
