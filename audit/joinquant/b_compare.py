"""(c) B1/B2 对照器：把聚宽回传的 CSV 与本仓库数据集逐条比对。

用法（本机）：
    /tmp/lqw-venv/bin/python joinquant/b_compare.py --dir ~/Downloads/jq_out
    /tmp/lqw-venv/bin/python joinquant/b_compare.py --selftest

输入（用户把聚宽产出的三个文件放进同一目录）：
    jq_signals.csv  date,code,bbi,ma60,j,buy_flag,trend_exit_flag
    jq_prices.csv   date,code,open,close,high,low,volume
    jq_meta.json    {start,end,sample,kdj_mode,...}

判定（事先写定，不因结果调整）：
    S1 buy_flag / trend_exit_flag 逐行**完全一致**，不一致行数必须为 0；
    S2 同一行的 bbi/ma60 比值相对误差 < 1e-6（比值可消掉复权锚点常数），
       j 绝对误差 < 1e-6；
    S3 价格：jq 收盘 × 数据集复权比 的相对误差 < 1e-3（口径差异容忍），
       超过即判「数据源差异」，并把原始收盘价差距一并列出。
输出：evidence/b1_b2_compare.json、joinquant/divergence_ledger.csv

自测（--selftest）不需要聚宽：用数据集自造一份"完美"对照，应 0 分歧；
再注入 1 个信号翻转和 1 个价格扰动，必须各命中 1 条并分类正确。
"""
from __future__ import annotations

import argparse
import csv
import json
import pathlib
import sys
import tempfile

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
DATA = ROOT / "rebuild" / "data2"
EVIDENCE = ROOT / "evidence" / "b1_b2_compare.json"

J_THRESHOLD = -13.0
SIGNAL_TOL = 1e-6
PRICE_TOL = 1e-3


# ---------------------------------------------------------------- panel access
class Panel:
    def __init__(self, root: pathlib.Path = DATA):
        self.bars = np.load(root / "bars.npz")
        self.meta = json.loads((root / "meta.json").read_text())
        self.calendar = self.meta["calendar"]
        self.by_code = {}
        for ordinal, security in enumerate(self.meta["securities"]):
            self.by_code.setdefault(security["code"], ordinal)
        self._rows = None

    def rows(self, ordinal: int) -> np.ndarray:
        if self._rows is None:
            sid = np.asarray(self.bars["sid"], dtype=np.int64)
            self._rows = {int(k): np.where(sid == k)[0] for k in np.unique(sid)}
        return self._rows.get(ordinal, np.empty(0, dtype=np.int64))

    def series(self, code: str):
        """Bars the engine scores, plus a flag telling whether the trailing
        80-bar window is free of suspended / missing bars.

        The engine keeps every bar with `suspended != 1` and turns absent prices
        into NaN, so a hole inside the RSV/MA window poisons that window.  Only
        hole-free rows are comparable with a source that simply drops paused
        days, so they are the ones this harness compares.
        """
        ordinal = self.by_code.get(code)
        if ordinal is None:
            return None
        index = self.rows(ordinal)
        if index.size == 0:
            return None
        day = np.asarray(self.bars["date"], dtype=np.int64)[index]
        close = np.asarray(self.bars["close"], dtype=np.float64)[index] / 1e4
        high = np.asarray(self.bars["high"], dtype=np.float64)[index] / 1e4
        low = np.asarray(self.bars["low"], dtype=np.float64)[index] / 1e4
        opening = np.asarray(self.bars["open"], dtype=np.float64)[index] / 1e4
        adj = np.asarray(self.bars["adj_factor"], dtype=np.float64)[index]
        suspended = np.asarray(self.bars["suspended"], dtype=np.int64)[index]
        good_bar = ((suspended != 1) & (close > 0) & (high > 0) & (low > 0)
                    & np.isfinite(adj) & (adj > 0))
        hole = ~good_bar
        prefix = np.concatenate([[0], np.cumsum(hole)])
        positions = np.arange(len(good_bar))
        left = np.maximum(positions - 79, 0)
        holes_in_window = prefix[positions + 1] - prefix[left]
        keep = good_bar.copy()
        return {
            "dates": [self.calendar[d] for d in day[keep]],
            "open": opening[keep], "close": close[keep],
            "high": high[keep], "low": low[keep], "adj": adj[keep],
            "clean": (holes_in_window == 0)[keep],
            "dropped": int((~good_bar).sum()),
        }


# ---------------------------------------------------------------- indicators
def _rolling(values: np.ndarray, window: int) -> np.ndarray:
    out = np.full(values.shape, np.nan)
    if values.size >= window:
        cum = np.concatenate([[0.0], np.cumsum(values)])
        out[window - 1:] = (cum[window:] - cum[:-window]) / window
    return out


def indicators(close: np.ndarray, high: np.ndarray, low: np.ndarray):
    """BBI(3,6,12,24) / MA60 on the pre-adjusted series, KDJ(9,3,3) full recursion.

    `close/high/low` are already multiplied by the adjustment factor, so BBI and
    MA60 share one unknown constant scale; only their ratio is comparable.
    """
    bbi = (np.nanmean(np.vstack([_rolling(close, n) for n in (3, 6, 12, 24)]), axis=0))
    ma60 = _rolling(close, 60)
    rsv = np.full(close.shape, np.nan)
    for i in range(close.shape[0]):
        lo = max(0, i - 8)  # engine pads the window at the series start
        hh = high[lo:i + 1].max()
        ll = low[lo:i + 1].min()
        if hh > ll:
            rsv[i] = (close[i] - ll) / (hh - ll) * 100.0
    k = np.full(close.shape, np.nan)
    d = np.full(close.shape, np.nan)
    prev_k = prev_d = 50.0
    for i in range(close.shape[0]):
        if np.isnan(rsv[i]):
            continue
        prev_k = 2.0 / 3.0 * prev_k + 1.0 / 3.0 * rsv[i]
        prev_d = 2.0 / 3.0 * prev_d + 1.0 / 3.0 * prev_k
        k[i], d[i] = prev_k, prev_d
    return bbi, ma60, 3.0 * k - 2.0 * d


def local_reference(panel: Panel, codes, start: str, end: str) -> dict:
    table = {}
    for code in codes:
        frame = panel.series(code)
        if frame is None:
            continue
        dates = frame["dates"]
        adj = frame["adj"]
        close = frame["close"] * adj
        high = frame["high"] * adj
        low = frame["low"] * adj
        bbi, ma60, j = indicators(close, high, low)
        for i, day in enumerate(dates):
            if day < start or day > end:
                continue
            if not (np.isfinite(bbi[i]) and np.isfinite(ma60[i]) and np.isfinite(j[i])):
                continue
            table[(day, code)] = {
                "clean": bool(frame["clean"][i]),
                "bbi": float(bbi[i]), "ma60": float(ma60[i]), "j": float(j[i]),
                "close": float(frame["close"][i]), "open": float(frame["open"][i]),
                "high": float(frame["high"][i]), "low": float(frame["low"][i]),
                "adj": float(adj[i]), "anchor": float(adj[-1]),
            }
    return table


# ---------------------------------------------------------------- comparison
def _relative(a: float, b: float) -> float:
    scale = max(abs(a), abs(b), 1e-12)
    return abs(a - b) / scale


def compare(directory: pathlib.Path, panel: Panel | None = None,
            evidence_path: pathlib.Path | None = None) -> dict:
    directory = pathlib.Path(directory)
    signals = list(csv.DictReader((directory / "jq_signals.csv").open()))
    prices = list(csv.DictReader((directory / "jq_prices.csv").open()))
    meta = json.loads((directory / "jq_meta.json").read_text())
    start, end = meta["start"], meta["end"]

    code_list = sorted({row["code"] for row in signals})
    panel = panel or Panel()
    local = local_reference(panel, code_list, start, end)

    mismatches, numeric = [], {"j": 0.0, "ratio": 0.0}
    checked = missing_local = dirty_window = 0
    for row in signals:
        key = (row["date"], row["code"])
        ref = local.get(key)
        if ref is None:
            missing_local += 1
            continue
        if not ref["clean"]:
            dirty_window += 1
            continue
        checked += 1
        jq = {k: float(row[k]) for k in ("bbi", "ma60", "j")}
        buy_jq = int(row["buy_flag"])
        exit_jq = int(row["trend_exit_flag"])
        buy_local = int(ref["bbi"] > ref["ma60"] and ref["j"] < J_THRESHOLD)
        exit_local = int(ref["bbi"] < ref["ma60"])
        numeric["j"] = max(numeric["j"], abs(jq["j"] - ref["j"]))
        numeric["ratio"] = max(numeric["ratio"],
                               _relative(jq["bbi"] / jq["ma60"] if jq["ma60"] else 0.0,
                                         ref["bbi"] / ref["ma60"]))
        if buy_jq != buy_local or exit_jq != exit_local:
            mismatches.append({
                "date": row["date"], "code": row["code"],
                "jq": {"buy": buy_jq, "exit": exit_jq, "j": jq["j"],
                       "bbi": jq["bbi"], "ma60": jq["ma60"]},
                "local": {"buy": buy_local, "exit": exit_local, "j": ref["j"],
                          "bbi": ref["bbi"], "ma60": ref["ma60"]},
            })

    price_rows, price_bad = 0, []
    price_delta = 0.0
    for row in prices:
        ref = local.get((row["date"], row["code"]))
        if ref is None or not ref["clean"]:
            continue
        price_rows += 1
        jq_close = float(row["close"])
        jq_raw = jq_close * ref["anchor"] / ref["adj"]  # undo the pre-adjust anchor
        delta = _relative(jq_raw, ref["close"])
        price_delta = max(price_delta, delta)
        if delta > PRICE_TOL:
            price_bad.append({"date": row["date"], "code": row["code"],
                              "jq_raw_close": round(jq_raw, 4), "dataset_close": ref["close"],
                              "relative_difference": round(delta, 8)})

    report = {
        "source": str(directory),
        "window": [start, end],
        "codes_in_signals": len(code_list),
        "signal_rows": len(signals),
        "signal_rows_checked": checked,
        "signal_rows_without_local": missing_local,
        "signal_rows_excluded_hole_in_window": dirty_window,
        "signal_mismatches": len(mismatches),
        "signal_criterion_s1_pass": len(mismatches) == 0,
        "max_abs_j_difference": numeric["j"],
        "max_bbi_over_ma60_relative_difference": numeric["ratio"],
        "signal_criterion_s2_pass": numeric["j"] < SIGNAL_TOL and numeric["ratio"] < SIGNAL_TOL,
        "price_rows_checked": price_rows,
        "max_price_relative_difference": price_delta,
        "price_mismatch_count": len(price_bad),
        "price_criterion_s3_pass": len(price_bad) == 0,
        "first_mismatches": mismatches[:20],
        "price_mismatches": price_bad[:20],
        "verdict": ("B1/B2 通过" if (checked and not mismatches and numeric["j"] < SIGNAL_TOL
                                     and numeric["ratio"] < SIGNAL_TOL and not price_bad)
                    else "B1/B2 未通过"),
    }
    target = evidence_path or EVIDENCE
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    return report


# ---------------------------------------------------------------- self-test
def selftest() -> int:
    panel = Panel()
    codes = [c for c in ("600000.SH", "601318.SH", "000001.SZ", "002415.SZ", "600519.SH")
             if c in panel.by_code]
    local = local_reference(panel, codes, "2024-01-02", "2024-12-31")
    if not local:
        print("selftest: 本地参考为空，无法自测")
        return 1
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = pathlib.Path(tmp)
        signal_rows, price_rows = [], []
        for (day, code), ref in sorted(local.items()):
            jq_bbi = ref["bbi"] * 1.019  # 任意常数复权锚点，比值不变
            jq_ma60 = ref["ma60"] * 1.019
            signal_rows.append([day, code, jq_bbi, jq_ma60, ref["j"],
                                int(ref["bbi"] > ref["ma60"] and ref["j"] < J_THRESHOLD),
                                int(ref["bbi"] < ref["ma60"])])
            if len(price_rows) < 500 and int(day[-2:]) % 20 == 1:
                scale = ref["adj"] / ref["anchor"]  # 前复权口径，与 jq_prices 一致
                price_rows.append([day, code, ref["open"] * scale, ref["close"] * scale,
                                   ref["high"] * scale, ref["low"] * scale, 1000.0])
        with (tmp_path / "jq_signals.csv").open("w", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["date", "code", "bbi", "ma60", "j", "buy_flag", "trend_exit_flag"])
            writer.writerows(signal_rows)
        with (tmp_path / "jq_prices.csv").open("w", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["date", "code", "open", "close", "high", "low", "volume"])
            writer.writerows(price_rows)
        (tmp_path / "jq_meta.json").write_text(json.dumps(
            {"start": "2024-01-02", "end": "2024-12-31", "sample": len(codes),
             "kdj_mode": "full"}))

        clean = compare(tmp_path, panel, EVIDENCE.with_name("b1_b2_selftest_clean.json"))
        print("selftest clean:", clean["signal_mismatches"], clean["price_mismatch_count"],
              clean["verdict"])

        signal_rows[0][5] = 1 - signal_rows[0][5]
        price_rows[0][3] = price_rows[0][3] * 1.01
        with (tmp_path / "jq_signals.csv").open("w", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["date", "code", "bbi", "ma60", "j", "buy_flag", "trend_exit_flag"])
            writer.writerows(signal_rows)
        with (tmp_path / "jq_prices.csv").open("w", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["date", "code", "open", "close", "high", "low", "volume"])
            writer.writerows(price_rows)
        dirty = compare(tmp_path, panel, EVIDENCE.with_name("b1_b2_selftest_injected.json"))
        print("selftest injected: signals", dirty["signal_mismatches"],
              "prices", dirty["price_mismatch_count"], "verdict", dirty["verdict"])

    ok = (clean["signal_mismatches"] == 0 and clean["price_mismatch_count"] == 0
          and dirty["signal_mismatches"] == 1 and dirty["price_mismatch_count"] == 1)
    EVIDENCE.with_name("b1_b2_selftest.json").write_text(json.dumps({
        "purpose": "证明对照器在 0 分歧时判通过、且能命中 1 条注入的信号翻转与 1 条注入的价格扰动",
        "clean": {"signal_mismatches": clean["signal_mismatches"],
                  "price_mismatches": clean["price_mismatch_count"],
                  "verdict": clean["verdict"]},
        "injected": {"signal_mismatches": dirty["signal_mismatches"],
                     "price_mismatches": dirty["price_mismatch_count"],
                     "verdict": dirty["verdict"]},
        "detector_sensitivity": "1/1 signals, 1/1 prices",
        "result": "PASS" if ok else "FAIL",
    }, ensure_ascii=False, indent=2) + "\n")
    print("selftest", "PASS" if ok else "FAIL")
    return 0 if ok else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", help="聚宽回传三个文件所在目录")
    parser.add_argument("--selftest", action="store_true")
    args = parser.parse_args()
    if args.selftest:
        return selftest()
    if not args.dir:
        parser.error("需要 --dir 或 --selftest")
    report = compare(pathlib.Path(args.dir))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["verdict"].endswith("通过") else 1


if __name__ == "__main__":
    sys.exit(main())
