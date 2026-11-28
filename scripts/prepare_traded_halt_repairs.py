#!/usr/bin/env python3
"""Resolve full-day state from coherent original trades; retain unknown opening."""
import argparse
from collections import Counter, defaultdict
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "audit/rebuild")]
import indicators as I
from lqw.data_integrity import sha256
from lqw.v04_ingestion import _suspension


def prepare(base, assessment, ledger, output):
    base, assessment, ledger, output = map(Path, (base, assessment, ledger, output))
    if output.exists():
        raise FileExistsError(output)
    panel = I.load(base)
    securities = {s["security_id"]: s for s in panel.securities}
    observations = json.loads(assessment.read_text())["observations"]
    target = {(o["security_id"], o["date"].replace("-", "")): o for o in observations}
    addresses = {}
    for sid, _ in target:
        s = securities[sid]
        for code in {s["code"]} | {a["code"] for a in s.get("provider_addresses", [])}:
            if code in addresses and addresses[code] != sid:
                raise ValueError("证券地址复用须单独核对")
            addresses[code] = sid
    wanted_dates = {day for _, day in target}
    sources, quotes = {}, defaultdict(list)

    def source(path, acquired):
        path = path.resolve();digest = sha256(path)
        sources[digest] = {"path": str(path), "sha256": digest,
                           "url": "https://api.tushare.pro", "acquired_at": acquired}
        return digest

    def verify_body(path, digest):
        if sha256(path) != digest:
            raise ValueError("原始行情或停牌响应摘要不符")
        value = json.loads(path.read_text())
        fields, items = value["data"]["fields"], value["data"]["items"]
        if value["code"] != 0 or value["data"].get("has_more") is not False or len(fields) != len(set(fields)):
            raise ValueError("原始响应不完整")
        if any(len(row) != len(fields) for row in items):
            raise ValueError("原始字段数不符")
        return [dict(zip(fields, row)) for row in items]

    with sqlite3.connect((ledger / "budget.sqlite3").resolve().as_uri() + "?mode=ro", uri=True) as db:
        receipt_names = [row[0] for row in db.execute("SELECT receipt FROM attempts WHERE endpoint='daily' AND status='accepted'")]
    for name in receipt_names:
        path = ledger / name
        with path.open() as stream:
            head = stream.read(16384)
        marker = head.find('"call":')
        if marker < 0:
            raise ValueError("行情回执缺少请求")
        call, _ = json.JSONDecoder().raw_decode(head[marker + len('"call":'):].lstrip())
        params = call["params"]
        if params.get("trade_date") not in wanted_dates and params.get("ts_code") not in addresses:
            continue
        receipt = json.loads(path.read_text());result = receipt["result"]
        body = ledger / receipt["body_path"]
        rows = verify_body(body, receipt["body_sha256"])
        if (not result["accepted"] or result["at_limit"] or result["row_count"] != len(rows)
                or len(rows) >= call["limit"] or result["rows"] != rows
                or result["response_sha256"] != receipt["body_sha256"]):
            raise ValueError("行情原件与完整回执不符")
        refs = None
        for row in rows:
            key = addresses.get(row["ts_code"]), row["trade_date"]
            if key not in target:
                continue
            if refs is None:
                refs = [source(body, receipt["finished_at"]), source(path, receipt["finished_at"])]
            quotes[key].append((row, refs))
    wanted_ordinals = {i for i, s in enumerate(panel.securities) if s["security_id"] in {k[0] for k in target}}
    indexes = {}
    for index in np.flatnonzero(np.isin(panel.arrays["sid"], list(wanted_ordinals)) & (panel.arrays["suspended"] < 0)):
        sid = panel.securities[int(panel.arrays["sid"][index])]["security_id"]
        indexes[sid, panel.calendar[int(panel.arrays["date"][index])].replace("-", "")] = int(index)
    changes, unresolved, checked_suspensions = [], [], {}
    for key, observation in target.items():
        if key not in indexes:
            continue
        index = indexes[key]
        path = Path(observation["receipt"])
        if str(path) not in checked_suspensions:
            receipt = json.loads(path.read_text());result = receipt["result"]
            body = path.parent / "raw" / (result["response_sha256"] + ".json")
            rows = verify_body(body, result["response_sha256"])
            if (not result["accepted"] or result["at_limit"] or result["rows"] != rows
                    or result["row_count"] != len(rows) or len(rows) >= receipt["case"]["limit"]):
                raise ValueError("停牌观察与原件不符")
            checked_suspensions[str(path)] = (rows, [source(body, receipt["retrieved_at"]), source(path, receipt["retrieved_at"])])
        rows, suspension_refs = checked_suspensions[str(path)]
        halted = [row for row in rows if row["trade_date"] == key[1] and addresses.get(row["ts_code"]) == key[0]]
        daily = [row for row, _ in quotes[key]]
        state, opening = _suspension(halted, daily_rows=daily)
        if not daily or state is not False:
            unresolved.append({"security_id": key[0], "date": observation["date"],
                               "reason": "quote_original_missing" if not daily else "no_unambiguous_partial_day_basis"})
            continue
        matches = all(all(Decimal(str(row[field])) * I.SCALE == int(panel.arrays[field][index])
                          for field in ("open", "high", "low", "close"))
                      and Decimal(str(row["vol"])) * 100 * I.SCALE == int(panel.arrays["volume"][index]) for row in daily)
        if not matches:
            unresolved.append({"security_id": key[0], "date": observation["date"], "reason": "quote_values_conflict_with_panel"})
            continue
        refs = sorted(set(suspension_refs + [ref for _, refs in quotes[key] for ref in refs]))
        for field, value in (("suspended", 0), ("opening_blocked", -1 if opening is None else int(opening))):
            old = panel.arrays[field][index].item()
            if old != value:
                changes.append({"security_id": key[0], "date": observation["date"], "field": field,
                    "before": old, "after": value, "source_refs": refs,
                    "basis": ("coherent_original_multiple_trade_prices_disprove_full_session_halt; untimed_status_does_not_prove_0930"
                              if opening is None else "parsed_original_halt_start_after_0930; missing_end_not_invented")})
    used = {ref for change in changes for ref in change["source_refs"]}
    result = {"base_manifest_sha256": sha256(base / "manifest.json"),
              "review": "split observed traded session from unknown 09:30 status; prices remain unchanged",
              "sources": {ref: sources[ref] for ref in sorted(used)}, "changes": changes,
              "unresolved": unresolved, "preparer_sha256": sha256(__file__)}
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    return {"changes": dict(Counter(c["field"] for c in changes)), "unresolved": len(unresolved),
            "unresolved_reasons": dict(Counter(r["reason"] for r in unresolved))}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("base", "assessment", "ledger", "out"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(prepare(args.base, args.assessment, args.ledger, args.out), ensure_ascii=False))
