"""Explicit local templates; arbitrary prose stays unresolved, never auto-runs."""
import re
from decimal import Decimal, InvalidOperation

from .ai_semantics import parse_supported_text


def local_contract_issues(text, spec):
    """Prove the complete prose against the proposed rule, including old drafts.

    Template selection supplies parameters; it is not evidence that conflicting
    or additional prose has been understood. Unknown prose stays a draft.
    """
    parsed = parse_supported_text(text) if isinstance(text, str) else None
    if parsed is None:
        return ["原文包含尚未完整理解的条件、否定或执行时点。请修改原文，或逐项明确人工修订；不能直接采用模板规则。"]
    strategy = spec.get("strategy") if isinstance(spec, dict) else None
    if not isinstance(strategy, dict):
        return ["没有可与原文逐项核对的规则。"]
    issues = []
    allowed = {"kind", "weights", "price_basis"} | ({"lookback"} if parsed["kind"] == "moving_average" else set())
    if set(strategy) - allowed or strategy.get("price_basis", "raw") != "raw":
        issues.append("规则包含未由原文确认的参数或价格口径。")
    if strategy.get("kind") != parsed["kind"]:
        issues.append("原文中的买卖方式与所选模板不同。")
    if parsed["kind"] == "moving_average" and (type(strategy.get("lookback")) is not int or strategy["lookback"] != parsed["lookback"]):
        issues.append(f"原文写的是{parsed['lookback']}日均线，与表单中的均线天数不同。请核对后重新生成。")
    weights = strategy.get("weights")
    if not parsed["universe"]:
        issues.append("原文尚未明确证券范围；不能用表单替原文猜测证券。")
    elif len(parsed["universe"]) != 1:
        issues.append("多只证券的原文尚未明确总仓位与每只证券的分配，需逐项人工修订。")
    if not isinstance(weights, dict) or not weights or set(weights) != set(parsed["universe"]):
        issues.append("原文的证券范围与表单中的证券不一致。")
    try:
        if not isinstance(weights, dict) or any(isinstance(value, bool) for value in weights.values()):
            raise ValueError
        values = [Decimal(str(value)) for value in weights.values()]
        if not values or any(not value.is_finite() or not 0 <= value <= 1 for value in values):
            raise ValueError
        total = sum(values, Decimal(0))
        if total > 1 or total != parsed["weight"]:
            issues.append("原文的目标仓位与表单权重合计不同，请核对后重新生成。")
    except (InvalidOperation, ValueError, TypeError):
        issues.append("目标权重必须是有限的非负数，合计不超过100%。")
    return issues


def create_local_draft(body):
    result = draft_strategy(body)
    issues = local_contract_issues(result["text"], result["suggested_spec"])
    result["unresolved"] = list(dict.fromkeys([*result["unresolved"], *issues]))
    result["semantic_contract"] = "whole_text_and_explicit_form_v1"
    if result["unresolved"]:
        result["suggested_spec"] = None
        result["preview"] = {key: "原文与表单尚未核对一致，不能作为交易规则。" for key in
                             ("buy", "exit", "position", "signal_time", "execution_time", "boundary_example")}
    return result


def draft_strategy(body):
    text = str(body.get("text", "")).strip()
    template = body.get("template")
    lookback = body.get("lookback", 20)
    weights = body.get("weights", {})
    unresolved = []
    if template not in ("moving_average", "buy_hold"):
        match = re.fullmatch(r"收盘价(?:高于|大于)(\d{1,3})日均线时买入[，,；;]?否则持有现金[。.]?", text)
        if match:
            template, lookback = "moving_average", int(match[1])
        else:
            unresolved = ["尚未明确完整的买入和退出条件；请选择规则模板或填写 Python 策略。"]
    if type(lookback) is not int or not 2 <= lookback <= 252:
        unresolved.append("均线窗口需为 2 至 252 的整数。")
    if not isinstance(weights, dict) or not weights:
        unresolved.append("尚未指定稳定证券身份及目标权重。")
    strategy = {"kind": template or "unresolved", "weights": weights, "price_basis": "raw"}
    if template == "moving_average":
        strategy["lookback"] = lookback
    preview = {
        "buy": f"T 日未复权收盘价严格高于含 T 日在内最近 {lookback} 个已知收盘价的算术均值时，每个交易日按已确认权重重新计算目标" if template == "moving_average" else "首个满足数据和交易条件的收盘时点生成已确认目标，首次成交后持有，不每日再平衡",
        "exit": "收盘价小于或等于均线时目标为现金" if template == "moving_average" else "不主动退出，期末持仓按规则估值",
        "position": weights,
        "signal_time": "T 日收盘后；历史不足或未知值不作为买入条件",
        "execution_time": "下一交易日未复权开盘代理；股数和预算在 T 日冻结，超预算整单拒绝。目标仓位按 T 日权益计算，成交后的实际比例不保证恰好等于目标",
        "positive_example": "均线 10 元，收盘 11 元，已满足预热：产生买入目标" if template == "moving_average" else "现金账户按目标权重首次建仓",
        "negative_example": "均线 10 元，收盘 9 元：目标为现金" if template == "moving_average" else "已有目标持仓后不每日重复买入",
        "boundary_example": "收盘价等于均线不买；不足窗口天数不买；停牌和价格限制可能拒单" if template == "moving_average" else "首次建仓未成交时可在后续交易日重试；首次成交后持有；停牌和价格限制可能拒单",
        "price_basis": "未复权；公司行为由账户单独核算。均线跨除权的经济含义需使用者确认。",
    }
    supported = template in ("moving_average", "buy_hold")
    if not supported:
        preview = {"buy": "尚未解释买入条件", "exit": "尚未解释退出条件", "position": weights,
                   "signal_time": "待明确", "execution_time": "待明确",
                   "positive_example": "条件不完整，尚不能生成正例", "negative_example": "条件不完整，尚不能生成反例",
                   "boundary_example": "需先明确规则及边界", "price_basis": "待选择已支持的规则模板"}
    return {"status": "draft", "text": text, "template": template, "unresolved": unresolved, "preview": preview, "suggested_spec": {"strategy": strategy} if supported else None, "requires_confirmation": True, "uses_cloud_ai": False}
