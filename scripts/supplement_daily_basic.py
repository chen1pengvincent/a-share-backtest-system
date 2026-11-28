#!/usr/bin/env python3
"""Fill missing market caps from retained Tushare originals into a new snapshot.

No network access, no overwritten observations and no changed security/date
membership. Conflicting existing values are reported and refuse publication.
"""
from __future__ import annotations

import argparse
from collections import Counter
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import shutil
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lqw.data_integrity import sha256


def read_observation(receipt_path):
    receipt_path = Path(receipt_path)
    receipt = json.loads(receipt_path.read_text())
    result = receipt["result"]
    if not result.get("accepted") or result.get("at_limit") or result.get("api") != "daily_basic":
        raise ValueError("需要完整且成功的 daily_basic 观察")
    digest = result["response_sha256"]
    raw_path = receipt_path.parent / (digest + ".json")
    if sha256(raw_path) != digest:
        raise ValueError("供应商原件摘要不符")
    body = json.loads(raw_path.read_text())
    if body.get("code") != 0:
        raise ValueError("供应商原始响应失败")
    fields = body["data"]["fields"]
    rows = [dict(zip(fields, values)) for values in body["data"]["items"]]
    if len(rows) >= min(int(result["request"]["limit"]), 6000):
        raise ValueError("响应达到接口上限，不能按完整观察处理")
    if rows != result["rows"] or len(rows) != result["row_count"]:
        raise ValueError("观察中的结构化行不等于原始响应")
    if not receipt.get("acquired_at") or not any(x.get("body_sha256") == digest for x in receipt.get("bodies", [])):
        raise ValueError("缺少取得时间或请求回执")
    params = result["request"]["params"]
    for row in rows:
        for field in ("ts_code", "trade_date"):
            if params.get(field) and params[field] != row[field]:
                raise ValueError("返回证券或日期超出请求条件")
    return rows, receipt, raw_path


def supplement(base, receipts, output):
    base, output = Path(base), Path(output)
    if output.exists():
        raise FileExistsError(output)
    manifest = json.loads((base / "manifest.json").read_text())
    for name, digest in manifest["files_sha256"].items():
        if sha256(base / name) != digest:
            raise ValueError("基础版本校验失败: " + name)
    meta = json.loads((base / "meta.json").read_text())
    with np.load(base / "bars.npz") as source:
        arrays = {name: source[name] for name in source.files}
    observations, sources = {}, []
    for path in receipts:
        rows, receipt, body = read_observation(path)
        for row in rows:
            key = row["ts_code"], row["trade_date"]
            if key in observations:
                raise ValueError("输入包含重复证券日，必须先解决重复来源: " + str(key))
            observations[key] = (row, receipt["result"]["response_sha256"])
        sources.append((Path(path), body, receipt))
    codes = {}
    for ordinal, security in enumerate(meta["securities"]):
        codes.setdefault(security["code"], []).append(ordinal)
    dates = {day.replace("-", ""): i for i, day in enumerate(meta["calendar"])}
    # Only index dates actually requested, not all fourteen million rows.
    relevant = np.isin(arrays["date"], [dates[d] for _, d in observations if d in dates])
    positions = {}
    for index in np.flatnonzero(relevant):
        key = int(arrays["sid"][index]), int(arrays["date"][index])
        if key in positions:
            raise ValueError("基础版本证券日重复")
        positions[key] = int(index)
    changes, conflicts, coverage = [], [], Counter()
    units = {0: Decimal(10000), 1: Decimal(100000000), 2: Decimal(1)}
    for (code, day), (row, digest) in observations.items():
        ordinals = codes.get(code, [])
        if len(ordinals) != 1 or day not in dates:
            coverage["outside_or_ambiguous_identity"] += 1
            continue
        index = positions.get((ordinals[0], dates[day]))
        if index is None:
            coverage["no_existing_bar"] += 1
            continue
        value = row.get("circ_mv")
        if value is None:
            coverage["provider_null"] += 1
            continue
        value = Decimal(str(value))
        if not value.is_finite() or value < 0:
            raise ValueError("供应商流通市值无效")
        old, unit = arrays["circ_mv"][index], int(arrays["circ_mv_unit"][index])
        if np.isfinite(old):
            if unit not in units or (Decimal(str(old)) * units[unit]).quantize(Decimal("0.01")) != (value * 10000).quantize(Decimal("0.01")):
                conflicts.append({"code": code, "date": day, "old": float(old), "old_unit": unit,
                                  "provider_wan_yuan": str(value), "source_sha256": digest})
            else:
                coverage["existing_equal"] += 1
            continue
        changes.append({"security_id": meta["securities"][ordinals[0]]["security_id"],
                        "code": code, "date": meta["calendar"][dates[day]],
                        "field": "circ_mv", "before": None, "after": str(value),
                        "unit": "wan_yuan", "source_sha256": digest})
        arrays["circ_mv"][index] = float(value)
        arrays["circ_mv_unit"][index] = 0
        coverage["filled_missing"] += 1
    report = {"base_manifest_sha256": sha256(base / "manifest.json"),
              "field_contract": "Tushare daily_basic.circ_mv, 万元; snapshot keeps business date, not a recorded PIT claim",
              "coverage": dict(coverage), "changes": changes, "conflicts": conflicts}
    if conflicts:
        raise ValueError("已有值与供应商冲突，不发布新版本: " + json.dumps(report, ensure_ascii=False))
    shutil.copytree(base, output)
    originals = output / "market-supplement-originals"
    originals.mkdir()
    for receipt_path, body, receipt in sources:
        shutil.copy2(body, originals / body.name)
        shutil.copy2(receipt_path, originals / (sha256(receipt_path) + ".receipt.json"))
    meta["dataset_identity"] = str(meta["dataset_identity"]) + ":market-supplement:" + hashlib.sha256(json.dumps(changes, sort_keys=True).encode()).hexdigest()[:16]
    meta.setdefault("market_supplements", []).append({"report": "market-supplement.json", "source": "Tushare",
                                                     "fields": ["circ_mv", "circ_mv_unit"],
                                                     "price_and_membership_changed": False})
    (output / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n")
    np.savez_compressed(output / "bars.npz", **arrays)
    (output / "market-supplement.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    manifest["market_supplement"] = {"base_dataset": str(base.resolve()),
                                     "base_manifest_sha256": report["base_manifest_sha256"],
                                     "script_sha256": sha256(__file__), "coverage": report["coverage"]}
    for path in [output / "bars.npz", output / "meta.json", output / "market-supplement.json", *originals.iterdir()]:
        manifest["files_sha256"][str(path.relative_to(output))] = sha256(path)
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, action="append", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    report = supplement(args.base, args.receipt, args.out)
    print(json.dumps({"output": str(args.out), "coverage": report["coverage"], "conflicts": len(report["conflicts"])}, ensure_ascii=False))


if __name__ == "__main__":
    main()
