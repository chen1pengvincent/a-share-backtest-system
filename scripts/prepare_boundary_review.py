"""Prepare reviewable real-boundary observations from existing local bytes only.

This is deliberately not an importable evidence pack and grants no trust.
It does not open a workspace, access credentials, or make a network request.
"""
from pathlib import Path
import hashlib
import json


ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "evidence/round2/boundary-review"
CASES = {
    "sh-haitong-merger": {"codes": ["600837.SH", "601211.SH"],
        "source_ids": ["sse-haitong-delisting", "sse-merger-later-summary",
            "sse-merger-january-summary-network-enabled",
            "hkex-merger-march-implementation-network-enabled",
            "hkex-merger-march-listing-network-enabled"],
        "missing": ["完整事件覆盖和逐阶段公开时点证明", "账户实际零碎股分配或可验证的等价依据",
                    "完整身份、状态、日历与当时可知行情证据", "逐项人工来源审查"]},
    "sz-zuojiang-delisting": {"codes": ["300799.SZ"],
        "source_ids": ["szse-zuojiang-entry-notice", "szse-zuojiang-delisting"],
        "missing": ["7月5日缺行情的实际状态依据，不能猜为停牌", "首日无限价事实的公开时点证明",
                    "完整事件覆盖、退市后账户处理和历史状态依据", "逐项人工来源审查"]},
    "bj-zhisheng-code-switch": {"codes": ["832171.BJ", "920171.BJ"],
        "source_ids": ["bse-code-mapping"],
        "missing": ["2025-10-09切换生效通知的可校验原件", "供应商回填数据键与当日交易代码的分别核对",
                    "完整身份、公司行为、状态、日历与公开版本证据", "逐项人工来源审查"]},
}
ADDITIONAL_FACTS = {
    "sz-zuojiang-delisting": [
        {"fact": "进入退市整理期首日", "value": "2024-07-08",
         "source_id": "szse-zuojiang-entry-notice", "pdf_page": 1},
        {"fact": "整理期价格限制安排", "value": "首日无价格涨跌幅限制，其后涨跌幅限制为20%",
         "source_id": "szse-zuojiang-entry-notice", "pdf_pages": [1, 2]},
    ],
    "bj-zhisheng-code-switch": [
        {"fact": "志晟信息代码关系", "value": {"old_code": "832171", "new_code": "920171"},
         "source_id": "bse-code-mapping", "html_table_row_number": "178",
         "limitation": "表内2021/11/15标为上市日期，不能解释为换码生效日；当前页面也不是历史版本证明。"},
    ],
}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def sha_bytes(value):
    return hashlib.sha256(value).hexdigest()


def read_json(relative):
    return json.loads((ROOT / relative).read_text())


def checked_file(relative, expected_sha, expected_size=None):
    path = ROOT / relative
    if path.is_symlink() or path.resolve().is_relative_to(ROOT.resolve()) is not True:
        raise ValueError("Source path is outside the project or a symlink")
    raw = path.read_bytes()
    if sha_bytes(raw) != expected_sha or (expected_size is not None and len(raw) != expected_size):
        raise ValueError("Source bytes changed: " + relative)
    return raw


def main():
    receipt_index = read_json("evidence/round2/real-boundary-receipts/index.json")
    source_index = read_json("evidence/round2/boundary-public-sources/index.json")
    supplement = read_json("evidence/round2/public-boundary-supplement.json")
    sources = {}
    for source in source_index["sources"]:
        if source.get("status") == "downloaded_unreviewed":
            checked_file(source["local_path"], source["sha256"], source["bytes"])
            if source["id"] in sources:
                raise ValueError("Duplicate source identity")
            sources[source["id"]] = source
    if len(sources) != 8 or len(receipt_index["files"]) != 17:
        raise ValueError("Unexpected frozen review input inventory")
    receipts, case_rows, shared = [], {name: [] for name in CASES}, []
    total = 0
    for entry in receipt_index["files"]:
        raw = checked_file(entry["delivery_path"], entry["sha256"], entry["bytes"])
        receipt = json.loads(raw)
        result = receipt["result"]
        rows = result["rows"]
        if len(rows) != result["row_count"] or result["accepted"] is not True:
            raise ValueError("Receipt is not a complete accepted observation")
        if entry["api"] != receipt["request"]["api"] or entry["api"] != result["api"]:
            raise ValueError("Receipt API identity mismatch")
        request = {"request_id": entry["request_id"], "receipt_path": entry["delivery_path"],
                   "receipt_sha256": entry["sha256"], "request": receipt["request"],
                   "captured_at": receipt["captured_at"], "row_count": len(rows),
                   "empty_response_is_not_absence_proof": not bool(rows)}
        receipts.append(request)
        for index, row in enumerate(rows):
            item = {"request_id": entry["request_id"], "api": entry["api"], "row_index": index,
                    "raw_row_sha256": sha_bytes(canonical(row).encode()), "raw_row": row}
            if entry["api"] == "trade_cal":
                shared.append(item)
            else:
                matches = [name for name, case in CASES.items() if row.get("ts_code") in case["codes"]]
                if len(matches) != 1:
                    raise ValueError("Unassigned or ambiguous raw row; never silently omitted")
                case_rows[matches[0]].append(item)
            total += 1
    if total != 532:
        raise ValueError("Raw row coverage changed")
    documents = {}
    for name, case in CASES.items():
        facts = [fact for fact in supplement["fact_candidates"] if fact["source_id"] in case["source_ids"]]
        facts += ADDITIONAL_FACTS.get(name, [])
        related_requests = [r for r in receipts if r["request"]["params"].get("ts_code") in case["codes"]]
        documents[name + ".json"] = {"schema": "lqw-boundary-review-draft-v1", "case": name,
            "status": "incomplete_unreviewed", "importable_evidence_pack": False,
            "codes_are_vendor_identifiers_not_certified_historical_universe": case["codes"],
            "raw_observations": case_rows[name], "requests_including_empty": related_requests,
            "source_originals": [sources[source_id] for source_id in case["source_ids"]],
            "official_fact_candidates": facts, "unresolved_requirements": case["missing"],
            "shared_calendar_file": "shared-calendars.json", "known_at": None,
            "human_reviewed": False, "snapshot_created": False}
    documents["shared-calendars.json"] = {"schema": "lqw-boundary-review-draft-v1",
        "status": "supplier_observations_not_official_calendar_certification",
        "raw_observations": shared, "requests": [r for r in receipts if r["request"]["api"] == "trade_cal"],
        "human_reviewed": False, "known_at": None}
    # Verify all inputs before creating output. Only this script's named products
    # may be replaced; original receipts, workspaces and source files are untouched.
    OUT.mkdir(exist_ok=True)
    inventory = {}
    for name, document in documents.items():
        raw = (json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()
        (OUT / name).write_bytes(raw)
        inventory[name] = {"sha256": sha_bytes(raw), "bytes": len(raw)}
    report = {"schema": "lqw-boundary-review-index-v1", "status": "prepared_incomplete_unreviewed",
        "source_receipts": 17, "raw_rows": total, "assigned_case_rows": {name: len(rows) for name, rows in case_rows.items()},
        "shared_calendar_rows": len(shared), "saved_original_sources": len(sources), "files": inventory,
        "network_requests": 0, "keychain_accesses": 0, "workspace_writes": 0,
        "human_reviews_created": 0, "verified_snapshots_created": 0,
        "warning": "This review draft is not an evidence pack. Missing history, publication and account facts remain blockers."}
    (OUT / "index.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
