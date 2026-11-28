"""Collect complete dated A-share research fields with retained vendor bodies.

Daily requests cover every exchange date, not just today's listed securities.
Financial quarter requests retain all returned report versions. Capped quarters
are continued using explicit offsets, never treated as complete pages.
This command collects evidence only; it does not change a published dataset.
"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import gzip
import hashlib
import json
from pathlib import Path
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lqw.data import API_FIELDS, TushareClient, canonical
from lqw.security import Keychain
from audit_tushare_contracts import CredentialReference


def identity(request):
    return hashlib.sha256(canonical(request)).hexdigest()


def make_plan(meta, contracts, families):
    requests = []
    def add(api, params, limit):
        requests.append(dict(api=api, params=params, limit=limit, fields=contracts[api]))
    for family in families:
        if family in {"daily", "daily_basic"}:
            for day in meta["calendar"]:
                add(family, {"trade_date": day.replace("-", "")}, 6000)
        elif family == "dividend":
            for code in sorted({s["code"] for s in meta["securities"]}):
                add(family, {"ts_code": code}, 2000)
        elif family.endswith("_vip"):
            # Include four quarters before the first price date for as-of seeds.
            for year in range(int(meta["calendar"][0][:4]) - 1, int(meta["calendar"][-1][:4]) + 1):
                for suffix in ("0331", "0630", "0930", "1231"):
                    period = str(year) + suffix
                    if period <= meta["calendar"][-1].replace("-", ""):
                        add(family, {"period": period}, 2000)
        else:
            raise ValueError("No complete partition plan for " + family)
    return requests


class Collector:
    def __init__(self, token, contracts, output, *, retry_failed=False, interval=0.25):
        self.token, self.contracts, self.output = token, contracts, Path(output)
        self.retry_failed = retry_failed
        self.interval = interval
        self.local = threading.local()
        self.rate_lock = threading.Lock()
        self.next_start = 0.0
        self.stop = threading.Event()
        for name in ("raw", "receipts"):
            (self.output / name).mkdir(parents=True, exist_ok=True)

    def sink(self, raw, metadata):
        digest = hashlib.sha256(raw).hexdigest()
        path = self.output / "raw" / (digest + ".json.gz")
        if not path.exists():
            # Each body has a content-derived name; identical concurrent writes
            # are byte-identical because the gzip timestamp is fixed.
            path.write_bytes(gzip.compress(raw, mtime=0))
        self.local.bodies.append({"sha256": digest, "file": str(path.relative_to(self.output)), **metadata})

    def observe(self, request):
        target = self.output / "receipts" / (identity(request) + ".json")
        if target.exists():
            prior = json.loads(target.read_text())
            if prior["request"] != request:
                raise ValueError("Receipt request identity differs")
            if prior["result"].get("accepted") or not self.retry_failed:
                return prior
        if self.stop.is_set():
            raise RuntimeError("Collection stopped after authentication/rate failure")
        if not hasattr(self.local, "client"):
            self.local.client = TushareClient(self.token, field_contract=self.contracts,
                                             raw_sink=self.sink, min_interval=0, max_attempts=2)
        with self.rate_lock:
            pause = self.next_start - time.monotonic()
            if pause > 0:
                time.sleep(pause)
            self.next_start = time.monotonic() + self.interval
        self.local.bodies = []
        started = time.monotonic()
        result = self.local.client.request(request["api"], request["params"], limit=request["limit"],
                                           offset=request.get("offset"))
        rows = result.pop("rows")
        result["rows_sha256"] = hashlib.sha256(canonical(rows)).hexdigest()
        # A provider ignoring a partition condition must never silently remove
        # or duplicate securities in the assembled research dataset.
        for row in rows:
            for name, value in request["params"].items():
                key = "end_date" if name == "period" else name
                # A period is an equality filter; start/end_date are range
                # bounds and do not mean every returned row ends on that date.
                if name in {"trade_date", "ts_code", "period", "report_type", "comp_type"} and str(row.get(key)) != str(value):
                    result.update(accepted=False, status="partition_condition_mismatch")
        receipt = {"request": request, "retrieved_at": datetime.now(timezone.utc).isoformat(),
                   "seconds": round(time.monotonic() - started, 4), "result": result,
                   "bodies": self.local.bodies}
        target.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
        if result["status"] in {"credential_invalid", "rate_limited"}:
            self.stop.set()
        return receipt

    def collect(self, request):
        receipt = self.observe(request)
        result = receipt["result"]
        if result.get("accepted") and result.get("at_limit"):
            pages = [identity(request)]
            seen = {result["rows_sha256"]}
            offset = result["row_count"]
            # A complete collection requires an accepted terminal page. The
            # repeated-page check detects endpoints silently ignoring offsets.
            for _ in range(1000):
                page = {**request, "offset": offset}
                receipt = self.observe(page)
                result = receipt["result"]
                pages.append(identity(page))
                if not result.get("accepted"):
                    break
                if result["row_count"] and result["rows_sha256"] in seen:
                    return {"request_id": identity(request), "complete": False,
                            "status": "repeated_page", "pages": pages}
                seen.add(result["rows_sha256"])
                offset += result["row_count"]
                if not result.get("at_limit"):
                    return {"request_id": identity(request), "complete": True,
                            "status": "paginated", "pages": pages, "rows": offset}
                if result["row_count"] == 0:
                    break
            return {"request_id": identity(request), "complete": False, "status": "pagination_incomplete",
                    "pages": pages}
        return {"request_id": identity(request), "complete": bool(result.get("accepted") and not result.get("at_limit")),
                "status": result["status"], "rows": result["row_count"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, type=Path)
    parser.add_argument("--workspace", required=True, type=Path)
    parser.add_argument("--schemas", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--families", nargs="+", default=["daily_basic", "daily", "balancesheet_vip", "income_vip", "cashflow_vip", "fina_indicator_vip", "dividend"])
    parser.add_argument("--workers", type=int, default=4, choices=range(1, 5))
    parser.add_argument("--retry-failed", action="store_true")
    parser.add_argument("--sample", type=int, default=0)
    parser.add_argument("--report-types", nargs="*", choices=[str(i) for i in range(1, 13)])
    parser.add_argument("--interval", type=float, default=0.25)
    args = parser.parse_args()
    contracts = dict(API_FIELDS)
    for path in args.schemas.glob("*.schema.json"):
        api = path.name.split(".")[0]
        contracts[api] = ",".join(json.loads(path.read_text())["fields"])
        if api in {"income", "balancesheet", "cashflow", "fina_indicator"}:
            contracts[api + "_vip"] = contracts[api]
    meta = json.loads((args.base / "meta.json").read_text())
    requests = make_plan(meta, contracts, args.families)
    if not 0.25 <= args.interval <= 5:
        raise ValueError("Request interval must be between 0.25 and 5 seconds")
    if args.report_types:
        if set(args.families) - {"income_vip", "balancesheet_vip", "cashflow_vip"}:
            raise ValueError("Report types apply only to the three financial statements")
        requests = [{**row, "params": {**row["params"], "report_type": kind}}
                    for row in requests for kind in args.report_types]
    if args.sample:
        # One early and one late request in each family, so broad schemas are
        # tested before the multi-year acquisition starts.
        requests = [row for family in args.families for row in
                    ([r for r in requests if r["api"] == family][:args.sample] +
                     [r for r in requests if r["api"] == family][-args.sample:])]
    args.out.mkdir(parents=True, exist_ok=True)
    plan_path = args.out / "plan.json"
    if plan_path.exists() and json.loads(plan_path.read_text()) != requests:
        raise ValueError("Use another output folder for a changed collection plan")
    plan_path.write_text(json.dumps(requests, ensure_ascii=False, indent=2) + "\n")
    collector = Collector(Keychain(CredentialReference(args.workspace)).get(), contracts, args.out,
                          retry_failed=args.retry_failed, interval=args.interval)
    results = []
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(collector.collect, request): request for request in requests}
        for future in as_completed(futures):
            request = futures[future]
            try:
                result = future.result()
            except Exception as error:
                # Do not serialize network exception text or credential material.
                result = {"request_id": identity(request), "complete": False, "status": type(error).__name__}
            results.append(result)
            with (args.out / "progress.jsonl").open("a") as out:
                out.write(json.dumps(result, ensure_ascii=False) + "\n")
            if len(results) % 20 == 0 or not result["complete"] or len(results) == len(requests):
                progress = {"completed": len(results), "total": len(requests),
                            "incomplete": sum(not row["complete"] for row in results),
                            "seconds": round(time.monotonic() - started), "last_api": request["api"],
                            "last_status": result["status"]}
                (args.out / "status.json").write_text(json.dumps(progress))
                print(json.dumps(progress), flush=True)
    summary = {"requests": len(requests), "complete": sum(row["complete"] for row in results),
               "seconds": round(time.monotonic() - started), "results": results,
               "statuses": dict(Counter(row["status"] for row in results))}
    (args.out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    return 0 if summary["complete"] == summary["requests"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
