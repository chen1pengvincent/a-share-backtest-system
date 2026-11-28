"""Replaceable v0.4 strategies, immutable definitions and explicit factor layers.

This module proposes targets and lot-specific exits. It never holds a Store,
places an order, reads a future label, or changes account cash.
"""
from __future__ import annotations

from copy import deepcopy
from decimal import Decimal
from math import sqrt
from functools import lru_cache

from .contracts import ResearchBlocked, decimal, integer
from .store import canonical, digest
from .v04_inputs import circ_mv_yuan, cutoff, timestamp

ZERO, ONE = Decimal(0), Decimal(1)


@lru_cache(maxsize=64)
def _check_python_source(source):
    from .v04_python import check_python_source
    return check_python_source(source)


def test_strategy(kind="momentum"):
    """Explicit engineering fixtures; saving one does not adopt an investment rule."""
    bbi = kind == "bbi_pullback"
    return {
        "name": "BBI-MA60 严格B适配测试" if bbi else "20日动量测试策略",
        "family_id": "bbi-test" if bbi else "momentum-test", "kind": kind,
        "purpose": "engineering_test", "price_basis": "adjusted" if bbi else "raw",
        "universe": {"markets": ["SSE", "SZSE"], "exclude_st": True, "exclude_delisting": True,
                     "min_circ_mv_yuan": "5000000000" if bbi else None},
        "entry": {"window": 80 if bbi else 20, "j_threshold": "-13"} if bbi else {"window": 20, "threshold": "0"},
        "portfolio": {"target_weight": "0.1" if bbi else "0.2", "max_single_weight": "0.1" if bbi else "0.3",
                      "max_positions": 10 if bbi else 5, "max_buy_securities": 5 if bbi else 3,
                      "add_to_existing": False, "cross_lot_policy": "explicit_lots_only"},
        "exit": {"stop_loss_multiple": "0.98" if bbi else None, "stop_loss_anchor": "signal_low",
                 "take_profit_multiple": "1.10" if bbi else None, "max_hold_days": 63 if bbi else 20,
                 "trend_exit": bbi, "risk_exit": True, "paused_policy": "count_days_wait",
                 "conflict": "exit_priority", "pending": "until_fill", "known_true_exit": "proceed"},
        "execution": {"model": "strict_b", "cash_policy": "shrink_before_publish",
                      "commission_rate": "0.0001", "minimum_commission": "5", "slippage_bps": "15",
                      "quantity_reference": "signal_close", "reserve": "known_upper_price_plus_fees"},
        "buy_conditions": {"gap_guard": "0.98", "open_gain_fraction": "0.35"} if bbi else None,
        "factor_layers": [], "missing_policy": "block_affected", "tie_break": "security_id",
        "unused_exit_types": ["trailing_stop"], "state_policy": "explicit_json",
    }


def normalize_factor(spec):
    if not isinstance(spec, dict):
        raise ResearchBlocked("factor_definition", "因子须有完整定义。")
    out = deepcopy(spec)
    if out.get("kind") not in {"field", "momentum", "ma_gap", "volatility", "python"}:
        raise ResearchBlocked("factor_kind", "支持字段、动量、均线偏离、波动率或受控Python因子。")
    if out.get("price_basis") not in {"raw", "adjusted"}:
        raise ResearchBlocked("factor_price_basis", "因子必须明确原价或动态复权。")
    if out["kind"] == "field" and out.get("field") not in {"open", "high", "low", "close", "volume", "amount", "circ_mv_yuan"}:
        raise ResearchBlocked("factor_field", "字段因子未声明受支持字段。")
    out["window"] = integer(out.get("window"), "factor window", 1)
    if out["window"] > 10000:
        raise ResearchBlocked("factor_window", "因子窗口超过10000根，须缩小明确的研究范围。")
    if out["kind"] == "python":
        source = out.get("source")
        if not isinstance(source, str) or not source.strip():
            raise ResearchBlocked("python_source", "Python因子须有evaluate函数源码。")
        _check_python_source(source)
    out["version"] = digest({k: v for k, v in out.items() if k != "version"})
    return out


def normalize_strategy(spec):
    if not isinstance(spec, dict):
        raise ResearchBlocked("strategy_definition", "策略须为完整定义对象。")
    out = deepcopy(spec)
    required = {"name", "family_id", "kind", "purpose", "price_basis", "universe", "entry", "portfolio", "exit", "execution",
                "factor_layers", "missing_policy", "tie_break", "state_policy", "unused_exit_types"}
    if required - out.keys():
        raise ResearchBlocked("incomplete_strategy", "策略缺少：" + "、".join(sorted(required - out.keys())))
    if out["kind"] not in {"momentum", "price_above_ma", "bbi_pullback", "python"}:
        raise ResearchBlocked("strategy_kind", "策略类型尚未实现，不能以默认模板代替。")
    if any(not isinstance(out[k], str) or not out[k].strip() for k in ("name", "family_id", "purpose")):
        raise ResearchBlocked("strategy_identity", "策略名称、家族及用途必须明确。")
    if out["price_basis"] not in {"raw", "adjusted"} or out["missing_policy"] != "block_affected" or out["tie_break"] != "security_id" or out["state_policy"] != "explicit_json":
        raise ResearchBlocked("strategy_policy", "价格、缺失、同分或状态政策未定义。")
    universe = out["universe"]
    if (not isinstance(universe, dict) or not isinstance(universe.get("markets"), list)
            or not universe["markets"] or set(universe["markets"]) - {"SSE", "SZSE"}
            or any(type(universe.get(k)) is not bool for k in ("exclude_st", "exclude_delisting"))):
        raise ResearchBlocked("strategy_universe", "首版沪深股票范围及ST/退市整理过滤必须明确。")
    if "min_circ_mv_yuan" not in universe or (universe["min_circ_mv_yuan"] is not None and decimal(universe["min_circ_mv_yuan"]) < 0):
        raise ResearchBlocked("strategy_market_cap", "市值门槛须明确数值或不使用。")
    p = out["portfolio"]
    if not isinstance(p, dict) or set(p) != {"target_weight", "max_single_weight", "max_positions", "max_buy_securities", "add_to_existing", "cross_lot_policy"}:
        raise ResearchBlocked("portfolio_definition", "持仓、买入额度、单股上限、加仓与批次政策必须完整。")
    if not ZERO < decimal(p["target_weight"]) <= decimal(p["max_single_weight"]) <= ONE or type(p["add_to_existing"]) is not bool:
        raise ResearchBlocked("portfolio_weight", "目标和单股上限必须在0至1之间且顺序正确。")
    for key in ("max_positions", "max_buy_securities"):
        p[key] = integer(p[key], key, 1)
    if p["cross_lot_policy"] not in {"explicit_lots_only", "disabled"}:
        raise ResearchBlocked("lot_policy", "跨批次分配须另行明确；本版支持指定批次，不暗用FIFO。")
    exits = out["exit"]
    exit_fields = {"stop_loss_multiple", "stop_loss_anchor", "take_profit_multiple", "max_hold_days", "trend_exit", "risk_exit", "paused_policy", "conflict", "pending", "known_true_exit"}
    if not isinstance(exits, dict) or set(exits) != exit_fields:
        raise ResearchBlocked("exit_definition", "退出类型、未使用项、停牌、冲突及待卖政策须明确。")
    if exits["stop_loss_multiple"] is not None and not ZERO < decimal(exits["stop_loss_multiple"]) < ONE:
        raise ResearchBlocked("stop_loss", "止损比例须在0和1之间，或明确不使用。")
    if exits["take_profit_multiple"] is not None and decimal(exits["take_profit_multiple"]) <= ONE:
        raise ResearchBlocked("take_profit", "止盈倍数须大于1，或明确不使用。")
    if exits["max_hold_days"] is not None:
        exits["max_hold_days"] = integer(exits["max_hold_days"], "max_hold_days", 1)
    if (exits["stop_loss_anchor"] != "signal_low" or exits["paused_policy"] != "count_days_wait"
            or exits["conflict"] != "exit_priority" or exits["pending"] != "until_fill" or exits["known_true_exit"] != "proceed"
            or any(type(exits[k]) is not bool for k in ("trend_exit", "risk_exit"))):
        raise ResearchBlocked("exit_policy", "退出冲突、停牌或持续规则不受支持。")
    e = out["execution"]
    if (not isinstance(e, dict) or e.get("model") != "strict_b" or e.get("cash_policy") not in {"shrink_before_publish", "skip"}
            or e.get("quantity_reference") != "signal_close" or e.get("reserve") != "known_upper_price_plus_fees"):
        raise ResearchBlocked("execution_configuration", "须选择发布前缩量或整单跳过，固定股数及事前价格预留不可省略。")
    for key in ("commission_rate", "minimum_commission", "slippage_bps"):
        if key not in e or decimal(e[key]) < 0:
            raise ResearchBlocked("execution_costs", "费用及滑点必须明确为非负数。")
    if e.get("price_rounding", "adverse") not in {"adverse", "nearest"}:
        raise ResearchBlocked("execution_costs", "价格取整须选择 adverse 或 nearest。")
    entry = out["entry"]
    if not isinstance(entry, dict):
        raise ResearchBlocked("entry_definition", "入场条件缺失。")
    entry["window"] = integer(entry.get("window"), "entry window", 2)
    if entry["window"] > 10000:
        raise ResearchBlocked("entry_window", "历史窗口超过本版限额。")
    if out["kind"] == "bbi_pullback":
        if entry["window"] != 80 or out["price_basis"] != "adjusted" or "j_threshold" not in entry:
            raise ResearchBlocked("bbi_definition", "本测试BBI使用80根有效K线及动态复权，J阈值须明确。")
        decimal(entry["j_threshold"])
        conditions = out.get("buy_conditions")
        if not isinstance(conditions, dict) or set(conditions) != {"gap_guard", "open_gain_fraction"}:
            raise ResearchBlocked("bbi_buy_conditions", "BBI跳空与开盘涨幅条件须明确。")
        if not ZERO < decimal(conditions["gap_guard"]) <= ONE or not ZERO <= decimal(conditions["open_gain_fraction"]) <= ONE:
            raise ResearchBlocked("bbi_buy_conditions", "BBI价格条件比例超出范围。")
    elif out["kind"] == "python":
        if not isinstance(out.get("source"), str) or not out["source"].strip():
            raise ResearchBlocked("python_source", "Python策略须有evaluate源码。")
        _check_python_source(out["source"])
    else:
        decimal(entry.get("threshold"))
    uses_seen = set()
    if not isinstance(out["factor_layers"], list):
        raise ResearchBlocked("factor_layers", "因子作用必须是明确列表。")
    for layer in out["factor_layers"]:
        if not isinstance(layer, dict):
            raise ResearchBlocked("factor_layer", "因子作用定义缺失。")
        layer["factor"] = normalize_factor(layer.get("factor"))
        uses = layer.get("uses")
        if not isinstance(uses, list) or not uses or len(set(uses)) != len(uses) or set(uses) - {"display", "rank", "filter", "position", "exit"}:
            raise ResearchBlocked("factor_use", "须明确仅展示、排序、筛选、仓位或退出用途。")
        # Multiple independently named factors may filter/exit. Composite rank or
        # allocation needs a declared formula rather than accidental loop order.
        for use in {"rank", "position"} & set(uses):
            if use in uses_seen:
                raise ResearchBlocked("factor_combination", "多排序或多仓位因子需先定义组合公式，不能靠列表次序覆盖。")
            uses_seen.add(use)
        if "rank" in uses and layer.get("direction") not in {"ascending", "descending"}:
            raise ResearchBlocked("factor_rank", "因子排序方向必须明确。")
        for use in ("filter", "exit"):
            if use in uses:
                rule = layer.get(use)
                if not isinstance(rule, dict) or rule.get("operator") not in {">", ">=", "<", "<=", "=="} or "threshold" not in rule:
                    raise ResearchBlocked("factor_condition", "筛选或退出须明确比较符与阈值。")
                decimal(rule["threshold"])
                if use == "exit" and not ZERO < decimal(rule.get("fraction")) <= ONE:
                    raise ResearchBlocked("factor_exit", "退出须明确卖出比例。")
        if "position" in uses:
            rule = layer.get("position")
            if (not isinstance(rule, dict) or set(rule) != {"intercept", "slope", "min", "max", "rebalance_existing"}
                    or type(rule["rebalance_existing"]) is not bool):
                raise ResearchBlocked("factor_position", "仓位映射需明确截距、斜率、上下限及是否调整旧仓。")
            if not ZERO <= decimal(rule["min"]) <= decimal(rule["max"]) <= ONE:
                raise ResearchBlocked("factor_position", "仓位映射范围必须在0至1之间。")
            decimal(rule["intercept"]); decimal(rule["slope"])
    out["schema_version"] = "v04-strategy-1"
    out["version"] = digest({k: v for k, v in out.items() if k != "version"})
    return out


def _known(value):
    return {"status": "known", "value": str(value), "reason": None}


def _unknown(reason, status="missing"):
    return {"status": status, "value": None, "reason": reason}


def price_series(rows, basis, day, *, fields=("high", "low", "close")):
    if not rows:
        raise ResearchBlocked("history_missing", "没有可用历史行情。")
    anchor = rows[-1].get("adj_factor") if basis == "adjusted" else None
    if basis == "adjusted" and anchor is None:
        raise ResearchBlocked("adjustment_missing", "缺少当日复权锚因子，不能默认1。")
    output = []
    for row in rows:
        if any(row.get(field) is None for field in fields):
            raise ResearchBlocked("history_missing", "计算所需历史字段有缺失，不能压缩未知行情。")
        ratio = ONE
        if basis == "adjusted":
            if row.get("adj_factor") is None or (row.get("adj_known_at") and timestamp(row["adj_known_at"]) > cutoff(day)):
                raise ResearchBlocked("adjustment_missing", "复权因子缺失或在决策之后才可用。")
            ratio = decimal(row["adj_factor"]) / decimal(anchor)
        output.append({k: decimal(row[k]) * ratio for k in fields})
    return output


def bbi_indicators(rows, day, *, price_basis="adjusted"):
    rows = [row for row in rows if row.get("suspended") is not True and row["date"] <= day]
    if len(rows) < 60:
        return {"status": "warmup", "reason": "有效K线不足60根", "valid_bars": len(rows), "bbi": None, "ma60": None, "j": None}
    try:
        series = price_series(rows, price_basis, day)
    except ResearchBlocked as exc:
        return {"status": "missing", "reason": str(exc), "valid_bars": len(rows), "bbi": None, "ma60": None, "j": None}
    closes = [r["close"] for r in series]
    bbi = sum(sum(closes[-n:]) / n for n in (3, 6, 12, 24)) / 4
    ma60 = sum(closes[-60:]) / 60
    k, d, j = Decimal(50), Decimal(50), None
    rsv = Decimal(50)
    for index, row in enumerate(series[8:], start=8):
        window = series[max(0, index - 8):index + 1]
        low, high = min(r["low"] for r in window), max(r["high"] for r in window)
        if high > low:
            rsv = (row["close"] - low) / (high - low) * 100
        k = (rsv + 2 * k) / 3
        d = (k + 2 * d) / 3
        j = 3 * k - 2 * d
    return {"status": "known", "reason": None,
            "bbi": str(bbi), "ma60": str(ma60), "k": str(k), "d": str(d), "j": str(j), "valid_bars": min(80, len(rows))}


def compute_factor(spec, context, securities=None, *, provenance_sink=None):
    spec = normalize_factor(spec)
    ids = list(context["securities"] if securities is None else securities)
    if spec["kind"] == "python":
        from .v04_python import run_python
        # The process JSON boundary provides isolation. Copying every historical
        # row here before selecting the requested window multiplies peak memory.
        from .data_integrity import GuardedMap
        context = context.python_payload() if isinstance(context, GuardedMap) else context
        child = dict(context)
        child["securities"] = ids
        child["history"] = {sid: context["history"].get(sid, [])[-spec["window"]:] for sid in ids}
        invocation = run_python(spec["source"], child, spec.get("parameters", {}), {}, resource_profile="market")
        if provenance_sink is not None:
            provenance_sink.append({"phase": "factor", "factor_version": spec["version"], "date": context["date"],
                                    "provenance": invocation.get("provenance"), "logs": invocation.get("logs", "")})
        result = invocation.get("output", {})
        values = result.get("factors")
        if not isinstance(values, dict) or set(values) != set(ids):
            raise ResearchBlocked("python_factor_output", "Python因子必须逐项返回请求证券，包括缺值原因；不得漏证券或夹带未知证券。")
        output = {}
        for sid, value in values.items():
            if not isinstance(value, dict) or value.get("status") not in {"known", "missing", "undefined", "warmup"}:
                raise ResearchBlocked("python_factor_output", "Python因子须区分已知、缺失、未定义和预热。")
            output[sid] = _known(decimal(value.get("value"))) if value["status"] == "known" else _unknown(value.get("reason") or "Python未给出可用值", value["status"])
        return output
    output = {}
    for sid in ids:
        try:
            rows = context["history"].get(sid, [])
            if not rows or rows[-1]["date"] != context["date"]:
                raise ResearchBlocked("factor_day_missing", "因子当日行情不可用。")
            window = spec["window"]
            needed = window + 1 if spec["kind"] in {"momentum", "volatility"} else window
            if len(rows) < needed:
                output[sid] = _unknown("因子预热不足", "warmup")
                continue
            if spec["kind"] == "field":
                field = spec["field"]
                value = circ_mv_yuan(rows[-1].get("circ_mv"), rows[-1].get("circ_mv_unit")) if field == "circ_mv_yuan" else rows[-1].get(field)
                if value is None:
                    raise ResearchBlocked("factor_field_missing", "因子所需字段缺失。")
                output[sid] = _known(decimal(value))
                continue
            used_rows = rows[-needed:]
            if any(used_rows[0]["date"] <= day <= context["date"] for day in context.get("history_gaps", {}).get(sid, [])):
                raise ResearchBlocked("history_gap", "因子实际窗口存在未解释缺口。")
            series = price_series(used_rows, spec["price_basis"], context["date"], fields=("close",))
            prices = [row["close"] for row in series]
            if spec["kind"] == "momentum":
                value = prices[-1] / prices[0] - 1
            elif spec["kind"] == "ma_gap":
                value = prices[-1] / (sum(prices) / len(prices)) - 1
            else:
                returns = [b / a - 1 for a, b in zip(prices, prices[1:])]
                if len(returns) < 2:
                    output[sid] = _unknown("波动率样本不足", "undefined")
                    continue
                mean = sum(returns) / len(returns)
                value = (sum((r - mean) ** 2 for r in returns) / (len(returns) - 1)).sqrt()
            output[sid] = _known(value)
        except ResearchBlocked as exc:
            output[sid] = _unknown(str(exc))
    return output


def _condition(value, rule):
    left, right = decimal(value), decimal(rule["threshold"])
    return {">": left > right, ">=": left >= right, "<": left < right, "<=": left <= right, "==": left == right}[rule["operator"]]


def _eligibility(spec, context, sid):
    membership = context["membership"][sid]
    if membership["status"] != "included":
        return {"status": membership["status"], "reason": membership["reason"]}
    meta = context["security_metadata"][sid]
    if meta["market"] not in spec["universe"]["markets"]:
        return {"status": "excluded", "reason": "不在本策略市场范围"}
    row = context["current"].get(sid)
    if row is None:
        return {"status": "unknown", "reason": "当日行情缺失或尚不可用"}
    if row.get("suspended") is None:
        return {"status": "unknown", "reason": "当日停牌状态未知"}
    if row["suspended"]:
        return {"status": "excluded", "reason": "当日停牌不生成新买入"}
    for field, flag in (("st", "exclude_st"), ("delisting", "exclude_delisting")):
        if spec["universe"][flag]:
            if row.get(field) is None:
                return {"status": "unknown", "reason": field + "历史状态未知"}
            if row[field]:
                return {"status": "excluded", "reason": field + "历史状态不合格"}
    minimum = spec["universe"]["min_circ_mv_yuan"]
    needs_cap = minimum is not None or spec["kind"] == "bbi_pullback"
    market_cap = circ_mv_yuan(row.get("circ_mv"), row.get("circ_mv_unit")) if needs_cap else None
    if needs_cap:
        if market_cap is None:
            return {"status": "unknown", "reason": "历史流通市值缺失"}
        if minimum is not None and market_cap < decimal(minimum):
            return {"status": "excluded", "reason": "低于该策略流通市值门槛"}
    return {"status": "eligible", "reason": None, "market_cap": market_cap}


def _entry(spec, context, sid):
    eligibility = _eligibility(spec, context, sid)
    if eligibility["status"] != "eligible":
        return eligibility
    market_cap = eligibility["market_cap"]
    row = context["current"][sid]
    if spec["kind"] == "bbi_pullback" and context.get("history_gaps", {}).get(sid):
        return {"status": "unknown", "reason": "指标窗口有未解释的历史缺口"}
    rows = context["history"].get(sid, [])
    if spec["kind"] == "bbi_pullback":
        indicators = bbi_indicators(rows, context["date"], price_basis=spec["price_basis"])
        if indicators["status"] != "known":
            return {"status": "unknown" if indicators["status"] == "missing" else "excluded", "reason": indicators["reason"], "indicators": indicators}
        hit = decimal(indicators["bbi"]) > decimal(indicators["ma60"]) and decimal(indicators["j"]) < decimal(spec["entry"]["j_threshold"])
        score = market_cap
    else:
        kind = "momentum" if spec["kind"] == "momentum" else "ma_gap"
        factor = {"kind": kind, "window": spec["entry"]["window"], "price_basis": spec["price_basis"]}
        value = compute_factor(factor, context, [sid])[sid]
        if value["status"] != "known":
            return {"status": "unknown" if value["status"] == "missing" else "excluded", "reason": value["reason"], "indicators": value}
        indicators = {"entry_value": value["value"]}
        score = decimal(value["value"])
        hit = score > decimal(spec["entry"]["threshold"])
    return {"status": "hit" if hit else "not_hit", "reason": "满足完整入场规则" if hit else "未满足入场条件",
            "base_score": str(score) if score is not None else None, "indicators": indicators,
            "anchors": {"signal_date": context["date"], "signal_low": row["low"], "signal_close": row["close"], "signal_adj_factor": row.get("adj_factor") if spec["price_basis"] == "adjusted" else None,
                        "signal_adj_factor_known_at": row.get("adj_known_at") if spec["price_basis"] == "adjusted" else None}}


def history_window_for_strategy(spec):
    """Only native declared formulae may reduce the historical input window."""
    entry = spec["entry"]["window"]
    if spec["kind"] == "momentum":
        entry += 1
    if spec["kind"] in {"bbi_pullback", "python"} or spec["exit"]["trend_exit"]:
        entry = max(80, entry)
    return max([entry, *[layer["factor"]["window"] + (layer["factor"]["kind"] in {"momentum", "volatility"})
                       for layer in spec["factor_layers"]]])


def evaluate_exits(spec, context, lots, *, provenance_sink=None):
    """Each supplied lot is already matched to its own bound exit version."""
    rules, results, proposals = spec["exit"], [], []
    for lot in lots:
        sid = lot["security_id"]
        lot_id = lot.get("lot_id", lot.get("id"))
        row = context["current"].get(sid)
        reasons, unknown = [], []
        if rules["risk_exit"]:
            if row and (row.get("st") is True or row.get("delisting") is True):
                reasons.append("risk_state")
            elif row is None or row.get("st") is None or row.get("delisting") is None:
                unknown.append("risk_state_unknown")
        paused = row is not None and row.get("suspended") is True
        if not paused:
            if row is None or row.get("suspended") is None:
                unknown.append("current_bar_or_suspension_unknown")
            else:
                anchors = lot.get("anchors", {})
                current_factor = row.get("adj_factor") if spec["price_basis"] == "adjusted" else "1"
                if rules["stop_loss_multiple"] is not None:
                    source_factor = anchors.get("signal_adj_factor") if spec["price_basis"] == "adjusted" else "1"
                    if spec["price_basis"] == "adjusted" and anchors.get("signal_adj_factor_known_at") and timestamp(anchors["signal_adj_factor_known_at"]) > cutoff(context["date"]):
                        source_factor = None
                    if anchors.get("signal_low") is None or source_factor is None or current_factor is None or row.get("low") is None:
                        unknown.append("stop_loss_anchor_missing")
                    elif decimal(row["low"]) < decimal(anchors["signal_low"]) * decimal(source_factor) / decimal(current_factor) * decimal(rules["stop_loss_multiple"]):
                        reasons.append("stop_loss")
                if rules["take_profit_multiple"] is not None:
                    buy_factor = anchors.get("buy_adj_factor") if spec["price_basis"] == "adjusted" else "1"
                    if spec["price_basis"] == "adjusted" and anchors.get("buy_adj_factor_known_at") and timestamp(anchors["buy_adj_factor_known_at"]) > cutoff(context["date"]):
                        buy_factor = None
                    buy_price = lot.get("buy_price", lot.get("fill_price"))
                    if buy_price is None or buy_factor is None or current_factor is None or row.get("close") is None:
                        unknown.append("take_profit_anchor_missing")
                    elif decimal(row["close"]) >= decimal(buy_price) * decimal(buy_factor) / decimal(current_factor) * decimal(rules["take_profit_multiple"]):
                        reasons.append("take_profit")
                if rules["trend_exit"]:
                    values = bbi_indicators(context["history"].get(sid, []), context["date"], price_basis=spec["price_basis"])
                    if values.get("bbi") is None or values.get("ma60") is None:
                        unknown.append("trend_unknown")
                    elif decimal(values["bbi"]) < decimal(values["ma60"]):
                        reasons.append("trend")
                if rules["max_hold_days"] is not None:
                    bought = lot.get("buy_date", lot.get("acquired_date"))
                    if not bought:
                        unknown.append("buy_date_missing")
                    else:
                        held = sum(bought <= d <= context["date"] for d in context["calendar_through_date"])
                        if held >= rules["max_hold_days"]:
                            reasons.append("time")
        quantity = integer(lot["quantity"], "lot quantity", 1)
        factor_quantity = 0
        for layer in spec["factor_layers"]:
            if "exit" not in layer["uses"]:
                continue
            value = compute_factor(layer["factor"], context, [sid], provenance_sink=provenance_sink)[sid]
            if value["status"] != "known":
                unknown.append("exit_factor:" + str(value["reason"]))
            elif _condition(value["value"], layer["exit"]):
                reasons.append("factor_exit:" + layer["factor"]["version"])
                factor_quantity = max(factor_quantity, int(Decimal(quantity) * decimal(layer["exit"]["fraction"])))
        sell_qty = quantity if any(not r.startswith("factor_exit:") for r in reasons) else factor_quantity
        result = {"lot_id": lot_id, "security_id": sid, "exit_version": lot.get("exit_version"), "reasons": reasons,
                  "unknown": unknown, "paused": paused, "status": "triggered" if sell_qty else "unknown" if unknown else "not_triggered"}
        results.append(result)
        if sell_qty:
            proposals.append({"lot_id": lot_id, "quantity": sell_qty, "reason": ";".join(reasons)})
    return results, proposals


def _python_context(context, securities, lots, phase):
    # Only replace the selected mappings; run_python serializes them into the
    # isolated child, whose mutations cannot reach this process's context.
    from .data_integrity import GuardedMap
    context = context.python_payload() if isinstance(context, GuardedMap) else context
    result = dict(context)
    result["phase"] = phase
    result["securities"] = sorted(securities)
    for field in ("history", "current", "membership", "security_metadata", "history_gaps"):
        result[field] = {sid: context.get(field, {}).get(sid) for sid in securities}
    for sid in result.pop("_frozen_price_securities", ()):
        if result["current"].get(sid) is not None:
            result["current"][sid] = dict(result["current"][sid], suspended=True)
    result["lots"] = list(lots)
    return result


def _python_exit_proposals(output, lots):
    if not isinstance(output, dict) or set(output) - {"candidates", "exits", "state"} or output.get("candidates", []) != []:
        raise ResearchBlocked("python_management_output", "持仓管理调用只允许退出和状态，不得生成新机会候选。")
    if not isinstance(output.get("exits", []), list) or not isinstance(output.get("state", {}), dict):
        raise ResearchBlocked("python_management_output", "持仓管理须返回明确退出列表和JSON状态。")
    lot_map = {lot.get("lot_id", lot.get("id")): lot for lot in lots}
    seen, result = set(), []
    for row in output.get("exits", []):
        if not isinstance(row, dict):
            raise ResearchBlocked("python_exit", "Python退出必须是明确对象。")
        lot = lot_map.get(row.get("lot_id"))
        if lot is None or row["lot_id"] in seen or not 0 < integer(row.get("quantity"), "exit quantity", 1) <= integer(lot["quantity"], "lot quantity", 1):
            raise ResearchBlocked("python_exit", "Python只能管理本次指定且绑定本版本的批次，不得重复卖出。")
        seen.add(row["lot_id"])
        result.append({"lot_id": row["lot_id"], "quantity": integer(row["quantity"], "exit quantity", 1), "reason": str(row.get("reason") or "Python退出提议")})
    return result


def evaluate_strategy(spec, context, *, lots=(), exit_definitions=None, macro=None, state=None, _entry_results=None):
    spec = normalize_strategy(spec)
    if _entry_results is not None and spec["kind"] != "bbi_pullback":
        raise ValueError("预计算入场结果仅供共享BBI计算路径使用")
    macro = macro or {"mode": "independent"}
    if macro.get("mode") not in {"independent", "linked"}:
        raise ResearchBlocked("macro_mode", "须明确独立或联动模式。")
    allowed = macro["mode"] == "independent" or (macro.get("status") == "allow" and macro.get("date") == context["date"] and bool(macro.get("rule_version")))
    state = deepcopy(state or {})
    if not isinstance(state, dict):
        raise ResearchBlocked("strategy_state", "策略状态必须为JSON对象。")
    exit_rows, sells, python_groups, python_runs = [], [], {}, []
    for lot in lots:
        version = lot.get("exit_version")
        bound = (exit_definitions or {}).get(version)
        if bound is None and version in {spec["version"], None}:
            bound = spec
        if bound is None:
            exit_rows.append({"lot_id": lot.get("lot_id", lot.get("id")), "status": "unknown", "reason": "绑定的退出版本不可得"})
            continue
        bound = normalize_strategy(bound)
        rows, proposals = evaluate_exits(bound, context, [lot], provenance_sink=python_runs)
        exit_rows.extend(rows); sells.extend(proposals)
        if bound["kind"] == "python":
            python_groups.setdefault(version or bound["version"], {"definition": bound, "lots": []})["lots"].append(lot)
    exit_states = deepcopy(state.get("exit_by_version", {}))
    for version, group in python_groups.items():
        from .v04_python import run_python
        managed = group["lots"]
        bound = group["definition"]
        # Rotation exits compare a held security with the declared read universe.
        # The managed lot list and _python_exit_proposals still restrict sales
        # to this strategy version; read scope is not ownership permission.
        read_ids = set(context["securities"])
        read_ids.update(lot["security_id"] for lot in managed)
        child = _python_context(context, read_ids, managed, "position_management")
        invocation = run_python(bound["source"], child, bound.get("parameters", {}), exit_states.get(version, {}), resource_profile="market")
        output = invocation["output"]
        python_runs.append({"phase": "position_management", "strategy_version": version, "provenance": invocation.get("provenance"), "logs": invocation.get("logs", "")})
        sells.extend(_python_exit_proposals(output, managed))
        exit_states[version] = output.get("state", {})
    # Different known reasons on the same lot combine once; no double shares.
    combined = {}
    for proposal in sells:
        old = combined.get(proposal["lot_id"])
        if old is None:
            combined[proposal["lot_id"]] = deepcopy(proposal)
        else:
            old["quantity"] = max(old["quantity"], proposal["quantity"])
            old["reason"] += ";" + proposal["reason"]
    sells = list(combined.values())
    result = {"strategy_version": spec["version"], "date": context["date"], "base_hits": [], "universe_results": [],
              "layer_results": [], "candidates": [], "exits": sells, "exit_checks": exit_rows,
              "macro": deepcopy(macro), "scan_started": allowed,
              "python_runs": python_runs,
              "state": {"entry_by_version": deepcopy(state.get("entry_by_version", {})), "exit_by_version": exit_states}, "missing": []}
    if not allowed:
        result["status"] = "macro_disallow" if macro.get("status") == "deny" else "waiting_macro"
        return result
    if spec["kind"] == "python":
        from .v04_python import run_python
        child = _python_context(context, context["securities"], [], "new_opportunities")
        invocation = run_python(spec["source"], child, spec.get("parameters", {}), state.get("entry_by_version", {}).get(spec["version"], {}), resource_profile="market")
        output = invocation["output"]
        python_runs.append({"phase": "new_opportunities", "strategy_version": spec["version"], "provenance": invocation.get("provenance"), "logs": invocation.get("logs", "")})
        if set(output) - {"candidates", "exits", "state"} or not isinstance(output.get("candidates"), list) or not isinstance(output.get("exits", []), list):
            raise ResearchBlocked("python_strategy_output", "Python策略须返回候选、明确批次退出及显式状态。")
        seen = set()
        for row in output["candidates"]:
            if not isinstance(row, dict):
                raise ResearchBlocked("python_strategy_output", "Python候选必须是明确对象。")
            sid = row.get("security_id")
            if sid in seen or sid not in context["securities"] or context["membership"][sid]["status"] != "included":
                raise ResearchBlocked("python_security", "Python候选含重复、范围外或资格未知的证券。")
            if row.get("date", context["date"]) != context["date"]:
                raise ResearchBlocked("python_date", "Python不能输出其他业务日期的信号。")
            weight = decimal(row.get("target_weight"))
            if not ZERO <= weight <= ONE:
                raise ResearchBlocked("python_weight", "Python仓位必须是0至1之间的有限数。")
            seen.add(sid)
            eligibility = _eligibility(spec, context, sid)
            if eligibility["status"] != "eligible":
                result["universe_results"].append({"security_id": sid, **{k: v for k, v in eligibility.items() if k != "market_cap"}})
                if eligibility["status"] == "unknown":
                    result["missing"].append({"security_id": sid, "reason": eligibility["reason"]})
                continue
            result["base_hits"].append({"security_id": sid, "base_score": str(decimal(row.get("score", 0))), "target_weight": str(weight), "anchors": row.get("anchors", {}), "reason": row.get("reason", "Python明确提议")})
        if output.get("exits", []):
            raise ResearchBlocked("python_entry_exit", "新机会调用不能接管旧股份退出；退出由其绑定版本独立评估。")
        if not isinstance(output.get("state", {}), dict):
            raise ResearchBlocked("python_state", "Python状态必须是显式JSON对象。")
        result["state"]["entry_by_version"][spec["version"]] = output.get("state", {})
    else:
        for sid in context["securities"]:
            entry = (_entry(spec, context, sid) if _entry_results is None else
                     deepcopy(_entry_results.get(sid, {"status": "unknown", "reason": "缺少当日行情"})))
            result["universe_results"].append({"security_id": sid, **entry})
            if entry["status"] == "unknown":
                result["missing"].append({"security_id": sid, "reason": entry["reason"]})
            if entry["status"] == "hit":
                result["base_hits"].append({"security_id": sid, **entry, "target_weight": spec["portfolio"]["target_weight"]})
    result["base_hits"].sort(key=lambda row: (-decimal(row["base_score"] or 0), row["security_id"]))
    result["base_order"] = [r["security_id"] for r in result["base_hits"]]
    candidates = deepcopy(result["base_hits"])
    holdings = {lot["security_id"] for lot in lots}
    for layer in spec["factor_layers"]:
        ids = [row["security_id"] for row in result["base_hits"]]
        values = compute_factor(layer["factor"], context, ids, provenance_sink=python_runs)
        traces = []
        next_rows = []
        for row in candidates:
            sid, candidate = row["security_id"], deepcopy(row)
            value = values[sid]
            trace = {"security_id": sid, "factor": value, "filter_status": "not_used", "target_weight_before": row["target_weight"]}
            blocked = False
            if set(layer["uses"]) & {"rank", "filter", "position"} and value["status"] != "known":
                trace["filter_status"] = "unknown"
                trace["reason"] = value["reason"]
                result["missing"].append({"security_id": sid, "reason": "交易因子不可用：" + str(value["reason"])})
                blocked = True
            if not blocked and "filter" in layer["uses"]:
                passes = _condition(value["value"], layer["filter"])
                trace["filter_status"] = "passed" if passes else "excluded"
                trace["reason"] = None if passes else "明确不满足二次条件"
                blocked = not passes
            if not blocked and "position" in layer["uses"]:
                rule = layer["position"]
                target = max(decimal(rule["min"]), min(decimal(rule["max"]), decimal(rule["intercept"]) + decimal(rule["slope"]) * decimal(value["value"])))
                candidate["target_weight"] = str(target)
                candidate["position_factor_rebalance"] = rule["rebalance_existing"]
            if not blocked and "rank" in layer["uses"]:
                candidate["rank_score"] = value["value"]
            trace["target_weight_after"] = candidate["target_weight"]
            trace["trade_affected"] = bool(set(layer["uses"]) & {"rank", "filter", "position"})
            traces.append(trace)
            if not blocked:
                next_rows.append(candidate)
        candidates = next_rows
        if "rank" in layer["uses"]:
            sign = -1 if layer["direction"] == "descending" else 1
            candidates.sort(key=lambda row: (sign * decimal(row["rank_score"]), row["security_id"]))
        result["layer_results"].append({"factor_version": layer["factor"]["version"], "uses": layer["uses"],
                                        "all_base_values": values, "rows": traces, "order_after": [r["security_id"] for r in candidates]})
    selling_sids = {lot["security_id"] for lot in lots if any(s["lot_id"] == lot.get("lot_id", lot.get("id")) for s in result["exits"])}
    for row in candidates:
        sid = row["security_id"]
        reason = None
        if sid in selling_sids:
            reason = "退出优先，不进行条件卖后买回"
        elif sid in holdings and not spec["portfolio"]["add_to_existing"] and not row.get("position_factor_rebalance"):
            reason = "该策略不对已有持仓加仓"
        if reason:
            row["plan_exclusion"] = reason
        else:
            result["candidates"].append(row)
    result["candidate_trace"] = candidates
    result["status"] = "partial" if result["missing"] else "completed_hits" if result["base_hits"] else "completed_zero"
    return result


def execution_configuration(spec):
    spec = normalize_strategy(spec)
    return {k: spec["execution"][k] for k in ("model", "cash_policy", "commission_rate", "minimum_commission", "slippage_bps")} | {
        k: spec["portfolio"][k] for k in ("max_positions", "max_buy_securities", "max_single_weight")}
