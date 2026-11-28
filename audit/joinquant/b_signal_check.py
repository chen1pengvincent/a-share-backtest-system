# -*- coding: utf-8 -*-
"""B1/B2: JoinQuant research-environment signal & price cross-check.

Run inside 聚宽「研究」 (free account is enough).  It recomputes the frozen
BBI-MA60 signal from JoinQuant's own prices and writes three CSVs into your
research space, which you then hand back:

    jq_signals.csv   date, code, bbi, ma60, j, buy_flag, trend_exit_flag
    jq_prices.csv    date, code, open, close, high, low, volume   (sampled days)
    jq_meta.json     window, sample size, universe file, errors

Nothing here places orders; B3 (net value parity) uses jq_backtest.py.
"""
import builtins
import json
import random

import numpy as np
import pandas as pd

import jqdata  # noqa: F401  (research environment shim)

WINDOW_START = "2023-06-01"
WINDOW_END = "2026-09-30"
SAMPLE = 400           # securities sampled from universe.csv; set None for all
SEED = 20261101
J_THRESHOLD = -13.0
WINDOW = 80


def jq_code(code):
    """000001.SZ -> 000001.XSHE ; 600000.SH -> 600000.XSHG"""
    return code[:-3] + (".XSHG" if code.endswith(".SH") else ".XSHE")


def _get_price(*args, **kwargs):
    """研究环境的 get_price 是注入到命名空间的全局函数。

    某些账号下 `jqdata` 模块并不暴露 `get_price`（本次报错
    `module 'jqdata' has no attribute 'get_price'` 即此），所以全局函数优先，
    模块属性兜底。
    """
    getter = globals().get("get_price")
    if getter is None:
        getter = getattr(builtins, "get_price", None)
    if getter is None:
        getter = getattr(jqdata, "get_price", None)
    if getter is None:
        names = ", ".join(sorted(n for n in dir(builtins) if "price" in n.lower())) or "none"
        raise RuntimeError("get_price 不可用（builtins 里的 price 类名字：" + names + "）")
    return getter(*args, **kwargs)


def load_universe():
    """universe.csv ships with this task: code,security_id,start."""
    frame = pd.read_csv("universe.csv")
    codes = [code for code in frame["code"].tolist() if isinstance(code, str)]
    if SAMPLE:
        random.Random(SEED).shuffle(codes)
        codes = sorted(codes[:SAMPLE])
    return codes


def kdj(close, high, low, n=9):
    """KDJ(9,3,3)，与交付引擎同口径：RSV 用 bar 的高/低（不是收盘价的高低），
    K/D 从 50 起全历史递推，RSV 无定义（9 根内最高=最低）时跳过。
    """
    top = high.rolling(n, min_periods=1).max()
    bottom = low.rolling(n, min_periods=1).min()
    span = top - bottom
    rsv = np.where(span > 0, (close - bottom) / span.where(span > 0) * 100.0, np.nan)
    k = np.full(len(close), np.nan)
    d = np.full(len(close), np.nan)
    prev_k = prev_d = 50.0
    for i in range(len(close)):
        if np.isnan(rsv[i]):
            continue
        prev_k = 2 / 3 * prev_k + 1 / 3 * rsv[i]
        prev_d = 2 / 3 * prev_d + 1 / 3 * prev_k
        k[i], d[i] = prev_k, prev_d
    return pd.Series(k, index=close.index), pd.Series(d, index=close.index)


def main():
    codes = load_universe()
    start = (pd.Timestamp(WINDOW_START) - pd.Timedelta(days=200)).strftime("%Y-%m-%d")
    signals, prices, errors = [], [], []

    for index, code in enumerate(codes, 1):
        try:
            frame = _get_price(jq_code(code), start_date=start, end_date=WINDOW_END,
                               frequency="daily",
                               fields=["open", "close", "high", "low", "volume"],
                               skip_paused=False, fq="pre", panel=False)
            if frame is None or len(frame) == 0:
                errors.append([code, "empty frame"])
                continue
            frame = frame.sort_index()
            # 停牌日价格为空 → 视为无效 bar（与引擎"有效 bar"口径一致）
            frame = frame.dropna(subset=["close", "high", "low"])
            if len(frame) < WINDOW:
                errors.append([code, "history too short"])
                continue
            close = frame["close"].astype(float)
            bbi = (close.rolling(3).mean() + close.rolling(6).mean()
                   + close.rolling(12).mean() + close.rolling(24).mean()) / 4
            ma60 = close.rolling(60).mean()
            k, d = kdj(close, frame["high"].astype(float), frame["low"].astype(float))
            j = 3 * k - 2 * d
            window = frame.loc[WINDOW_START:]
            for day in window.index:
                if day not in bbi.index:
                    continue
                signals.append([day.strftime("%Y-%m-%d"), code,
                                float(bbi[day]), float(ma60[day]), float(j[day]),
                                int(bool(bbi[day] > ma60[day] and j[day] < J_THRESHOLD)),
                                int(bool(bbi[day] < ma60[day]))])
            for day in window.index[::20]:
                row = frame.loc[day]
                prices.append([day.strftime("%Y-%m-%d"), code, float(row["open"]),
                               float(row["close"]), float(row["high"]), float(row["low"]),
                               float(row["volume"])])
        except Exception as exc:  # keep going; every failure is reported
            errors.append([code, repr(exc)])
            if index == 1:
                print("FIRST ERROR:", repr(exc), flush=True)
        if index % 25 == 0:
            print("fetched", index, "/", len(codes), "errors", len(errors), flush=True)

    pd.DataFrame(signals, columns=["date", "code", "bbi", "ma60", "j", "buy_flag", "trend_exit_flag"]) \
        .to_csv("jq_signals.csv", index=False)
    pd.DataFrame(prices, columns=["date", "code", "open", "close", "high", "low", "volume"]) \
        .to_csv("jq_prices.csv", index=False)
    with open("jq_meta.json", "w") as handle:
        json.dump({"start": WINDOW_START, "end": WINDOW_END, "sample": len(codes),
                   "kdj_mode": "full", "errors": errors[:50],
                   "error_count": len(errors)}, handle, ensure_ascii=False, indent=1)
    print("rows:", len(signals), len(prices), "errors:", len(errors))


if __name__ == "__main__":
    main()
