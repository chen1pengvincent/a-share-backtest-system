"""Explicit second-precision halt intervals for a daily opening-price proxy.

Parsing a saved interval does not establish its original publication time or
prove an order could have filled. The caller must still verify daily prices
and reconcile whole-day suspension and resumption records.
"""
import re

from .contracts import ResearchBlocked

POLICY = 'explicit-second-multi-interval-after-open-v1'
OPENING_POLICY = 'explicit-second-multi-interval-opening-state-v1'
OPEN = 9 * 3600 + 30 * 60
CLOSE = 15 * 3600
CLOCK = r'[0-9]{2}:[0-9]{2}(?::[0-9]{2})?'
SEGMENT = re.compile('(' + CLOCK + ')-(' + CLOCK + ')')


def fail(message):
    raise ResearchBlocked('multiyear_intraday_suspension', message)


def seconds(text):
    parts = [int(part) for part in text.split(':')]
    hour, minute = parts[:2]
    second = parts[2] if len(parts) == 3 else 0
    if hour > 23 or minute > 59 or second > 59:
        fail('临停时刻无效。')
    return hour * 3600 + minute * 60 + second


def parse_intervals(raw_text):
    return _parse_intervals(raw_text, allow_opening=False)


def parse_opening_intervals(raw_text):
    """New policy only: a 09:30 start blocks opening orders, not daily prices."""
    return _parse_intervals(raw_text, allow_opening=True)


def _parse_intervals(raw_text, *, allow_opening):
    """Only exact ASCII clocks/separators are accepted; never sort or repair."""
    if not isinstance(raw_text, str) or not raw_text:
        fail('临停时段缺失或格式不能明确解释。')
    result = []
    previous_end = None
    for part in raw_text.split(','):
        matched = SEGMENT.fullmatch(part)
        if matched is None:
            fail('临停时段缺失或格式不能明确解释。')
        start, end = matched.groups()
        first, last = seconds(start), seconds(end)
        valid_start = OPEN <= first if allow_opening else OPEN < first
        if not valid_start or not first < last <= CLOSE:
            fail('临停覆盖开盘或时段不成立，不能使用日线首笔价冒充开盘价。')
        if previous_end is not None and first < previous_end:
            fail('同日临停时段重叠或顺序不明确；未重新排序或合并。')
        result.append({'start': start, 'end': end, 'start_seconds': first, 'end_seconds': last,
                       'timezone': 'Asia/Shanghai', 'original_publication_time': None})
        previous_end = last
    return result


def opening_suspension(records, current):
    """Return whole-day status and raw-preserving checks for the opt-in policy."""
    return _opening_suspension(records, current, allow_opening=False)


def opening_state(records, current):
    """Keep whole-day missing-price status separate from opening tradability.

    A timed S starting at 09:30 leaves full_day_suspended false. The caller
    must retain and validate the actual daily bar, and block opening fills.
    An untimed whole-day S remains the only missing-daily-bar interpretation.
    """
    full_day, checks = _opening_suspension(records, current, allow_opening=True)
    return {'full_day_suspended': full_day,
            'opening_blocked': full_day or any(c['opening_blocked'] for c in checks),
            'checks': checks, 'policy': OPENING_POLICY, 'original_opening_publication_time': None}


def _opening_suspension(records, current, *, allow_opening):
    full_day = False
    checks = []
    all_intervals = []
    for row in records:
        kind, timing = row.get('suspend_type'), row.get('suspend_timing')
        if kind not in {'S', 'R'}:
            fail(current + '未知停复牌状态。')
        if timing is None or timing == '':
            full_day |= kind == 'S'
            continue
        if kind != 'S':
            fail(current + '复牌记录包含尚未解释的时段。')
        intervals = _parse_intervals(timing, allow_opening=allow_opening)
        for interval in intervals:
            first, last = interval['start_seconds'], interval['end_seconds']
            if any(first < end and start < last for start, end in all_intervals):
                fail(current + '不同原记录的临停时段重复或重叠。')
            all_intervals.append((first, last))
        checks.append({'source_record': row, 'raw_text': timing, 'intervals': intervals,
            'opening_proxy_basis': 'all_explicit_intervals_start_after_0930_and_complete_daily_prices_required',
            'original_opening_publication_time': None, 'policy': POLICY})
        if allow_opening:
            blocked = any(interval['start_seconds'] == OPEN for interval in intervals)
            checks[-1].update(policy=OPENING_POLICY, opening_blocked=blocked,
                opening_proxy_basis=('explicit_halt_covers_0930_opening_orders_blocked_complete_daily_prices_retained'
                                     if blocked else 'all_explicit_intervals_start_after_0930_and_complete_daily_prices_required'))
    if full_day and checks:
        fail(current + '全天停牌与盘中临停记录并存，不能推定为全天停牌或开盘可交易。')
    if any(row.get('suspend_type') == 'R' for row in records) and any(row.get('suspend_type') == 'S' for row in records):
        fail(current + '同日停复牌原记录缺少可核对的先后次序。')
    return full_day, checks
