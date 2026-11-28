"""用日历周一、十进制定点行情与独立递推，对照策略实际读取的日周信号。"""
from collections import defaultdict, deque, Counter
from datetime import date, timedelta
from decimal import Decimal as D
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace
import sys

import numpy as np

p = Path(__file__).resolve().parent
src = p / '冻结实测源码/source'
sys.path[:0] = [str(src), str(src / 'audit/rebuild')]
from indicators import technical_observations
from lqw.technical_bars import weekly_bars

base = p / '底座/指标39'
cal = json.loads((base / 'meta.json').read_bytes())['calendar']
dates = [date.fromisoformat(day) for day in cal]
mondays = [d - timedelta(days=d.weekday()) for d in dates]
with np.load(base / 'bars.npz') as data:
    arr = {k: data[k] for k in ('sid','date','open','high','low','close','volume','amount','adj_factor','suspended')}
groups = {sid: np.flatnonzero(arr['sid'] == sid) for sid in np.unique(arr['sid'])}
actual = technical_observations(SimpleNamespace(calendar=cal, arrays=arr), groups, groups)
count = Counter()
max_err = Counter()


def recurse(bars):
    prices = deque(maxlen=9)
    k = d = rsv = D(50)
    ema12 = ema26 = None
    signal = D(0)
    for n, (high, low, close) in enumerate(bars, 1):
        prices.append((high, low))
        if ema12 is None:
            ema12 = ema26 = close
        else:
            ema12 = (ema12 * 11 + close * 2) / 13
            ema26 = (ema26 * 25 + close * 2) / 27
        dif = ema12 - ema26
        signal = (signal * 4 + dif) / 5
        j = None
        if n >= 9:
            high, low = max(x[0] for x in prices), min(x[1] for x in prices)
            if high != low:
                rsv = 100 * (close - low) / (high - low)
            k = (k * 2 + rsv) / 3
            d = (d * 2 + k) / 3
            j = 3 * k - 2 * d
        yield j, n >= 26 and dif > signal


for sid, raw_indices in groups.items():
    entries = []
    week_map = defaultdict(list)
    rows = []
    for i in raw_indices:
        day = arr['date'][i]
        if arr['suspended'][i] != 0 or not np.isfinite(arr['adj_factor'][i]) or arr['adj_factor'][i] <= 0 or min(arr[k][i] for k in ('open','high','low','close')) <= 0:
            assert i not in actual
            continue
        factor = D(str(arr['adj_factor'][i]))
        raw = {k: D(int(arr[k][i])) / 10000 for k in ('open','high','low','close','volume','amount')}
        rows.append(dict(raw, date=cal[day], adj_factor=factor, suspended=False))
        values = [raw[k] * factor for k in ('open','high','low','close')]
        item = (*values, raw['volume'], raw['amount'])
        entries.append((i, day, item))
        week_map[mondays[day]].append(item)
    weeks = list(week_map)
    week_index = {week: i for i, week in enumerate(weeks)}
    aggs = []
    for items in week_map.values():
        aggs.append((items[0][0], max(i[1] for i in items), min(i[2] for i in items), items[-1][3],
                     sum(i[4] for i in items), sum(i[5] for i in items)))
        count['one_to_four_session_security_weeks'] += len(items) < 5
    weekly = list(recurse((v[1], v[2], v[3]) for v in aggs))
    daily = recurse((v[1], v[2], v[3]) for _, _, v in entries)
    for (i, day, _), (daily_j, _) in zip(entries, daily, strict=True):
        w = week_index[mondays[day]]
        end = day + 1 < len(cal) and mondays[day + 1] != mondays[day]
        j, bull = weekly[w] if end else (weekly[w - 1] if w else (None, False))
        for field, value in [('week_j', j), ('daily_j', daily_j)]:
            observed = actual[i][field]
            assert (value is None) == (observed is None)
            if value is not None:
                max_err[field] = max(max_err[field], abs(float(value) - observed))
                count[field] += 1
        count['weekly_bull_mismatches'] += bool(bull) != actual[i]['weekly_bull']
        count['daily_rows'] += 1
    cutoff = cal.index('2026-10-08')
    included = [w for w in weeks if w < mondays[cutoff]]
    # 采用终端日可知的正锚点。OHLC、量、额六项逐根比较。
    eligible = [r for r in rows if r['date'] <= cal[cutoff]]
    if not eligible:
        continue
    anchor = eligible[-1]['adj_factor']
    batched = weekly_bars(rows, cal[cutoff], anchor)
    assert len(batched) == len(included)
    for week, observed in zip(included, batched, strict=True):
        o, h, l, c, vol, amount = aggs[week_index[week]]
        expected = (o / anchor, h / anchor, l / anchor, c / anchor, vol, amount)
        assert expected == tuple(observed[k] for k in ('open','high','low','close','volume','amount'))
    count['six_field_completed_weeks'] += len(batched)
assert len(groups) == 39 and max(max_err.values()) < 1e-8 and count['weekly_bull_mismatches'] == 0
result = dict(securities=len(groups), counts=dict(count), maximum_absolute_error=dict(max_err),
              bars_sha256=sha256((base/'bars.npz').read_bytes()).hexdigest(),
              coverage='含预热，至发布窗末日。六字段合成截至 2026-10-08 的上一已结束自然周。')
(p / '自然周全样本独立回执.json').write_text(json.dumps(result, ensure_ascii=False, indent=2))
print(result)
