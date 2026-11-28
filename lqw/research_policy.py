"""Finite, preregistered selection and adoption rules; never a statistical test."""
from __future__ import annotations

from decimal import Decimal, localcontext

from .contracts import ResearchBlocked, decimal


DIRECTIONS = {"total_return": "maximize", "sharpe": "maximize", "max_drawdown": "minimize"}
ADOPTION_KEYS = {"min_total_return", "min_incremental_total_return", "max_drawdown_lte"}


def normalize_selection(value):
    if (not isinstance(value, dict) or set(value) - {"metric", "direction", "tie_break"}
            or not {"metric", "tie_break"} <= set(value)
            or not isinstance(value["metric"], str) or value["metric"] not in DIRECTIONS
            or value["tie_break"] != "grid_order"):
        raise ResearchBlocked("rolling_selection", "主目标只支持税费后总收益、夏普或最大回撤，同分按预登记网格顺序。")
    direction = DIRECTIONS[value["metric"]]
    if value.get("direction", direction) != direction:
        raise ResearchBlocked("rolling_selection_direction", "总收益和夏普取最大，最大回撤取最小；不能倒置登记方向。")
    return {"metric": value["metric"], "direction": direction, "tie_break": "grid_order"}


def _thresholds(value, allowed, code):
    if not isinstance(value, dict) or set(value) - allowed:
        raise ResearchBlocked(code, "门槛必须是明确对象，只能使用本版已实现的有限字段。")
    result = {}
    for key, raw in value.items():
        number = decimal(raw, key)
        if key == "max_drawdown_lte" and not Decimal(0) <= number <= 1:
            raise ResearchBlocked(code, "最大回撤上限必须在0至1之间。")
        if key == "min_total_return" and number < -1:
            raise ResearchBlocked(code, "最低总收益不能小于-1。")
        result[key] = str(number)
    return result


def normalize_risk_constraints(value):
    return _thresholds(value, {"max_drawdown_lte"}, "rolling_risk_constraints")


def normalize_adoption_criteria(value):
    return _thresholds(value, ADOPTION_KEYS, "adoption_criteria")


def account_metric(account, name):
    """Read an available backend metric; total return retains exact money order."""
    try:
        if (not isinstance(account, dict) or account.get("status") != "completed"
                or account.get("accounting_validated") is not True
                or not isinstance(account.get("metrics"), dict)):
            raise ValueError()
        number = decimal(account["metrics"].get(name), name)
        if name == "max_drawdown" and not Decimal(0) <= number <= 1:
            raise ValueError()
        if name == "total_return":
            initial = decimal(account["assumptions"]["initial_cash"])
            terminal = decimal(account["equity_curve"][-1]["equity"])
            if initial <= 0 or terminal <= 0:
                raise ValueError()
            with localcontext() as context:
                context.prec = 40
                number = terminal / initial - 1
        return number
    except (KeyError, IndexError, TypeError, ValueError, ResearchBlocked):
        raise ResearchBlocked("research_metric_unavailable", "预登记目标或门槛所需的完整账户指标不可计算；不能改用其他指标、删候选或猜测通过。") from None


def selection_evaluation(account, selection, risk_constraints):
    objective = account_metric(account, selection["metric"])
    total_return = account_metric(account, "total_return")
    checks = []
    if "max_drawdown_lte" in risk_constraints:
        actual = account_metric(account, "max_drawdown")
        threshold = decimal(risk_constraints["max_drawdown_lte"])
        checks.append({"criterion": "max_drawdown_lte", "metric": "max_drawdown", "operator": "<=",
                       "threshold": str(threshold), "actual": str(actual), "passed": actual <= threshold})
    return {"metric": selection["metric"], "direction": selection["direction"], "objective_value": str(objective),
            "total_return": str(total_return), "eligible": all(row["passed"] for row in checks),
            "risk_checks": checks, "ineligible_reasons": [row["criterion"] for row in checks if not row["passed"]]}


def assess_adoption(criteria, account, baseline, *, account_mode):
    """Describe frozen thresholds after evaluation; never filter a test family."""
    criteria = normalize_adoption_criteria(criteria)
    result = {"criteria": criteria, "account_mode": account_mode, "status": "not_registered",
              "meets_criteria": None, "checks": [], "automatic_adoption": False, "significance_used": False,
              "message": "没有登记采用门槛；不能据此声称已通过研究采用标准。"}
    if not criteria:
        return result
    try:
        for key, raw in criteria.items():
            threshold = decimal(raw)
            if key == "min_incremental_total_return":
                with localcontext() as context:
                    context.prec = 40
                    actual = account_metric(account, "total_return") - account_metric(baseline, "total_return")
                metric, operator = "incremental_total_return", ">="
            else:
                metric = "total_return" if key == "min_total_return" else "max_drawdown"
                actual = account_metric(account, metric)
                operator = ">=" if key == "min_total_return" else "<="
            passed = actual >= threshold if operator == ">=" else actual <= threshold
            result["checks"].append({"criterion": key, "metric": metric, "operator": operator,
                                     "threshold": str(threshold), "actual": str(actual), "passed": passed})
    except ResearchBlocked as error:
        result.update(status="blocked", reason=error.code,
                      message="采用门槛所需的账户指标不可计算；没有作出通过或未通过判断，仍须人工决定。")
        return result
    meets = all(row["passed"] for row in result["checks"])
    result.update(status="passed" if meets else "failed", meets_criteria=meets,
                  message="已达到预登记的数值门槛，仍需人工决定；这不是显著性结论。" if meets else "未达到预登记的数值门槛；人工选择不会改写这一事实。")
    return result
