#!/usr/bin/env python3
"""Freeze an unseen-sample holdout before any supplement work is attempted.

The selection rule is fixed here, before anything is fetched: it only reads the
already accepted r019 dataset and the already accepted 90-case pool files.  The
output records the rule, the search space, the deterministic ranking hash and
the input digests so that a reviewer can reproduce the choice and can verify
that the sample was not picked after seeing a repair result.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys

import numpy as np


SEED = "m3-holdout-v1"
WINDOW = ("2018-05-02", "2018-09-28")
EXCLUDED_CODES = ("300262.SZ", "300329.SZ")
BUCKETS = ("pure_cash", "pure_bonus", "mixed_cash_bonus")
PER_BUCKET = 2
MIN_SESSIONS_BEFORE_EVENT = 40
MIN_SESSIONS_IN_WINDOW = 40


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def rank_key(security_id: str, ex_date: str) -> str:
    return hashlib.sha256(f"{SEED}|{security_id}|{ex_date}".encode()).hexdigest()


def load_pool_codes(pool_dir: Path) -> dict[str, set[str]]:
    result = {}
    for path in sorted(pool_dir.glob("*.json")):
        payload = json.loads(path.read_text())
        result[path.name] = {row["security_id"] for row in payload.get("securities", [])}
    return result


def classify(event: dict) -> str:
    cash = float(event.get("cash_gross_per_share") or 0)
    bonus = float(event.get("bonus_ratio") or 0)
    if cash > 0 and bonus > 0:
        return "mixed_cash_bonus"
    if cash > 0:
        return "pure_cash"
    if bonus > 0:
        return "pure_bonus"
    return "no_terms"


def session_flags(bars_path: Path, meta: dict, event_days: dict[int, str], start: str, end: str):
    """Return per-security session counts, event-day tradability and history depth."""
    calendar = meta["calendar"]
    first, last = calendar.index(start), calendar.index(end)
    wanted = set(event_days)
    with np.load(bars_path) as arrays:
        sid = arrays["sid"]
        date = arrays["date"]
        suspended = arrays["suspended"]
        close = arrays["close"]
        order = np.lexsort((date, sid))
        counts = np.bincount(sid, minlength=len(meta["securities"]))
        starts = np.r_[0, np.cumsum(counts)]
        stats = {}
        for security in wanted:
            rows = order[starts[security]:starts[security + 1]]
            days = date[rows]
            inside = (days >= first) & (days <= last)
            event_day = calendar.index(event_days[security])
            stats[security] = {
                "window_sessions": int(inside.sum()),
                "history_sessions": int((days <= event_day).sum()),
                "suspended_days": sorted(int(day) for day in days[inside & (suspended[rows] > 0)]),
                "event_day": event_day,
                "last_close": float(close[rows[inside][-1]]) if inside.any() else None,
                "first_day": int(days.min()) if len(days) else None,
                "last_day": int(days.max()) if len(days) else None,
            }
        return stats, calendar


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", required=True, type=Path)
    parser.add_argument("--pools", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()

    data = args.data.resolve()
    manifest = json.loads((data / "manifest.json").read_text())
    corporate = json.loads((data / "corporate.json").read_text())
    meta = json.loads((data / "meta.json").read_text())
    pool_codes = load_pool_codes(args.pools)
    pools = set().union(*pool_codes.values())
    securities = {row["security_id"]: row for row in meta["securities"]}
    excluded = {row["security_id"] for row in meta["securities"] if row["code"] in EXCLUDED_CODES}
    issue_owners = {issue["security_id"] for issue in corporate.get("issues", [])}
    start, end = WINDOW

    candidates = []
    for event in corporate.get("distributions", []):
        ex_date = event.get("ex_date")
        if not ex_date or not (start <= ex_date <= end):
            continue
        security_id = event.get("security_id")
        if (security_id in pools or security_id in excluded or security_id in issue_owners
                or security_id not in securities):
            continue
        bucket = classify(event)
        if bucket == "no_terms":
            continue
        candidates.append({"event": event, "bucket": bucket, "security_id": security_id,
                           "rank": rank_key(security_id, ex_date)})
    candidates.sort(key=lambda row: row["rank"])

    wanted = {}
    for row in candidates:
        wanted.setdefault(row["security_id"], row)
    index_of = {row["security_id"]: position for position, row in enumerate(meta["securities"])}
    event_days = {index_of[security_id]: row["event"]["ex_date"] for security_id, row in wanted.items()}
    stats, calendar = session_flags(data / "bars.npz", meta, event_days, start, end)

    eligible, rejected = [], []
    for security_id, row in wanted.items():
        security = securities[security_id]
        stat = stats[index_of[security_id]]
        reasons = []
        if security.get("delist_date") and security["delist_date"] < end:
            reasons.append("delisted_inside_window")
        if stat["history_sessions"] < MIN_SESSIONS_BEFORE_EVENT:
            reasons.append("insufficient_history")
        if stat["window_sessions"] < MIN_SESSIONS_IN_WINDOW:
            reasons.append("insufficient_window_sessions")
        if stat["event_day"] in stat["suspended_days"]:
            reasons.append("suspended_on_ex_date")
        row = {**row, "code": security["code"], "board": security.get("board"),
               "market": security.get("market"), "history_sessions": stat["history_sessions"],
               "window_sessions": stat["window_sessions"]}
        (rejected if reasons else eligible).append({**row, "reasons": reasons})

    chosen, per_bucket = [], {name: 0 for name in BUCKETS}
    for row in eligible:
        if per_bucket[row["bucket"]] >= PER_BUCKET:
            continue
        per_bucket[row["bucket"]] += 1
        event = row["event"]
        chosen.append({
            "security_id": row["security_id"], "code": row["code"], "market": row["market"],
            "board": row["board"], "bucket": row["bucket"], "rank_hash": row["rank"],
            "event_id": event["event_id"], "ex_date": event["ex_date"],
            "record_date": event.get("record_date"), "pay_date": event.get("pay_date"),
            "cash_gross_per_share": event.get("cash_gross_per_share"),
            "bonus_ratio": event.get("bonus_ratio"),
            "implementation_announcement_date": event.get("implementation_announcement_date"),
            "history_sessions": row["history_sessions"], "window_sessions": row["window_sessions"],
        })
        if len(chosen) == PER_BUCKET * len(BUCKETS):
            break

    if len(chosen) < 4:
        raise SystemExit(f"合格未见样本不足：{len(chosen)}，需要至少 4")

    result = {
        "schema": "m3-holdout-freeze-1",
        "seed": SEED,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "frozen_before_supplement": True,
        "statement": ("本清单在任何补证、下载或解析之前冻结；选择只使用 r019 已验收数据与 90 案既有股票池，"
                      "不使用任何未来补证结果，也不使用策略收益。"),
        "window": {"start": start, "end": end},
        "rule": {
            "candidate_pool": "r019 distributions 中 ex_date 落在窗口内的证券",
            "excluded": ["90 案 432 只池内证券", "300262.SZ（M0—M2 认证案例）",
                         "300329.SZ（M2 补全案例）", "有未决 issues 的证券"],
            "ranking": f"sha256('{SEED}|<security_id>|<ex_date>') 升序，每只证券取排名最前的一个事件",
            "eligibility": [f"上市历史至少 {MIN_SESSIONS_BEFORE_EVENT} 个交易日",
                            f"窗口内至少 {MIN_SESSIONS_IN_WINDOW} 个交易日",
                            "除权日不得停牌", "窗口内不得退市"],
            "stratification": f"按 {list(BUCKETS)} 各取至多 {PER_BUCKET} 只，先到先取",
        },
        "inputs": {
            "data": str(data), "manifest_sha256": digest(data / "manifest.json"),
            "corporate_sha256": digest(data / "corporate.json"), "meta_sha256": digest(data / "meta.json"),
            "bars_sha256": digest(data / "bars.npz"), "manifest_files_sha256": manifest.get("files_sha256"),
            "pool_files": {name: sorted(codes) for name, codes in pool_codes.items()},
            "pool_file_sha256": {path.name: digest(path) for path in sorted(args.pools.glob("*.json"))},
        },
        "search_space": {
            "events_in_window": len(candidates),
            "distinct_securities_in_window": len(wanted),
            "eligible_securities": len(eligible), "rejected": len(rejected),
            "per_bucket_chosen": per_bucket,
        },
        "selected": chosen,
        "rejected_sample": [{"security_id": row["security_id"], "code": row["code"],
                             "reasons": row["reasons"]} for row in rejected[:50]],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2))
    print(json.dumps({"selected": chosen, "search_space": result["search_space"]},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
