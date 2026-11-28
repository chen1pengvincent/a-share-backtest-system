# -*- coding: utf-8 -*-
"""B3-v3.1 同口径移植：按本地 rebuild 引擎语义复刻（T 收盘决策、T+1 开盘成交）。

- 指标与比较全部在后复权（fq='post'）基准；成交/涨跌停/数量用原始价（fq=None）。
- 阶梯：FEES=False = P0（零费用），FEES=True = P1（佣金+印花）。
"""
from jqdata import *
import pandas as pd

CODES = ['000001.XSHE', '000019.XSHE', '000038.XSHE', '000065.XSHE', '000158.XSHE', '000412.XSHE', '000501.XSHE', '000520.XSHE', '000538.XSHE', '000556.XSHE', '000576.XSHE', '000597.XSHE', '000617.XSHE', '000637.XSHE', '000667.XSHE', '000687.XSHE', '000709.XSHE', '000729.XSHE', '000758.XSHE', '000785.XSHE', '000805.XSHE', '000826.XSHE', '000858.XSHE', '000886.XSHE', '000909.XSHE', '000929.XSHE', '000957.XSHE', '000977.XSHE', '001201.XSHE', '001221.XSHE', '001248.XSHE', '001285.XSHE', '001317.XSHE', '001356.XSHE', '001388.XSHE', '002004.XSHE', '002022.XSHE', '002040.XSHE', '002058.XSHE', '002076.XSHE', '002094.XSHE', '002112.XSHE', '002130.XSHE', '002148.XSHE', '002166.XSHE', '002184.XSHE', '002202.XSHE', '002220.XSHE', '002238.XSHE', '002256.XSHE', '002275.XSHE', '002293.XSHE', '002311.XSHE', '002329.XSHE', '002347.XSHE', '002365.XSHE', '002383.XSHE', '002401.XSHE', '002419.XSHE', '002437.XSHE', '002455.XSHE', '002473.XSHE', '002491.XSHE', '002509.XSHE', '002528.XSHE', '002546.XSHE', '002564.XSHE', '002582.XSHE', '002600.XSHE', '002618.XSHE', '002636.XSHE', '002654.XSHE', '002672.XSHE', '002690.XSHE', '002709.XSHE', '002729.XSHE', '002748.XSHE', '002768.XSHE', '002787.XSHE', '002807.XSHE', '002826.XSHE', '002846.XSHE', '002865.XSHE', '002884.XSHE', '002903.XSHE', '002923.XSHE', '002943.XSHE', '002963.XSHE', '002983.XSHE', '003002.XSHE', '003021.XSHE', '003041.XSHE', '300015.XSHE', '300033.XSHE', '300051.XSHE', '300070.XSHE', '300088.XSHE', '300106.XSHE', '300125.XSHE', '300143.XSHE', '300161.XSHE', '300179.XSHE', '300197.XSHE', '300215.XSHE', '300233.XSHE', '300251.XSHE', '300269.XSHE', '300287.XSHE', '300305.XSHE', '300323.XSHE', '300341.XSHE', '300359.XSHE', '300378.XSHE', '300396.XSHE', '300414.XSHE', '300432.XSHE', '300450.XSHE', '300468.XSHE', '300486.XSHE', '300504.XSHE', '300522.XSHE', '300541.XSHE', '300560.XSHE', '300579.XSHE', '300597.XSHE', '300615.XSHE', '300633.XSHE', '300652.XSHE', '300670.XSHE', '300688.XSHE', '300707.XSHE', '300726.XSHE', '300747.XSHE', '300767.XSHE', '300785.XSHE', '300804.XSHE', '300822.XSHE', '300840.XSHE', '300858.XSHE', '300877.XSHE', '300895.XSHE', '300913.XSHE', '300933.XSHE', '300953.XSHE', '300972.XSHE', '300991.XSHE', '301009.XSHE', '301028.XSHE', '301048.XSHE', '301068.XSHE', '301088.XSHE', '301108.XSHE', '301128.XSHE', '301155.XSHE', '301175.XSHE', '301195.XSHE', '301215.XSHE', '301234.XSHE', '301263.XSHE', '301285.XSHE', '301305.XSHE', '301323.XSHE', '301353.XSHE', '301373.XSHE', '301396.XSHE', '301468.XSHE', '301510.XSHE', '301536.XSHE', '301569.XSHE', '301596.XSHE', '301628.XSHE', '301677.XSHE', '600001.XSHG', '600021.XSHG', '600050.XSHG', '600068.XSHG', '600086.XSHG', '600104.XSHG', '600122.XSHG', '600145.XSHG', '600166.XSHG', '600185.XSHG', '600205.XSHG', '600225.XSHG', '600243.XSHG', '600265.XSHG', '600284.XSHG', '600303.XSHG', '600323.XSHG', '600346.XSHG', '600367.XSHG', '600387.XSHG', '600409.XSHG', '600438.XSHG', '600469.XSHG', '600491.XSHG', '600512.XSHG', '600532.XSHG', '600555.XSHG', '600575.XSHG', '600593.XSHG', '600611.XSHG', '600629.XSHG', '600647.XSHG', '600665.XSHG', '600683.XSHG', '600701.XSHG', '600719.XSHG', '600737.XSHG', '600755.XSHG', '600773.XSHG', '600791.XSHG', '600809.XSHG', '600827.XSHG', '600845.XSHG', '600864.XSHG', '600882.XSHG', '600900.XSHG', '600935.XSHG', '600970.XSHG', '600990.XSHG', '601010.XSHG', '601066.XSHG', '601112.XSHG', '601162.XSHG', '601222.XSHG', '601326.XSHG', '601512.XSHG', '601606.XSHG', '601678.XSHG', '601798.XSHG', '601869.XSHG', '601921.XSHG', '601990.XSHG', '603010.XSHG', '603029.XSHG', '603051.XSHG', '603071.XSHG', '603091.XSHG', '603111.XSHG', '603130.XSHG', '603161.XSHG', '603181.XSHG', '603200.XSHG', '603219.XSHG', '603239.XSHG', '603275.XSHG', '603297.XSHG', '603318.XSHG', '603336.XSHG', '603363.XSHG', '603386.XSHG', '603416.XSHG', '603499.XSHG', '603533.XSHG', '603580.XSHG', '603607.XSHG', '603637.XSHG', '603669.XSHG', '603698.XSHG', '603725.XSHG', '603776.XSHG', '603810.XSHG', '603843.XSHG', '603880.XSHG', '603903.XSHG', '603936.XSHG', '603976.XSHG', '603997.XSHG', '605056.XSHG', '605116.XSHG', '605178.XSHG', '605268.XSHG', '605339.XSHG', '605566.XSHG', '688011.XSHG', '688031.XSHG', '688055.XSHG', '688075.XSHG', '688093.XSHG', '688113.XSHG', '688132.XSHG', '688157.XSHG', '688177.XSHG', '688196.XSHG', '688216.XSHG', '688235.XSHG', '688260.XSHG', '688281.XSHG', '688301.XSHG', '688320.XSHG', '688339.XSHG', '688363.XSHG', '688383.XSHG', '688409.XSHG', '688450.XSHG', '688496.XSHG', '688517.XSHG', '688543.XSHG', '688566.XSHG']

FEES = True
WINDOW = 80
J_THRESHOLD = -13.0
MAX_HOLD = 63
MAX_POSITIONS = 10
MAX_BUY = 5
TARGET_WEIGHT = 0.10
GAP_GUARD = 0.98
OPEN_GAIN_FRACTION = 0.35
TAKE_PROFIT = 1.10
STOP_LOSS = 0.98
MIN_CAP_YI = 50.0


def initialize(context):
    set_option('use_real_price', True)
    set_option('avoid_future_data', True)
    set_benchmark('000300.XSHG')
    if FEES:
        set_order_cost(OrderCost(open_tax=0, close_tax=0.0005, open_commission=0.0001,
                                 close_commission=0.0001, min_commission=5,
                                 close_today_commission=0), type='stock')
    else:
        set_order_cost(OrderCost(open_tax=0, close_tax=0, open_commission=0, close_commission=0,
                                 min_commission=0, close_today_commission=0), type='stock')
    set_slippage(PriceRelatedSlippage(0.0015))
    g.codes = list(CODES)
    g.raw = {c: [] for c in g.codes}
    g.post = {c: [] for c in g.codes}
    g.k = {c: 50.0 for c in g.codes}
    g.d = {c: 50.0 for c in g.codes}
    g.last = {c: None for c in g.codes}
    g.entry = {}
    g.pending_buy = []
    g.pending_sell = {}
    g.nav = []
    _seed(context)
    run_daily(open_trade, time='09:30')
    run_daily(after_close, time='17:30')


def _gp(codes, end, count, fq):
    return get_price(codes, end_date=end, count=count, frequency='daily',
                     fields=['open', 'high', 'low', 'close', 'volume'], fq=fq, panel=False)


def _split(func, codes):
    """Bisect a failing multi-code query; returns concatenated frame or None."""
    try:
        return func(codes)
    except Exception:
        if len(codes) <= 1:
            log.info('DROP %s' % codes[0])
            return None
        mid = len(codes) // 2
        left = _split(func, codes[:mid])
        right = _split(func, codes[mid:])
        parts = [x for x in (left, right) if x is not None and len(x) > 0]
        return pd.concat(parts) if parts else None


def _fetch(context, count, end_date=None):
    end = end_date or context.current_dt.date()
    raw = _split(lambda cs: _gp(cs, end, count, None), list(g.codes))
    post = _split(lambda cs: _gp(cs, end, count, 'post'), list(g.codes))
    if raw is not None and len(raw) > 0 and count > 1:
        known = sorted(set(str(c) for c in raw['code'].unique()))
        dropped = [c for c in g.codes if c not in known]
        if dropped:
            log.info('DROPPED %s' % ','.join(dropped))
            g.codes = known
    return raw, post


def _absorb(raw, post):
    if raw is None or len(raw) == 0:
        return 0
    pmap = {}
    if post is not None and len(post) > 0:
        for t in post.itertuples():
            pmap[(t.code, str(t.time)[:10])] = t
    added = 0
    for r in raw.itertuples():
        code = r.code
        if code not in g.raw:
            continue
        day = str(r.time)[:10]
        if g.last[code] is not None and day <= g.last[code]:
            continue
        c = float(r.close)
        if not (c > 0):
            continue
        p = pmap.get((code, day))
        if p is None or not float(p.close) > 0:
            continue
        g.raw[code].append({'d': day, 'o': float(r.open), 'h': float(r.high),
                            'l': float(r.low), 'c': c, 'v': float(r.volume)})
        g.post[code].append({'d': day, 'o': float(p.open), 'h': float(p.high),
                             'l': float(p.low), 'c': float(p.close)})
        g.last[code] = day
        added += 1
        _update_kdj(code)
    return added


def _update_kdj(code):
    bars = g.post[code]
    n = len(bars)
    if n < 1:
        return
    seg = bars[max(0, n - 9):n]
    hh = max(b['h'] for b in seg)
    ll = min(b['l'] for b in seg)
    if hh <= ll:
        return
    rsv = (bars[-1]['c'] - ll) / (hh - ll) * 100.0
    g.k[code] = (rsv + 2.0 * g.k[code]) / 3.0
    g.d[code] = (g.k[code] + 2.0 * g.d[code]) / 3.0


def _seed(context):
    raw, post = _fetch(context, 300, context.previous_date)
    added = _absorb(raw, post)
    log.info('SEED added=%s codes=%s' % (added, len(g.codes)))


def _bbi_ma60(code):
    bars = g.post[code]
    n = len(bars)
    if n < 60:
        return None, None
    closes = [b['c'] for b in bars]

    def ma(k):
        return sum(closes[n - k:n]) / k

    return (ma(3) + ma(6) + ma(12) + ma(24)) / 4.0, ma(60)


def _factor(code):
    r, p = g.raw[code], g.post[code]
    if not r or not p or r[-1]['c'] <= 0:
        return None
    return p[-1]['c'] / r[-1]['c']


def _caps(context):
    day = context.current_dt.date()
    q = query(valuation.code, valuation.circulating_market_cap).filter(valuation.code.in_(g.codes))
    df = None
    for attempt in (day, context.previous_date):
        try:
            df = get_fundamentals(q, date=attempt)
        except Exception as exc:
            log.info('CAPFAIL %s %s' % (attempt, exc))
            df = None
        if df is not None and len(df) > 0:
            break
    if df is None or len(df) == 0:
        return {}
    return {str(r.code): float(r.circulating_market_cap) for r in df.itertuples()}  # unit: 亿元


def _st_map(context):
    try:
        df = get_extras('is_st', g.codes, end_date=context.current_dt.date(), count=1, df=True)
        row = df.iloc[-1]
        return {str(k): bool(v) for k, v in row.items()}
    except Exception as exc:
        log.info('STFAIL %s' % exc)
        return {}


def _tradable(code):
    return bool(g.raw[code]) and g.raw[code][-1].get('v', 0) > 0


def _is_star(code):
    return code[:3] in ('688', '689')


def _limit_px(cur, ref, side):
    if side == 'buy':
        p = ref * 1.02
        hl = getattr(cur, 'high_limit', None)
        if hl and p > hl:
            p = hl
    else:
        p = ref * 0.98
        ll = getattr(cur, 'low_limit', None)
        if ll and p < ll:
            p = ll
    return round(float(p), 2)



def order_bridge(context, code, side, qty=None, target_value=None):
    """标准订单桥（见 joinquant/聚宽语义映射规范.md §4）。"""
    cd = get_current_data()
    cur = cd[code]
    if cur.paused:
        return False, 'paused', 0
    px = float(cur.last_price or 0)
    hi = float(getattr(cur, 'high_limit', 0) or 0)
    lo = float(getattr(cur, 'low_limit', 0) or 0)
    if px <= 0 or hi <= 0 or lo <= 0:
        return False, 'bad_price', 0
    is_star = code[:3] in ('688', '689')
    step = 1 if is_star else 100
    min_lot = 200 if is_star else 100
    pos = context.portfolio.positions.get(code)
    if side == 'buy':
        if px >= hi:
            return False, 'limit_up', 0
        n = int(target_value / px) if target_value is not None else int(qty or 0)
        n = (n // step) * step
        if n < min_lot:
            return False, 'below_min_lot', 0
        cash = float(context.portfolio.available_cash)
        if n * px * 1.002 > cash:
            n = int(cash / (px * 1.002) // step) * step
            if n < min_lot:
                return False, 'insufficient_cash', 0
        if is_star:
            protect = min(hi, px * 1.02)
            if not (0 < protect < 10000):
                return False, 'bad_protect', 0
            o = order(code, n, style=MarketOrderStyle(round(protect, 2)))
        else:
            o = order(code, n)
        return (o is not None), ('ok' if o is not None else 'rejected'), n
    if pos is None or pos.total_amount <= 0 or pos.closeable_amount <= 0:
        return False, 'no_position', 0
    if px <= lo:
        return False, 'limit_down', 0
    n = int(qty if qty is not None else pos.closeable_amount)
    n = min(n, pos.closeable_amount)
    if is_star:
        protect = max(lo, px * 0.98)
        if not (0 < protect < 10000):
            return False, 'bad_protect', 0
        o = order(code, -n, style=MarketOrderStyle(round(protect, 2)))
    else:
        o = order(code, -n)
    return (o is not None), ('ok' if o is not None else 'rejected'), n


def after_close(context):
    raw, post = _fetch(context, 1)
    added = _absorb(raw, post)
    if len(g.nav) <= 8:
        last = None
        if raw is not None and len(raw) > 0:
            last = str(raw['time'].max())[:10]
        log.info('BAR today=%s fetched_last=%s added=%s' % (context.current_dt.date(), last, added))
    caps = _caps(context)
    sts = _st_map(context)
    cd = get_current_data()
    cash = float(context.portfolio.available_cash)
    equity = float(context.portfolio.total_value)

    for code in list(g.entry.keys()):
        if code not in g.entry or not _tradable(code) or not g.post[code]:
            continue
        e = g.entry[code]
        b = g.post[code][-1]
        held = len(g.post[code]) - 1 - e['i_buy'] + 1
        sig_low = g.post[code][e['i_sig']]['l']
        hit = None
        if b['l'] < sig_low * STOP_LOSS:
            hit = 'stop'
        elif b['c'] >= e['buy_price'] * TAKE_PROFIT:
            hit = 'tp'
        else:
            bbi, ma60 = _bbi_ma60(code)
            if bbi is not None and bbi < ma60:
                hit = 'trend'
            elif held >= MAX_HOLD:
                hit = 'time'
        if hit is None and (sts.get(code) or '退' in str(getattr(cd[code], 'name', ''))):
            hit = 'risk'
        if hit:
            g.pending_sell[code] = hit

    cands = []
    n_hist = n_up = n_j = n_cap = 0
    for code in g.codes:
        if code in g.entry or code in g.pending_sell or not g.post[code]:
            continue
        if len(g.post[code]) < WINDOW:
            continue
        n_hist += 1
        if sts.get(code):
            continue
        bbi, ma60 = _bbi_ma60(code)
        if bbi is None or not bbi > ma60:
            continue
        n_up += 1
        j = 3.0 * g.k[code] - 2.0 * g.d[code]
        if j >= J_THRESHOLD:
            continue
        n_j += 1
        cap = caps.get(code, 0.0)
        if cap < MIN_CAP_YI:
            continue
        n_cap += 1
        cands.append((cap, code, bbi))
    if len(g.nav) <= 12:
        log.info('FUNNEL %s hist=%s up=%s j=%s cap=%s cands=%s' % (
            context.current_dt.date(), n_hist, n_up, n_j, n_cap, len(cands)))
        if cands:
            c0 = cands[0]
            log.info('TOP %s cap=%.2f bbi=%.4f ma60=%.4f j=%.4f' % (
                c0[1], c0[0], c0[2], _bbi_ma60(c0[1])[1], 3.0 * g.k[c0[1]] - 2.0 * g.d[c0[1]]))
    # local engine selects in security-ordinal order (code ascending), not by cap
    cands.sort(key=lambda x: x[1])
    g.pending_buy = [c for _, c, _ in cands[:MAX_BUY]]

    g.nav.append((str(context.current_dt.date()), round(equity, 2), round(cash, 2)))
    if len(g.nav) <= 3:
        up = sum(1 for c in g.codes if len(g.post[c]) >= WINDOW and _bbi_ma60(c)[0] is not None
                 and _bbi_ma60(c)[0] > _bbi_ma60(c)[1] and 3.0 * g.k[c] - 2.0 * g.d[c] < J_THRESHOLD)
        log.info('DIAG day=%s caps=%s up_j=%s pending_buy=%s' % (context.current_dt.date(), len(caps), up, len(g.pending_buy)))
    log.info('NAV %s %.2f %.2f pos=%s pend=%s buy=%s' % (
        context.current_dt.date(), equity, cash, len(g.entry), len(g.pending_sell), len(g.pending_buy)))


def open_trade(context):
    cd = get_current_data()
    if g.pending_sell:
        for code in list(g.pending_sell.keys()):
            pos = context.portfolio.positions.get(code)
            if pos is not None and pos.total_amount > 0:
                cur = cd[code]
                ref = cur.last_price if (cur.last_price and cur.last_price > 0) else g.raw[code][-1]['c']
                ok, why, n = order_bridge(context, code, 'sell', qty=int(pos.total_amount))
                log.info('SELL %s %s qty=%s why=%s' % (context.current_dt.date(), code, n, why))
            g.entry.pop(code, None)
            g.pending_sell.pop(code, None)

    if not g.pending_buy:
        return
    cash = float(context.portfolio.available_cash)
    equity = float(context.portfolio.total_value)
    for code in g.pending_buy:
        if code in g.entry:
            continue
        if len(g.entry) >= MAX_POSITIONS:
            break
        if not g.raw[code] or not g.post[code]:
            continue
        raw = g.raw[code][-1]
        post = g.post[code][-1]
        cur = cd[code]
        if cur.paused or cur.is_st:
            continue
        try:
            hi, lo = float(cur.high_limit), float(cur.low_limit)
        except Exception:
            continue
        if not (hi > 0 and lo > 0):
            continue
        f = _factor(code)
        if not f or f <= 0:
            continue
        ref_post = (hi + lo) / 2.0 * f
        close_post = post['c']
        op_raw = float(cur.last_price) if cur.last_price else raw['o']
        op_post = op_raw * f
        if close_post <= 0 or op_post <= 0:
            continue
        if not (op_post >= post['l'] * GAP_GUARD * (ref_post / close_post)):
            if len(g.nav) <= 12:
                log.info('REJ1 %s op=%.4f low=%.4f ref=%.4f close=%.4f' % (code, op_post, post['l'], ref_post, close_post))
            continue
        if not (op_post / ref_post - 1.0 <= (hi * f / ref_post - 1.0) * OPEN_GAIN_FRACTION):
            if len(g.nav) <= 12:
                log.info('REJ2 %s op=%.4f ref=%.4f hi=%.4f f=%.4f' % (code, op_post, ref_post, hi, f))
            continue
        qty = int((equity * TARGET_WEIGHT) / raw['c'] / 100) * 100
        if qty < 100:
            continue
        cost = qty * op_raw
        if cost > cash:
            qty = int(cash / op_raw / 100) * 100
        if qty < 100:
            continue
        ok, why, n = order_bridge(context, code, 'buy', qty=qty)
        log.info('BUY %s %s qty=%s why=%s' % (context.current_dt.date(), code, n, why))
        if not ok:
            continue
        cash -= qty * raw['o']
        g.entry[code] = {'i_sig': len(g.post[code]) - 1, 'i_buy': len(g.post[code]) - 1,
                         'buy_price': op_post, 'qty': qty}
    g.pending_buy = []
