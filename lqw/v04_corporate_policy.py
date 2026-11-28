"""Explicit simulation policy for corporate rights, separate from strategy lots.

This profile describes a simulation account. Selecting it is not a declaration
of the user's real tax residence or investor category. Existing accounts without
a profile retain their original explicit-cash contract.
"""
from __future__ import annotations

from calendar import monthrange
from copy import deepcopy
from datetime import date
from decimal import Decimal

from .contracts import ResearchBlocked, iso_date

SCHEMA = "v04-corporate-policy-1"
DEFAULTS = {
    "schema_version": SCHEMA,
    "cash_availability": "after_close",
    "fractional_allocation": "explicit_account_evidence",
    "pending_order_adjustment": "preserve_frozen_budget",
    "cost_allocation": "proportional_shares",
    "tax_settlement": "at_payment_and_sale",
    "applied_scope": "unrestricted_cash_a_shares",
}
TAX_SOURCES = {
    "2005": "https://www.chinatax.gov.cn/chinatax/n810341/n810765/n812188/200506/c1200151/content.html",
    "2005_application": "https://www.mof.gov.cn/zhengwuxinxi/zhengcefabu/2005zcfb/200805/t20080524_34851.htm",
    "2012": "https://www.chinatax.gov.cn/chinatax/n810341/n810765/n812151/n812386/c1082457/content.html",
    "2015": "https://www.chinatax.gov.cn/n810341/n810755/c1797427/content.html",
    "holding_period": "https://shanghai.chinatax.gov.cn/zcfw/zcjd/201509/t419000.html",
}


def normalize_policy(value):
    """Require an explicit tax profile; keep every mechanical choice versioned."""
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - (set(DEFAULTS) | {"tax_profile"}):
        raise ResearchBlocked("v04_corporate_policy", "公司行为配置包含未知字段。")
    if value.get("tax_profile") not in {"cn_individual_a_share", "explicit_net"}:
        raise ResearchBlocked("v04_corporate_policy", "模拟账户须明确选择普通流通A股个人税制，或具有来源的明确税后金额。")
    result = {**deepcopy(DEFAULTS), **deepcopy(value)}
    if any(result[key] != expected for key, expected in DEFAULTS.items()):
        raise ResearchBlocked("v04_corporate_policy", "本版仅支持已定义的到账、零碎股、成本和固定预算处理规则。")
    return result


def _anniversary(day, months):
    index = day.year * 12 + day.month - 1 + months
    year, month = divmod(index, 12)
    month += 1
    return date(year, month, min(day.day, monthrange(year, month)[1]))


def holding_bucket(acquisition_date, sale_date):
    """Calendar month/year boundaries, never 30/365-day approximations.

    The holding period ends on the day preceding transfer settlement. A sale
    on the same calendar day of the following month completes one month and
    remains within the inclusive one-month bracket.
    """
    acquired = date.fromisoformat(iso_date(acquisition_date))
    sold = date.fromisoformat(iso_date(sale_date))
    if sold < acquired:
        raise ResearchBlocked("v04_corporate_tax_dates", "卖出日期不能早于税务取得日期。")
    if sold <= _anniversary(acquired, 1):
        return "at_most_one_month"
    if sold <= _anniversary(acquired, 12):
        return "at_most_one_year"
    return "over_one_year"


def tax_rates(record_date, acquisition_date, *, sale_date=None):
    """Return the event's initial withholding and final effective tax rates.

    Fiscal regimes attach to the dividend's registration date; a later sale
    does not retroactively move that distribution into a newer regime.
    """
    registered = iso_date(record_date)
    iso_date(acquisition_date)
    if acquisition_date > registered:
        raise ResearchBlocked("v04_corporate_tax_dates", "登记权益不能属于登记日之后才取得的股份。")
    if registered < "2005-06-13":
        raise ResearchBlocked("v04_corporate_tax_regime", "本税制证据覆盖自2005年6月13日起；更早事件须另有明确口径。")
    if registered < "2013-01-01":
        return {"regime": "pre_2013", "withholding_rate": Decimal("0.10"),
                "final_rate": Decimal("0.10"), "holding_bucket": None}
    initial = Decimal("0.05") if registered < "2015-09-08" else Decimal(0)
    if sale_date is None:
        return {"regime": "2013_2015" if initial else "2015_onward",
                "withholding_rate": initial, "final_rate": None, "holding_bucket": None}
    if iso_date(sale_date) <= registered:
        raise ResearchBlocked("v04_corporate_tax_dates", "登记日收盘权益的卖出须发生在登记日之后。")
    bucket = holding_bucket(acquisition_date, sale_date)
    final = {"at_most_one_month": Decimal("0.20"), "at_most_one_year": Decimal("0.10"),
             "over_one_year": initial}[bucket]
    return {"regime": "2013_2015" if initial else "2015_onward",
            "withholding_rate": initial, "final_rate": final, "holding_bucket": bucket}
