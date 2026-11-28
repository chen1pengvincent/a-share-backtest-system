#!/usr/bin/env python3
"""Stage 2 data layer: lossless-enough columnar copy of the delivered dataset.

Why a second pass exists
- The stage-1 parquet copy (convert.py) kept only the fields the indicator layer
  needed.  Execution needs more: the per-bar `rule` (fees, lot sizes, T+n,
  price tick, transfer-fee basis), the `next_session` terms projected onto the
  following session (reference/upper/lower price, corporate quantity factor),
  the `circ_mv_unit`, and the corporate-action collections.
- Everything is written as fixed-point integers or float64 arrays plus an
  interned rule table, so the event loop can slice a whole session in O(1).

Outputs (rebuild/data2/):
  meta.json          calendar, securities, rule table, corporate actions
  bars.npz           one row per (security, date) sorted by (security, date)
  day_index.npz      CSR index: session -> row ids sorted by security
  corporate.json     distribution events + unresolved issues
  manifest.json      counts, hashes, source identity

Precision policy
- Prices are fixed-point int32 scaled by 10^4; the source carries at most two
  decimals, so the mapping is exact and reversible.
- Decimal arithmetic (fees, limits, cash) is done at use time from these ints,
  never from binary floats, so the ledger stays bit-identical to a Decimal run.
"""
from __future__ import annotations

import hashlib
import argparse
import json
import math
import os
import pathlib
import sys
import time
import zlib
from multiprocessing import Pool

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from lqw.research_fields import RESEARCH_FIELDS, OBSERVATION_FLAGS

ROOT = pathlib.Path(__file__).resolve().parent
DATASET = None
OUT = ROOT / "data2"
SCALE = 10_000

PRICE_FIELDS = ("open", "high", "low", "close", "limit_up", "limit_down", "provider_reference_price")
TERM_PRICE_FIELDS = ("reference_price", "upper_price", "lower_price", "buy_open_min", "buy_open_max")
FLAG_FIELDS = ("st", "suspended", "delisting", "corporate_action_pending", "share_unit_changed", "opening_blocked")
UNIT_CODES = {"wan_yuan": 0, "yi_yuan": 1, "yuan": 2}
STATUS_CODES = {"limited": 0, "unlimited": 1, "unknown": 2, "none": 3}
RESEARCH_COLUMNS = tuple(sorted(RESEARCH_FIELDS))
OBSERVATION_COLUMNS = tuple(sorted(set(OBSERVATION_FLAGS.values())))


def _fixed(value):
    """Decimal-free exact fixed point: scale the decimal string by 10^4."""
    if value is None or value == "":
        return 0
    text = value.strip()
    if "e" in text or "E" in text:
        from decimal import Decimal
        text = format(Decimal(text), "f")
    negative = text.startswith("-")
    if negative:
        text = text[1:]
    whole, _, frac = text.partition(".")
    frac = (frac + "0000")[:4]
    number = int(whole or "0") * SCALE + int(frac)
    return -number if negative else number


def _flag(value):
    return -1 if value is None else (1 if value else 0)


def worker(args):
    """Decode a chunk-id range inside the child: JSON parsing is the hot loop."""
    lo, hi = args
    import sqlite3
    import zlib
    conn = sqlite3.connect(f"file:{DATASET}?mode=ro&immutable=1", uri=True)
    rows = conn.execute("SELECT payload FROM chunks WHERE id >= ? AND id < ?", (lo, hi)).fetchall()
    conn.close()
    out = []
    for (payload,) in rows:
        for row in json.loads(zlib.decompress(payload)):
            terms = row.get("next_session") or {}
            out.append((
                row.get("security_id"), row.get("date"),
                *(_fixed(row.get(name)) for name in PRICE_FIELDS),
                float(row["adj_factor"]) if row.get("adj_factor") is not None else math.nan,
                float(row["circ_mv"]) if row.get("circ_mv") is not None else math.nan,
                UNIT_CODES.get(row.get("circ_mv_unit"), 3),
                STATUS_CODES.get(row.get("price_limit_status"), 3),
                *(_flag(row.get(name)) for name in FLAG_FIELDS),
                json.dumps(row.get("rule"), sort_keys=True, ensure_ascii=False, separators=(",", ":")) if row.get("rule") else "",
                1 if terms else 0,
                *(_fixed(terms.get(name)) for name in TERM_PRICE_FIELDS),
                json.dumps(terms.get("rule"), sort_keys=True, ensure_ascii=False, separators=(",", ":")) if terms.get("rule") else "",
                float(terms.get("corporate_quantity_factor")) if terms.get("corporate_quantity_factor") else math.nan,
                1 if terms.get("corporate_action_revisions") else 0,
                1 if terms.get("corporate_price_basis") == "execution_date_units" else 0,
                _fixed(row.get("volume")),
                -1 if row.get("amount") is None else _fixed(str(row["amount"])),
                *(math.nan if row.get(name) is None else float(row[name]) for name in RESEARCH_COLUMNS),
                *(int(row.get(name) is True) for name in OBSERVATION_COLUMNS),
            ))
    return out


def configure_worker(dataset):
    global DATASET
    DATASET = dataset


def main(argv=None):
    global DATASET, OUT
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dataset', required=True, type=pathlib.Path)
    parser.add_argument('--output', required=True, type=pathlib.Path)
    parser.add_argument('--workers', type=int, default=2, choices=range(1, 9))
    args = parser.parse_args(argv)
    DATASET, OUT = str(args.dataset.resolve()), args.output.resolve()
    import sqlite3
    OUT.mkdir(parents=True, exist_ok=False)
    conn = sqlite3.connect(f"file:{DATASET}?mode=ro&immutable=1", uri=True)
    header = json.loads(conn.execute("SELECT payload FROM header").fetchone()[0])
    meta = header["metadata"]
    calendar = meta["calendar"]
    securities = meta["securities"]
    sid_index = {row["security_id"]: i for i, row in enumerate(securities)}
    date_index = {day: i for i, day in enumerate(calendar)}
    max_id = conn.execute("SELECT MAX(id) FROM chunks").fetchone()[0]
    conn.close()

    corporates = []
    cconn = sqlite3.connect(f"file:{DATASET}?mode=ro&immutable=1", uri=True)
    for collection in ("corporate_actions", "corporate_action_issues"):
        for (payload,) in cconn.execute("SELECT payload FROM corporate_chunks WHERE collection=? ORDER BY id", (collection,)):
            corporates.extend((collection, row) for row in json.loads(zlib.decompress(payload)))
    cconn.close()

    started = time.time()
    step = 20000
    tasks = [(lo, lo + step) for lo in range(0, max_id + 1, step)]
    columns = {name: [] for name in PRICE_FIELDS + TERM_PRICE_FIELDS}
    for name in ("adj_factor", "circ_mv", "ca_quantity_factor"):
        columns[name] = []
    columns["sid"] = []
    columns["date"] = []
    columns["circ_mv_unit"] = []
    columns["price_limit_status"] = []
    for name in FLAG_FIELDS:
        columns[name] = []
    columns["rule"] = []
    columns["has_terms"] = []
    columns["terms_rule"] = []
    columns["ca_revisions"] = []
    columns["ca_price_basis"] = []
    columns["volume"] = []
    columns["amount"] = []
    for name in RESEARCH_COLUMNS + OBSERVATION_COLUMNS:
        columns[name] = []
    rule_ids, rule_table = {}, []

    rows_seen = 0
    width = 7 + 2 + 2 + len(FLAG_FIELDS) + 1 + 1 + len(TERM_PRICE_FIELDS) + 1 + 1 + 1 + 1 + 1
    buffer = []

    def flush():
        nonlocal buffer
        if not buffer:
            return
        for record in buffer:
            sid = sid_index.get(record[0])
            day = date_index.get(record[1])
            if sid is None or day is None:
                raise SystemExit(f"unknown identity {record[0]} {record[1]}")
            columns["sid"].append(sid)
            columns["date"].append(day)
            body = record[2:]
            cursor = 0
            for name in PRICE_FIELDS:
                columns[name].append(body[cursor]); cursor += 1
            columns["adj_factor"].append(body[cursor]); cursor += 1
            columns["circ_mv"].append(body[cursor]); cursor += 1
            columns["circ_mv_unit"].append(body[cursor]); cursor += 1
            columns["price_limit_status"].append(body[cursor]); cursor += 1
            for name in FLAG_FIELDS:
                columns[name].append(body[cursor]); cursor += 1
            columns["rule"].append(intern_rule_key(body[cursor])); cursor += 1
            columns["has_terms"].append(body[cursor]); cursor += 1
            for name in TERM_PRICE_FIELDS:
                columns[name].append(body[cursor]); cursor += 1
            columns["terms_rule"].append(intern_rule_key(body[cursor])); cursor += 1
            columns["ca_quantity_factor"].append(body[cursor]); cursor += 1
            columns["ca_revisions"].append(body[cursor]); cursor += 1
            columns["ca_price_basis"].append(body[cursor]); cursor += 1
            columns["volume"].append(body[cursor]); cursor += 1
            columns["amount"].append(body[cursor]); cursor += 1
            for name in RESEARCH_COLUMNS + OBSERVATION_COLUMNS:
                columns[name].append(body[cursor]); cursor += 1
        buffer = []

    def intern_rule_key(key):
        if not key:
            return -1
        known = rule_ids.get(key)
        if known is not None:
            return known
        rule_ids[key] = len(rule_table)
        rule_table.append(json.loads(key))
        return rule_ids[key]

    with Pool(processes=args.workers, initializer=configure_worker, initargs=(DATASET,)) as pool:
        for batch in pool.imap(worker, tasks, chunksize=1):
            buffer.extend(batch)
            rows_seen += len(batch)
            if len(buffer) > 200_000:
                flush()
                print(f"  {rows_seen:,} rows / {time.time()-started:.0f}s", flush=True)
    flush()

    arrays = {name: np.asarray(values) for name, values in columns.items()}
    for name in PRICE_FIELDS + TERM_PRICE_FIELDS + ("sid", "date", "circ_mv_unit", "price_limit_status",
                                                    "rule", "has_terms", "terms_rule", "ca_revisions", "ca_price_basis"):
        dtype = np.int32 if name in PRICE_FIELDS + TERM_PRICE_FIELDS + ("circ_mv_unit", "price_limit_status") else np.int16
        arrays[name] = arrays[name].astype(dtype, copy=False)
    for name in FLAG_FIELDS:
        arrays[name] = arrays[name].astype(np.int8, copy=False)
    arrays["volume"] = arrays["volume"].astype(np.int64, copy=False)
    arrays["amount"] = arrays["amount"].astype(np.int64, copy=False)
    for name in OBSERVATION_COLUMNS:
        arrays[name] = arrays[name].astype(np.int8, copy=False)
    for name in ("adj_factor", "circ_mv", "ca_quantity_factor") + RESEARCH_COLUMNS:
        arrays[name] = arrays[name].astype(np.float64, copy=False)

    order = np.lexsort((arrays["date"], arrays["sid"]))
    arrays = {name: value[order] for name, value in arrays.items()}
    print(f"sorted {rows_seen:,} rows in {time.time()-started:.0f}s", flush=True)

    # CSR index session -> row ids in that session (already sorted by security).
    sessions = arrays["date"].astype(np.int32)
    day_counts = np.bincount(sessions, minlength=len(calendar))
    day_ptr = np.concatenate([[0], np.cumsum(day_counts)]).astype(np.int64)
    day_rows = np.argsort(sessions, kind="stable").astype(np.int32)

    np.savez_compressed(OUT / "bars.npz", **arrays)
    np.savez_compressed(OUT / "day_index.npz", day_ptr=day_ptr, day_rows=day_rows)

    corporate_out = {"distributions": [], "issues": []}
    for collection, row in corporates:
        if collection == "corporate_actions":
            corporate_out["distributions"].append({
                "security_id": row.get("security_id"), "event_id": row.get("event_id"),
                "kind": row.get("kind"), "ex_date": row.get("ex_date"), "record_date": row.get("record_date"),
                "pay_date": row.get("pay_date"), "announcement_date": row.get("announcement_date"),
                "cash_gross_per_share": row.get("cash_gross_per_share"),
                "cash_net_per_share": row.get("cash_net_per_share"),
                "bonus_ratio": row.get("bonus_ratio"), "retained_ratio": row.get("retained_ratio"),
                "evidence_kind": row.get("evidence_kind"), "revision_id": row.get("revision_id"),
                "contemporaneous": bool((row.get("historical_availability") or {}).get("contemporaneous_capture")),
            })
        else:
            corporate_out["issues"].append({
                "security_id": row.get("security_id"), "code": row.get("code"),
                "dates": row.get("dates"), "missing_fields": row.get("missing_fields"),
            })
    (OUT / "corporate.json").write_text(json.dumps(corporate_out, ensure_ascii=False))

    meta_out = {
        "dataset_identity": header["identity"],
        "evidence_kind": meta["evidence_kind"],
        "calendar": calendar,
        "securities": [{k: row.get(k) for k in ("security_id", "code", "market", "board", "list_date", "delist_date",
                                                "membership_status", "membership_intervals", "provider_addresses")}
                       for row in securities],
        "rules": rule_table,
        "row_count": int(rows_seen),
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "source_dataset_sha256": hashlib.sha256(json.dumps({"identity": header["identity"], "rows": int(rows_seen)},
                                                          sort_keys=True).encode()).hexdigest(),
    }
    (OUT / "meta.json").write_text(json.dumps(meta_out, ensure_ascii=False))
    (OUT / "manifest.json").write_text(json.dumps({
        "format": "lqw-rebuild-bars-v1", "row_count": int(rows_seen), "calendar": len(calendar),
        "securities": len(securities), "distinct_rules": len(rule_table),
        "distributions": len(corporate_out["distributions"]), "issues": len(corporate_out["issues"]),
        "elapsed_seconds": round(time.time() - started, 1),
    }, ensure_ascii=False, indent=1))
    print(f"DONE rows={rows_seen:,} rules={len(rule_table)} elapsed={time.time()-started:.1f}s")


if __name__ == "__main__":
    main()
