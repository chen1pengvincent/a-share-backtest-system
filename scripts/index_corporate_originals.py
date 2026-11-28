#!/usr/bin/env python3
"""Bind retained Tushare dividend rows to exact events in a new data snapshot.

This indexes observations, not historical publication certificates. It never
changes economic terms or infers a public timestamp from a download timestamp.
"""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
from datetime import date
from decimal import Decimal
import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lqw.data_integrity import EvidenceRecord, sha256, value_hash

DATE_FIELDS = {"record_date": "record_date", "ex_date": "ex_date", "pay_date": "pay_date",
               "share_available_date": "div_listdate", "implementation_announcement_date": "imp_ann_date"}
NUMBER_FIELDS = {"cash_gross_per_share": "cash_div_tax", "bonus_ratio": "stk_div"}


def iso(value):
    if value in (None, ""):
        return None
    value = str(value)
    return date.fromisoformat(value[:4] + "-" + value[4:6] + "-" + value[6:] if len(value) == 8 else value).isoformat()


def build(base, ledger, output, *, originals_roots=()):
    base, ledger, output = map(lambda p: Path(p).resolve(), (base, ledger, output))
    if output.exists():
        raise FileExistsError(output)
    manifest = json.loads((base / "manifest.json").read_text())
    for name, digest in manifest["files_sha256"].items():
        if sha256(base / name) != digest:
            raise ValueError("基础数据校验失败: " + name)
    corporate = json.loads((base / "corporate.json").read_text())
    before = deepcopy(corporate)
    meta = json.loads((base / "meta.json").read_text())
    securities = {s["security_id"]: s for s in meta["securities"]}
    index = json.loads((base / manifest["evidence_index"]).read_text())
    indexed = {r["evidence_id"]: r for r in index["records"]}
    bodies, receipts, copy_sources, records, issues = {}, {}, {}, {}, []
    counts = Counter()

    def locate(original_path, fallback):
        for path in (Path(original_path), fallback):
            if path.is_file():
                return path
        # Relocated archives use content hashes as names. Search only supplied
        # roots; every selected body/receipt is still validated below.
        name = Path(original_path).name
        if len(Path(name).stem) == 64:
            for root in originals_roots:
                for path in Path(root).rglob(name):
                    if path.is_file() and sha256(path) == Path(name).stem:
                        return path
        raise FileNotFoundError(original_path)

    def original(ref):
        digest = ref["body_sha256"]
        if digest not in bodies:
            path = locate(ref["body_path"], ledger / "bodies" / (digest + ".bin"))
            if sha256(path) != digest:
                raise ValueError("公司行动原件摘要不符: " + digest)
            payload = json.loads(path.read_text())
            data = payload["data"]
            if payload.get("code") != 0 or data.get("has_more") is not False:
                raise ValueError("公司行动原件不是完整成功响应: " + digest)
            fields, items = data["fields"], data["items"]
            if len(fields) != len(set(fields)) or any(len(row) != len(fields) for row in items):
                raise ValueError("公司行动原始字段不完整")
            bodies[digest] = [dict(zip(fields, row)) for row in items]
            copy_sources[digest + ".json"] = path
        receipt_path = locate(ref["receipt_path"], ledger / "receipts" / Path(ref["receipt_path"]).name)
        receipt_key = str(receipt_path)
        if receipt_key not in receipts:
            receipt = json.loads(receipt_path.read_text())
            if "call" not in receipt and receipt.get("api") == "dividend":
                # Older validated acquisition receipts keep the same contract
                # flat and reference the original bytes instead of copying rows.
                receipt = {"body_sha256": receipt["raw_sha256"], "finished_at": receipt["acquired_at"],
                    "call": {"api": receipt["api"], "limit": receipt["limit"]},
                    "result": {"accepted": receipt["accepted"], "at_limit": receipt["at_limit"],
                        "response_sha256": receipt["raw_sha256"], "row_count": receipt["row_count"],
                        "rows": bodies[digest]}}
            result, call = receipt["result"], receipt["call"]
            if (receipt["body_sha256"] != digest or call["api"] != "dividend"
                    or not result.get("accepted") or result.get("at_limit")
                    or result["response_sha256"] != digest or result["rows"] != bodies[digest]
                    or result["row_count"] != len(bodies[digest]) or len(bodies[digest]) >= call["limit"]):
                raise ValueError("公司行动回执与原件不匹配")
            receipts[receipt_key] = receipt
            copy_sources[sha256(receipt_path) + ".receipt.json"] = receipt_path
        receipt = receipts[receipt_key]
        if receipt["body_sha256"] != digest:
            raise ValueError("重复回执指向不同原件")
        return bodies[digest][ref["row_index"]], receipt

    for event in corporate["distributions"]:
        counts["events"] += 1
        security = securities[event["security_id"]]
        codes = {security["code"]} | {a["code"] for a in security.get("provider_addresses", [])}
        replacements = {}
        for ref in event.get("original_rows", []):
            row, receipt = original(ref)
            if (row.get("ts_code") not in codes or row.get("div_proc") != "实施"
                    or iso(row.get("record_date")) != event.get("record_date")
                    or iso(row.get("ex_date")) != event.get("ex_date")):
                issues.append({"event_id": event["event_id"], "kind": "original_row_identity_mismatch", "original": ref})
                continue
            claims = {}
            for target, field in DATE_FIELDS.items():
                value = iso(row.get(field))
                if value is not None and value == event.get(target):
                    claims[target] = value
                elif value is not None and event.get(target) is not None:
                    issues.append({"event_id": event["event_id"], "kind": "field_difference_retained",
                                   "field": target, "observed": value, "event": event[target], "original": ref})
            for target, field in NUMBER_FIELDS.items():
                value, actual = row.get(field), event.get(target)
                if value is not None and actual is not None and Decimal(str(value)) == Decimal(str(actual)):
                    claims[target] = str(value)
                elif value is not None and actual is not None:
                    issues.append({"event_id": event["event_id"], "kind": "field_difference_retained",
                                   "field": target, "observed": str(value), "event": actual, "original": ref})
            if event.get("kind") == "distribution" and Decimal(str(event.get("retained_ratio"))) == 1:
                claims["retained_ratio"] = "1"
            digest = ref["body_sha256"]
            identity = digest + ":row:" + str(ref["row_index"])
            record = {"evidence_id": identity, "source_type": "provider_latest_dividend_row",
                "original_url": "https://api.tushare.pro", "local_path": str(output / "corporate-originals" / (digest + ".json")),
                "sha256": digest, "acquired_at": receipt["finished_at"], "published_at": None,
                "earliest_visible_at": None, "security_ids": [event["security_id"]], "event_ids": [event["event_id"]],
                "proves": sorted(claims), "not_certified": ["历史首次发布版本", "原始公开时刻", "账户实际到账与零碎股"],
                "parser_version": "tushare-dividend-exact-row-v1", "review_version": "exact-field-match-v1"}
            if identity in records and records[identity] != record:
                raise ValueError("同一原始行被绑定到不同事件")
            records[identity] = record
            replacements.setdefault(digest, []).append(identity)
            sources = event.setdefault("sources", [])
            sources[:] = [s for s in sources if s.get("id") != identity]
            sources.append({"id": identity, "verified_claims": claims, "evidence_kind": "latest_series",
                "row_index": ref["row_index"], "row_sha256": value_hash(row),
                "historical_publication_date": iso(row.get("imp_ann_date")),
                "historical_date_basis": "provider_reported_implementation_date_not_independently_verified"})
            counts["rows_bound"] += 1
        updated = []
        for ref in event.get("source_refs", []):
            existing = indexed.get(ref)
            if existing and event["event_id"] in existing.get("event_ids", []):
                updated.append(ref)
            elif ref not in replacements:
                updated.append(ref)
            updated.extend(replacements.get(ref, []))
        event["source_refs"] = sorted(set(updated))
    # Assert that references are the only event changes before publishing.
    def economics(value):
        value = deepcopy(value)
        for event in value["distributions"]:
            for key in ("sources", "source_refs"):
                event.pop(key, None)
        return value
    if economics(corporate) != economics(before):
        raise ValueError("建立索引不得修改经济条款")
    shutil.copytree(base, output)
    originals = output / "corporate-originals"
    originals.mkdir()
    for name, path in copy_sources.items():
        shutil.copy2(path, originals / name)
    for record in records.values():
        EvidenceRecord(**record)
    index["records"].extend(records[k] for k in sorted(records))
    report = {"base_manifest_sha256": sha256(base / "manifest.json"), "script_sha256": sha256(__file__),
              "counts": dict(counts), "new_records": len(records), "original_files": len(copy_sources),
              "economic_terms_unchanged": True, "issues": issues,
              "historical_publication_certification_added": False}
    meta["dataset_identity"] += ":corporate-index:" + value_hash(report)[:16]
    for name, value in (("corporate.json", corporate), ("evidence-index.json", index),
                        ("corporate-index-report.json", report), ("meta.json", meta)):
        (output / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
        manifest["files_sha256"][name] = sha256(output / name)
    for path in originals.iterdir():
        manifest["files_sha256"][str(path.relative_to(output))] = sha256(path)
    manifest["evidence_index"] = "evidence-index.json"
    manifest["corporate_original_index"] = {k: v for k, v in report.items() if k != "issues"}
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    return {k: v for k, v in report.items() if k != "issues"} | {"issue_count": len(issues)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, type=Path)
    parser.add_argument("--ledger", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--originals-root", action="append", default=[], type=Path)
    args = parser.parse_args()
    print(json.dumps(build(args.base, args.ledger, args.out, originals_roots=args.originals_root), ensure_ascii=False))
