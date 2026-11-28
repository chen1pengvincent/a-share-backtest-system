"""Versioned research scope, separate from certification of historical vintages."""
from copy import deepcopy
import hashlib

from .contracts import ResearchBlocked, decision_clock, iso_date, decimal
from .data import canonical
from .research_scope import ACCOUNT_FIELDS
from .strategies import load_strategy, strategy_universe, history_requirement
from .state_admission import checked_policy
from .identity_scope import strategy_identities
from .conversion_claim import checked_plan as checked_conversion_plan

VERSION = "lqw-multiyear-research-contract-v1"
PLAN_VERSION = "lqw-multiyear-research-plan-v1"
BASE_CASH = "payment_day_after_close_before_equity_and_signal"
ALT_CASH = "payment_day_open_before_orders"


def parameter_equal(key, baseline, actual):
    """Compare only declared numeric fields by value, keeping saved inputs exact."""
    if key in set(ACCOUNT_FIELDS) - {'corporate_action_policy'}:
        return decimal(baseline, key) == decimal(actual, key)
    if key == 'strategy' and isinstance(baseline, dict) and isinstance(actual, dict):
        if {k: v for k, v in baseline.items() if k != 'weights'} != {k: v for k, v in actual.items() if k != 'weights'}:
            return False
        left, right = baseline.get('weights'), actual.get('weights')
        if not isinstance(left, dict) or not isinstance(right, dict) or set(left) != set(right):
            return left == right
        return all(decimal(left[sid], 'weight') == decimal(right[sid], 'weight') for sid in left)
    return baseline == actual


def checked_contract(value):
    if type(value) is not dict or value.get("schema_version") != VERSION or type(value.get("plan")) is not dict:
        raise ResearchBlocked("multiyear_contract", "多年研究合同缺失或版本不受支持。")
    plan = value["plan"]
    checked_policy(plan)
    checked_conversion_plan(plan)
    if (value.get("plan_sha256") != hashlib.sha256(canonical(plan)).hexdigest()
            or plan.get("schema_version") != PLAN_VERSION
            or value.get("assumptions") != plan.get("execution_assumptions")
            or value.get("historical_evidence") != {"original_vintage": "not_fully_verified", "unknown_known_at": None}
            or value.get("data_quality") != "automatically_checked"
            or value.get("statistical_claims_allowed") is not False):
        raise ResearchBlocked("multiyear_contract", "多年合同内容、计划指纹或证据边界不一致。")
    dates = plan.get("dates", {})
    for key in ("evaluation_start", "evaluation_end", "raw_start", "raw_end"):
        iso_date(dates.get(key), key)
    if not dates["raw_start"] <= dates["evaluation_start"] <= dates["evaluation_end"] <= dates["raw_end"]:
        raise ResearchBlocked("multiyear_dates", "预热、评价和资料范围不一致。")
    if type(dates.get("max_lookback")) is not int or not 1 <= dates["max_lookback"] <= 10000:
        raise ResearchBlocked("multiyear_warmup", "最大回看长度必须明确登记。")
    securities = plan.get("selection", {}).get("security_ids")
    if not isinstance(securities, list) or not securities or len(securities) != len(set(securities)):
        raise ResearchBlocked("multiyear_identity", "登记的证券集合为空或重复。")
    if plan.get("initial_state") != {"cash": plan.get("account", {}).get("initial_cash"), "positions": {}, "receivables": {}, "pending_orders": []}:
        raise ResearchBlocked("multiyear_initial_state", "本版只接受明确现金及空仓、无历史应收和待处理订单的初始状态。")
    if set(ACCOUNT_FIELDS) - set(plan.get("account", {})):
        raise ResearchBlocked("multiyear_account", "研究计划缺少资金或交易费用参数。")
    if strategy_universe(plan.get("strategy", {})) != strategy_identities(plan):
        raise ResearchBlocked("multiyear_strategy", "固定策略范围与登记身份不一致。")
    if plan.get("benchmarks", [{}])[0].get("normalization") != "preceding_last_trading_close":
        raise ResearchBlocked("multiyear_benchmark", "多年基准必须明确上一交易日收盘起算。")
    return deepcopy(value)


def make_contract(plan):
    return checked_contract({"schema_version": VERSION, "plan": plan,
        "plan_sha256": hashlib.sha256(canonical(plan)).hexdigest(),
        "assumptions": deepcopy(plan["execution_assumptions"]), "data_quality": "automatically_checked",
        "historical_evidence": {"original_vintage": "not_fully_verified", "unknown_known_at": None},
        "statistical_claims_allowed": False})


def check_spec(contract, spec, view=None):
    contract = checked_contract(contract)
    plan = contract["plan"]
    if ('state_admission_policy' in spec
            and canonical(spec['state_admission_policy']) != canonical(plan.get('state_admission_policy'))):
        raise ResearchBlocked('state_admission_contract', '买入准入假设改变须另建研究计划，不能在回测参数中覆盖。')
    baseline = {**{k: deepcopy(plan["account"][k]) for k in ACCOUNT_FIELDS}, "strategy": deepcopy(plan["strategy"]),
                "start_date": plan["dates"]["evaluation_start"], "end_date": plan["dates"]["evaluation_end"],
                "decision_time": plan["signal_contract"]["decision_time"], "cash_payment_timing": BASE_CASH}
    if set(baseline) - set(spec):
        raise ResearchBlocked("multiyear_spec", "回测须完整记录资金、日期、策略、费用与派息时序。")
    start, end = iso_date(spec["start_date"]), iso_date(spec["end_date"])
    if not plan["dates"]["evaluation_start"] <= start <= end <= plan["dates"]["evaluation_end"]:
        raise ResearchBlocked("multiyear_scope_dates", "所选日期超出这份资料实际核验的范围。")
    strategy = spec["strategy"]
    if strategy.get("kind") not in {"moving_average", "buy_hold", "constant_weight", "moving_average_all"}:
        raise ResearchBlocked("multiyear_strategy", "本阶段只支持已登记的确定性价格策略。")
    load_strategy(strategy)
    if strategy_universe(strategy) != strategy_identities(plan):
        raise ResearchBlocked("multiyear_security", "策略不能静默删减或加入尚未核验的证券。")
    decision_clock(spec["decision_time"])
    if spec["cash_payment_timing"] not in {BASE_CASH, ALT_CASH}:
        raise ResearchBlocked("multiyear_cash", "派息现金时序不在已登记的两种研究口径中。")
    if spec["corporate_action_policy"] != plan["account"]["corporate_action_policy"]:
        raise ResearchBlocked("multiyear_rights_policy", "配股处理改变须另建研究计划，不能覆盖固定验收规则。")
    window = history_requirement(strategy)
    if window is None or window > plan["dates"]["max_lookback"]:
        raise ResearchBlocked("multiyear_warmup", "策略窗口超过这份资料登记的预热长度。")
    if view is not None:
        selected = [d for d in view.calendar if start <= d <= end]
        if not selected:
            raise ResearchBlocked("multiyear_calendar", "评价区间没有实际交易日。")
        first = selected[0]
        for sid in strategy_universe(strategy):
            # Later listings accumulate their history after eligibility begins.
            if view.active(sid, first) and view.history_count(sid, first, window, spec["decision_time"]) < window:
                raise ResearchBlocked("multiyear_warmup", "首评价日已上市证券的指标资料不足，未推迟评价起点。")
    changes = {k: {"baseline": baseline.get(k), "actual": spec.get(k)}
               for k in sorted(set(baseline) | set(spec))
               if k not in baseline or k not in spec or not parameter_equal(k, baseline[k], spec[k])}
    return {"classification": "baseline_parameters" if not changes else "exploratory",
            "parent_plan_sha256": contract["plan_sha256"], "parameter_changes": changes, "statistical_claims_allowed": False}
