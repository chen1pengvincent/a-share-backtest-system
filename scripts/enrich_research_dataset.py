"""Merge retained daily/financial observations into a new compact dataset.

The old prices, execution rules, membership and known market caps are preserved.
New nullable research columns carry observation flags. Financial revisions are
joined by announcement date, never by report period alone.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from decimal import Decimal
import gzip
import hashlib
import json
from itertools import chain
from pathlib import Path
import shutil
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lqw.data import canonical
from lqw.data_integrity import sha256
from lqw.research_fields import DAILY_BASIC_FIELDS, FINANCIAL_FIELDS, balance_timeline


def request_id(request):
    return hashlib.sha256(canonical(request)).hexdigest()


class Archive:
    def __init__(self, root):
        self.root = Path(root)
        self.plan = json.loads((self.root / "plan.json").read_text())
        summary = self.root / "summary.json"
        if summary.exists():
            results = json.loads(summary.read_text())["results"]
        else:
            results = [json.loads(line) for line in (self.root / "progress.jsonl").read_text().splitlines()]
        self.results = {item["request_id"]: item for item in results}
        self.used = set()

    def observations(self, family, *, exact_decimal=False):
        requests = [item for item in self.plan if item["api"] == family]
        if not requests:
            raise ValueError("No acquisition plan for " + family)
        for request in requests:
            result = self.results.get(request_id(request))
            if not result or not result["complete"]:
                raise ValueError("Acquisition incomplete: " + family + " " + str(request["params"]))
            pages = result.get("pages", [result["request_id"]])
            offset, seen = 0, set()
            for number, identity in enumerate(pages):
                receipt_path = Path("receipts") / (identity + ".json")
                receipt = json.loads((self.root / receipt_path).read_text())
                actual, observation = receipt["request"], receipt["result"]
                if request_id(actual) != identity or {k: v for k, v in actual.items() if k != "offset"} != request:
                    raise ValueError("Page belongs to another request")
                if actual.get("offset", 0) != offset or not observation.get("accepted"):
                    raise ValueError("Unaccepted or nonconsecutive page")
                if bool(observation.get("at_limit")) != (number < len(pages) - 1):
                    raise ValueError("Missing terminal page or false completeness claim")
                digest = observation["response_sha256"]
                body = next(item for item in receipt["bodies"] if item["sha256"] == digest)
                raw_path = Path(body["file"])
                if raw_path.is_absolute() or ".." in raw_path.parts:
                    raise ValueError("Archive body escapes its directory")
                raw = gzip.decompress((self.root / raw_path).read_bytes())
                if hashlib.sha256(raw).hexdigest() != digest:
                    raise ValueError("Provider body checksum differs")
                envelope = json.loads(raw)
                fields = envelope["data"]["fields"]
                if envelope["code"] != 0 or set(fields) != set(request["fields"].split(",")):
                    raise ValueError("Provider schema differs")
                rows = [dict(zip(fields, row)) for row in envelope["data"]["items"]]
                rows_hash = hashlib.sha256(canonical(rows)).hexdigest()
                if len(rows) != observation["row_count"] or rows_hash != observation["rows_sha256"]:
                    raise ValueError("Decoded provider observations differ")
                if rows and rows_hash in seen:
                    raise ValueError("Repeated provider page")
                seen.add(rows_hash)
                offset += len(rows)
                self.used.update((receipt_path, raw_path))
                if exact_decimal:
                    envelope = json.loads(raw, parse_float=Decimal)
                    rows = [dict(zip(fields, row)) for row in envelope["data"]["items"]]
                yield request, rows, digest


def enrich(base, archive_root, output, financial_archive=None):
    base, output = Path(base), Path(output)
    if output.exists():
        raise FileExistsError(output)
    manifest = json.loads((base / "manifest.json").read_text())
    for name, digest in manifest["files_sha256"].items():
        if sha256(base / name) != digest:
            raise ValueError("Base dataset checksum differs: " + name)
    meta = json.loads((base / "meta.json").read_text())
    archive = Archive(archive_root)
    version_archive = Archive(financial_archive) if financial_archive is not None else None
    expected_days = {day.replace("-", "") for day in meta["calendar"]}
    for family in ("daily", "daily_basic"):
        actual_days = {item["params"].get("trade_date") for item in archive.plan if item["api"] == family}
        if actual_days != expected_days:
            raise ValueError("Daily acquisition plan does not cover the full calendar")
    expected_periods = {str(year) + quarter
        for year in range(int(meta["calendar"][0][:4]) - 1, int(meta["calendar"][-1][:4]) + 1)
        for quarter in ("0331", "0630", "0930", "1231")
        if str(year) + quarter <= meta["calendar"][-1].replace("-", "")}
    if {item["params"].get("period") for item in archive.plan if item["api"] == "balancesheet_vip"} != expected_periods:
        raise ValueError("Financial acquisition plan does not cover seed and review quarters")
    if version_archive is not None:
        expected_versions = {(period, str(kind)) for period in expected_periods for kind in range(2, 13)}
        versions = {(item["params"].get("period"), item["params"].get("report_type"))
                    for item in version_archive.plan if item["api"] == "balancesheet_vip"}
        if versions != expected_versions:
            raise ValueError("Financial historical report-type plan is incomplete")
    with np.load(base / "bars.npz") as original:
        arrays = {name: original[name] for name in original.files}
    count, day_count = len(arrays["sid"]), len(meta["calendar"])
    keys = arrays["sid"].astype(np.int64) * day_count + arrays["date"]
    order = np.argsort(keys)
    ordered_keys = keys[order]
    if len(ordered_keys) > 1 and np.any(ordered_keys[1:] == ordered_keys[:-1]):
        raise ValueError("Duplicate security/date in the base dataset")
    codes = defaultdict(list)
    for i, security in enumerate(meta["securities"]):
        codes[security["code"]].append(i)
    dates = {day.replace("-", ""): i for i, day in enumerate(meta["calendar"])}
    coverage, differences = Counter(), []

    def positions(rows, day):
        selected, ordinals = [], []
        seen = set()
        for row in rows:
            code = row["ts_code"]
            if row.get("trade_date") != day or code in seen:
                raise ValueError("Daily response has a wrong date or duplicate security")
            seen.add(code)
            matches = codes.get(code, [])
            if len(matches) != 1:
                coverage["outside_or_ambiguous_security_rows"] += 1
                continue
            selected.append(row)
            ordinals.append(matches[0])
        wanted = np.asarray(ordinals, dtype=np.int64) * day_count + dates[day]
        at = np.searchsorted(ordered_keys, wanted)
        valid = at < count
        valid[valid] &= ordered_keys[at[valid]] == wanted[valid]
        coverage["provider_rows_without_base_bar"] += int((~valid).sum())
        return order[at[valid]], [row for row, keep in zip(selected, valid) if keep]

    arrays["amount"] = np.full(count, -1, dtype=np.int64)
    arrays["daily_basic_observed"] = np.zeros(count, dtype=np.int8)
    arrays["financial_observed"] = np.zeros(count, dtype=np.int8)
    for name in set(DAILY_BASIC_FIELDS) | set(FINANCIAL_FIELDS):
        arrays[name] = np.full(count, np.nan, dtype=np.float64)
    arrays["financial_report_period"] = np.zeros(count, dtype=np.int32)
    arrays["financial_published_date"] = np.zeros(count, dtype=np.int32)
    for number, (request, rows, digest) in enumerate(archive.observations("daily_basic"), 1):
        day = request["params"]["trade_date"]
        indices, rows = positions(rows, day)
        coverage["daily_basic_loaded_rows"] += len(rows)
        for name, (source, multiplier) in DAILY_BASIC_FIELDS.items():
            values = np.array([np.nan if row[source] is None else float(row[source]) for row in rows]) * multiplier
            if np.isinf(values).any():
                raise ValueError("Infinite daily_basic field " + source)
            arrays[name][indices] = values
        arrays["daily_basic_observed"][indices] = 1
        for index, row in zip(indices, rows):
            if row["close"] is not None and int(arrays["close"][index]) != int(Decimal(str(row["close"])) * 10000):
                coverage["daily_basic_close_differences"] += 1
                differences.append({"api": "daily_basic", "code": row["ts_code"], "date": day,
                    "field": "close", "retained": int(arrays["close"][index]) / 10000,
                    "new_provider": row["close"], "source_sha256": digest})
        caps = np.array([np.nan if row["circ_mv"] is None else float(row["circ_mv"]) for row in rows])
        old = arrays["circ_mv"][indices]
        fill = np.isnan(old) & np.isfinite(caps)
        arrays["circ_mv"][indices[fill]], arrays["circ_mv_unit"][indices[fill]] = caps[fill], 0
        coverage["missing_circ_mv_filled"] += int(fill.sum())
        multipliers = np.array([10000, 100000000, 1, np.nan])
        unit = arrays["circ_mv_unit"][indices]
        conflict = np.isfinite(old) & np.isfinite(caps) & (np.abs(old * multipliers[unit] - caps * 10000) > 0.011)
        coverage["existing_circ_mv_provider_differences"] += int(conflict.sum())
        for i in np.flatnonzero(conflict):
            differences.append({"api": "daily_basic", "code": rows[i]["ts_code"], "date": day,
                "field": "circ_mv", "retained_yuan": float(old[i] * multipliers[unit[i]]),
                "new_provider_yuan": float(caps[i] * 10000), "source_sha256": digest})
        if number % 250 == 0:
            print(json.dumps({"family": "daily_basic", "dates": number, "rows": coverage["daily_basic_loaded_rows"]}), flush=True)
    for number, (request, rows, digest) in enumerate(archive.observations("daily"), 1):
        day = request["params"]["trade_date"]
        indices, rows = positions(rows, day)
        for index, row in zip(indices, rows):
            for field in ("open", "high", "low", "close", "volume"):
                source = "vol" if field == "volume" else field
                multiple = 1000000 if field == "volume" else 10000
                if row[source] is not None:
                    observed = Decimal(str(row[source])) * multiple
                    if observed != int(arrays[field][index]):
                        coverage["daily_" + field + "_differences"] += 1
                        differences.append({"api": "daily", "code": row["ts_code"], "date": day,
                            "field": field, "retained_fixed": int(arrays[field][index]),
                            "new_provider_fixed": str(observed), "source_sha256": digest})
            if row["amount"] is None:
                coverage["provider_null_amount"] += 1
                continue
            # Tushare amount is thousand yuan; compact values are yuan * 10^4.
            value = Decimal(str(row["amount"])) * 10000000
            if not value.is_finite() or value < 0 or value != value.to_integral_value():
                raise ValueError("Amount is invalid or cannot be represented losslessly")
            arrays["amount"][index] = int(value)
            coverage["amount_loaded_rows"] += 1
        if number % 250 == 0:
            print(json.dumps({"family": "daily", "dates": number, "rows": coverage["amount_loaded_rows"]}), flush=True)
    financial = defaultdict(list)
    balance_sources = [archive.observations("balancesheet_vip")]
    if version_archive is not None:
        balance_sources.append(version_archive.observations("balancesheet_vip"))
    for request, rows, digest in chain.from_iterable(balance_sources):
        for row in rows:
            if row["end_date"] != request["params"]["period"]:
                raise ValueError("Financial response belongs to another period")
            if len(codes.get(row["ts_code"], [])) == 1:
                financial[row["ts_code"]].append({key: row[key] for key in
                    ("ts_code", "ann_date", "f_ann_date", "end_date", "report_type", "total_assets", "total_liab", "update_flag")})
                financial[row["ts_code"]][-1]["source_sha256"] = digest
                coverage["balance_source_rows"] += 1
    timelines, diagnostics = {}, {}
    calendar = np.array([int(day.replace("-", "")) for day in meta["calendar"]])
    counts = np.bincount(arrays["sid"], minlength=len(meta["securities"]))
    starts = np.r_[0, np.cumsum(counts)]
    for code, ordinals in codes.items():
        if len(ordinals) != 1:
            continue
        timeline, detail = balance_timeline(financial.get(code, []))
        timelines[code], diagnostics[code] = timeline, detail
        ordinal = ordinals[0]
        indices = order[starts[ordinal]:starts[ordinal + 1]]
        for i, item in enumerate(timeline):
            visible = int(item["effective_date"])
            until = int(timeline[i + 1]["effective_date"]) if i + 1 < len(timeline) else 99999999
            selected = indices[(calendar[arrays["date"][indices]] >= visible) &
                               (calendar[arrays["date"][indices]] < until)]
            arrays["financial_observed"][selected] = int(item["financial_observed"])
            arrays["financial_report_period"][selected] = int(item["report_period"])
            arrays["financial_published_date"][selected] = int(item["published_date"])
            for name in FINANCIAL_FIELDS:
                arrays[name][selected] = np.nan if item[name] is None else float(item[name])
    traded = arrays["suspended"] != 1
    coverage.update({"base_rows": count, "traded_rows": int(traded.sum()),
        "daily_basic_missing_traded_rows": int(((arrays["daily_basic_observed"] != 1) & traded).sum()),
        "amount_missing_traded_rows": int(((arrays["amount"] < 0) & traded).sum()),
        "financial_missing_or_conflicting_traded_rows": int(((arrays["financial_observed"] != 1) & traded).sum())})
    report = {"base_manifest_sha256": sha256(base / "manifest.json"), "coverage": dict(coverage),
        "daily_units": {name: {"source": source, "multiplier": multiplier} for name, (source, multiplier) in DAILY_BASIC_FIELDS.items()},
        "null_policy": "Retained provider null remains None. An absent observation fails strategy preflight.",
        "financial_date_policy": "max(ann_date,f_ann_date), reject publication before report period; newest eligible report period then revision; same-date conflicts unavailable",
        "financial_evidence_kind": "latest_exploration; date-level reconstruction, not contemporaneous historical PIT",
        "preserved_fields": "All existing fields except previously missing circ_mv; no price, fee, membership or corporate change.",
        "provider_differences_preserved": len(differences), "financial_diagnostics": diagnostics,
        "nullable_cells": {name: int(np.isnan(arrays[name]).sum()) for name in set(DAILY_BASIC_FIELDS) | set(FINANCIAL_FIELDS)}}
    shutil.copytree(base, output)
    originals = output / "research-originals"
    for label, collected in (("main", archive), ("financial-versions", version_archive)):
        if collected is None:
            continue
        directory = originals / label
        for relative in sorted(collected.used):
            target = directory / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(collected.root / relative, target)
        selected_plan = [row for row in collected.plan if row["api"] in {"daily", "daily_basic", "balancesheet_vip"}]
        (directory / "plan.json").write_text(json.dumps(selected_plan, ensure_ascii=False))
        (directory / "summary.json").write_text(json.dumps({"results": [collected.results[request_id(row)] for row in selected_plan]}, ensure_ascii=False))
    for name, value in (("research-enrichment.json", report), ("research-provider-differences.json", differences)):
        (output / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    for name, value in (("financial-observations.json.gz", financial), ("financial-timeline.json.gz", timelines)):
        (output / name).write_bytes(gzip.compress(canonical(value), mtime=0))
    meta["dataset_identity"] = "tushare-research-" + hashlib.sha256(canonical(report)).hexdigest()[:24]
    meta["research_fields"] = {"source": "Tushare", "report": "research-enrichment.json", "fields": sorted(set(DAILY_BASIC_FIELDS) | set(FINANCIAL_FIELDS)),
                               "financial_evidence_kind": report["financial_evidence_kind"]}
    (output / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n")
    np.savez_compressed(output / "bars.npz", **arrays)
    added = ["bars.npz", "meta.json", "research-enrichment.json", "research-provider-differences.json",
             "financial-observations.json.gz", "financial-timeline.json.gz"]
    added.extend(str(path.relative_to(output)) for path in originals.rglob("*") if path.is_file())
    manifest["research_enrichment"] = {"base_dataset": str(base.resolve()), "base_manifest_sha256": report["base_manifest_sha256"],
                                       "script_sha256": sha256(__file__), "coverage": dict(coverage)}
    manifest["files_sha256"].update({name: sha256(output / name) for name in added})
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, type=Path)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--financial-archive", type=Path)
    args = parser.parse_args()
    report = enrich(args.base, args.archive, args.out, financial_archive=args.financial_archive)
    print(json.dumps({"output": str(args.out), "coverage": report["coverage"]}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
