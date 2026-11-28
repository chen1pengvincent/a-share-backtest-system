"""Apply explicitly evidenced low-price exceptions after price rounding."""
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP

from .contracts import ResearchBlocked, decimal


def validate_low_price_policy(policy, tick):
    if policy is None:
        return None
    quantum = decimal(tick)
    if not isinstance(policy, dict) or quantum <= 0:
        raise ResearchBlocked("v04_price_limit_policy", "低价股票规则须为有依据的明确对象。")
    kind = policy.get("kind")
    required = {"kind"} if kind == "minimum_tick_change" else {"kind", "threshold", "inclusive", "change"}
    if kind not in {"minimum_tick_change", "fixed_change_below"} or not required <= policy.keys() or policy.keys() - required - {"minimum_price"}:
        raise ResearchBlocked("v04_price_limit_policy", "低价股票规则类型或字段不完整。")
    for key in ("threshold", "change", "minimum_price"):
        if key in policy:
            number = decimal(policy[key])
            if number <= 0 or number % quantum:
                raise ResearchBlocked("v04_price_limit_policy", "低价阈值、价差及最低价须符合价格单位。")
    if kind == "fixed_change_below" and type(policy["inclusive"]) is not bool:
        raise ResearchBlocked("v04_price_limit_policy", "低价阈值是否包含本数必须明确。")
    return deepcopy(policy)


def price_band(reference, *, tick, up_ratio, down_ratio, low_price_policy=None):
    reference, quantum = decimal(reference), decimal(tick)
    up, down = decimal(up_ratio), decimal(down_ratio)
    if reference <= 0 or quantum <= 0 or reference % quantum or not 0 <= up <= 1 or not 0 <= down < 1:
        raise ResearchBlocked("v04_price_limit_inputs", "涨跌停计算须使用有效参考价、价格单位和明确比例。")
    def rounded(number):
        return (number / quantum).quantize(Decimal(1), rounding=ROUND_HALF_UP) * quantum
    upper, lower = rounded(reference * (1 + up)), rounded(reference * (1 - down))
    policy = validate_low_price_policy(low_price_policy, quantum)
    if policy:
        if policy["kind"] == "minimum_tick_change":
            if upper - reference < quantum:
                upper = reference + quantum
            if reference - lower < quantum:
                lower = reference - quantum
        elif reference < decimal(policy["threshold"]) or (policy["inclusive"] and reference == decimal(policy["threshold"])):
            upper, lower = reference + decimal(policy["change"]), reference - decimal(policy["change"])
        if "minimum_price" in policy:
            upper, lower = max(upper, decimal(policy["minimum_price"])), max(lower, decimal(policy["minimum_price"]))
    return upper, lower
