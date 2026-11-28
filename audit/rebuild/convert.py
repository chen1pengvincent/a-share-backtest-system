#!/usr/bin/env python3
"""Stage 1 of the hybrid rebuild: convert the delivered chunk store to Parquet.

Source of truth stays untouched (read-only). Output is a columnar copy that
DuckDB / polars can scan, which is what makes full-market, full-history
indicator precomputation feasible in minutes instead of hours.

Design notes
- Parallel by chunk id ranges (the blobs decompress independently).
- One Parquet file per calendar month keeps files small and partitioning cheap.
- Only the columns the engine actually needs are kept, plus provenance ids.
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import time
import zlib
from multiprocessing import Pool

import pyarrow as pa
import pyarrow.parquet as pq

DATASET = os.environ.get(
    "ASHARE_LEGACY_DATASET",
    str(pathlib.Path(__file__).resolve().parents[2] / "data" / "dataset.sqlite"),
)
OUT = pathlib.Path(
    os.environ.get("ASHARE_CONVERT_OUT", str(pathlib.Path(__file__).resolve().parent / "data" / "bars"))
)

COLUMNS = {
    "date": pa.string(),
    "security_id": pa.string(),
    "open": pa.string(),
    "high": pa.string(),
    "low": pa.string(),
    "close": pa.string(),
    "volume": pa.string(),
    "amount": pa.string(),
    "adj_factor": pa.string(),
    "circ_mv": pa.string(),
    "st": pa.bool_(),
    "suspended": pa.bool_(),
    "delisting": pa.bool_(),
    "limit_up": pa.string(),
    "limit_down": pa.string(),
    "provider_reference_price": pa.string(),
    "price_limit_status": pa.string(),
    "acquired_at": pa.string(),
    "validated_at": pa.string(),
}

SCHEMA = pa.schema([(k, v) for k, v in COLUMNS.items()])


def _rows(payload):
    for r in json.loads(zlib.decompress(payload)):
        yield {k: r.get(k) for k in COLUMNS}


def worker(args):
    lo, hi, month = args
    import sqlite3
    conn = sqlite3.connect(f"file:{DATASET}?mode=ro&immutable=1", uri=True)
    stmt = "SELECT payload FROM chunks WHERE id >= ? AND id < ?"
    if month:
        stmt += " AND month = ?"
        rows = conn.execute(stmt, (lo, hi, month))
    else:
        rows = conn.execute(stmt, (lo, hi))
    batch = []
    for (payload,) in rows:
        batch.extend(_rows(payload))
    conn.close()
    return month, batch


def main(months=None):
    import sqlite3
    OUT.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(f"file:{DATASET}?mode=ro&immutable=1", uri=True)
    total = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    max_id = conn.execute("SELECT MAX(id) FROM chunks").fetchone()[0]
    conn.close()
    print(f"chunks={total} max_id={max_id}", flush=True)

    started = time.time()
    step = 20000
    tasks = []
    if months:
        for m in months:
            for lo in range(0, max_id + 1, step):
                tasks.append((lo, lo + step, m))
    else:
        for lo in range(0, max_id + 1, step):
            tasks.append((lo, lo + step, None))

    written = files = 0
    with Pool(processes=max(2, (os.cpu_count() or 4) - 1)) as pool:
        for i, (month, batch) in enumerate(pool.imap_unordered(worker, tasks, chunksize=1)):
            if batch:
                table = pa.Table.from_pylist(batch, schema=SCHEMA)
                pq.write_table(table, OUT / f"part-{i:04d}.parquet", compression="zstd")
                written += table.num_rows
                files += 1
            if (i + 1) % 25 == 0:
                print(f"  {i+1}/{len(tasks)} tasks, {written:,} rows, {time.time()-started:.0f}s", flush=True)

    print(f"\nDONE rows={written:,} files={files} elapsed={time.time()-started:.1f}s")


if __name__ == "__main__":
    main(sys.argv[1:] or None)
