"""Separate an unresolved original from its market and account effects.

An old missing payment remains evidence. It is not, by itself, a claim that
today's share units or ex-rights price are unknown.
"""
from __future__ import annotations

from .contracts import ResearchBlocked, iso_date, decimal
from .store import digest

MARKET_CHECK = "v04-corporate-market-check-1"


def issue_dates(issue):
    values = issue.get("dates", issue)
    result = {}
    for key in ("record_date", "ex_date", "pay_date", "div_listdate", "share_available_date",
                "ann_date", "imp_ann_date"):
        value = values.get(key) if isinstance(values, dict) else None
        if not isinstance(value, str) or not value:
            result[key] = None
            continue
        if len(value) == 8 and value.isdigit():
            value = value[:4] + "-" + value[4:6] + "-" + value[6:]
        try:
            result[key] = iso_date(value)
        except (ValueError, TypeError, ResearchBlocked):
            result[key] = None
    return result


def issue_identity(issue):
    # A different request, row ordering or acquisition time is not a new
    # economic problem. The exact original stays in the block separately.
    semantic = {key: value for key, value in issue.items() if key not in {"source_refs", "sources", "raw_row", "original_row", "conflicting_actions"}}
    raw = issue.get("raw_row")
    if isinstance(raw, dict):
        semantic["raw_row_sha256"] = raw.get("row_sha256")
        semantic["report_period"] = raw.get("report_period")
    if issue.get("conflicting_actions"):
        semantic["conflicting_revision_ids"] = sorted({action["revision_id"] for action in issue["conflicting_actions"]})
    return "v04-corporate-source-issue-" + digest(semantic)


def issue_observation(issue, account, *, evidence_kind, day, phase):
    """Return the exact replayable observation basis, or no visible evidence."""
    from datetime import datetime, time
    from .v04_inputs import availability_time, timestamp, ZONE
    if phase not in {"before_open", "after_close"}:
        raise ResearchBlocked("v04_corporate_issue_phase", "原件缺项须明确开盘前或收盘后观察。")
    instant = datetime.combine(datetime.fromisoformat(iso_date(day)).date(),
        time(9, 30) if phase == "before_open" else time(21, 30), ZONE)
    sources = issue.get("sources", [])
    refs = set(issue_source_refs(issue))
    source_map = {source["id"]: source for source in sources if isinstance(source, dict) and source.get("id") in refs}
    raw_ref = issue.get("raw_row", {}).get("source_ref")
    required = {raw_ref} if raw_ref else refs
    if not required or not required <= set(source_map):
        return None
    for source in source_map.values():
        availability_time(source, source_ref=source["id"])
    historical = (account["mode"] == "historical_replay"
        and account.get("evidence") in {"historical_reconstruction", "latest_exploration"}
        and evidence_kind in {"latest_series", "reconstructed"}
        and all(source_map[ref].get("evidence_kind") in {"latest_series", "reconstructed"} for ref in required))
    if historical:
        original = issue.get("original_row")
        implementation = issue_dates(issue)["imp_ann_date"]
        original_dates = issue_dates(original) if isinstance(original, dict) else {}
        if (isinstance(original, dict) and digest(original) == issue.get("raw_row", {}).get("row_sha256")
                and original.get("div_proc") == "实施" and implementation
                and implementation == original_dates.get("imp_ann_date") and implementation < day):
            return {"basis": "provider_implementation_announcement_date", "date": implementation,
                "precision": "date", "contemporaneous_capture": False, "source_refs": sorted(required),
                "original_row_sha256": digest(original)}
        variants = issue.get("conflicting_actions")
        if variants:
            from .v04_corporate import validate_actions
            dates = []
            for action in variants:
                validate_actions([action], {action["security_id"]: {}})
                if (action["event_id"] != issue.get("event_id") or action["security_id"] != issue.get("security_id")
                        or not action.get("historical_availability") or not action.get("raw_rows")):
                    return None
                date = action["historical_availability"]["date"]
                if (date >= day or any(source.get("historical_publication_date") != date for source in action["sources"])
                        or any(raw.get("source_ref") not in source_map or not isinstance(raw.get("row_sha256"), str)
                            or len(raw["row_sha256"]) != 64 for raw in action["raw_rows"])):
                    return None
                dates.append(date)
            return {"basis": "conflicting_implementation_announcement_dates", "dates": sorted(set(dates)),
                "precision": "date", "contemporaneous_capture": False, "source_refs": sorted(required),
                "revision_ids": sorted({action["revision_id"] for action in variants})}
    if all(availability_time(source_map[ref], source_ref=ref) <= instant
            and all(source_map[ref].get(key) and timestamp(source_map[ref][key]) <= instant
                for key in ("acquired_at", "validated_at")) for ref in required):
        return {"basis": "actual_source_availability", "as_of": instant.isoformat(), "source_refs": sorted(required)}
    return None


def known_issue_terms(issue):
    """Reconstruct the non-missing terms from the exact saved provider row."""
    if issue.get("code") == "corporate_terms_conflict":
        raise ResearchBlocked("v04_corporate_issue_conflict", "原件条款冲突须明确更正，不能作为普通缺项覆盖。")
    raw = issue.get("original_row")
    if (not isinstance(raw, dict) or not raw or digest(raw) != issue.get("raw_row", {}).get("row_sha256")
            or raw.get("div_proc") != "实施"):
        raise ResearchBlocked("v04_corporate_issue_original", "补齐缺项须保留可核对的原始行；请先从已保存原件重新标准化。")
    known = {"kind": "distribution", "retained_ratio": "1"}
    for original, target in (("record_date", "record_date"), ("ex_date", "ex_date"),
            ("pay_date", "pay_date"), ("div_listdate", "share_available_date")):
        value = raw.get(original)
        if value not in (None, ""):
            value = str(value)
            known[target] = iso_date(value[:4] + "-" + value[4:6] + "-" + value[6:] if len(value) == 8 else value)
    for original, target in (("cash_div_tax", "cash_gross_per_share"), ("stk_div", "bonus_ratio")):
        if raw.get(original) not in (None, ""):
            value = decimal(raw[original])
            if value < 0:
                raise ResearchBlocked("v04_corporate_issue_conflict", "原件已有无效金额或比例，须明确更正。")
            known[target] = str(value)
    components = [decimal(raw[key]) for key in ("stk_bo_rate", "stk_co_rate") if raw.get(key) not in (None, "")]
    if any(value < 0 for value in components) or ("bonus_ratio" in known and
            (sum(components) > decimal(known["bonus_ratio"]) or
             (len(components) == 2 and sum(components) != decimal(known["bonus_ratio"])))):
        raise ResearchBlocked("v04_corporate_issue_conflict", "原件股份总数与组成冲突，须明确更正。")
    return known


def validate_issue_completion(issue, action):
    for key, value in known_issue_terms(issue).items():
        supplied = action.get(key)
        same = (supplied is not None and decimal(supplied) == decimal(value)) if key in {
            "retained_ratio", "bonus_ratio", "cash_gross_per_share"} else supplied == value
        if not same:
            raise ResearchBlocked("v04_corporate_issue_known_term", "补齐缺项不能修改原件已知条款：" + key)
    raw = issue["original_row"]
    components = [decimal(raw[key]) for key in ("stk_bo_rate", "stk_co_rate") if raw.get(key) not in (None, "")]
    bonus = decimal(action.get("bonus_ratio"))
    if sum(components) > bonus or (len(components) == 2 and sum(components) != bonus):
        raise ResearchBlocked("v04_corporate_issue_known_term", "补齐股份总数不能违背原件已经明确的送股、转增组成。")
    return True


def issue_source_refs(issue):
    values = list(issue.get("source_refs", []))
    raw = issue.get("raw_row", {})
    if isinstance(raw, dict) and raw.get("source_ref"):
        values.append(raw["source_ref"])
    return sorted({value for value in values if isinstance(value, str) and value})


def prelisting_distribution_boundary(issue):
    """An issuer-proven old-shareholder dividend is not attached to IPO shares."""
    resolution = issue.get("market_resolution")
    if not isinstance(resolution, dict) or resolution.get("kind") != "prelisting_cash_distribution":
        return None
    dates = issue_dates(issue)
    try:
        refs = resolution["source_refs"]
        offered = iso_date(resolution["public_offering_on"])
        listed = iso_date(resolution["listed_on"])
        announced = iso_date(resolution["announced_on"])
        raw = issue["original_row"]
        valid = (issue.get("code") == "corporate_row_incomplete"
            and resolution["security_id"] == issue["security_id"]
            and resolution["public_shares_entitled"] is False
            and dates["ex_date"] is None and dates["record_date"] is None
            and dates["imp_ann_date"] == announced < listed and offered < listed
            and raw.get("div_proc") == "实施" and digest(raw) == issue.get("raw_row", {}).get("row_sha256")
            and decimal(raw["stk_div"]) == 0
            and decimal(raw["cash_div_tax"]) == decimal(resolution["cash_per_old_share"]) > 0
            and isinstance(refs, list) and bool(refs) and set(refs) <= set(issue_source_refs(issue)))
    except (KeyError, TypeError, ValueError):
        valid = False
    if not valid:
        raise ResearchBlocked("v04_corporate_market_resolution", "上市前分红的权益范围缺少一致的条款或原件引用。")
    return {"public_offering_on": offered, "listed_on": listed}


def issue_affects_market(issue, on):
    """Only the unknown ex-rights date/terms can change today's price units.

    Never infer a missing ex-date from a payment or new-share listing date.
    A known later registration does prove the distribution cannot ex-date yet.
    """
    iso_date(on)
    dates = issue_dates(issue)
    resolution = issue.get("market_resolution")
    prelisting = prelisting_distribution_boundary(issue)
    if prelisting:
        if on >= prelisting["listed_on"]:
            return False
        resolution = None
    if isinstance(resolution, dict) and resolution.get("kind") == "issuer_confirmed_market_effect_completed":
        # An actual completion notice/annual report can close an event's
        # market-price uncertainty without supplying its missing ex-date.
        # Residual beneficiary claims are deliberately not discharged here.
        try:
            refs = resolution["source_refs"]
            completed = iso_date(resolution["completed_on"])
            known_dates = [dates[k] for k in ("record_date", "pay_date", "div_listdate", "share_available_date") if dates[k]]
            valid = (issue.get("code") in {"corporate_row_incomplete", "corporate_terms_unknown"}
                and resolution["security_id"] == issue["security_id"]
                and resolution["record_date"] == dates["record_date"]
                and dates["ex_date"] is None
                and resolution["event_type"] in {"capital_reorganization", "external_cash_compensation"}
                and resolution["issuer_market_effect_complete"] is True
                and all(completed >= day for day in known_dates)
                and isinstance(refs, list) and bool(refs) and set(refs) <= set(issue_source_refs(issue)))
        except (KeyError, TypeError, ValueError):
            valid = False
        if not valid:
            raise ResearchBlocked("v04_corporate_market_resolution", "已完成事项的市场影响边界缺少一致的条款或原件引用。")
        if on > completed:
            return False
        resolution = None
    if isinstance(resolution, dict) and resolution.get("kind") == "issuer_confirmed_no_ex_rights":
        # Some court-approved reorganizations and share reforms explicitly
        # have NO ex-rights price adjustment. A null ex_date is then meaningful,
        # rather than an indefinitely pending distribution. This evidence does
        # not settle a registered holder's shares, cash or other obligations.
        try:
            refs = resolution["source_refs"]
            announced = iso_date(resolution["announced_on"])
            raw_cash = issue.get("original_row", {}).get("cash_div_tax")
            valid = (issue.get("code") in {"corporate_row_incomplete", "corporate_terms_unknown"}
                and resolution["security_id"] == issue["security_id"]
                and resolution["record_date"] == dates["record_date"]
                and dates["record_date"] is not None and announced <= dates["record_date"]
                and dates["ex_date"] is None
                and resolution["price_adjustment"] is False
                and decimal(resolution["issuer_cash_per_share"]) == 0
                and (raw_cash in (None, "") or decimal(raw_cash) == 0)
                and isinstance(refs, list) and bool(refs) and set(refs) <= set(issue_source_refs(issue)))
        except (KeyError, TypeError, ValueError):
            valid = False
        if not valid:
            raise ResearchBlocked("v04_corporate_market_resolution", "不除权事项的市场影响边界缺少一致的条款或原件引用。")
        if on > announced:
            return False
        # Before this original is public the ordinary unknown-date gate applies.
        resolution = None
    if resolution is not None:
        # An issuer-confirmed completed transfer of EXISTING shares does not
        # leave an indefinitely unknown future ex-rights event. This only
        # bounds market-price uncertainty; registration/beneficiary rights
        # remain in the unresolved issue and are checked independently.
        try:
            refs = resolution["source_refs"]
            announced_transfer = resolution["kind"] == "issuer_confirmed_existing_share_transfer"
            boundary = iso_date(resolution["announced_on"] if announced_transfer else resolution["completed_on"])
            raw_cash = issue.get("original_row", {}).get("cash_div_tax")
            valid = (resolution["kind"] in {"completed_existing_share_transfer", "issuer_confirmed_existing_share_transfer"}
                and issue.get("code") in {"corporate_row_incomplete", "corporate_terms_unknown"}
                and resolution["security_id"] == issue["security_id"]
                and resolution["record_date"] == dates["record_date"]
                and dates["record_date"] is not None
                and (boundary <= dates["record_date"] if announced_transfer else boundary > dates["record_date"])
                and dates["ex_date"] is None
                and decimal(resolution["issuer_cash_per_share"]) == 0
                and (raw_cash in (None, "") or decimal(raw_cash) == 0)
                and decimal(resolution["issuer_shares_before"]) > 0
                and decimal(resolution["issuer_shares_before"]) == decimal(resolution["issuer_shares_after"])
                and isinstance(refs, list) and bool(refs) and set(refs) <= set(issue_source_refs(issue)))
        except (KeyError, TypeError, ValueError):
            valid = False
        if not valid:
            raise ResearchBlocked("v04_corporate_market_resolution", "股份过户的市场影响边界缺少一致的条款或原件引用。")
        # A proved transfer of existing shares changes ownership, not the
        # issuer's price units, even while beneficiary delivery is pending.
        if on > boundary:
            return False
    if dates["ex_date"]:
        return dates["ex_date"] == on
    if dates["record_date"] and dates["record_date"] >= on:
        return False
    return True


def issue_may_affect_account(issue, account, on, *, phase):
    """Conservative exposure prefilter; exact registration is checked next."""
    dates = issue_dates(issue)
    record = dates["record_date"]
    if record and (record > on or (record == on and phase != "after_close")):
        return False
    if not record and dates["ex_date"] and dates["ex_date"] > on:
        return False
    sid = issue.get("security_id")
    lots = [lot for lot in account.get("lots", []) if sid is None or lot["security_id"] == sid]
    sales = [sale for sale in account.get("tax_sales", []) if sid is None or sale["security_id"] == sid]
    prelisting = prelisting_distribution_boundary(issue)
    if prelisting:
        bound = prelisting["public_offering_on"]
        lots = [lot for lot in lots if not lot.get("buy_date") or lot["buy_date"] < bound]
        sales = [sale for sale in sales if not sale.get("acquisition_date") or sale["acquisition_date"] < bound]
    # A purchase after the explicitly known ex-date cannot inherit that old
    # event's entitlement. Sales retain acquisitions that are no longer held.
    if not record and dates["ex_date"]:
        bound = dates["ex_date"]
        lots = [lot for lot in lots if lot["buy_date"] < bound]
        sales = [sale for sale in sales if sale["acquisition_date"] < bound]
    return bool(lots or sales)


def validate_market_check(value, day):
    if (not isinstance(value, dict) or set(value) != {
            "schema_version", "date", "effect_revisions", "unresolved", "source_refs", "coverage_complete", "unresolved_issue_ids"}
            or value.get("schema_version") != MARKET_CHECK or value.get("date") != day
            or type(value.get("unresolved")) is not bool or type(value.get("coverage_complete")) is not bool):
        raise ResearchBlocked("v04_corporate_market_check", "公司行为开盘检查须绑定同一天、事件版本和明确未知状态。")
    iso_date(day)
    for field in ("effect_revisions", "source_refs", "unresolved_issue_ids"):
        values = value.get(field)
        if (not isinstance(values, list) or any(not isinstance(item, str) or not item for item in values)
                or len(values) != len(set(values))
                or (field == "source_refs" and not values)):
            raise ResearchBlocked("v04_corporate_market_check", "公司行为开盘检查的事件或原件引用无效。")
    if value["unresolved"] != (not value["coverage_complete"] or bool(value["unresolved_issue_ids"])):
        raise ResearchBlocked("v04_corporate_market_check", "公司行为检查的未知状态与请求覆盖、原件缺项不一致。")
    return value
