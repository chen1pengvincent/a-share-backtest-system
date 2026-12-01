"""Account information and point-tier evidence for the official Tushare Pro service.

The data API authenticates a token. The provider documents exact account points in
its signed-in personal center, independently of individual data API permissions.
"""
import re

from .contracts import ResearchBlocked


ACCOUNT_URL = "https://tushare.pro/home/"
RULES_URL = "https://tushare.pro/document/1?doc_id=290"
# The provider's worked example has data on this trading day. One matching row is enough.
TIER_PROBES = {
    "ci_index_weight_d": {
        "title": "中信指数日度成分权重", "minimum_points": 10000,
        "params": {"ts_code": "CI005001.CI", "trade_date": "20261109"},
        "fields": "ts_code,trade_date", "doc_url": "https://tushare.pro/document/2?doc_id=518",
    },
}
ACCOUNT_TIERS = (15000, 10000, 5000, 2000, 120)
JS_MAX_SAFE_INTEGER = 2**53 - 1


def confirmed_probe_floor(api, result):
    """Accept only a populated response matching the narrow official example query."""
    probe = TIER_PROBES.get(api)
    if not probe or result.get("accepted") is not True:
        return None
    rows = result.get("rows")
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        return None
    if all(rows[0].get(key) == value for key, value in probe["params"].items()):
        return probe["minimum_points"]
    return None


def _points(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,16}", value.strip()):
        value = int(value.strip())
    return value if type(value) is int and 0 <= value <= JS_MAX_SAFE_INTEGER else None


def validate_reported_points(value):
    if value is None or isinstance(value, str) and not value.strip():
        return None
    points = _points(value)
    if points is None:
        raise ResearchBlocked("tushare_reported_points", "请输入个人中心显示的非负整数积分，或留空清除登记。")
    return points


def account_details(profile):
    """Describe a saved profile without a network call, including pre-points profiles.

    points is reserved for a provider-confirmed exact balance. reported_points belongs
    to the local credential and regular_rpm is governed by verified API evidence.
    """
    profile = profile or {}
    reported = _points(profile.get("reported_points"))
    floor = _points(profile.get("verified_floor"))
    declared_floor = _points(profile.get("reported_floor"))
    reference = reported if reported is not None else max((n for n in (floor, declared_floor) if n is not None), default=None)
    tier = next((n for n in ACCOUNT_TIERS if reference is not None and reference >= n), None)
    rpm = 500 if (floor or 0) >= 5000 else 200 if (floor or 0) >= 2000 else 50
    if tier == 15000:
        terms = "官方 15000 分档对特色数据放宽日总量，实际频次和额度仍按单个接口规定。"
    elif tier == 10000:
        terms = "官方 10000 分档的特色数据通常每分钟 300 次，具体接口另有日限额。"
    else:
        terms = "特色数据按单个接口规定积分门槛、频次和日限额。"
    verified = set(profile.get("verified_probes") or [])
    return {
        "points": None, "reported_points": reported, "reported_floor": declared_floor, "display_points": reported,
        "points_source": "self_reported" if reported is not None else "reported_minimum" if declared_floor is not None else "unknown",
        "verified_floor": floor, "account_tier": tier,
        "tier_source": "self_reported" if reported is not None else "reported_minimum" if declared_floor is not None and reference == declared_floor else "verified_floor" if floor is not None else "unknown",
        "account_url": ACCOUNT_URL, "rules_url": RULES_URL, "regular_rpm": rpm,
        "special_terms": terms, "verified_capabilities": [
            {"api": name, "title": p["title"], "minimum_points": p["minimum_points"], "doc_url": p["doc_url"]}
            for name, p in TIER_PROBES.items() if name in verified],
    }


def endpoint_limits(entry, profile):
    """Use the endpoint's published tier table, bounded by the verified account rate."""
    rate = min(profile["limits"]["rpm"], entry.get("rpm") or profile["limits"]["rpm"])
    account = account_details(profile)
    points = (account["reported_points"] if account["reported_points"] is not None else
              max(account["reported_floor"] or 0, account["verified_floor"] or 0))
    daily = None
    api = entry["api"]
    if api == "daily" and entry.get("rpm") in (None, 50):
        # Document 27 quotes 50 for trial accounts and 500 for the higher tier.
        rate = min(profile["limits"]["rpm"], account["regular_rpm"])
    # Official permission table 290 lists these independently of the endpoint pages.
    if api in {"rt_k", "rt_idx_k", "rt_sw_k", "rt_etf_k", "rt_etf_sz_iopv"}:
        rate = min(rate, 50)
    elif api in {"news", "major_news", "cctv_news"}:
        rate = min(rate, 400)
    elif api == "monetary_policy":
        rate = min(rate, 200)
    if points >= 10000 and api in {"report_rc", "cyq_perf", "cyq_chips", "broker_recommend"}:
        rate = min(rate, 300)
    if api in {"cyq_perf", "cyq_chips"}:
        # Tushare documents a separate daily allowance in documents 293 and 294.
        daily = None if points >= 15000 else 200000 if points >= 10000 else 20000
    elif api == "report_rc":
        daily = None if points >= 10000 else 100000 if points >= 8000 else 10
    elif api in {"limit_list_d", "kpl_list"}:
        daily = None if points >= 8000 else 10000
        rate = min(profile["limits"]["rpm"], 500 if points >= 8000 else 200)
    return {"endpoint_rpm": rate, "endpoint_per_day": daily}
