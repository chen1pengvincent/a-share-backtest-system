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

CODES = ['000033.SZ', '000036.SZ', '000045.SZ', '000058.SZ', '000078.SZ', '000530.SZ', '000531.SZ', '000561.SZ', '000570.SZ', '000620.SZ', '000625.SZ', '000631.SZ', '000661.SZ', '000688.SZ', '000750.SZ', '000757.SZ', '000776.SZ', '000780.SZ', '000823.SZ', '000838.SZ', '000917.SZ', '000948.SZ', '000952.SZ', '000967.SZ', '000988.SZ', '000993.SZ', '001223.SZ', '001236.SZ', '001246.SZ', '001260.SZ', '001289.SZ', '001306.SZ', '001324.SZ', '001360.SZ', '002011.SZ', '002025.SZ', '002052.SZ', '002075.SZ', '002076.SZ', '002096.SZ', '002099.SZ', '002115.SZ', '002144.SZ', '002147.SZ', '002175.SZ', '002188.SZ', '002245.SZ', '002251.SZ', '002254.SZ', '002262.SZ', '002266.SZ', '002274.SZ', '002277.SZ', '002284.SZ', '002316.SZ', '002326.SZ', '002327.SZ', '002331.SZ', '002350.SZ', '002353.SZ', '002369.SZ', '002420.SZ', '002489.SZ', '002521.SZ', '002552.SZ', '002562.SZ', '002625.SZ', '002655.SZ', '002709.SZ', '002723.SZ', '002753.SZ', '002762.SZ', '002795.SZ', '002821.SZ', '002822.SZ', '002825.SZ', '002827.SZ', '002836.SZ', '002849.SZ', '002861.SZ', '002870.SZ', '002875.SZ', '002907.SZ', '002911.SZ', '002940.SZ', '002961.SZ', '002980.SZ', '002982.SZ', '003020.SZ', '003021.SZ', '003025.SZ', '003032.SZ', '300001.SZ', '300011.SZ', '300013.SZ', '300025.SZ', '300028.SZ', '300038.SZ', '300039.SZ', '300041.SZ', '300054.SZ', '300073.SZ', '300083.SZ', '300098.SZ', '300111.SZ', '300150.SZ', '300168.SZ', '300189.SZ', '300214.SZ', '300216.SZ', '300220.SZ', '300230.SZ', '300288.SZ', '300293.SZ', '300320.SZ', '300341.SZ', '300363.SZ', '300377.SZ', '300396.SZ', '300401.SZ', '300402.SZ', '300403.SZ', '300436.SZ', '300450.SZ', '300453.SZ', '300459.SZ', '300489.SZ', '300502.SZ', '300522.SZ', '300526.SZ', '300531.SZ', '300560.SZ', '300571.SZ', '300634.SZ', '300673.SZ', '300694.SZ', '300697.SZ', '300739.SZ', '300758.SZ', '300761.SZ', '300776.SZ', '300783.SZ', '300801.SZ', '300807.SZ', '300814.SZ', '300899.SZ', '300910.SZ', '300911.SZ', '300912.SZ', '300940.SZ', '300946.SZ', '301004.SZ', '301025.SZ', '301066.SZ', '301069.SZ', '301073.SZ', '301097.SZ', '301117.SZ', '301118.SZ', '301120.SZ', '301121.SZ', '301141.SZ', '301162.SZ', '301177.SZ', '301182.SZ', '301190.SZ', '301255.SZ', '301279.SZ', '301293.SZ', '301315.SZ', '301339.SZ', '301383.SZ', '301577.SZ', '301636.SZ', '301677.SZ', '600004.SH', '600064.SH', '600066.SH', '600091.SH', '600150.SH', '600163.SH', '600206.SH', '600210.SH', '600248.SH', '600270.SH', '600307.SH', '600310.SH', '600317.SH', '600327.SH', '600351.SH', '600355.SH', '600377.SH', '600425.SH', '600488.SH', '600495.SH', '600501.SH', '600546.SH', '600552.SH', '600626.SH', '600662.SH', '600679.SH', '600687.SH', '600691.SH', '600700.SH', '600728.SH', '600796.SH', '600807.SH', '600821.SH', '600850.SH', '600862.SH', '600874.SH', '600985.SH', '600991.SH', '600998.SH', '601018.SH', '601106.SH', '601216.SH', '601311.SH', '601608.SH', '601686.SH', '601818.SH', '601933.SH', '603041.SH', '603058.SH', '603076.SH', '603078.SH', '603085.SH', '603093.SH', '603126.SH', '603161.SH', '603187.SH', '603191.SH', '603194.SH', '603207.SH', '603221.SH', '603261.SH', '603298.SH', '603307.SH', '603315.SH', '603363.SH', '603396.SH', '603448.SH', '603516.SH', '603520.SH', '603533.SH', '603586.SH', '603609.SH', '603612.SH', '603613.SH', '603618.SH', '603619.SH', '603706.SH', '603709.SH', '603722.SH', '603790.SH', '603825.SH', '603826.SH', '603871.SH', '603899.SH', '603959.SH', '603993.SH', '605069.SH', '605117.SH', '605118.SH', '605138.SH', '605151.SH', '605377.SH', '605577.SH', '688038.SH', '688047.SH', '688050.SH', '688082.SH', '688093.SH', '688131.SH', '688156.SH', '688193.SH', '688232.SH', '688233.SH', '688234.SH', '688249.SH', '688322.SH', '688349.SH', '688353.SH', '688356.SH', '688365.SH', '688367.SH', '688388.SH', '688499.SH', '688511.SH', '688548.SH', '688549.SH', '688576.SH', '688578.SH', '688590.SH', '688597.SH', '688617.SH', '688661.SH', '688768.SH', '688786.SH', '688787.SH']

WINDOW_START = "2023-06-01"
WINDOW_END = "2026-09-30"
SAMPLE = None           # securities sampled from universe.csv; set None for all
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
    """内嵌股票池（300 只，由 universe.csv 用 seed=20261101 抽样），免去上传文件。"""
    return list(CODES)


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
    import traceback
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


DONE_MARK = "JQ_DONE"

if __name__ == "__main__":
    main()
