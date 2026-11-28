#!/usr/bin/env python3
"""B5: independent cross-check against the Tongdaxin (TDX) daily bars.

TDX ships unadjusted 32-byte daily records (date, open, high, low, close,
amount, volume).  Two checks:
  1. raw prices must agree with the dataset the replay actually used;
  2. BBI/MA60 recomputed from TDX bars must match the replay's series inside a
     window with no corporate action, where a constant adjustment cancels.
"""
from __future__ import annotations

import json
import pathlib
import struct
import sys
from decimal import Decimal

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
TDX = pathlib.Path.home() / "Downloads" / "hsjday"
RECORD = struct.Struct("<IIIIIfII")


def read_day(path):
    """date -> (open, high, low, close, volume) in yuan, raw (never adjusted)."""
    payload = pathlib.Path(path).read_bytes()
    out = {}
    for offset in range(0, len(payload) - RECORD.size + 1, RECORD.size):
        day, open_, high, low, close, _amount, volume, _ = RECORD.unpack_from(payload, offset)
        iso = f"{day // 10000:04d}-{day // 100 % 100:02d}-{day % 100:02d}"
        out[iso] = (open_ / 100, high / 100, low / 100, close / 100, volume)
    return out


def day_file(security_id, market, code_dotted):
    """CN_A_SH_600000_19991110 / VENDOR_IDENTITY_SSE_601288_... -> hsjday/sh/lday/sh600000.day."""
    folder = {"SSE": "sh", "SZSE": "sz", "BSE": "bj"}.get(market)
    if not folder:
        return None
    code = code_dotted.split(".")[0]
    if not code.isdigit():
        return None
    path = TDX / folder / "lday" / f"{folder}{code}.day"
    return path if path.exists() else None


def main():
    sys.path.insert(0, str(HERE))
    import indicators as I

    panel = I.load()
    calendar = panel.calendar
    meta = {row["security_id"]: row for row in panel.securities}
    arrays = panel.arrays

    sample, checked, mismatches = [], 0, []
    seen = set()
    for ordinal, row in enumerate(panel.securities):
        path = day_file(row["security_id"], row["market"], row["code"])
        if path is None:
            continue
        bars = read_day(path)
        rows = np.nonzero(arrays["sid"] == ordinal)[0]
        if len(rows) < 100:
            continue
        step = max(1, len(rows) // 150)
        for position in rows[::step]:  # ~150 observations per security keeps the scan cheap
            day = calendar[int(arrays["date"][position])]
            if day not in bars:
                continue
            checked += 1
            dataset_close = int(arrays["close"][position]) / 10_000
            tdx_close = bars[day][3]
            if abs(dataset_close - tdx_close) > 0.005:
                mismatches.append({"security_id": row["security_id"], "date": day,
                                   "dataset": dataset_close, "tdx": tdx_close})
        if len(sample) < 6 and row["security_id"] not in seen:
            seen.add(row["security_id"])
            sample.append((row["security_id"], bars, rows))
        if checked > 90_000:
            break

    report = {"checked_points": checked, "mismatch_count": len(mismatches),
              "mismatch_examples": mismatches[:10], "sample_securities": [item[0] for item in sample]}

    # Indicator check inside a window with a flat adjustment factor.
    def bbi_ma60(values):
        def ma(window):
            return np.convolve(values, np.ones(window) / window, mode="valid")
        ma3, ma6, ma12, ma24 = ma(3), ma(6), ma(12), ma(24)
        length = min(len(ma3), len(ma6), len(ma12), len(ma24))
        bbi = (ma3[-length:] + ma6[-length:] + ma12[-length:] + ma24[-length:]) / 4
        return bbi, ma(60)

    indicator_checks = []
    for security_id, bars, rows in sample:
        days = [calendar[int(arrays["date"][position])] for position in rows]
        adj = np.array([arrays["adj_factor"][position] for position in rows])
        closes = np.array([int(arrays["close"][position]) / 10_000 for position in rows])
        tdx_closes = np.array([bars[day][3] if day in bars else np.nan for day in days])
        # Walk to a stretch of 80 sessions where the adjustment factor is constant.
        for start in range(90, len(days) - 90, 40):
            window = slice(start - 80, start + 1)
            if not np.all(np.isfinite(tdx_closes[window])):
                continue
            if len(set(np.round(adj[window], 12))) != 1:
                continue
            tdx_bbi, tdx_ma60 = bbi_ma60(tdx_closes[:start + 1])
            d_bbi, d_ma60 = bbi_ma60(closes[:start + 1])
            factor = adj[start]
            ref_bbi, ref_ma60 = d_bbi[-1] * factor, d_ma60[-1] * factor
            mine_bbi, mine_ma60 = tdx_bbi[-1] * factor, tdx_ma60[-1] * factor
            indicator_checks.append({
                "security_id": security_id, "date": days[start],
                "bbi_tdx_vs_dataset_rel": float(abs(mine_bbi - ref_bbi) / ref_bbi),
                "ma60_tdx_vs_dataset_rel": float(abs(mine_ma60 - ref_ma60) / ref_ma60)})
            if sum(1 for c in indicator_checks if c["security_id"] == security_id) >= 3:
                break
        if len({c["security_id"] for c in indicator_checks}) >= 6:
            break

    worst = max((max(row["bbi_tdx_vs_dataset_rel"], row["ma60_tdx_vs_dataset_rel"])
                 for row in indicator_checks), default=None)
    report["indicator_checks"] = indicator_checks
    report["worst_relative_difference"] = worst
    report["within_1e-6"] = bool(worst is not None and worst < 1e-6)
    (HERE / "out" / "b5-tdx.json").write_text(json.dumps(report, ensure_ascii=False, indent=1))
    print(json.dumps({key: report[key] for key in ("checked_points", "mismatch_count", "worst_relative_difference", "within_1e-6")}))
    print("mismatch examples:", mismatches[:3])
    return 0 if report["within_1e-6"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
