# -*- coding: utf-8 -*-
"""B3: 聚宽策略回测（BBI-MA60 冻结策略的最小忠实移植）—— v2 增量版。

v1 的 bug：在 initialize 里一次取全窗口（2023-06~2026-09）数据，聚宽
`avoid_future_data=True` 直接拒绝，300 只全部 `PRECOMPUTE-SKIP`，全程零成交、
净值恒为初始资金。v2 改为**逐日增量**：开盘前只取上一交易日一根 bar，滚动
维护 BBI / MA60 / KDJ 状态，绝不触碰未来数据。

用法：聚宽「策略」→ 新建 → 粘贴 → 回测区间 2023-06-01 ~ 2026-09-30、
初始资金 10,000,000、频率「每天」→ 运行 → 复制日志里所有 `NAV` / `SUMMARY` 行。

口径（与冻结规格一致，勿改）：
  * BBI = MA3/6/12/24 的均值，MA60 = 60 日均线，都用**前复权收盘价**；
  * KDJ(9,3,3)：RSV = (C − LLV(L,9)) / (HHV(H,9) − LLV(L,9)) × 100，
    K/D 从 50 起全历史递推，一字横盘（HHV=LLV）当日跳过；
  * 入场：BBI > MA60 且 J < −13，次日开盘买入，单只 10% 目标仓位，每日最多 5 只；
  * 出场：止盈 +10%、止损 signal_low×0.98、持仓 63 个交易日、BBI < MA60。
"""
import json

import jqdata  # noqa: F401  （引擎会注入 order_* / log / g；不要 from jqdata import *）

J_THRESHOLD = -13.0
WINDOW = 80
SLIPPAGE = 0.0015
MAX_POSITIONS = 10
MAX_BUY = 5
TARGET_WEIGHT = 0.10
TAKE_PROFIT = 1.10
STOP_LOSS = 0.98
MAX_HOLD_DAYS = 63

B3_UNIVERSE = ["000001.SZ", "000019.SZ", "000038.SZ", "000065.SZ", "000158.SZ", "000412.SZ", "000501.SZ", "000520.SZ", "000538.SZ", "000556.SZ", "000576.SZ", "000597.SZ", "000617.SZ", "000637.SZ", "000667.SZ", "000687.SZ", "000709.SZ", "000729.SZ", "000758.SZ", "000785.SZ", "000805.SZ", "000826.SZ", "000858.SZ", "000886.SZ", "000909.SZ", "000929.SZ", "000957.SZ", "000977.SZ", "001201.SZ", "001221.SZ", "001248.SZ", "001285.SZ", "001317.SZ", "001356.SZ", "001388.SZ", "002004.SZ", "002022.SZ", "002040.SZ", "002058.SZ", "002076.SZ", "002094.SZ", "002112.SZ", "002130.SZ", "002148.SZ", "002166.SZ", "002184.SZ", "002202.SZ", "002220.SZ", "002238.SZ", "002256.SZ", "002275.SZ", "002293.SZ", "002311.SZ", "002329.SZ", "002347.SZ", "002365.SZ", "002383.SZ", "002401.SZ", "002419.SZ", "002437.SZ", "002455.SZ", "002473.SZ", "002491.SZ", "002509.SZ", "002528.SZ", "002546.SZ", "002564.SZ", "002582.SZ", "002600.SZ", "002618.SZ", "002636.SZ", "002654.SZ", "002672.SZ", "002690.SZ", "002709.SZ", "002729.SZ", "002748.SZ", "002768.SZ", "002787.SZ", "002807.SZ", "002826.SZ", "002846.SZ", "002865.SZ", "002884.SZ", "002903.SZ", "002923.SZ", "002943.SZ", "002963.SZ", "002983.SZ", "003002.SZ", "003021.SZ", "003041.SZ", "300015.SZ", "300033.SZ", "300051.SZ", "300070.SZ", "300088.SZ", "300106.SZ", "300125.SZ", "300143.SZ", "300161.SZ", "300179.SZ", "300197.SZ", "300215.SZ", "300233.SZ", "300251.SZ", "300269.SZ", "300287.SZ", "300305.SZ", "300323.SZ", "300341.SZ", "300359.SZ", "300378.SZ", "300396.SZ", "300414.SZ", "300432.SZ", "300450.SZ", "300468.SZ", "300486.SZ", "300504.SZ", "300522.SZ", "300541.SZ", "300560.SZ", "300579.SZ", "300597.SZ", "300615.SZ", "300633.SZ", "300652.SZ", "300670.SZ", "300688.SZ", "300707.SZ", "300726.SZ", "300747.SZ", "300767.SZ", "300785.SZ", "300804.SZ", "300822.SZ", "300840.SZ", "300858.SZ", "300877.SZ", "300895.SZ", "300913.SZ", "300933.SZ", "300953.SZ", "300972.SZ", "300991.SZ", "301009.SZ", "301028.SZ", "301048.SZ", "301068.SZ", "301088.SZ", "301108.SZ", "301128.SZ", "301155.SZ", "301175.SZ", "301195.SZ", "301215.SZ", "301234.SZ", "301263.SZ", "301285.SZ", "301305.SZ", "301323.SZ", "301353.SZ", "301373.SZ", "301396.SZ", "301468.SZ", "301510.SZ", "301536.SZ", "301569.SZ", "301596.SZ", "301628.SZ", "301677.SZ", "600001.SH", "600021.SH", "600050.SH", "600068.SH", "600086.SH", "600104.SH", "600122.SH", "600145.SH", "600166.SH", "600185.SH", "600205.SH", "600225.SH", "600243.SH", "600265.SH", "600284.SH", "600303.SH", "600323.SH", "600346.SH", "600367.SH", "600387.SH", "600409.SH", "600438.SH", "600469.SH", "600491.SH", "600512.SH", "600532.SH", "600555.SH", "600575.SH", "600593.SH", "600611.SH", "600629.SH", "600647.SH", "600665.SH", "600683.SH", "600701.SH", "600719.SH", "600737.SH", "600755.SH", "600773.SH", "600791.SH", "600809.SH", "600827.SH", "600845.SH", "600864.SH", "600882.SH", "600900.SH", "600935.SH", "600970.SH", "600990.SH", "601010.SH", "601066.SH", "601112.SH", "601162.SH", "601222.SH", "601326.SH", "601512.SH", "601606.SH", "601678.SH", "601798.SH", "601869.SH", "601921.SH", "601990.SH", "603010.SH", "603029.SH", "603051.SH", "603071.SH", "603091.SH", "603111.SH", "603130.SH", "603161.SH", "603181.SH", "603200.SH", "603219.SH", "603239.SH", "603275.SH", "603297.SH", "603318.SH", "603336.SH", "603363.SH", "603386.SH", "603416.SH", "603499.SH", "603533.SH", "603580.SH", "603607.SH", "603637.SH", "603669.SH", "603698.SH", "603725.SH", "603776.SH", "603810.SH", "603843.SH", "603880.SH", "603903.SH", "603936.SH", "603976.SH", "603997.SH", "605056.SH", "605116.SH", "605178.SH", "605268.SH", "605339.SH", "605566.SH", "688011.SH", "688031.SH", "688055.SH", "688075.SH", "688093.SH", "688113.SH", "688132.SH", "688157.SH", "688177.SH", "688196.SH", "688216.SH", "688235.SH", "688260.SH", "688281.SH", "688301.SH", "688320.SH", "688339.SH", "688363.SH", "688383.SH", "688409.SH", "688450.SH", "688496.SH", "688517.SH", "688543.SH", "688566.SH"]


def _probe_order_api():
    import builtins
    names = ("order", "order_target", "order_value", "order_target_value", "order_target_percent")
    log.info("ORD builtins=%s" % [n for n in names if hasattr(builtins, n)])
    log.info("ORD globals=%s" % [n for n in names if n in globals()])
    try:
        import jqdata as _jq
        log.info("ORD jqdata=%s" % [n for n in names if hasattr(_jq, n)])
    except Exception as exc:
        log.info("ORD jqdata import failed: %s" % exc)
    try:
        import jqboson.api as _api
        log.info("ORD jqboson=%s" % [n for n in names if hasattr(_api, n)])
    except Exception as exc:
        log.info("ORD jqboson import failed: %s" % exc)


def _order(name, *args, **kwargs):
    import builtins
    fn = globals().get(name) or getattr(builtins, name, None)
    if fn is None:
        try:
            import jqdata as _jq
            fn = getattr(_jq, name, None)
        except Exception:
            fn = None
    if fn is None:
        raise RuntimeError("下单函数不可用: %s" % name)
    return fn(*args, **kwargs)


def jq_code(code):
    """000001.SZ -> 000001.XSHE ; 600000.SH -> 600000.XSHG"""
    return code[:-3] + (".XSHG" if code.endswith(".SH") else ".XSHE")


def _get_price(*args, **kwargs):
    import builtins
    getter = globals().get("get_price") or getattr(builtins, "get_price", None)
    if getter is None:
        raise RuntimeError("get_price 不可用")
    return getter(*args, **kwargs)


def _to_wide(df):
    """把 get_price(panel=False) 的结果统一成 index=time, columns=代码 的宽表。

    聚宽在传证券列表且 panel=False 时可能返回长表（列含 time/code/字段），
    也可能返回宽表（列即代码）；两种形态都要兼容，否则 `code in df.columns`
    会恒为假 —— 这正是 SEED ok=0 与逐日零追加的共同入口。
    """
    if df is None:
        return None
    cols = list(getattr(df, "columns", []))
    if "code" in cols:
        value_cols = [c for c in cols if c not in ("time", "code")]
        if not value_cols:
            return None
        return df.pivot(index="time", columns="code", values=value_cols[0])
    if hasattr(df.columns, "nlevels") and df.columns.nlevels > 1:
        try:
            return df.xs("close", axis=1, level=0)
        except Exception:
            return None
    return df


def _seed(context):
    """用截至上一交易日的历史，初始化滚动窗口与 KDJ 状态。"""
    end = context.previous_date
    frames = {}
    for field in ("close", "high", "low"):
        for _try in range(5):
            try:
                raw = _get_price(g.codes, count=260, end_date=end,
                                 frequency="daily", fields=field,
                                 fq="pre", panel=False, skip_paused=False)
                if _try == 0:
                    log.info("SEEDSHAPE field=%s type=%s shape=%s cols=%s" % (
                        field, type(raw).__name__, getattr(raw, "shape", None),
                        list(getattr(raw, "columns", []))[:3]))
                frames[field] = _to_wide(raw)
                break
            except Exception as e:
                bad = str(e).rsplit(" ", 1)[-1].strip()
                if bad in g.codes:
                    g.codes.remove(bad)
                    log.info("DROP unknown security %s" % bad)
                else:
                    raise
    close_df, high_df, low_df = frames["close"], frames["high"], frames["low"]
    g.hist = {code: {"c": [], "h": [], "l": []} for code in g.codes}
    g.last_bar_date = {}
    seeded = 0

    def _ffill(values):
        out, last = [], None
        for x in values:
            v = float(x)
            if v == v:
                last = v
            out.append(last)
        return [v for v in out if v is not None]

    for code in g.codes:
        if code not in close_df.columns:
            continue
        c = _ffill(close_df[code].tolist())
        h = _ffill(high_df[code].tolist()) if code in high_df.columns else []
        l = _ffill(low_df[code].tolist()) if code in low_df.columns else []
        if len(c) < 70 or len(h) < 70 or len(l) < 70:
            continue
        g.hist[code] = {"c": c[-300:], "h": h[-300:], "l": l[-300:]}
        g.last_bar_date[code] = str(end)
        seeded += 1
    # KDJ 全历史递推状态
    for code in g.codes:
        c, h, l = g.hist[code]["c"], g.hist[code]["h"], g.hist[code]["l"]
        k = d = 50.0
        for i in range(len(c)):
            lo = max(0, i - 8)
            hh = max(h[lo:i + 1]); ll = min(l[lo:i + 1])
            if hh > ll:
                rsv = (c[i] - ll) / (hh - ll) * 100.0
                k = 2.0 / 3.0 * k + 1.0 / 3.0 * rsv
                d = 2.0 / 3.0 * d + 1.0 / 3.0 * k
        g.k[code], g.d[code] = k, d
    log.info("SEED ok=%d/%d" % (seeded, len(g.codes)))


def initialize(context):
    set_benchmark("000300.XSHG")
    set_option("use_real_price", True)
    set_option("avoid_future_data", True)
    set_slippage(PriceRelatedSlippage(SLIPPAGE))
    set_order_cost(OrderCost(open_tax=0, close_tax=0.0005,
                             open_commission=0.0001, close_commission=0.0001,
                             close_today_commission=0, min_commission=5), type="stock")

    g.codes = [jq_code(code) for code in B3_UNIVERSE]
    try:
        _listed = set(get_all_securities(types=["stock"], date="2023-06-01").index)
        _kept = [c for c in g.codes if c in _listed]
        log.info("FILTER %d -> %d (missing %d)" % (len(g.codes), len(_kept), len(g.codes) - len(_kept)))
        g.codes = _kept
    except Exception as e:
        log.info("FILTER skipped: %s" % e)
    g.ds = {jq_code(code): code for code in B3_UNIVERSE}
    g.hist = {}
    g.k, g.d = {}, {}
    g.entry = {}
    g.buys = []
    g.pending = {}

    run_daily(before, "09:20")
    run_daily(trade, "09:30")
    run_daily(record, "15:05")
    log.info("INIT universe=%d" % len(g.codes))
    _probe_order_api()
    _seed(context)


def _bar(context):
    """上一交易日一根 bar；停牌返回 None。"""
    prev = context.previous_date
    out = {}
    for field in ("close", "high", "low"):
        df = _to_wide(_get_price(g.codes, count=1, end_date=prev, frequency="daily",
                                 fields=field, fq="pre", panel=False, skip_paused=False))
        if df is None:
            continue
        for code in g.codes:
            if code in df.columns:
                v = df[code].iloc[-1]
                if v == v:
                    out.setdefault(code, {})[field] = float(v)
    return out


def before(context):
    """更新滚动窗口与 KDJ；生成次日（今日开盘执行）的候选名单。"""
    bars = _bar(context)
    g.buys = []
    g.days = getattr(g, "days", 0) + 1
    if g.days <= 3:
        _sample = g.codes[0] if g.codes else None
        log.info("DIAG day=%s bars=%d hit=%d hist0=%s" % (
            context.current_dt.strftime("%Y-%m-%d"), len(bars),
            sum(1 for c in g.codes if c in bars),
            len(g.hist.get(_sample, {}).get("c", [])) if _sample else -1))
    for code in g.codes:
        b = bars.get(code)
        if not b or "close" not in b or "high" not in b or "low" not in b:
            continue
        bar_date = str(context.previous_date)
        if bar_date <= g.last_bar_date.get(code, ""):
            continue
        h = g.hist.setdefault(code, {"c": [], "h": [], "l": []})
        h["c"].append(b["close"]); h["h"].append(b["high"]); h["l"].append(b["low"])
        g.last_bar_date[code] = bar_date
        for key in ("c", "h", "l"):
            if len(h[key]) > 300:
                del h[key][0]
        c, hs, ls = h["c"], h["h"], h["l"]
        if len(c) < 60:
            continue
        lo = max(0, len(c) - 9)
        hh = max(hs[lo:]); ll = min(ls[lo:])
        if hh > ll:
            rsv = (c[-1] - ll) / (hh - ll) * 100.0
            g.k[code] = 2.0 / 3.0 * g.k.get(code, 50.0) + 1.0 / 3.0 * rsv
            g.d[code] = 2.0 / 3.0 * g.d.get(code, 50.0) + 1.0 / 3.0 * g.k[code]
        j = 3 * g.k.get(code, 50.0) - 2 * g.d.get(code, 50.0)
        bbi = sum(sum(c[-n:]) / n for n in (3, 6, 12, 24)) / 4.0
        ma60 = sum(c[-60:]) / 60.0
        g.pending[code] = {
            "buy": bool(bbi > ma60 and j < J_THRESHOLD),
            "trend_exit": bool(bbi < ma60),
            "j": j, "bbi": bbi, "ma60": ma60, "close": c[-1], "low": ls[-1],
        }
        if g.pending[code]["buy"] and code not in g.entry:
            g.buys.append((code, g.pending[code]["close"]))

    g.buys.sort(key=lambda item: -g.pending[item[0]]["bbi"])
    g.buys = g.buys[:MAX_BUY]
    if g.days <= 3:
        log.info("DIAG2 day=%s pending=%d buy_signals=%d buys=%d len60=%d" % (
            context.current_dt.strftime("%Y-%m-%d"),
            len(g.pending), sum(1 for v in g.pending.values() if v["buy"]),
            len(g.buys), sum(1 for c in g.codes if len(g.hist.get(c, {}).get("c", [])) >= 60)))


def trade(context):
    # 先卖
    for code, pos in list(context.portfolio.positions.items()):
        if pos.total_amount == 0:
            continue
        info = g.entry.get(code)
        if not info:
            continue
        sig = g.pending.get(code, {})
        px = pos.price
        reason = None
        if px >= info["anchor"] * TAKE_PROFIT:
            reason = "take_profit"
        elif px <= info["low"] * STOP_LOSS:
            reason = "stop_loss"
        elif sig.get("trend_exit"):
            reason = "trend"
        elif info["days"] >= MAX_HOLD_DAYS:
            reason = "max_hold"
        if reason:
            _order("order_target_value", code, 0)
            log.info("SELL %s %s %s" % (code, reason, px))
            del g.entry[code]
    # 再买
    room = MAX_POSITIONS - len([c for c in context.portfolio.positions if context.portfolio.positions[c].total_amount > 0])
    for code, _ in g.buys:
        if room <= 0:
            break
        if code in context.portfolio.positions and context.portfolio.positions[code].total_amount > 0:
            continue
        _order("order_target_value", code, context.portfolio.total_value * TARGET_WEIGHT)
        g.entry[code] = {"anchor": g.pending[code]["close"], "low": g.pending[code]["low"], "days": 0}
        room -= 1
        log.info("BUY %s %s" % (code, g.pending[code]["close"]))
    for code in g.entry:
        g.entry[code]["days"] += 1


def record(context):
    log.info("NAV %s,%.2f" % (context.current_dt.strftime("%Y-%m-%d"),
                              context.portfolio.total_value))
    log.info("SUMMARY %s,%.2f" % (context.current_dt.strftime("%Y-%m-%d"),
                                  context.portfolio.total_value))
