"""B1 归因：判定聚宽回传的 signals 用的是哪一种 KDJ 口径。

冻结规格（`BBI-MA60双均线短期回调策略.md:132`）：
    RSV = (C - LLV(L,9)) / (HHV(H,9) - LLV(L,9)) * 100
即 HHV/LLV 取**最高价/最低价**。

本脚本用数据集独立重算两种口径，与回传文件的 j / buy_flag 比较，给出：
  * `high_low`：口径与规格一致（引擎默认）
  * `close`   ：HHV(C,9)/LLV(C,9)，常见实现错误

输出 `evidence/b1_attribution.json`。只做归因，不判定引擎对错。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import pathlib
import random
import sys

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "joinquant"))

import importlib.util

_spec = importlib.util.spec_from_file_location("bc", ROOT / "joinquant" / "b_compare.py")
bc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bc)

J_THRESHOLD = -13.0


def sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def kdj(close: np.ndarray, high: np.ndarray, low: np.ndarray, rsv_from: str) -> np.ndarray:
    k = d = 50.0
    j = np.full(close.shape, np.nan)
    for i in range(close.shape[0]):
        lo = max(0, i - 8)
        hh = (close if rsv_from == "close" else high)[lo:i + 1].max()
        ll = (close if rsv_from == "close" else low)[lo:i + 1].min()
        if hh > ll:
            rsv = (close[i] - ll) / (hh - ll) * 100.0
            k = 2.0 / 3.0 * k + 1.0 / 3.0 * rsv
            d = 2.0 / 3.0 * d + 1.0 / 3.0 * k
            j[i] = 3.0 * k - 2.0 * d
    return j


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--codes", type=int, default=25)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", default=str(ROOT / "evidence" / "b1_attribution.json"))
    args = ap.parse_args()

    directory = pathlib.Path(args.dir).expanduser()
    signals = directory / "jq_signals.csv"
    rows = []
    for r in csv.DictReader(signals.open()):
        try:
            float(r["j"]); float(r["bbi"]); float(r["ma60"]); int(r["buy_flag"])
        except ValueError:
            continue
        rows.append(r)
    by_code: dict[str, list] = {}
    for r in rows:
        by_code.setdefault(r["code"], []).append(r)
    codes = random.Random(args.seed).sample(sorted(by_code), min(args.codes, len(by_code)))

    panel = bc.Panel()
    result = {
        "signals_file": str(signals),
        "signals_sha256": sha256(signals),
        "codes_sampled": len(codes),
        "rows_sampled": 0,
        "modes": {},
    }
    for mode in ("high_low", "close"):
        j_err, flag_ok, n = [], 0, 0
        for code in codes:
            frame = panel.series(code)
            if frame is None:
                continue
            c = frame["close"] * frame["adj"]
            h = frame["high"] * frame["adj"]
            l = frame["low"] * frame["adj"]
            j = kdj(c, h, l, "close" if mode == "close" else "high_low")
            index = {d: i for i, d in enumerate(frame["dates"])}
            for r in by_code[code]:
                i = index.get(r["date"])
                if i is None or not np.isfinite(j[i]):
                    continue
                n += 1
                j_err.append(abs(float(r["j"]) - j[i]))
                local_flag = int(float(r["bbi"]) > float(r["ma60"]) and j[i] < J_THRESHOLD)
                flag_ok += local_flag == int(r["buy_flag"])
        err = np.asarray(j_err)
        result["rows_sampled"] = n
        result["modes"][mode] = {
            "rows": n,
            "median_abs_j_error": float(np.median(err)),
            "p90_abs_j_error": float(np.percentile(err, 90)),
            "j_within_1.5": float((err < 1.5).mean()),
            "buy_flag_agreement": flag_ok / n,
        }

    best = max(result["modes"], key=lambda m: result["modes"][m]["buy_flag_agreement"])
    result["detected_rsv_source"] = "high_low" if best == "high_low" else "close"
    result["verdict"] = (
        "回传文件与规格口径一致" if best == "high_low"
        else "回传文件按收盘价取 HHV/LLV，与冻结规格（高低价）不一致"
    )
    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=1))
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
