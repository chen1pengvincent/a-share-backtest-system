#!/usr/bin/env python3
"""Scan raw Tushare provider-ledger bodies and report significant decimal places.

Reads the raw HTTP response bodies (not the normalized receipt.result.rows),
verifies each body's sha256, and counts significant decimal digits per field.
The trailing-zero-insensitive count answers "how many decimals does the API
actually provide", independent of JSON formatting.

Writes evidence/tushare_precision_scan.json.
"""
from __future__ import annotations

import collections
import decimal
import hashlib
import json
import os
import sys
from pathlib import Path

LEDGER = Path(os.environ.get(
    "TS_LEDGER",
    str(Path(__file__).resolve().parents[2] / "data" / "provider-ledgers" / "cn-historical-a"),
))

APIS = {
    "daily": ["open", "high", "low", "close", "pre_close", "change", "pct_chg", "vol", "amount"],
    "adj_factor": ["adj_factor"],
    "daily_basic": ["turnover_rate", "turnover_rate_f", "volume_ratio", "pe", "pe_ttm", "pb",
                    "ps", "ps_ttm", "dv_ratio", "dv_ttm", "total_share", "float_share",
                    "free_share", "total_mv", "circ_mv"],
    "index_daily": ["open", "high", "low", "close", "pre_close", "change", "pct_chg", "vol", "amount"],
    "stk_limit": ["up_limit", "down_limit"],
    "fund_daily": ["open", "high", "low", "close", "pre_close", "change", "pct_chg", "vol", "amount"],
}

def sig_decimals(x) -> int:
    """Number of significant decimal digits, trailing zeros stripped."""
    d = decimal.Decimal(str(x))
    s = format(d, "f")
    if "." not in s:
        return 0
    frac = s.split(".", 1)[1].rstrip("0")
    return len(frac)

def main() -> int:
    counts = collections.defaultdict(collections.Counter)
    max_dec = collections.defaultdict(int)
    examples = collections.defaultdict(list)
    # Key by (api, field): daily.close and index_daily.close have different precision.
    rows = collections.Counter()
    receipts = collections.Counter()
    bad_sha = 0
    bad_rows = 0
    non_numeric = collections.Counter()
    files = 0
    for p in sorted((LEDGER / "receipts").glob("*.json")):
        try:
            rec = json.loads(p.read_text())
        except Exception as e:
            print(f"skip receipt {p}: {e}", file=sys.stderr)
            continue
        api = (rec.get("call") or {}).get("api")
        if api not in APIS:
            continue
        body_path = LEDGER / rec["body_path"]
        raw = body_path.read_bytes()
        want = rec.get("body_sha256") or (rec.get("result") or {}).get("response_sha256")
        if want and hashlib.sha256(raw).hexdigest() != want:
            bad_sha += 1
            print(f"sha mismatch {p}", file=sys.stderr)
            continue
        try:
            body = json.loads(raw)
        except Exception as e:
            print(f"bad json {p}: {e}", file=sys.stderr)
            continue
        data = body.get("data") or {}
        fields = data.get("fields") or []
        items = data.get("items") or []
        if not items:
            continue
        files += 1
        receipts[api] += 1
        rows[api] += len(items)
        expected = (rec.get("result") or {}).get("row_count")
        if expected is not None and expected != len(items):
            bad_rows += 1
        idx = {name: i for i, name in enumerate(fields)}
        for row in items:
            for name in APIS[api]:
                j = idx.get(name)
                if j is None or j >= len(row):
                    continue
                v = row[j]
                if v is None or v == "":
                    continue
                try:
                    n = sig_decimals(v)
                except Exception:
                    non_numeric[name] += 1
                    continue
                key = f"{api}.{name}"
                counts[key][n] += 1
                if n > max_dec[key]:
                    max_dec[key] = n
                    examples[key] = [str(v)]
                elif n == max_dec[key] and len(examples[key]) < 5 and str(v) not in examples[key]:
                    examples[key].append(str(v))
    out = {
        "ledger": str(LEDGER),
        "files_scanned": files,
        "bad_sha256": bad_sha,
        "bad_row_count": bad_rows,
        "receipts": dict(receipts),
        "rows": dict(rows),
        "fields": {
            name: {
                "max_significant_decimals": max_dec[name],
                "distribution": {str(k): v for k, v in sorted(counts[name].items())},
                "examples_at_max": examples[name],
                "non_numeric": non_numeric[name],
            }
            for name in sorted(counts)
        },
    }
    outp = Path("evidence/tushare_precision_scan.json")
    outp.parent.mkdir(exist_ok=True)
    outp.write_text(json.dumps(out, ensure_ascii=False, indent=2))
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 1 if (bad_sha or bad_rows) else 0

if __name__ == "__main__":
    raise SystemExit(main())
