"""Explicit daily research qualification, separate from historical verification."""
from copy import deepcopy
import hashlib

from .contracts import ResearchBlocked, decision_clock
from .data import canonical
from .research_scope import ACCOUNT_FIELDS
from .strategies import load_strategy, strategy_universe, history_requirement

EVIDENCE = "research_model"
VERSION = "lqw-daily-research-contract-v1"
PLAN_HASH = "38bb4a879f698ecec07a7f50d3f873d694dbf90c48b700252509226addfa0b10"
BASE_CASH = "payment_day_after_close_before_equity_and_signal"
ALT_CASH = "payment_day_open_before_orders"
WARNINGS = [
    "当前冻结历史版本；逐条原始公开时间及修订历史未完全验证。",
    "收盘资料按模型在当日收盘后可用；实际公开时间未知项保持为空。",
    "次交易日开盘价代理成交；已知停牌、限价和缺值会阻断，不保证09:30实盘成交。",
    "派息日收盘后现金可用是研究假设；不是券商到账规律或收益上下界。",
    "佣金含券商及经手、监管费；另列过户费和卖出印花税。股息税前，未模拟个人后续补税。",
    "仅限已核对的证券及日期；参数修改属于探索，不输出统计显著性。",
]


def checked_contract(value):
    from . import multiyear_contract
    if isinstance(value, dict) and value.get("schema_version") == multiyear_contract.VERSION:
        return multiyear_contract.checked_contract(value)
    if (type(value) is not dict or value.get("schema_version") != VERSION
            or value.get("plan_sha256") != PLAN_HASH or type(value.get("plan")) is not dict
            or hashlib.sha256(canonical(value["plan"])).hexdigest() != PLAN_HASH
            or value.get("assumptions") != value["plan"]["execution_assumptions"]
            or value.get("historical_evidence") != {"original_vintage": "not_fully_verified", "unknown_known_at": None}
            or value.get("data_quality") != "automatically_checked"
            or value.get("statistical_claims_allowed") is not False):
        raise ResearchBlocked("daily_contract", "日频研究合同缺失、损坏或与已登记假设不一致。")
    return deepcopy(value)


def make_contract(plan):
    return checked_contract({"schema_version": VERSION, "plan": plan, "plan_sha256": PLAN_HASH,
        "assumptions": deepcopy(plan["execution_assumptions"]), "data_quality": "automatically_checked",
        "historical_evidence": {"original_vintage": "not_fully_verified", "unknown_known_at": None},
        "statistical_claims_allowed": False})


def baseline_spec(contract):
    plan = checked_contract(contract)["plan"]
    return {**{k: deepcopy(plan["account"][k]) for k in ACCOUNT_FIELDS}, "strategy": deepcopy(plan["strategy"]),
        "start_date": plan["dates"]["evaluation_start"], "end_date": plan["dates"]["evaluation_end"],
        "decision_time": plan["signal_contract"]["decision_time"], "cash_payment_timing": BASE_CASH}


def check_spec(contract, spec, view=None):
    from . import multiyear_contract
    if isinstance(contract, dict) and contract.get("schema_version") == multiyear_contract.VERSION:
        return multiyear_contract.check_spec(contract, spec, view)
    contract = checked_contract(contract)
    plan = contract["plan"]
    if set(baseline_spec(contract)) - set(spec):
        raise ResearchBlocked("daily_spec_incomplete", "日频研究须完整保存策略、资金、费用、日期和派息时序，不能依赖未记录的默认值。")
    if spec.get("start_date") != plan["dates"]["evaluation_start"] or spec.get("end_date") != plan["dates"]["evaluation_end"]:
        raise ResearchBlocked("daily_scope_dates", "本版支持2025全年评价，2024年11—12月只作预热；其他日期需新增数据核对。")
    strategy = spec.get("strategy", {})
    if strategy.get("kind") not in {"moving_average", "buy_hold", "constant_weight", "moving_average_all"}:
        raise ResearchBlocked("daily_strategy_scope", "本版日频资料支持均线及持有类价格策略；自定义代码、拟合及其他策略尚未验收。")
    load_strategy(strategy)
    if strategy_universe(strategy) != set(plan["selection"]["security_ids"]):
        raise ResearchBlocked("daily_security_scope", "策略必须使用已核对的平安银行历史身份；不能替换或增加证券。")
    decision_clock(spec.get("decision_time", "21:30"))
    if spec.get("cash_payment_timing") not in {BASE_CASH, ALT_CASH}:
        raise ResearchBlocked("daily_cash_model", "必须明确选择已登记的派息现金时序。")
    if spec.get("corporate_action_policy") != plan["account"]["corporate_action_policy"]:
        raise ResearchBlocked("daily_corporate_policy", "本版日频公司行为仅核验现金分红；不得改变配股处理或外推其他权益。")
    if view is not None:
        first = next(d for d in view.calendar if d >= spec["start_date"])
        window = history_requirement(strategy)
        if any(view.history_count(sid, first, window, spec.get("decision_time", "21:30")) < window for sid in strategy_universe(strategy)):
            raise ResearchBlocked("daily_warmup", "现有预热资料不足以支持所选窗口；未减少窗口或偷偷截去日期。")
    expected = baseline_spec(contract)
    changes = {k: {"baseline": expected.get(k), "actual": spec.get(k)} for k in sorted(set(expected) | set(spec)) if expected.get(k) != spec.get(k)}
    return {"classification": "baseline_parameters" if not changes else "exploratory",
            "parent_plan_sha256": PLAN_HASH, "parameter_changes": changes, "statistical_claims_allowed": False}
