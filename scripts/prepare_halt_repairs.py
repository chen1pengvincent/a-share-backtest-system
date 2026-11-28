#!/usr/bin/env python3
"""Reconcile missing-price rows with retained suspension ranges and issuer records.

An interval from the legacy API is accepted only when its resumption date has
a real quote and no quote contradicts the covered suspension. Reviewed issuer
intervals take precedence for known legacy endpoint errors. All other gaps stay
unresolved; a missing quote alone never establishes a halt.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "audit/rebuild")]
import indicators as I
from lqw.data_integrity import sha256


def prepare(base, observations, reviewed, output):
    base, observations, reviewed, output = map(Path, (base, observations, reviewed, output))
    panel = I.load(base)
    sources, cases = {}, {}

    def source(path, url, acquired_at):
        path = Path(path).resolve()
        ref = sha256(path)
        sources[ref] = {"path": str(path), "sha256": ref, "url": url, "acquired_at": acquired_at}
        return ref

    for path in sorted(observations.glob("*.json")):
        receipt = json.loads(path.read_text())
        case, result = receipt.get("case", {}), receipt.get("result", {})
        if case.get("api") not in {"daily", "suspend"}:
            continue
        if not result.get("accepted") or result.get("at_limit") or result["row_count"] >= case["limit"]:
            raise ValueError("停牌核对需要完整成功观察")
        body = observations / "raw" / (result["response_sha256"] + ".json")
        if sha256(body) != result["response_sha256"]:
            raise ValueError("供应商原件摘要不符")
        raw = json.loads(body.read_text())
        rows = [dict(zip(raw["data"]["fields"], row)) for row in raw["data"]["items"]]
        if raw.get("code") != 0 or rows != result["rows"] or len(rows) != result["row_count"]:
            raise ValueError("结构化行不等于原始响应")
        code = case["params"]["ts_code"]
        if any(row["ts_code"] != code for row in rows):
            raise ValueError("证券不匹配")
        refs = [source(body, "https://api.tushare.pro", receipt["retrieved_at"]),
                source(path, "https://api.tushare.pro", receipt["retrieved_at"])]
        key = code, case["api"]
        if key in cases:
            raise ValueError("同一证券接口存在多个观察，先确定版本")
        cases[key] = {"rows": rows, "refs": refs, "params": case["params"]}
    issuer = json.loads(reviewed.read_text())
    for item in issuer:
        item["refs"] = []
        for original in item["sources"]:
            path = (reviewed.parent / original["path"]).resolve()
            if sha256(path) != original["sha256"]:
                raise ValueError("公告原件摘要不符")
            item["refs"].append(source(path, original["url"], original["acquired_at"]))
    changes, unresolved, checked = [], [], []
    for ordinal, security in enumerate(panel.securities):
        code = security["code"]
        if (code, "daily") not in cases:
            continue
        quote_case = cases[code, "daily"]
        quote_days = {r["trade_date"] for r in quote_case["rows"]}
        traded_days = {r["trade_date"] for r in quote_case["rows"]
                       if all(r.get(k) is not None and float(r[k]) > 0 for k in ("open", "high", "low", "close", "vol"))}
        if len(quote_days) != len(quote_case["rows"]):
            raise ValueError("日线观察包含重复日期")
        intervals = []
        for item in issuer:
            if item["code"] == code:
                intervals.append({"start": item["start"].replace("-", ""), "end": item["end_exclusive"].replace("-", ""),
                                  "refs": item["refs"], "basis": "issuer_document_historical_reconstruction"})
        if (code, "suspend") in cases:
            halt_case = cases[code, "suspend"]
            for row in halt_case["rows"]:
                start, end = row.get("suspend_date"), row.get("resume_date")
                if start and end and start < end and end in traded_days:
                    intervals.append({"start": start, "end": end, "refs": halt_case["refs"],
                                      "basis": "provider_halt_interval_with_observed_resumption"})
        valid = []
        for item in intervals:
            if any(item["start"] <= d < item["end"] for d in quote_days):
                checked.append({"code": code, **item, "status": "conflicting_quote_not_used"})
                continue
            valid.append(item)
        indexes = np.flatnonzero((panel.arrays["sid"] == ordinal) & (panel.arrays["suspended"] != 1)
                                & (panel.arrays["close"] <= 0))
        for index in indexes:
            day = panel.calendar[int(panel.arrays["date"][index])]
            compact = day.replace("-", "")
            if not quote_case["params"]["start_date"] <= compact <= quote_case["params"]["end_date"]:
                raise ValueError("缺价日期未被行情观察覆盖")
            matching = [item for item in valid if item["start"] <= compact < item["end"]]
            if not matching or compact in quote_days or any(panel.arrays[n][index] > 0 for n in ("open", "high", "low", "close", "volume")):
                unresolved.append({"security_id": security["security_id"], "code": code, "date": day})
                continue
            chosen = matching[0]  # issuer intervals were inserted before vendor ranges
            for field in ("suspended", "opening_blocked"):
                old = panel.arrays[field][index].item()
                if old == 1:
                    continue
                changes.append({"security_id": security["security_id"], "date": day, "field": field,
                                "before": old, "after": 1, "basis": chosen["basis"],
                                "interval": {k: chosen[k] for k in ("start", "end")},
                                "source_refs": list(dict.fromkeys(chosen["refs"] + quote_case["refs"]))})
    used = {ref for row in changes for ref in row["source_refs"]}
    plan = {"base_manifest_sha256": sha256(base / "manifest.json"),
            "review": "full-day halts: issuer boundary or non-contradicted vendor interval with observed resumption; raw prices unchanged",
            "sources": {ref: sources[ref] for ref in sorted(used)}, "changes": changes,
            "unresolved": unresolved, "rejected_intervals": checked, "preparer_sha256": sha256(__file__)}
    if output.exists():
        raise FileExistsError(output)
    output.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n")
    return {"changes": dict(Counter(c["field"] for c in changes)), "unresolved_stock_days": len(unresolved)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, type=Path)
    parser.add_argument("--observations", required=True, type=Path)
    parser.add_argument("--reviewed", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(prepare(args.base, args.observations, args.reviewed, args.out), ensure_ascii=False))
