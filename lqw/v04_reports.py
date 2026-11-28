"""Explicit report statistics; missing benchmarks are not zero returns."""
from copy import deepcopy
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
import math
from statistics import stdev, mean
from .contracts import ResearchBlocked, decimal, iso_date
from .store import digest


METRIC_DEFINITION_VERSION = "lqw-v04-metrics-3"
METRIC_DEFINITIONS = {
    "net_return": {"formula": "V_n / V_0 - 1", "unit": "ratio", "basis": "V_0为账户初始现金；V_t为连续账户每日收盘净资产，含现金、持仓和已确认应收"},
    "annualized_return": {"formula": "(V_n / V_0) ** (252 / n) - 1", "unit": "ratio", "basis": "n包含初始资金至首个收盘；少于2个观察收盘时保留旧口径为未定义"},
    "sharpe": {"formula": "mean(r_t) / sample_std(r_t, ddof=1) * sqrt(252); r_t=V_t/V_(t-1)-1", "unit": "ratio", "basis": "同一连续账户日收益序列，零无风险收益假设，波动为0或不足2期则未定义"},
    "max_drawdown": {"formula": "max_t(1 - V_t / max(V_0,...,V_t))", "unit": "ratio", "basis": "包括初始资金，缺失收盘净值不以0填充"},
    "calmar": {"formula": "annualized_return / max_drawdown", "unit": "ratio", "basis": "无回撤或缺少年度收益时未定义"},
    "realized_win_rate": {"formula": "count(realized_sale_portion_pnl > 0) / count(known_sale_portions)", "unit": "ratio", "basis": "按已成交卖出份额统计；存在未知成本的卖出时不发布整体胜率；股息不分摊"},
    "payoff_ratio": {"formula": "mean(positive_sale_portion_pnl) / mean(abs(negative_sale_portion_pnl))", "unit": "ratio", "basis": "必须同时有盈利和亏损，且全部卖出成本已知"},
    "turnover": {"formula": "sum(buy_and_sell_notional) / mean(closing_account_equity)", "unit": "ratio", "basis": "双边名义成交额除以平均每日收盘净资产"},
    "annual_turnover": {"formula": "turnover * 252 / n", "unit": "ratio", "basis": "按同一观察期数量年化"},
    "fee_to_gross_profit": {"formula": "total_fees / (V_n - V_0 + total_fees)", "unit": "ratio", "basis": "分母必须正；不是无成本反事实收益"},
    "realized_price_pnl": {"formula": "sale_notional - sale_fees - ledger_cost_basis_released", "unit": "currency", "basis": "释放成本使用成交时权威批次账本，包含买入成本，不用原始买入股数倒推；股息留在账户净值"},
    "monthly_net_return": {"formula": "last_equity_in_month / previous_observed_close_equity - 1", "unit": "ratio", "basis": "首段以前置初始现金为基准；每月延续同一账户，不重新开户；仅覆盖该月实际观察范围"},
    "account_daily_profit_concentration": {"formula": "p_t=max(V_t-V_(t-1),0); top_k=sum(k largest p_t)/sum(p_t); HHI=sum((p_t/sum(p_t))**2)", "unit": "ratio", "basis": "账户盈利金额按日集中度；亏损单列，不除以可能为零或负的净收益"},
    "realized_security_profit_concentration": {"formula": "P_s=sum(known realized price pnl of security s); p_s=max(P_s,0); top_k=sum(k largest p_s)/sum(p_s)", "unit": "ratio", "basis": "仅已实现价差损益按证券集中度；不代表含股息与浮盈的完整证券归因"},
    "benchmark_net_return": {"formula": "index_close_last / index_close_on_explicit_preceding_session - 1", "unit": "ratio", "basis": "价格指数与全收益指数单独列示，必须覆盖账户每个观察日及明确的前一交易日"},
    "benchmark_excess_return": {"formula": "account_net_return - benchmark_net_return", "unit": "ratio", "basis": "同区间累计收益差，不是回归alpha，也不是每日主动收益复利"},
    "execution_waiting_sessions": {"formula": "index(actual_fill_date, verified_calendar) - index(frozen_execute_date, verified_calendar)", "unit": "trading_sessions", "basis": "按不可变冻结指令与实际成交匹配；原定日成交为0；端点不在明确交易日历或指令有歧义时未知；不以自然日代替"},
}


def execution_delay_report(plans, fills, calendar, *, execution_results=(), pending_orders=(), as_of=None):
    """Describe observed execution waits without assigning hypothetical P&L."""
    orders, conflicts, attempts = {}, set(), defaultdict(list)
    try:
        calendar_valid = isinstance(calendar, list) and bool(calendar) and calendar == sorted(set(calendar)) and all(iso_date(day) for day in calendar)
    except (TypeError, ValueError):
        calendar_valid = False
    indices = {day: index for index, day in enumerate(calendar)} if calendar_valid else {}
    for plan in plans:
        if not isinstance(plan, dict):
            continue
        for order in plan.get("orders", []):
            identity = order.get("order_id")
            if not isinstance(identity, str) or not identity:
                continue
            frozen = {"order_id": identity, "plan_id": order.get("plan_id", plan.get("plan_id")),
                "execute_date": order.get("execute_date", plan.get("execute_date")), "security_id": order.get("security_id"),
                "side": order.get("side"), "signal_reason": order.get("reason"), "quantity": order.get("quantity")}
            if identity in orders and orders[identity] != frozen:
                conflicts.add(identity)
            orders[identity] = frozen
    seen_events, attempt_errors = set(), []
    for result in execution_results:
        if not isinstance(result, dict):
            attempt_errors.append("execution_result_not_object"); continue
        event_key = result.get("event_id") or digest(result)
        if event_key in seen_events:
            continue
        seen_events.add(event_key)
        try:
            attempt_day = iso_date(result.get("execute_date"))
        except ValueError:
            attempt_errors.append("attempt_date_unknown"); continue
        for outcome in result.get("outcomes", []):
            if isinstance(outcome, dict) and isinstance(outcome.get("order_id"), str):
                attempts[outcome["order_id"]].append({"date": attempt_day, "status": outcome.get("status"), "reason": outcome.get("reason"), "event_id": result.get("event_id")})
    def observation(item, actual_date, pending=False):
        identity = item.get("order_id"); order = orders.get(identity)
        row = {"order_id": identity, "security_id": item.get("security_id"), "side": item.get("side"),
            "actual_fill_date": None if pending else actual_date, "as_of": actual_date if pending else None,
            "scheduled_execute_date": order.get("execute_date") if order else None,
            "plan_id": order.get("plan_id") if order else None, "signal_reason": order.get("signal_reason") if order else None,
            "waiting_sessions": None, "status": "unknown", "reason": None, "attempts": deepcopy(attempts.get(identity, []))}
        problem = None
        if identity in conflicts:
            problem = "frozen_order_conflict"
        elif order is None:
            problem = "frozen_order_missing"
        elif order["side"] != item.get("side") or order["security_id"] != item.get("security_id"):
            problem = "fill_order_identity_mismatch"
        elif not calendar_valid:
            problem = "verified_calendar_missing_or_invalid"
        elif order["execute_date"] not in indices or actual_date not in indices:
            problem = "date_outside_verified_calendar"
        elif actual_date < order["execute_date"]:
            problem = "as_of_before_planned_date" if pending else "fill_before_planned_date"
        if problem is None:
            row.update(status="still_pending" if pending else "known", waiting_sessions=indices[actual_date]-indices[order["execute_date"]])
        else:
            row["reason"] = problem
        return row
    rows = [observation(fill, fill.get("date")) for fill in fills if isinstance(fill, dict)]
    pending = [observation(order, as_of, True) for order in pending_orders if isinstance(order, dict)]
    groups = {}
    for side in ("buy", "sell"):
        chosen = [row for row in rows if row["side"] == side]
        known = [row["waiting_sessions"] for row in chosen if row["status"] == "known"]
        unknown = len(chosen)-len(known)
        groups[side] = {"fill_portion_count": len(chosen), "known_count": len(known), "unknown_count": unknown,
            "delayed_count": sum(value > 0 for value in known), "average_waiting_sessions": mean(known) if known and not unknown else None,
            "maximum_waiting_sessions": max(known) if known and not unknown else None,
            "known_subset_average": mean(known) if known else None,
            "signal_reason_counts": dict(Counter(row["signal_reason"] for row in chosen if row["signal_reason"]))}
    reasons = Counter(attempt["reason"] or "unspecified" for entries in attempts.values() for attempt in entries if attempt["status"] in {"unknown", "rejected"})
    return {"schema_version": "v04-execution-delay-1", "status": "partial_unknown" if any(row["status"] == "unknown" for row in rows+pending) or attempt_errors else "known",
        "definition": deepcopy(METRIC_DEFINITIONS["execution_waiting_sessions"]), "calendar_sha256": digest(calendar) if calendar_valid else None,
        "fill_details": rows, "by_side": groups, "pending_details": pending, "pending_count": len(pending),
        "observed_failed_attempt_reason_counts": dict(reasons), "attempt_evidence_errors": attempt_errors,
        "profit_effect": None, "profit_effect_reason": "observed_wait_is_not_a_same_path_counterfactual_return"}


def _curve_dates(curves):
    try:
        days = [iso_date(row["date"]) for row in curves]
        return days if days == sorted(set(days)) else None
    except (KeyError, TypeError, ResearchBlocked):
        return None


def _finite_number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (OverflowError, ValueError):
        return None


def _concentration(items, *, reason=None, basis):
    result = {"status": "unknown" if reason else "known", "reason": reason, "basis": basis,
        "positive_pnl_total": None, "loss_pnl_total": None, "net_pnl_total": None,
        "top_1_share": None, "top_5_share": None, "herfindahl": None, "positive_count": None, "contributions": []}
    if reason:
        return result
    ordered = sorted(items, key=lambda item: (-item[1], item[0]))
    profits = sum((value for _, value in ordered if value > 0), Decimal(0))
    losses = sum((-value for _, value in ordered if value < 0), Decimal(0))
    positive = [value for _, value in ordered if value > 0]
    result.update(positive_pnl_total=str(profits), loss_pnl_total=str(losses), net_pnl_total=str(profits - losses), positive_count=len(positive),
        contributions=[{"key": key, "pnl": str(value), "positive_profit_share": str(value / profits) if value > 0 and profits else "0"} for key, value in ordered])
    if profits:
        result.update(top_1_share=float(positive[0] / profits), top_5_share=float(sum(positive[:5]) / profits),
            herfindahl=float(sum(((value / profits) ** 2 for value in positive), Decimal(0))))
    else:
        result.update(status="undefined", reason="no_positive_pnl")
    return result


def _monthly_segments(curves, fills, initial_cash, roundtrips, unresolved):
    days = _curve_dates(curves)
    if days is None:
        return {"status": "unknown", "reason": "account_dates_not_unique_in_order", "segments": [], "account_restarted": False}
    if not days:
        return {"status": "unknown", "reason": "account_curve_missing", "segments": [], "account_restarted": False}
    segments, previous, previous_date = [], decimal(initial_cash), None
    index = 0
    while index < len(curves):
        month = days[index][:7]; end = index
        while end + 1 < len(curves) and days[end + 1].startswith(month):
            end += 1
        part = curves[index:end+1]
        complete = previous is not None and all(row.get("equity") is not None for row in part)
        final = decimal(part[-1]["equity"]) if part[-1].get("equity") is not None else None
        maximum = None
        if complete:
            peak, maximum = previous, Decimal(0)
            for row in part:
                value = decimal(row["equity"]); peak = max(peak, value)
                if peak > 0:
                    maximum = max(maximum, 1 - value / peak)
        transactions = [fill for fill in fills if isinstance(fill.get("date"), str) and days[index] <= fill["date"] <= days[end]]
        sold = [item for item in roundtrips if days[index] <= item["sell_date"] <= days[end]]
        unknown_sales = [item for item in unresolved if isinstance(item.get("date"), str) and days[index] <= item["date"] <= days[end]]
        segments.append({"month": month, "start_date": days[index], "end_date": days[end], "period_count": len(part),
            "status": "known" if complete else "partial", "baseline_date": previous_date,
            "baseline_kind": "previous_observed_close" if previous_date is not None else "account_initial_cash",
            "beginning_equity": str(previous) if previous is not None else None, "ending_equity": str(final) if final is not None else None,
            "net_pnl": str(final-previous) if final is not None and previous is not None else None,
            "net_return": str(final/previous-1) if final is not None and previous is not None and previous > 0 else None,
            "max_drawdown": str(maximum) if maximum is not None else None,
            "total_fees": str(sum((decimal(value) for fill in transactions for value in fill["fees"].values()), Decimal(0))),
            "fill_count": len(transactions), "realized_price_pnl": str(sum((decimal(item["net_price_pnl"]) for item in sold), Decimal(0))) if not unknown_sales else None,
            "realized_unknown_count": len(unknown_sales), "scope": "observed_dates_in_month", "account_restarted": False})
        previous, previous_date, index = final, days[end], end + 1
    return {"status": "known" if all(item["status"] == "known" for item in segments) else "partial", "reason": None,
        "segments": segments, "account_restarted": False,
        "interpretation": "每段起点承接上一观察日净资产；首段承接初始现金。未重开账户，未强制月末清仓，也不把截取的月份说成完整自然月。"}


def _benchmark_comparisons(benchmarks, curves, initial_cash, account_complete, baseline_date):
    days = _curve_dates(curves)
    summaries, comparisons = {}, []
    for series, title in (("CSI300", "沪深300"), ("CSI_ALL", "中证全指")):
        supplied = benchmarks.get(series) if isinstance(benchmarks, dict) else None
        if supplied is None:
            summaries[series] = {"status": "missing", "reason": f"该输入未登记{title}同区间版本", "missing_kinds": ["price_index", "total_return"]}
            continue
        versions = supplied if isinstance(supplied, list) else [supplied]
        if not versions:
            summaries[series] = {"status": "missing", "reason": "benchmark_versions_empty", "missing_kinds": ["price_index", "total_return"]}
            continue
        results, seen_versions = [], set()
        for version in versions:
            result = {"series_id": series, "status": "unknown", "reason": None, "kind": None, "version": None,
                "source_refs": [], "baseline_date": baseline_date, "start_date": days[0] if days else None,
                "end_date": days[-1] if days else None, "period_count": len(days) if days else 0,
                "net_return": None, "annualized_return": None, "account_net_return": None, "excess_return": None,
                "daily": [], "scope": "observed_account_dates_only"}
            if not isinstance(version, dict):
                result["reason"] = "benchmark_version_not_object"; results.append(result); continue
            result.update(kind=version.get("kind"), source_refs=deepcopy(version.get("source_refs", [])))
            if not isinstance(result["kind"], str) or result["kind"] not in {"price_index", "total_return"}:
                result["reason"] = "benchmark_kind_not_declared"; results.append(result); continue
            if not isinstance(result["source_refs"], list) or not result["source_refs"] or any(not isinstance(ref, str) or not ref.strip() for ref in result["source_refs"]):
                result["reason"] = "benchmark_source_missing"; results.append(result); continue
            source_rows = version.get("rows")
            if not isinstance(source_rows, list) or not source_rows:
                result["reason"] = "benchmark_rows_missing"; results.append(result); continue
            try:
                rows = {}
                for row in source_rows:
                    day, close = iso_date(row["date"]), decimal(row["close"])
                    if day in rows or close <= 0:
                        raise ValueError
                    rows[day] = close
                content = {"kind": result["kind"], "source_refs": result["source_refs"], "rows": [{"date": day, "close": str(rows[day])} for day in sorted(rows)]}
                result["content_sha256"] = digest(content)
                result["version"] = version.get("version", version.get("id")) or "content-" + result["content_sha256"]
                if not isinstance(result["version"], str) or result["version"] in seen_versions:
                    raise ValueError
                seen_versions.add(result["version"])
            except (KeyError, TypeError, ValueError, ResearchBlocked):
                result["reason"] = "benchmark_rows_or_version_invalid"; results.append(result); continue
            if not days:
                result["reason"] = "account_dates_missing_or_invalid"; results.append(result); continue
            try:
                anchor_day = iso_date(baseline_date)
                if anchor_day >= days[0]:
                    raise ValueError
            except (ValueError, TypeError, ResearchBlocked):
                result["reason"] = "preceding_session_baseline_not_declared"; results.append(result); continue
            missing = [day for day in [anchor_day, *days] if day not in rows]
            if missing:
                result.update(reason="benchmark_same_period_prices_missing", missing_dates=missing); results.append(result); continue
            previous = rows[anchor_day]; anchor = previous
            for day in days:
                close = rows[day]
                result["daily"].append({"date": day, "close": str(close), "return": str(close/previous-1), "cumulative_return": str(close/anchor-1)})
                previous = close
            total = previous/anchor-1
            annual = None
            try:
                candidate = float(previous/anchor) ** (252/len(days))-1
                annual = candidate if math.isfinite(candidate) else None
            except (OverflowError, ValueError):
                pass
            account_return = decimal(curves[-1]["equity"])/decimal(initial_cash)-1 if account_complete and decimal(initial_cash)>0 else None
            result.update(status="known", net_return=str(total), annualized_return=annual,
                annualized_return_reason=None if annual is not None else "annualization_outside_finite_numeric_range",
                account_net_return=str(account_return) if account_return is not None else None,
                excess_return=str(account_return-total) if account_return is not None else None,
                comparison_status="known" if account_return is not None else "unknown_account_curve",
                dividend_basis="原始价格指数，不推算分红再投资" if result["kind"] == "price_index" else "使用已登记全收益指数原始序列，不由价格指数自行补造股息")
            results.append(result)
        comparisons.extend(results)
        present_kinds = {item["kind"] for item in results if isinstance(item["kind"], str) and item["kind"] in {"price_index", "total_return"}}
        known_kinds = {item["kind"] for item in results if item["status"] == "known"}
        summaries[series] = {"status": "known" if all(item["status"] == "known" for item in results) else "partial" if any(item["status"] == "known" for item in results) else "unknown",
            "reason": None if all(item["status"] == "known" for item in results) else "one_or_more_versions_unavailable", "versions": results,
            "missing_kinds": sorted({"price_index", "total_return"} - present_kinds),
            "unavailable_kinds": sorted({"price_index", "total_return"} - known_kinds)}
    return summaries, comparisons


def metrics(curves, fills, initial_cash, base, *, benchmarks=None, benchmark_base_date=None):
    result = dict(base)
    known = len(curves) > 1 and base.get("ending_equity") is not None and all(r.get("equity") is not None for r in curves)
    values = [decimal(initial_cash)]+[decimal(r["equity"]) for r in curves] if known else []
    returns = [_finite_number(b/a-1) for a,b in zip(values,values[1:]) if a>0]
    annual = None
    annual_reason = "account_curve_missing_or_incomplete" if not known else "non_positive_initial_or_ending_equity"
    if len(curves) < 2:
        annual_reason = "fewer_than_two_observed_closes"
    if known and decimal(initial_cash)>0 and decimal(curves[-1]["equity"])>0:
        try:
            annual = _finite_number(float(decimal(curves[-1]["equity"])/decimal(initial_cash))**(252/len(curves))-1)
        except (OverflowError, ValueError):
            pass
        annual_reason = None if annual is not None else "annualization_outside_finite_numeric_range"
    volatility, sharpe = None, None
    sharpe_reason = "daily_returns_missing_or_non_positive_denominator"
    if len(returns) == len(curves) and len(returns)>1 and all(value is not None for value in returns):
        try:
            volatility = _finite_number(stdev(returns))
            sharpe = _finite_number(mean(returns)/volatility*(252**0.5)) if volatility else None
        except (OverflowError, ValueError):
            pass
        sharpe_reason = None if sharpe is not None else "zero_variance_or_outside_finite_numeric_range"
    drawdown = decimal(base["max_drawdown"]) if base.get("max_drawdown") is not None else None
    roundtrips, unresolved = [], []
    for fill in fills:
        fees = sum((decimal(v) for v in fill["fees"].values()), Decimal(0))
        if fill["side"] == "sell":
            if fill.get("cost_basis_released") is None or fill.get("buy_date") is None:
                unresolved.append({"order_id":fill["order_id"], "date":fill["date"], "security_id":fill.get("security_id"), "reason":"缺少该批次公司行为后实际释放成本或买入日期，不能从原买单反推"})
                continue
            pnl = decimal(fill["notional"])-fees-decimal(fill["cost_basis_released"])
            dates = [r["date"] for r in curves]
            duration = dates.index(fill["date"])-dates.index(fill["buy_date"]) if fill["buy_date"] in dates and fill["date"] in dates else None
            roundtrips.append({"lot_id":fill["lot_id"], "security_id":fill.get("security_id"), "sell_date":fill["date"], "quantity":fill["quantity"], "net_price_pnl":str(pnl), "holding_sessions":duration})
    gains = [decimal(r["net_price_pnl"]) for r in roundtrips if decimal(r["net_price_pnl"])>0]
    losses = [-decimal(r["net_price_pnl"]) for r in roundtrips if decimal(r["net_price_pnl"])<0]
    average_equity = sum((decimal(r["equity"]) for r in curves),Decimal(0))/len(curves) if known else None
    notional = sum((decimal(f["notional"]) for f in fills),Decimal(0))
    gross_profit = decimal(curves[-1]["equity"])-decimal(initial_cash)+decimal(base["total_fees"]) if known else None
    durations=[r["holding_sessions"] for r in roundtrips if r["holding_sessions"] is not None]
    days = _curve_dates(curves)
    account_complete = bool(curves) and base.get("ending_equity") is not None and all(row.get("equity") is not None for row in curves)
    observed_values = [decimal(initial_cash)] + [decimal(row["equity"]) for row in curves] if account_complete else []
    daily_changes = [(day, b-a) for day, a, b in zip(days or [], observed_values, observed_values[1:])] if account_complete and days else []
    security_pnl = {}
    for item in roundtrips:
        if item["security_id"] is not None:
            security_pnl[item["security_id"]] = security_pnl.get(item["security_id"], Decimal(0)) + decimal(item["net_price_pnl"])
    concentration = {"account_daily_profit": _concentration(daily_changes,
        reason=None if account_complete and days else "account_curve_missing_or_incomplete", basis="continuous_account_daily_currency_pnl"),
        "realized_security_profit": _concentration(list(security_pnl.items()),
            reason="realized_cost_or_security_unknown" if unresolved or any(item["security_id"] is None for item in roundtrips) else None,
            basis="net_realized_price_pnl_by_security_excluding_distributions_and_open_positions")}
    benchmark_status, benchmark_comparisons = _benchmark_comparisons(benchmarks, curves, initial_cash, account_complete, benchmark_base_date)
    calmar = _finite_number(decimal(annual)/drawdown) if annual is not None and drawdown is not None and drawdown > 0 else None
    turnover = _finite_number(notional/average_equity) if average_equity else None
    result.update(annualized_return=annual, sharpe=sharpe, calmar=calmar,
        annualization_sessions=252, return_period_count=len(curves), risk_free_rate="0", realized_win_rate=len(gains)/len(roundtrips) if roundtrips and not unresolved else None,
        payoff_ratio=_finite_number((sum(gains)/len(gains))/(sum(losses)/len(losses))) if gains and losses and not unresolved else None,
        average_holding_sessions=mean(durations) if durations and len(durations)==len(roundtrips) and not unresolved else None,
        turnover=turnover,
        annual_turnover=_finite_number(turnover*252/len(curves)) if turnover is not None and curves else None,
        fee_to_gross_profit=_finite_number(decimal(base["total_fees"])/gross_profit) if gross_profit and gross_profit>0 else None,
        realized_trade_details=roundtrips, realized_trade_unknown=unresolved,
        metric_definition_version=METRIC_DEFINITION_VERSION, metric_definitions_sha256=digest(METRIC_DEFINITIONS), metric_definitions=deepcopy(METRIC_DEFINITIONS),
        return_concentration=concentration, monthly_account=_monthly_segments(curves, fills, initial_cash, roundtrips, unresolved),
        benchmark_status=benchmark_status, benchmark_comparisons=benchmark_comparisons,
        metric_policy={"annualization":"252 sessions; one return for initial cash to first close, then each close; short periods can magnify values", "sharpe":"sample standard deviation of the same daily account return sequence, zero risk-free assumption",
            "turnover":"sum of buy and sell notional / average closing equity", "win_rate":"realized sale portions; price P&L after transaction fees; cash distributions remain in account NAV, not allocated to this statistic",
            "fee_to_gross_profit":"fees / (net account profit + fees); undefined if denominator is not positive; not a fee-free counterfactual",
            "undefined":"null means missing, no closed trade, zero variance, zero drawdown, or insufficient denominator; never filled with zero"})
    reasons = {"annualized_return": annual_reason, "sharpe": sharpe_reason,
        "calmar": annual_reason if annual is None else "zero_missing_or_nonpositive_drawdown_or_numeric_range",
        "realized_win_rate": "unresolved_realized_sales" if unresolved else "no_realized_sale_portions",
        "payoff_ratio": "unresolved_realized_sales" if unresolved else "requires_both_profit_and_loss_or_numeric_range",
        "average_holding_sessions": "unresolved_realized_sales" if unresolved else "no_sales_or_buy_date_outside_observed_calendar",
        "turnover": "account_curve_missing_or_incomplete" if not known else "zero_average_equity_or_numeric_range",
        "annual_turnover": "account_curve_missing_or_incomplete" if not known else "zero_average_equity_or_numeric_range",
        "fee_to_gross_profit": "account_curve_missing_or_incomplete" if not known else "non_positive_gross_profit_or_numeric_range"}
    result["metric_availability"] = {key: {"status": "known" if result[key] is not None else "undefined", "reason": None if result[key] is not None else reason}
        for key, reason in reasons.items()}
    return result
