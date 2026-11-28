#!/usr/bin/env python3
"""Build a new research dataset from exact, announcement-backed completions.

Price/volume/factor arrays and their admission flags are copied byte-for-byte.
The original provider dataset is never edited.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from lqw.v04_corporate import complete_normalized_dividends  # noqa: E402
from lqw.v04_corporate_evidence import issue_dates  # noqa: E402


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def build(source_data, completion_path, output):
    source_data, completion_path, output = map(Path, (source_data, completion_path, output))
    if output.exists():
        raise ValueError(f"输出路径已存在，请指定新目录：{output}")
    definition = json.loads(completion_path.read_text())
    if definition.get("schema") != "lqw-dividend-completions-1":
        raise ValueError("补全清单版本不符")
    for filename, item in definition["reviewed_docs"].items():
        local = completion_path.parent / "corporate-announcements" / filename
        if sha(local) != item["sha256"]:
            raise ValueError(f"公告原件摘要不符：{local}")
    parsed = complete_normalized_dividends(
        {"actions": [], "issues": definition["issues"], "no_distributions": []}, definition["completions"])
    if parsed["issues"]:
        raise ValueError("补全清单仍有未解决条目")
    corporate = json.loads((source_data / "corporate.json").read_text())
    metadata = json.loads((source_data / "meta.json").read_text())
    old_manifest = json.loads((source_data / "manifest.json").read_text())
    source_hashes = {name: sha(source_data / name) for name in
                     ("bars.npz", "day_index.npz", "corporate.json", "meta.json", "manifest.json")}
    matching_indices = set()
    for issue in definition["issues"]:
        indices = [index for index, candidate in enumerate(corporate["issues"])
                   if candidate == {key: issue.get(key) for key in candidate}]
        if len(indices) != 1:
            raise ValueError(f"原数据问题记录须唯一匹配：{issue['security_id']} {issue['dates']}，实际{len(indices)}项")
        matching_indices.add(indices[0])
    existing = {event["event_id"] for event in corporate["distributions"]}
    if any(action["event_id"] in existing for action in parsed["actions"]):
        raise ValueError("待补事件已在源数据中，不能再次添加")
    corporate["issues"] = [issue for index, issue in enumerate(corporate["issues"]) if index not in matching_indices]
    for action in parsed["actions"]:
        action["source"] = "tushare_with_verified_issuer_completion"
        original = next(issue for issue in definition["issues"] if issue["security_id"] == action["security_id"]
                        and issue_dates(issue)["ex_date"] == action["ex_date"])
        action["implementation_announcement_date"] = issue_dates(original)["imp_ann_date"]
        corporate["distributions"].append(action)
    corporate["completed_issues"] = deepcopy(parsed["completed_issues"])
    completion_hash = sha(completion_path)
    parent_identity = metadata["dataset_identity"]
    metadata["dataset_identity"] += "-corporate-completed-" + completion_hash[:16]
    metadata["generated_at"] = datetime.now(timezone.utc).isoformat()
    metadata["corporate_completion"] = {
        "source_dataset_identity": parent_identity, "definition_sha256": completion_hash,
        "resolved_events": [{key: action[key] for key in
                             ("security_id", "event_id", "revision_id", "record_date", "ex_date",
                              "share_available_date", "bonus_ratio", "cash_gross_per_share", "source_refs")}
                            for action in parsed["actions"]],
        "admission_flags": "preserved; corporate units and frozen orders must be reconciled before allowing ex-date execution"}
    output.mkdir(parents=True)
    for name in ("bars.npz", "day_index.npz"):
        shutil.copy2(source_data / name, output / name)
    for name, value in (("corporate.json", corporate), ("meta.json", metadata)):
        (output / name).write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":")))
    shutil.copy2(completion_path, output / "corporate-completions.json")
    manifest = {**old_manifest, "distributions": len(corporate["distributions"]), "issues": len(corporate["issues"]),
                "completed_issues": len(parsed["completed_issues"]), "source_data": str(source_data.resolve()),
                "source_file_sha256": source_hashes, "completion_definition_sha256": completion_hash,
                "files_sha256": {name: sha(output / name) for name in
                                 ("bars.npz", "day_index.npz", "corporate.json", "meta.json", "corporate-completions.json")}}
    for name, original_hash in source_hashes.items():
        if sha(source_data / name) != original_hash:
            raise ValueError(f"构建期间源文件发生变化：{name}")
    for name in ("bars.npz", "day_index.npz"):
        assert manifest["files_sha256"][name] == source_hashes[name]
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    return {"output": str(output.resolve()), "added_distributions": len(parsed["actions"]),
            "remaining_issues": len(corporate["issues"]), "dataset_identity": metadata["dataset_identity"],
            "raw_arrays_unchanged": True, "source_unchanged": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-data", required=True, type=Path)
    parser.add_argument("--completions", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(build(args.source_data, args.completions, args.output), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
