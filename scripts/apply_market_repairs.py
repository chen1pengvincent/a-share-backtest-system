#!/usr/bin/env python3
"""Apply source-backed, reviewed market observations to a new frozen panel.

The review plan contains exact before/after values, security IDs, dates and
retained source bytes. This command neither discovers nor guesses corrections.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import shutil
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lqw.data_integrity import sha256, value_hash

FIELDS = {"suspended", "opening_blocked", "adj_factor", "circ_mv", "circ_mv_unit"}


def apply(base, plan_path, output):
    base, plan_path, output = map(Path, (base, plan_path, output))
    if output.exists():
        raise FileExistsError(output)
    plan = json.loads(plan_path.read_text())
    if sha256(base / "manifest.json") != plan["base_manifest_sha256"]:
        raise ValueError("补录计划针对另一数据版本")
    manifest = json.loads((base / "manifest.json").read_text())
    for name, expected in manifest["files_sha256"].items():
        if sha256(base / name) != expected:
            raise ValueError("基础数据校验失败: " + name)
    sources = plan["sources"]
    for ref, source in sources.items():
        path = (plan_path.parent / source["path"]).resolve()
        if sha256(path) != source["sha256"] or not source.get("url") or not source.get("acquired_at"):
            raise ValueError("补证原件或取得记录不完整: " + ref)
    meta = json.loads((base / "meta.json").read_text())
    with np.load(base / "bars.npz") as source:
        arrays = {name: source[name] for name in source.files}
    ordinals = {s["security_id"]: i for i, s in enumerate(meta["securities"])}
    dates = {d: i for i, d in enumerate(meta["calendar"])}
    requested_ids = {ordinals[c["security_id"]] for c in plan["changes"]}
    indexes = {}
    for index in np.flatnonzero(np.isin(arrays["sid"], list(requested_ids))):
        key = int(arrays["sid"][index]), int(arrays["date"][index])
        if key in indexes:
            raise ValueError("证券日重复")
        indexes[key] = int(index)
    changed = set()
    for row in plan["changes"]:
        field = row["field"]
        if field not in FIELDS or not row.get("basis") or not row.get("source_refs") or not set(row["source_refs"]) <= set(sources):
            raise ValueError("补录字段或依据不完整")
        key = ordinals[row["security_id"]], dates[row["date"]]
        index = indexes[key]
        identity = (*key, field)
        if identity in changed:
            raise ValueError("同一字段被修改多次")
        changed.add(identity)
        actual = arrays[field][index].item()
        actual = actual if np.isfinite(actual) else None
        if actual != row["before"]:
            raise ValueError("补录前值不匹配: " + str(identity))
        value = row["after"]
        if value is None or not np.isfinite(value):
            raise ValueError("补录结果必须是已知数值")
        if (field == "suspended" and value not in (0, 1)
                or field == "opening_blocked" and value not in (-1, 0, 1)):
            raise ValueError("停牌补录必须有确定状态")
        if field == "adj_factor" and value <= 0:
            raise ValueError("复权因子必须为正")
        arrays[field][index] = value
        if arrays[field][index].item() != value:
            raise ValueError("存储类型不能精确表示补录值")
    plan_digest = sha256(plan_path)
    report_name = "market-repairs-" + plan_digest[:16] + ".json"
    original_name = "market-repair-originals/" + plan_digest[:16]
    if (base / report_name).exists() or (base / original_name).exists():
        raise ValueError("该补录计划已经存在于基础数据中")
    shutil.copytree(base, output)
    originals = output / original_name
    originals.mkdir(parents=True)
    for source in sources.values():
        path = (plan_path.parent / source["path"]).resolve()
        target = originals / (source["sha256"] + path.suffix)
        if not target.exists():
            shutil.copy2(path, target)
        source["path"] = str(target.relative_to(output))
    np.savez_compressed(output / "bars.npz", **arrays)
    meta["dataset_identity"] += ":reviewed-market:" + value_hash(plan)[:16]
    meta.setdefault("market_supplements", []).append({"report": report_name,
        "fields": dict(Counter(row["field"] for row in plan["changes"])), "review": plan["review"]})
    (output / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n")
    (output / report_name).write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n")
    repair = {"base_manifest_sha256": plan["base_manifest_sha256"],
        "plan_sha256": plan_digest, "script_sha256": sha256(__file__), "report": report_name,
        "changes": len(plan["changes"]), "fields": dict(Counter(c["field"] for c in plan["changes"]))}
    # Retain the older format when continuing an existing snapshot.
    manifest.setdefault("reviewed_market_repairs", [])
    if "reviewed_market_repair" in manifest:
        manifest["reviewed_market_repairs"].append(manifest.pop("reviewed_market_repair"))
    manifest["reviewed_market_repairs"].append(repair)
    for path in [output / "bars.npz", output / "meta.json", output / report_name, *originals.iterdir()]:
        manifest["files_sha256"][str(path.relative_to(output))] = sha256(path)
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    return repair


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, type=Path)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(apply(args.base, args.plan, args.out), ensure_ascii=False))
