#!/usr/bin/env python3
"""Equivalence regression for the KDJ dual-mode switch.

Three independent checks, in increasing order of scope:

1. `ref_vs_panel_sample`  the reference Decimal implementation
   (`lqw.v04_strategy.bbi_indicators`, the code the delivered engine actually
   ran) is called on rows fetched from the original dataset for sampled
   (security, date) pairs; the result is compared with the vectorised panel in
   both KDJ modes.
2. `ref_vs_panel_market`   the same comparison for one whole session
   (all securities), which is the unit the funnel works in.
3. `mode_vs_mode`          full-history recursion against the legacy
   window-restart semantics over the entire dataset, i.e. how large the
   artefact is and whether it can flip a signal.

The old engine restarts K=D=50 on the first bar of the trailing 80-effective-
bar window (mode `window_restart_50`), so check 1 with that mode is the literal
"same code, same numbers" test; check 1 with `full` measures the deliberate
specification change (ADR-05).

Output: evidence/13_kdj_equivalence.json
"""
from __future__ import annotations

import json
import pathlib
import random
import sys
import time

import numpy as np

import os
HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
SOURCE = pathlib.Path(os.environ.get("ASHARE_SOURCE_ROOT", str(ROOT.parent)))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "code"))
sys.path.insert(0, str(SOURCE))

import audit_lib  # noqa: E402  independent raw-data reader
import indicators as I  # noqa: E402
from lqw.v04_strategy import bbi_indicators  # noqa: E402  reference implementation

SCALE = 10_000
J_THRESHOLD = -13.0


def _money(value):
    """Fixed point -> shortest exact decimal string (source has <= 2 dp)."""
    text = f"{value / SCALE:.4f}".rstrip("0").rstrip(".")
    return text or "0"


def reference(rows, day, basis="adjusted"):
    return bbi_indicators(rows, day, price_basis=basis)


def panel_row(panel, sid_ordinal, day_ordinal):
    ids = np.nonzero(panel.arrays["sid"] == sid_ordinal)[0]
    days = panel.arrays["date"][ids]
    position = np.searchsorted(days, day_ordinal)
    if position < len(days) and days[position] == day_ordinal:
        return int(ids[position])
    return None


def check_sample(panel, table, samples, conn):
    """Reference vs panel for explicit (security, date) pairs."""
    out = {"points": 0, "max_abs_diff": {"full": {}, "window_restart_50": {}}, "mismatch": {}}
    for mode in ("full", "window_restart_50"):
        out["max_abs_diff"][mode] = {"j": 0.0, "bbi": 0.0, "ma60": 0.0}
        out["mismatch"][mode] = {"j": 0, "bbi": 0, "ma60": 0, "signal": 0}
    rows_detail = []
    for security_id, day in samples:
        ordinal = panel.meta["security_index"][security_id]
        day_ordinal = panel.meta["calendar_index"][day]
        row_id = panel_row(panel, ordinal, day_ordinal)
        if row_id is None:
            continue
        raw = audit_lib.bars(security_id, end=day, conn=conn)
        raw = [r for r in raw if r.get("suspended") is not True][-80:]
        if len(raw) < 60:
            continue
        expected = reference(raw, day)
        if expected["status"] == "warmup":
            continue
        # The reference divides the whole window by the signal-day adjustment
        # anchor, so its BBI/MA60 are in raw-price units. Multiply back to the
        # globally adjusted units the panel stores (the anchor cancels in every
        # comparison, so only the reported level is affected).
        anchor = float(raw[-1]["adj_factor"])
        expected = dict(expected)
        for name in ("bbi", "ma60"):
            if expected[name] is not None:
                expected[name] = str(float(expected[name]) * anchor)
        out["points"] += 1
        for mode in ("full", "window_restart_50"):
            if table[mode]["status"][row_id] == I.STATUS_WARMUP:
                out["mismatch"][mode]["j"] += 1
                continue
            for name, actual in (("j", table[mode]["j"][row_id]), ("bbi", table[mode]["bbi"][row_id]),
                                 ("ma60", table[mode]["ma60"][row_id])):
                want = expected[name]
                if want is None:
                    continue
                diff = abs(float(actual) - float(want))
                out["max_abs_diff"][mode][name] = max(out["max_abs_diff"][mode][name], diff)
                if diff > 1e-9 * max(1.0, abs(float(want))):
                    out["mismatch"][mode][name] += 1
            hit = bool(float(table[mode]["bbi"][row_id]) > float(table[mode]["ma60"][row_id])
                       and float(table[mode]["j"][row_id]) < J_THRESHOLD)
            want_hit = bool(float(expected["bbi"]) > float(expected["ma60"]) and float(expected["j"]) < J_THRESHOLD)
            if hit != want_hit:
                out["mismatch"][mode]["signal"] += 1
                rows_detail.append({"security_id": security_id, "date": day, "mode": mode,
                                    "reference_j": expected["j"], "panel_j": float(table[mode]["j"][row_id]),
                                    "reference_hit": want_hit, "panel_hit": hit})
    out["signal_disagreements"] = rows_detail[:20]
    return out


def check_market(panel, table, day):
    """Reference vs panel for every security on one session."""
    day_ordinal = panel.meta["calendar_index"][day]
    rows = panel.day_slice(day_ordinal)
    out = {"date": day, "securities": int(len(rows)), "different": {"full": 0, "window_restart_50": 0},
           "max_abs_j_diff": {"full": 0.0, "window_restart_50": 0.0},
           "signal_flips": {"full": 0, "window_restart_50": 0}, "checked": 0}
    for mode in ("full", "window_restart_50"):
        pass
    for row_id in rows:
        ordinal = int(panel.arrays["sid"][row_id])
        ids = np.nonzero(panel.arrays["sid"] == ordinal)[0]
        position = np.searchsorted(panel.arrays["date"][ids], day_ordinal)
        if position >= len(ids) or panel.arrays["date"][ids[position]] != day_ordinal:
            continue
        if panel.arrays["suspended"][row_id] == 1:
            continue
        history = ids[:position + 1]
        history = history[panel.arrays["suspended"][history] != 1][-80:]
        if len(history) < 60:
            continue
        day_string = panel.calendar[day_ordinal]
        raw = [{"date": panel.calendar[int(panel.arrays["date"][r])],
                "security_id": panel.securities[ordinal]["security_id"],
                "high": _money(panel.arrays["high"][r]), "low": _money(panel.arrays["low"][r]),
                "close": _money(panel.arrays["close"][r]),
                "adj_factor": repr(float(panel.arrays["adj_factor"][r])),
                "suspended": False} for r in history]
        expected = reference(raw, day_string)
        if expected["status"] != "known":
            continue
        out["checked"] += 1
        for mode in ("full", "window_restart_50"):
            actual = float(table[mode]["j"][row_id])
            diff = abs(actual - float(expected["j"]))
            out["max_abs_j_diff"][mode] = max(out["max_abs_j_diff"][mode], diff)
            if diff > 1e-8:
                out["different"][mode] += 1
            hit = bool(float(table[mode]["bbi"][row_id]) > float(table[mode]["ma60"][row_id]) and actual < J_THRESHOLD)
            want_hit = bool(float(expected["bbi"]) > float(expected["ma60"]) and float(expected["j"]) < J_THRESHOLD)
            out["signal_flips"][mode] += int(hit != want_hit)
    return out


def mode_vs_mode(panel, full, window):
    """Whole-dataset comparison of the two KDJ specifications."""
    knowable = (full["status"] == I.STATUS_KNOWN) & (window["status"] == I.STATUS_KNOWN)
    defined = knowable & ~np.isnan(full["j"]) & ~np.isnan(window["j"])
    diff = np.abs(full["j"][defined] - window["j"][defined])
    order = np.argsort(diff)[-5:][::-1]
    index_map = np.nonzero(defined)[0]
    outliers = [{"security_id": panel.securities[int(panel.arrays["sid"][index_map[i]])]["security_id"],
                 "date": panel.calendar[int(panel.arrays["date"][index_map[i]])],
                 "j_full": float(full["j"][index_map[i]]), "j_window": float(window["j"][index_map[i]]),
                 "diff": float(diff[i])} for i in order]
    hit_full = (full["bbi"] > full["ma60"]) & (full["j"] < J_THRESHOLD) & defined
    hit_window = (window["bbi"] > window["ma60"]) & (window["j"] < J_THRESHOLD) & defined
    flips = np.nonzero(hit_full != hit_window)[0]
    near = defined & (np.abs(full["j"] - J_THRESHOLD) < 1e-6) & (hit_full != hit_window)
    return {
        "compared_rows": int(defined.sum()),
        "max_abs_j_diff": float(diff.max()) if len(diff) else None,
        "p50_abs_j_diff": float(np.percentile(diff, 50)) if len(diff) else None,
        "p999_abs_j_diff": float(np.percentile(diff, 99.9)) if len(diff) else None,
        "signal_flips": int(len(flips)),
        "signal_flips_near_threshold": int(near.sum()),
        "full_hits": int(hit_full.sum()), "window_hits": int(hit_window.sum()),
        "outliers": outliers,
        "flip_examples": [{"security_id": panel.securities[int(panel.arrays["sid"][i])]["security_id"],
                           "date": panel.calendar[int(panel.arrays["date"][i])],
                           "j_full": float(full["j"][i]), "j_window": float(window["j"][i])}
                          for i in flips[:10]],
    }


def main():
    started = time.time()
    panel = I.load()
    panel.meta["security_index"] = {row["security_id"]: i for i, row in enumerate(panel.securities)}
    panel.meta["calendar_index"] = {day: i for i, day in enumerate(panel.calendar)}
    full = I.compute(panel, "full")
    window = I.compute(panel, "window_restart_50")
    print(f"indicators ready {time.time()-started:.0f}s", flush=True)

    random.seed(20261031)
    studies = [row for row in panel.securities if row["board"] in {"SH_MAIN", "SZ_MAIN", "SH_STAR", "SZ_GEM", "SZ_BSE"}]
    picked = random.sample(studies, 40)
    closings = [day for day in panel.calendar if "2012-03-01" <= day <= "2026-09-30"]
    samples = []
    for row in picked:
        for day in random.sample(closings, 8):
            samples.append((row["security_id"], day))

    conn = audit_lib.connect()
    result = {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
              "reference": "lqw.v04_strategy.bbi_indicators (Decimal, window_restart_50)",
              "sample": None, "market": [], "modes": None}
    result["sample"] = check_sample(panel, {"full": full, "window_restart_50": window}, samples, conn)
    print("sample done", json.dumps(result["sample"]["max_abs_diff"], ensure_ascii=False), flush=True)
    for day in ("2015-06-15", "2021-11-01", "2026-09-25"):
        if day in panel.meta["calendar_index"]:
            result["market"].append(check_market(panel, {"full": full, "window_restart_50": window}, day))
            print("market", day, result["market"][-1]["signal_flips"], flush=True)
    result["modes"] = mode_vs_mode(panel, full, window)
    result["elapsed_seconds"] = round(time.time() - started, 1)
    path = ROOT / "evidence" / "13_kdj_equivalence.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=1))
    print(json.dumps({k: result[k] for k in ("sample", "modes")}, ensure_ascii=False, indent=1)[:2500])
    print("wrote", path)


if __name__ == "__main__":
    main()
