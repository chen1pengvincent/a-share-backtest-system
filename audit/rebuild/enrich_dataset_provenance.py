#!/usr/bin/env python3
"""Restore implementation dates and dated rule evidence lost in the fast copy.

Reads retained originals. It changes no prices, corporate amounts, or source
files; it writes a new dataset and a report of every unmatched distribution.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from copy import deepcopy
from datetime import date
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def iso(value):
    if not value:
        return None
    value = str(value)
    if len(value) == 8:
        value = value[:4] + "-" + value[4:6] + "-" + value[6:]
    return date.fromisoformat(value).isoformat()


def amount(value):
    return None if value in (None, "") else Decimal(str(value))


def retained_original(dataset, relative, checksum):
    paths = [parent / relative for parent in Path(dataset).parents]
    body = next((path for path in paths if path.is_file()), None)
    if body is None or sha(body) != checksum:
        raise ValueError(f"已登记原件缺失或摘要不符: {relative}")
    return body


def dividend_rows(ledger, *, source_manifest=(), dataset=None):
    result = defaultdict(list)
    count = 0
    observed = set()

    def add(body, path, checksum, acquired_at):
        payload = json.loads(body.read_bytes())
        if payload.get("code") != 0:
            raise ValueError(f"原始分红响应失败: {path.name}")
        rows = [dict(zip(payload["data"]["fields"], values)) for values in payload["data"]["items"]]
        for index, row in enumerate(rows):
            if row.get("div_proc") != "实施" or not row.get("ex_date") or not row.get("record_date"):
                continue
            key = row["ts_code"], iso(row["record_date"]), iso(row["ex_date"])
            result[key].append({"row": row, "row_index": index, "body_sha256": checksum,
                                "body_path": str(body.resolve()), "receipt_path": str(path.resolve()),
                                "acquired_at": acquired_at})
        observed.add(checksum)

    for path in sorted((ledger / "receipts").glob("*.json")):
        receipt = json.loads(path.read_text())
        if receipt.get("call", {}).get("api") != "dividend" or receipt.get("status") != "accepted":
            continue
        body = ledger / receipt["body_path"]
        checksum = sha(body)
        if checksum != receipt["body_sha256"]:
            raise ValueError(f"原始分红回执与正文不一致: {path.name}")
        add(body, path, checksum, receipt["finished_at"])
        count += 1
    # Earlier acquisitions were imported under external_audited_accepted, not
    # the bulk ledger's accepted status. Follow the frozen source manifest and
    # verify their original receipts; do not relax event matching.
    for source in source_manifest:
        checksum = source.get("body_sha256")
        if source.get("api") != "dividend" or checksum in observed:
            continue
        body = retained_original(dataset, source["body_path"], checksum)
        payload = json.loads(body.read_bytes())
        if payload.get("code") != 0:
            raise ValueError(f"已登记分红响应失败: {body.name}")
        response_rows = [dict(zip(payload["data"]["fields"], values)) for values in payload["data"]["items"]]
        if not any(row.get("div_proc") == "实施" and row.get("record_date") and row.get("ex_date")
                   for row in response_rows):
            # Empty responses and proposal-only snapshots cannot supply a
            # distribution's implementation date and are not used here.
            continue
        path = retained_original(dataset, source["receipt_path"], source["receipt_sha256"])
        receipt = json.loads(path.read_text())
        receipts = receipt if isinstance(receipt, list) else [receipt]
        matches = []
        for original in receipts:
            request = original.get("request", {})
            api = original.get("api") or request.get("api")
            params = request.get("params") if "params" in request else request
            if ((original.get("status") == "accepted" or original.get("accepted") is True)
                    and api == "dividend" and original.get("raw_sha256") == checksum
                    and params == source.get("params")):
                matches.append(original)
        if len(matches) != 1:
            raise ValueError(f"已登记分红回执与正文或请求不一致: {path.name}")
        add(body, path, checksum, source["acquired_at"])
        count += 1
    return result, count


def restore_catalog(metadata, dataset):
    catalog = deepcopy(metadata["historical_rule_catalog"])
    source_by_hash = {r["body_sha256"]: r for r in metadata["source_manifest"] if r.get("body_sha256")}
    sources = {}
    for name, checksum in catalog["original_hashes"].items():
        original = source_by_hash[checksum]
        paths = [parent / original["body_path"] for parent in dataset.parents]
        body = next((path for path in paths if path.is_file()), None)
        if body is None or sha(body) != checksum:
            raise ValueError(f"交易规则原件缺失或摘要不符: {name}")
        sources[name] = {"id": name, "sha256": checksum, "path": str(body.resolve()),
                         "url": original.get("url"), "acquired_at": original["acquired_at"],
                         "validated_at": original["validated_at"]}
    catalog["sources"] = sources
    return catalog


def enrich(source, dataset, ledger, output):
    source, dataset, ledger, output = map(Path, (source, dataset, ledger, output))
    if output.exists():
        raise ValueError("输出目录已存在，请使用新的数据目录")
    original_hashes = {name: sha(source / name) for name in ("meta.json", "corporate.json", "bars.npz", "day_index.npz")}
    meta = json.loads((source / "meta.json").read_text())
    corporate = json.loads((source / "corporate.json").read_text())
    with sqlite3.connect(f"file:{dataset}?mode=ro", uri=True) as connection:
        source_header = json.loads(connection.execute("SELECT payload FROM header").fetchone()[0])
    # convert2 records the identity + row count digest, not the SQLite bytes.
    # Compare the same contract before expensive provenance restoration.
    identity_digest = hashlib.sha256(json.dumps(
        {"identity": source_header["identity"], "rows": source_header["row_count"]},
        sort_keys=True).encode()).hexdigest()
    if meta.get("source_dataset_sha256") != identity_digest:
        raise ValueError("规则目录原数据与快速数据记录的来源标识不一致")
    catalog = restore_catalog(source_header["metadata"], dataset)
    rows, receipts = dividend_rows(ledger, source_manifest=source_header["metadata"]["source_manifest"],
                                   dataset=dataset)
    codes = {s["security_id"]: s["code"] for s in meta["securities"]}
    updated, missing, dates_missing = 0, [], []
    for event in corporate["distributions"]:
        key = codes[event["security_id"]], event["record_date"], event["ex_date"]
        completed = event.get("source") == "tushare_with_verified_issuer_completion"
        matches = []
        for candidate in rows.get(key, []):
            raw = candidate["row"]
            cash, bonus = amount(raw.get("cash_div_tax")), amount(raw.get("stk_div"))
            # A separate issuer-backed completion may explicitly supply zero.
            if completed and cash is None and amount(event["cash_gross_per_share"]) == 0:
                cash = Decimal(0)
            if cash != amount(event["cash_gross_per_share"]) or bonus != amount(event["bonus_ratio"]):
                continue
            if not completed and event.get("announcement_date") and iso(raw.get("ann_date")) != event["announcement_date"]:
                continue
            matches.append(candidate)
        dates = {iso(candidate["row"].get("imp_ann_date")) for candidate in matches}
        share_dates = {iso(candidate["row"].get("div_listdate")) for candidate in matches}
        if not matches or len(dates) != 1 or len(share_dates) != 1:
            missing.append({"event_id": event["event_id"], "code": key[0], "ex_date": key[2],
                            "reason": "no_exact_source_row" if not matches else "source_dates_conflict"})
            continue
        implementation = next(iter(dates))
        share_date = next(iter(share_dates))
        if implementation:
            existing = event.get("implementation_announcement_date")
            if existing and existing != implementation:
                raise ValueError(f"实施公告日与已补证日期冲突: {event['event_id']}")
            event["implementation_announcement_date"] = implementation
        else:
            dates_missing.append({"event_id": event["event_id"], "code": key[0], "ex_date": key[2]})
        if share_date:
            existing = event.get("share_available_date")
            if existing and existing != share_date:
                raise ValueError(f"股份上市日与已补证日期冲突: {event['event_id']}")
            event["share_available_date"] = share_date
        event["source_refs"] = sorted(set(event.get("source_refs", []) + [r["body_sha256"] for r in matches]))
        event["original_rows"] = [{k: r[k] for k in ("body_sha256", "body_path", "row_index", "receipt_path", "acquired_at")} for r in matches]
        event["implementation_date_source"] = "tushare_dividend_imp_ann_date"
        updated += 1
    meta["historical_rule_catalog"] = catalog
    report = {"source_data": str(source.resolve()), "source_dataset_sha256": identity_digest,
              "source_dataset_digest_contract": "convert2_identity_and_row_count",
              "source_header_sha256": hashlib.sha256(json.dumps(source_header, sort_keys=True).encode()).hexdigest(),
              "source_validation_roots": source_header.get("validation_roots", {}),
              "source_file_sha256": original_hashes, "dividend_receipts_verified": receipts,
              "distributions_matched": updated, "distributions_unmatched": missing,
              "matched_but_implementation_date_missing": dates_missing,
              "rule_entries": len(catalog["entries"]), "rule_originals_verified": len(catalog["sources"])}
    identity = hashlib.sha256(json.dumps(report, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    meta["dataset_identity"] += "-provenance-" + identity[:16]
    meta["provenance_restoration"] = {"report_sha256": identity, "source": str(source.resolve()),
                                     "implementation_date_field": "imp_ann_date", "prices_unchanged": True}
    output.mkdir(parents=True)
    for name in ("bars.npz", "day_index.npz"):
        shutil.copy2(source / name, output / name)
    for name, value in (("meta.json", meta), ("corporate.json", corporate), ("provenance-report.json", report)):
        (output / name).write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n")
    manifest = json.loads((source / "manifest.json").read_text())
    manifest["provenance_restoration"] = report
    manifest["files_sha256"] = {name: sha(output / name) for name in ("bars.npz", "day_index.npz", "meta.json", "corporate.json", "provenance-report.json")}
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    if original_hashes != {name: sha(source / name) for name in original_hashes}:
        raise ValueError("构建过程中输入发生变化")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", required=True)
    parser.add_argument("--source-dataset", required=True)
    parser.add_argument("--provider-ledger", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    report = enrich(args.data, args.source_dataset, args.provider_ledger, args.output)
    print(json.dumps({k: len(v) if isinstance(v, list) else v for k, v in report.items() if k != "source_file_sha256"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
