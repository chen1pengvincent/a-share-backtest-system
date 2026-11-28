#!/usr/bin/env python3
"""Prepare exact, source-backed fills for gaps in a frozen adjustment series.

The fresh observation must agree exactly at both adjacent frozen anchors. A
changed scale or revised value at either boundary is reported, never spliced.
The resulting plan is applied by apply_market_repairs to a new snapshot.
"""
import argparse
from collections import Counter
from decimal import Decimal
import json
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "audit/rebuild")]
import indicators as I
from lqw.data_integrity import sha256


def prepare(base, observations, output):
    base, observations, output = map(Path, (base, observations, output))
    if output.exists():
        raise FileExistsError(output)
    panel = I.load(base)
    by_code = {}
    for ordinal, security in enumerate(panel.securities):
        by_code.setdefault(security["code"], []).append(ordinal)
    sources, changes, unresolved, assessments = {}, [], [], []
    seen = set()
    for path in sorted(observations.glob("*.json")):
        receipt = json.loads(path.read_text())
        case, result = receipt.get("case", {}), receipt.get("result", {})
        if case.get("api") != "adj_factor":
            continue
        code = case["params"]["ts_code"]
        if code in seen or len(by_code.get(code, [])) != 1:
            raise ValueError("同一证券的观察或身份不唯一")
        seen.add(code)
        digest = result["response_sha256"]
        body_path = observations / "raw" / (digest + ".json")
        if sha256(body_path) != digest:
            raise ValueError("复权原件摘要不符")
        body = json.loads(body_path.read_text())
        fields, items = body["data"]["fields"], body["data"]["items"]
        if len(fields) != len(set(fields)) or any(len(row) != len(fields) for row in items):
            raise ValueError("复权响应字段不完整")
        rows = [dict(zip(fields, row)) for row in items]
        if (body["code"] != 0 or body["data"].get("has_more") is not False
                or not result.get("accepted") or result.get("at_limit")
                or rows != result["rows"] or len(rows) != result["row_count"]
                or len(rows) >= min(case["limit"], 6000)):
            raise ValueError("复权原件与完整回执不符")
        fresh = {}
        for row in rows:
            day = row["trade_date"]
            if (row["ts_code"] != code or day in fresh
                    or not case["params"]["start_date"] <= day <= case["params"]["end_date"]):
                raise ValueError("复权证券日重复或超出请求")
            value = Decimal(str(row["adj_factor"]))
            if not value.is_finite() or value <= 0:
                raise ValueError("复权原始值无效")
            fresh[day] = value
        refs = []
        for original in (body_path, path):
            ref = sha256(original)
            sources[ref] = {"path": str(original.resolve()), "sha256": ref,
                "url": "https://api.tushare.pro", "acquired_at": receipt["retrieved_at"]}
            refs.append(ref)
        ordinal = by_code[code][0]
        security = panel.securities[ordinal]
        ids = np.flatnonzero(panel.arrays["sid"] == ordinal)
        ids = ids[np.argsort(panel.arrays["date"][ids])]
        days = [panel.calendar[int(panel.arrays["date"][i])] for i in ids]
        values = panel.arrays["adj_factor"][ids]
        gaps = []
        for pos in np.flatnonzero(~np.isfinite(values)):
            if gaps and gaps[-1][-1] + 1 == pos:
                gaps[-1].append(int(pos))
            else:
                gaps.append([int(pos)])
        conflicts = sum(np.isfinite(old) and day.replace("-", "") in fresh
                        and Decimal(str(old)) != fresh[day.replace("-", "")]
                        for day, old in zip(days, values))
        assessments.append({"security_id": security["security_id"], "code": code,
            "existing_values_different_in_observation": int(conflicts), "existing_values_changed": 0})
        for gap in gaps:
            positions = [gap[0] - 1, *gap, gap[-1] + 1]
            reason = None
            if positions[0] < 0 or positions[-1] >= len(ids):
                reason = "missing_two_frozen_anchors"
            elif any(days[i].replace("-", "") not in fresh for i in positions):
                reason = "observation_does_not_cover_gap_and_anchors"
            elif any(not np.isfinite(values[i]) or values[i] <= 0
                     or Decimal(str(values[i])) != fresh[days[i].replace("-", "")]
                     for i in (positions[0], positions[-1])):
                reason = "fresh_series_disagrees_with_frozen_anchors"
            if reason:
                unresolved.append({"security_id": security["security_id"], "code": code,
                    "start": days[gap[0]], "end": days[gap[-1]], "count": len(gap), "reason": reason})
                continue
            anchors = [{"date": days[i], "value": str(fresh[days[i].replace("-", "")])}
                       for i in (positions[0], positions[-1])]
            for pos in gap:
                value = fresh[days[pos].replace("-", "")]
                if Decimal(str(float(value))) != value:
                    raise ValueError("存储不能保留供应商原始精度")
                changes.append({"security_id": security["security_id"], "date": days[pos],
                    "field": "adj_factor", "before": None, "after": float(value), "source_refs": refs,
                    "basis": "exact_fresh_original_value_with_matching_frozen_anchors_on_both_sides",
                    "anchors": anchors})
    used = {ref for change in changes for ref in change["source_refs"]}
    plan = {"base_manifest_sha256": sha256(base / "manifest.json"),
        "review": "fill observed gaps only when both adjacent frozen anchors agree; retain all other version differences",
        "sources": {ref: sources[ref] for ref in sorted(used)}, "changes": changes,
        "unresolved": unresolved, "observations": assessments, "preparer_sha256": sha256(__file__)}
    output.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n")
    return {"changes": len(changes), "unresolved_rows": sum(row["count"] for row in unresolved),
        "reasons": dict(Counter(row["reason"] for row in unresolved))}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("base", "observations", "out"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(prepare(args.base, args.observations, args.out), ensure_ascii=False))
