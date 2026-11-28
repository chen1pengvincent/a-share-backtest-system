# -*- coding: utf-8 -*-
"""B3: 聚宽回测外壳（BBI-MA60 冻结策略的最小忠实移植）。

用法：聚宽「策略」→ 新建 → 粘贴本文件 → 回测区间 2023-06-01 ~ 2026-09-30、
初始资金 10,000,000、频率「每天」→ 运行。

设计要点（为了在免费账号 30 分钟限制内跑完）：
  * 信号在 initialize 里**一次性批量取数**算好（get_price 一次拉全部标的），
    逐日只查表，不在每日循环里对全市场调 attribute_history；
  * 股票池来自脚本内嵌的 B3_UNIVERSE（300 只，主板/中小/创业/科创板，
    与本地 universe.csv 同源），不跑全市场；
  * 每笔成交/净值都打印成一行文本，便于整段复制回传。

它是**移植**，不是逐位复刻：撮合由聚宽执行，差异事后按"数据源/引擎"分类。
不要调参。
"""
import json

import numpy as np
from jqdata import *

J_THRESHOLD = -13.0
WINDOW = 80
SLIPPAGE = 0.0015
MAX_POSITIONS = 10
MAX_BUY = 5
TARGET_WEIGHT = 0.10
TAKE_PROFIT = 1.10
STOP_LOSS = 0.98
MAX_HOLD_DAYS = 63

# 300 只、与 universe.csv 同源（按代码排序后等距抽取，种子固定）
def jq_code(code):
    """000001.SZ -> 000001.XSHE ; 600000.SH -> 600000.XSHG"""
    return code[:-3] + (".XSHG" if code.endswith(".SH") else ".XSHE")


B3_UNIVERSE = ["000001.SZ", "000019.SZ", "000038.SZ", "000065.SZ", "000158.SZ", "000412.SZ", "000501.SZ", "000520.SZ", "000538.SZ", "000556.SZ", "000576.SZ", "000597.SZ", "000617.SZ", "000637.SZ", "000667.SZ", "000687.SZ", "000709.SZ", "000729.SZ", "000758.SZ", "000785.SZ", "000805.SZ", "000826.SZ", "000858.SZ", "000886.SZ", "000909.SZ", "000929.SZ", "000957.SZ", "000977.SZ", "001201.SZ", "001221.SZ", "001248.SZ", "001285.SZ", "001317.SZ", "001356.SZ", "001388.SZ", "002004.SZ", "002022.SZ", "002040.SZ", "002058.SZ", "002076.SZ", "002094.SZ", "002112.SZ", "002130.SZ", "002148.SZ", "002166.SZ", "002184.SZ", "002202.SZ", "002220.SZ", "002238.SZ", "002256.SZ", "002275.SZ", "002293.SZ", "002311.SZ", "002329.SZ", "002347.SZ", "002365.SZ", "002383.SZ", "002401.SZ", "002419.SZ", "002437.SZ", "002455.SZ", "002473.SZ", "002491.SZ", "002509.SZ", "002528.SZ", "002546.SZ", "002564.SZ", "002582.SZ", "002600.SZ", "002618.SZ", "002636.SZ", "002654.SZ", "002672.SZ", "002690.SZ", "002709.SZ", "002729.SZ", "002748.SZ", "002768.SZ", "002787.SZ", "002807.SZ", "002826.SZ", "002846.SZ", "002865.SZ", "002884.SZ", "002903.SZ", "002923.SZ", "002943.SZ", "002963.SZ", "002983.SZ", "003002.SZ", "003021.SZ", "003041.SZ", "300015.SZ", "300033.SZ", "300051.SZ", "300070.SZ", "300088.SZ", "300106.SZ", "300125.SZ", "300143.SZ", "300161.SZ", "300179.SZ", "300197.SZ", "300215.SZ", "300233.SZ", "300251.SZ", "300269.SZ", "300287.SZ", "300305.SZ", "300323.SZ", "300341.SZ", "300359.SZ", "300378.SZ", "300396.SZ", "300414.SZ", "300432.SZ", "300450.SZ", "300468.SZ", "300486.SZ", "300504.SZ", "300522.SZ", "300541.SZ", "300560.SZ", "300579.SZ", "300597.SZ", "300615.SZ", "300633.SZ", "300652.SZ", "300670.SZ", "300688.SZ", "300707.SZ", "300726.SZ", "300747.SZ", "300767.SZ", "300785.SZ", "300804.SZ", "300822.SZ", "300840.SZ", "300858.SZ", "300877.SZ", "300895.SZ", "300913.SZ", "300933.SZ", "300953.SZ", "300972.SZ", "300991.SZ", "301009.SZ", "301028.SZ", "301048.SZ", "301068.SZ", "301088.SZ", "301108.SZ", "301128.SZ", "301155.SZ", "301175.SZ", "301195.SZ", "301215.SZ", "301234.SZ", "301263.SZ", "301285.SZ", "301305.SZ", "301323.SZ", "301353.SZ", "301373.SZ", "301396.SZ", "301468.SZ", "301510.SZ", "301536.SZ", "301569.SZ", "301596.SZ", "301628.SZ", "301677.SZ", "600001.SH", "600021.SH", "600050.SH", "600068.SH", "600086.SH", "600104.SH", "600122.SH", "600145.SH", "600166.SH", "600185.SH", "600205.SH", "600225.SH", "600243.SH", "600265.SH", "600284.SH", "600303.SH", "600323.SH", "600346.SH", "600367.SH", "600387.SH", "600409.SH", "600438.SH", "600469.SH", "600491.SH", "600512.SH", "600532.SH", "600555.SH", "600575.SH", "600593.SH", "600611.SH", "600629.SH", "600647.SH", "600665.SH", "600683.SH", "600701.SH", "600719.SH", "600737.SH", "600755.SH", "600773.SH", "600791.SH", "600809.SH", "600827.SH", "600845.SH", "600864.SH", "600882.SH", "600900.SH", "600935.SH", "600970.SH", "600990.SH", "601010.SH", "601066.SH", "601112.SH", "601162.SH", "601222.SH", "601326.SH", "601512.SH", "601606.SH", "601678.SH", "601798.SH", "601869.SH", "601921.SH", "601990.SH", "603010.SH", "603029.SH", "603051.SH", "603071.SH", "603091.SH", "603111.SH", "603130.SH", "603161.SH", "603181.SH", "603200.SH", "603219.SH", "603239.SH", "603275.SH", "603297.SH", "603318.SH", "603336.SH", "603363.SH", "603386.SH", "603416.SH", "603499.SH", "603533.SH", "603580.SH", "603607.SH", "603637.SH", "603669.SH", "603698.SH", "603725.SH", "603776.SH", "603810.SH", "603843.SH", "603880.SH", "603903.SH", "603936.SH", "603976.SH", "603997.SH", "605056.SH", "605116.SH", "605178.SH", "605268.SH", "605339.SH", "605566.SH", "688011.SH", "688031.SH", "688055.SH", "688075.SH", "688093.SH", "688113.SH", "688132.SH", "688157.SH", "688177.SH", "688196.SH", "688216.SH", "688235.SH", "688260.SH", "688281.SH", "688301.SH", "688320.SH", "688339.SH", "688363.SH", "688383.SH", "688409.SH", "688450.SH", "688496.SH", "688517.SH", "688543.SH", "688566.SH"]


def _get_price(*args, **kwargs):
    """研究/回测环境把 get_price 注入命名空间或内置，模块属性退化不存在。"""
    import builtins
    getter = globals().get("get_price") or getattr(builtins, "get_price", None)
    if getter is None:
        raise RuntimeError("get_price 不可用")
    return getter(*args, **kwargs)


def initialize(context):
    set_benchmark("000300.XSHG")
    set_option("use_real_price", True)
    set_option("avoid_future_data", True)
    set_slippage(PriceRelatedSlippage(SLIPPAGE))
    set_order_cost(OrderCost(open_tax=0, close_tax=0.0005,
                             open_commission=0.0001, close_commission=0.0001,
                             close_today_commission=0, min_commission=5), type="stock")
    run_daily(trade, time="09:30")
    run_daily(record, time="15:05")

    g.entry = {}
    g.signals = {}
    log.info("INIT universe=%d" % len(B3_UNIVERSE))
    _precompute(context)


def _precompute(context):
    """逐只取数、一次算好全窗口 BBI/MA60/KDJ(高低价 RSV)/80 日最低；逐日只查表。"""
    end = "2026-09-30"
    try:
        end = context.run_params.end_date.strftime("%Y-%m-%d")
    except Exception:
        pass
    start = "2022-12-01"                    # 预热，保证 2023-06-01 起 60 日窗口已填满

    g.codes = [jq_code(code) for code in B3_UNIVERSE]
    g.ds = {jq_code(code): code for code in B3_UNIVERSE}
    ok = 0
    for index, code in enumerate(g.codes, 1):
        try:
            frame = _get_price(code, start_date=start, end_date=end, frequency="daily",
                               fields=["close", "high", "low"], skip_paused=False,
                               fq="pre", panel=False)
            if frame is None or len(frame) == 0:
                continue
            frame = frame.sort_index().dropna(subset=["close", "high", "low"])
            if len(frame) < WINDOW + 60:
                continue
            close = frame["close"].astype(float)
            high = frame["high"].astype(float)
            low = frame["low"].astype(float)
            bbi = (close.rolling(3, min_periods=1).mean()
                   + close.rolling(6, min_periods=1).mean()
                   + close.rolling(12, min_periods=1).mean()
                   + close.rolling(24, min_periods=1).mean()) / 4
            ma60 = close.rolling(60, min_periods=1).mean()
            top = high.rolling(9, min_periods=1).max()
            bottom = low.rolling(9, min_periods=1).min()
            span = top - bottom
            rsv = np.where(span > 0, (close - bottom) / span.where(span > 0) * 100.0, np.nan)
            roll_low = low.rolling(WINDOW, min_periods=1).min()

            series = {}
            k = d = 50.0
            for i, day in enumerate(frame.index):
                if not np.isnan(rsv[i]):
                    k = 2 / 3 * k + 1 / 3 * rsv[i]
                    d = 2 / 3 * d + 1 / 3 * k
                if i < 60:
                    continue
                series[day.strftime("%Y-%m-%d")] = (
                    float(bbi.iloc[i]), float(ma60.iloc[i]), 3 * k - 2 * d,
                    float(roll_low.iloc[i]))
            g.signals[code] = series
            ok += 1
        except Exception as exc:
            log.info("PRECOMPUTE-SKIP %s %r" % (code, exc))
        if index % 25 == 0:
            log.info("PRECOMPUTE %d/%d ok=%d" % (index, len(g.codes), ok))
    log.info("PRECOMPUTE-DONE ok=%d/%d" % (ok, len(g.codes)))


def _flag(code, day):
    series = g.signals.get(code)
    if not series:
        return None
    return series.get(day)


def trade(context):
    today = context.current_dt.strftime("%Y-%m-%d")
    prev = context.previous_date.strftime("%Y-%m-%d")
    # ---- 出场：用上一交易日收盘算出的信号，今日开盘执行 ----
    for stock in list(g.entry):
        entry = g.entry[stock]
        try:
            price = get_current_data()[stock].last_price
        except Exception:
            price = None
        if not price:
            continue
        flag = _flag(stock, prev)
        hold = len(get_trade_days(start_date=entry["date"], end_date=context.previous_date)) - 1
        hit = (price >= entry["price"] * TAKE_PROFIT
               or price <= entry["low80"] * STOP_LOSS
               or hold >= MAX_HOLD_DAYS
               or (flag is not None and flag[0] < flag[1]))
        if hit:
            try:
                order_target_value(stock, 0)
            except Exception as exc:
                log.info("ORDER-SKIP sell %s %r" % (stock, exc))
                continue
            log.info("TRADE %s,%s,sell,%.3f" % (today, g.ds.get(stock, stock), float(price)))
            g.entry.pop(stock, None)

    # ---- 入场 ----
    free = min(MAX_BUY, MAX_POSITIONS - len(g.entry))
    if free <= 0:
        return
    picks = []
    for code in g.codes:
        if code in g.entry:
            continue
        flag = _flag(code, prev)
        if flag and flag[0] > flag[1] and flag[2] < J_THRESHOLD:
            picks.append(code)
    for code in picks[:free]:
        try:
            data = get_current_data()[code]
        except Exception:
            continue
        if data.paused or not data.last_price:
            continue
        try:
            order_target_percent(code, TARGET_WEIGHT)
        except Exception as exc:
            log.info("ORDER-SKIP buy %s %r" % (code, exc))
            continue
        flag = _flag(code, prev)
        g.entry[code] = {"date": context.previous_date, "price": float(data.last_price),
                         "low80": flag[3] if flag else 0.0}
        log.info("TRADE %s,%s,buy,%.3f" % (today, g.ds.get(code, code), float(data.last_price)))


def record(context):
    log.info("NAV %s,%.2f" % (context.current_dt.strftime("%Y-%m-%d"),
                              context.portfolio.total_value))


def after_trading_end(context):
    log.info("SUMMARY %s,%.2f" % (context.current_dt.strftime("%Y-%m-%d"),
                                  context.portfolio.total_value))
