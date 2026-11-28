#!/usr/bin/env python3
"""ADR-07 third-party cross-check: Hikyuu's KDJ / MA60 against the rebuild.

Hikyuu 3.0.0 (macosx arm64 wheel) is installed in a throwaway virtualenv and
fed exactly the effective, dynamically adjusted bars the rebuild uses for the
same security (`stock.set_kdata_from_df` + `get_kdata`).  KDJ is compared on
its native parameters (9, 3, 3); MA60 is compared against `bbi_indicators`'
plain 60-bar mean.

The check is limited to a sample: Hikyuu keeps one in-memory KData per Stock,
so the whole 14.15M-row panel is out of scope for a wheel-based tool.

Usage:  /tmp/hk-venv/bin/python rebuild/hikyuu_crosscheck.py
"""
from __future__ import annotations

import json
import pathlib
import sys

import numpy as np
import pandas as pd

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

import indicators as I  # noqa: E402

EVIDENCE = ROOT / "evidence"
SCALE = 10_000
SECURITIES = 24
TAIL = 250


def main():
    import hikyuu as h

    panel = I.load()
    table = I.compute(panel, "full")
    sid = panel.arrays["sid"]
    starts = np.concatenate([[0], np.cumsum(np.bincount(sid, minlength=len(panel.securities)))])
    rows = []
    for ordinal in range(len(panel.securities)):
        a, b = starts[ordinal], starts[ordinal + 1]
        if b - a < 400:
            continue
        window = slice(a, b)
        suspended = panel.arrays["suspended"][window] == 1
        close = panel.arrays["close"][window].astype(np.float64) / SCALE * panel.arrays["adj_factor"][window]
        high = panel.arrays["high"][window].astype(np.float64) / SCALE * panel.arrays["adj_factor"][window]
        low = panel.arrays["low"][window].astype(np.float64) / SCALE * panel.arrays["adj_factor"][window]
        keep = (~suspended) & np.isfinite(close) & (close > 0) & np.isfinite(high) & np.isfinite(low)
        if keep.sum() < 400:
            continue
        rows.append((ordinal, a, np.nonzero(keep)[0]))
        if len(rows) >= SECURITIES:
            break

    comparisons, worst = [], {"j": 0.0, "k": 0.0, "d": 0.0, "ma60": 0.0}
    counts = {"bars": 0, "over_1e-9": 0, "over_1e-8": 0, "worst_case": None}
    for ordinal, a, positions in rows:
        security = panel.securities[ordinal]
        dates = [panel.calendar[panel.arrays["date"][a + offset]] for offset in positions]
        close = panel.arrays["close"][a + positions].astype(np.float64) / SCALE * panel.arrays["adj_factor"][a + positions]
        high = panel.arrays["high"][a + positions].astype(np.float64) / SCALE * panel.arrays["adj_factor"][a + positions]
        low = panel.arrays["low"][a + positions].astype(np.float64) / SCALE * panel.arrays["adj_factor"][a + positions]
        frame = pd.DataFrame({"datetime": pd.to_datetime(dates), "open": close, "high": high, "low": low,
                              "close": close, "amount": np.full(len(close), 1.0), "volume": np.full(len(close), 1.0)})
        code = security["security_id"].split("_")[2]
        market = "SH" if security["security_id"].split("_")[1] == "SSE" else "SZ"
        stock = h.Stock(market, code, security.get("name") or code)
        stock.set_kdata_from_df(frame)
        kd = stock.get_kdata(h.Query(0))
        hk, hd, hj = h.KDJ(kd, 9, 3, 3)
        hma = h.MA(kd.close, 60)
        ours = table
        idx = a + positions
        compare = ours["status"][idx] == I.STATUS_KNOWN
        if not compare.any():
            continue
        hj = np.asarray(hj, dtype=np.float64)[compare]
        hk = np.asarray(hk, dtype=np.float64)[compare]
        hd = np.asarray(hd, dtype=np.float64)[compare]
        hma = np.asarray(hma, dtype=np.float64)[compare]
        oj, ok, od = ours["j"][idx][compare], ours["k"][idx][compare], ours["d"][idx][compare]
        oma = ours["ma60"][idx][compare]
        delta = {"j": float(np.max(np.abs(oj - hj))), "k": float(np.max(np.abs(ok - hk))),
                 "d": float(np.max(np.abs(od - hd))), "ma60": float(np.max(np.abs(oma - hma)))}
        for key, value in delta.items():
            worst[key] = max(worst[key], value)
        gaps = np.abs(oj - hj)
        counts["bars"] += int(compare.sum())
        counts["over_1e-9"] += int((gaps > 1e-9).sum())
        counts["over_1e-8"] += int((gaps > 1e-8).sum())
        if counts["worst_case"] is None or delta["j"] > counts["worst_case"]["max_abs_j"]:
            position = int(np.argmax(gaps))
            counts["worst_case"] = {"security_id": security["security_id"],
                                    "date": dates[int(np.nonzero(compare)[0][position])],
                                    "max_abs_j": round(delta["j"], 10),
                                    "hikyuu_j": float(hj[position]), "rebuild_j": float(oj[position])}
        comparisons.append({"security_id": security["security_id"], "bars": int(compare.sum()),
                            "first": dates[compare.argmax()], "last": dates[-1],
                            "max_abs_delta": {k: round(v, 10) for k, v in delta.items()}})

    payload = {
        "framework": "hikyuu",
        "wheel": "hikyuu-3.0.0-py3-none-macosx_11_0_arm64.whl (from mirror, 53.4 MB)",
        "runtime": f"python {sys.version.split()[0]} in /tmp/hk-venv (numpy, pandas, sqlalchemy, matplotlib, seaborn, bokeh, pyecharts)",
        "scope": f"{len(comparisons)} securities x every known bar, adjusted effective bars fed through set_kdata_from_df",
        "parameters": {"kdj": [9, 3, 3], "ma60": 60},
        "comparisons": comparisons,
        "worst_abs_delta": {k: round(v, 10) for k, v in worst.items()},
        "counts": counts,
        "tolerance": 1e-6,
        "passed": all(value < 1e-6 for value in worst.values()),
        "note": "Hikyuu keeps one KData per Stock object, so the full 14.15M-row panel is out of scope; "
                "this is a sample cross-check on the same series the rebuild consumes.",
    }
    EVIDENCE.mkdir(exist_ok=True)
    (EVIDENCE / "17_hikyuu.json").write_text(json.dumps(payload, ensure_ascii=False, indent=1))
    print(json.dumps({"securities": len(comparisons), "worst": payload["worst_abs_delta"], "passed": payload["passed"]}))
    return 0 if payload["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
