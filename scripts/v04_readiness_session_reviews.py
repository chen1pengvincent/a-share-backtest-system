"""Exact-day enrichment from retained exchange tables, never a vintage grant.

This separate contract resolves only an explicitly reviewed set of untimed
provider S/R observations. Explicit times and malformed rows are not repaired
by choosing a preferred source. All source observations, including complete
empty queries, remain bound to each resolution.
"""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re

from lqw.contracts import ResearchBlocked, iso_date
from lqw.store import canonical, digest

ROOT = Path(__file__).resolve().parents[1]


def fail(message):
    raise ResearchBlocked("readiness_session_review", message)


def review_json(raw):
    def pairs(items):
        value = {}
        for key, item in items:
            if key in value:
                fail("每日时段复核含重复 JSON 字段，不能选择覆盖后的值。")
            value[key] = item
        return value
    def invalid_constant(_value):
        fail("每日时段复核含非有限数值。")
    return json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid_constant)


def read_bound(value, root=ROOT):
    if not isinstance(value, dict) or not isinstance(value.get("path"), str):
        fail("每日时段依据须有明确原件路径。")
    path = Path(value["path"])
    if not path.is_absolute():
        path = Path(root) / path
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != value.get("sha256"):
        fail("每日时段依据摘要不一致。")
    return path, raw


def provider_observations(daily, code):
    """Keep request identity and its exact selected rows, including empties."""
    records, coverage = daily
    sources = coverage.get("*", []) + coverage.get(code, [])
    result = {}
    for source in sources:
        value = {"source_ref": source["body_sha256"],
                 "receipt_sha256": source["receipt_sha256"],
                 "params": deepcopy(source["params"]),
                 "rows": sorted([deepcopy(row) for row, origin in records.get(code, [])
                                  if origin["body_sha256"] == source["body_sha256"]
                                  and origin["receipt_sha256"] == source["receipt_sha256"]
                                  and origin["params"] == source["params"]], key=canonical)}
        result[canonical(value)] = value
    return [result[key] for key in sorted(result)]


def untimed_provider_observations(observations, code, on):
    """An empty query is an explicit reviewed omission, never sole proof."""
    positive_s = False
    if not observations:
        return False
    for observation in observations:
        for row in observation["rows"]:
            if (row.get("ts_code") != code or row.get("trade_date") != on.replace("-", "")
                    or row.get("suspend_type") not in {"S", "R"}
                    or not (row.get("suspend_timing") is None
                            or type(row.get("suspend_timing")) is str and row["suspend_timing"] == "")):
                return False
            positive_s |= row["suspend_type"] == "S"
    return positive_s


def membership(security, on):
    intervals = security.get("membership_intervals")
    if not intervals:
        return security.get("membership_status")
    active = [item for item in intervals if item["start"] <= on < item["end_exclusive"]]
    return active[0]["status"] if len(active) == 1 else "unknown"


def address(security, on):
    aliases = security.get("provider_addresses")
    if not aliases:
        return security.get("code")
    active = {item["code"] for item in aliases
              if (not item.get("start") or item["start"] <= on)
              and (not item.get("end") or on < item["end"])}
    return next(iter(active)) if len(active) == 1 else None


def sse_fact(table, code, on):
    matching = [item for item in table["dates"].get(on, [])
                if item["row"].get("productCode") == code.removesuffix(".SH")]
    # Inspect every matching row before checking its type. An extra LXTP,
    # unknown control or conflicting intraday record must not disappear.
    if len(matching) != 1:
        return None
    item, compact = matching[0], on.replace("-", "")
    row = item["row"]
    if (row.get("controlType") != "TR" or row.get("type") != "LSTP"
            or row.get("startStopDate") != compact or row.get("endStopDate") != compact
            or row.get("stopTime") not in {"WH", "930", "AM", "PM"}):
        return None
    meaning = {"WH": "全天", "930": "9:30-10:30", "AM": "上午", "PM": "下午"}
    return {"suspended": row["stopTime"] == "WH", "opening_blocked": row["stopTime"] != "PM",
            "official_time_semantics": meaning[row["stopTime"]],
            "official_rows": deepcopy(matching), "source_refs": list(table["day_source_refs"][on])}


def szse_time(raw):
    if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{4}/[0-9]{2}/[0-9]{2} [0-9]{2}:[0-9]{2}", raw):
        return None
    try:
        return datetime.strptime(raw, "%Y/%m/%d %H:%M")
    except ValueError:
        return None


def szse_prior_date(raw):
    value = szse_time(raw)
    if value is not None:
        return value.date().isoformat()
    if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{4}/[0-9]{2}/[0-9]{2} (即时|盘中即时)", raw):
        return None
    try:
        return datetime.strptime(raw[:10], "%Y/%m/%d").date().isoformat()
    except ValueError:
        return None


def szse_fact(table, code, on):
    matching = [item for item in table["dates"].get(on, [])
                if item["row"].get("code") == code.removesuffix(".SZ")]
    candidates, background = [], []
    for item in matching:
        row = item["row"]
        first_date = szse_prior_date(row.get("suspend_at_raw"))
        # An old unknown end does not assert continued suspension on this
        # date. Preserve it as context, but a directly stated later same-day
        # resumption remains positive evidence. Never trust a caller label
        # or turn arbitrary malformed dates into this narrow exception.
        if (first_date is not None and first_date < on
                and row.get("resume_at_raw") in ("", "9999/12/31 00:00")):
            background.append(item)
        else:
            candidates.append(item)
    if len(candidates) != 1:
        return None
    row = candidates[0]["row"]
    first, last = szse_time(row.get("suspend_at_raw")), szse_time(row.get("resume_at_raw"))
    if first is None or last is None:
        return None
    if first.date().isoformat() != on or last.date().isoformat() != on or not first < last:
        return None
    start, end = first.hour * 60 + first.minute, last.hour * 60 + last.minute
    # Initial monthly-table contract proves a same-day opening halt directly.
    # It does not infer a clear opening from absence of earlier-month events.
    if start != 570 or not 570 < end <= 900:
        return None
    return {"suspended": end == 900, "opening_blocked": True,
            "official_time_semantics": {"suspend_at": row["suspend_at_raw"], "resume_at": row["resume_at_raw"]},
            "official_rows": deepcopy(matching), "background_context": deepcopy(background),
            "source_refs": list(table["day_source_refs"][on])}


def load_session_review(path, qualification_sha256, originals, securities, *, root=ROOT):
    path = Path(path)
    raw = path.read_bytes()
    review_sha = hashlib.sha256(raw).hexdigest()
    review = review_json(raw)
    if (review.get("schema") != "lqw-official-daily-session-review-v1"
            or review.get("historical_signal_visibility_granted") is not False
            or review.get("review_status") != "verified_untimed_provider_rows_only"
            or review.get("empty_query_policy") != "retained_as_reviewed_omissions_with_positive_untimed_S"
            or review.get("qualification", {}).get("sha256") != qualification_sha256):
        fail("每日时段复核须绑定同一历史资格和明确的空记录处理范围。")
    read_bound(review["qualification"], root)
    tables, sources, support = {}, {}, {"session_review": {"path": str(path), "bytes": raw, "sha256": review_sha}}
    for venue, descriptor in review.get("table_indexes", {}).items():
        index_path, _ = read_bound(descriptor, root)
        if venue == "SSE":
            from scripts.v04_readiness_sse_sessions import load_sse_sessions
            tables[venue] = load_sse_sessions(index_path, root=root)
        elif venue == "SZSE":
            from scripts.v04_readiness_szse_sessions import load_szse_sessions
            tables[venue] = load_szse_sessions(index_path, root=root)
        else:
            fail("每日时段复核包含未支持的交易所来源。")
        for source in tables[venue]["sources"]:
            # Identical response bytes can legitimately be returned for
            # different dates. Retain every distinct request receipt.
            sources[canonical(source)] = source
        for role, value in tables[venue]["support"].items():
            support["session_" + venue.lower() + "_" + role] = value
    disclosures = None
    if review.get("disclosure_indexes") is not None:
        descriptor = review["disclosure_indexes"]
        if not isinstance(descriptor, dict) or set(descriptor) != {"query", "articles"}:
            fail("临停公告须同时绑定完整逐日查询和全文原件索引。")
        query_path, _ = read_bound(descriptor["query"], root)
        articles_path, _ = read_bound(descriptor["articles"], root)
        from scripts.v04_readiness_szse_disclosures import load_szse_disclosures
        disclosures = load_szse_disclosures(query_path, articles_path, root=root)
        for source in disclosures["sources"]:
            sources[canonical(source)] = source
        for role, value in disclosures["support"].items():
            support["session_disclosure_" + role] = value
    targets = review.get("targets")
    if not isinstance(targets, list) or not targets:
        fail("每日时段复核需要精确的证券和日期清单。")
    grouped = defaultdict(list)
    seen = set()
    for target in targets:
        key = (target.get("security_id"), target.get("date"))
        if key in seen:
            fail("每日时段复核证券日期重复。")
        seen.add(key)
        iso_date(target["date"])
        grouped[target["date"]].append(target)
    by_sid = {security["security_id"]: security for security in securities}
    facts = {}
    for on, values in sorted(grouped.items()):
        daily = originals.daily("suspend_d", on)
        identities = defaultdict(set)
        for security in securities:
            if membership(security, on) == "known":
                identities[address(security, on)].add(security["security_id"])
        for target in values:
            sid, code = target["security_id"], target.get("provider_code")
            security = by_sid.get(sid)
            if (not security or not isinstance(code, str) or identities.get(code) != {sid}
                    or membership(security, on) != "known" or address(security, on) != code):
                fail("每日时段事实的当日身份或地址不唯一。")
            venue = security["market"]
            if venue not in {"SSE", "SZSE"} or not code.endswith(".SH" if venue == "SSE" else ".SZ"):
                fail("每日时段事实不属于已核交易所表。")
            observations = provider_observations(daily, code)
            if (digest(observations) != target.get("provider_observation_sha256")
                    or not untimed_provider_observations(observations, code, on)):
                fail("供应商完整观察集合已变化或包含明确时段，不能沿用空时段复核。")
            table_fact = (sse_fact if venue == "SSE" else szse_fact)(tables[venue], code, on) if venue in tables else None
            disclosure_fact = disclosures["facts"].get((code, on)) if disclosures is not None and venue == "SZSE" else None
            if table_fact and disclosure_fact and any(disclosure_fact[field] is not table_fact[field]
                    for field in ("suspended", "opening_blocked")):
                fail("临停公告与明确的同日表格事实冲突，不能选择有利来源。")
            basis = target.get("evidence_basis", "exchange_table")
            if basis == "exchange_table":
                fact = table_fact
            elif basis == "exchange_disclosure" and venue == "SZSE" and disclosures is not None:
                fact = deepcopy(disclosure_fact)
            else:
                fail("每日时段复核选择了未提供或不支持的依据。")
            if fact and table_fact and disclosure_fact:
                fact = deepcopy(fact)
                fact["source_refs"] = sorted(set(table_fact["source_refs"] + disclosure_fact["source_refs"]))
                fact["corroborating_official_fact"] = disclosure_fact if basis == "exchange_table" else table_fact
            if not fact or not fact["source_refs"] or not set(fact["source_refs"]) <= {s["id"] for s in sources.values()}:
                fail("完整官方表不能直接证明目标日两个停牌状态。")
            if any(type(fact.get(field)) is not bool for field in ("suspended", "opening_blocked")):
                fail("官方时段原件未能同时明确全天与开盘状态。")
            facts[(sid, on)] = {**fact, "security_id": sid, "provider_code": code, "date": on,
                               "provider_observation_sha256": digest(observations),
                               "provider_observations": observations, "review_sha256": review_sha,
                               "historical_signal_visibility_granted": False,
                               **({"evidence_basis": basis} if basis == "exchange_disclosure" else {})}
    return facts, {"sources": list(sources.values())}, support


def apply_session_fact(fact, security, on, row, issues, refs, daily, *, observed_trading):
    if (membership(security, on) != "known" or address(security, on) != fact["provider_code"]
            or security["security_id"] != fact["security_id"] or on != fact["date"]
            or row.get("suspension_resolution") is not None):
        fail("每日时段事实与当前身份、日期或另一份复核重叠。")
    observations = provider_observations(daily, fact["provider_code"])
    if (digest(observations) != fact["provider_observation_sha256"]
            or not untimed_provider_observations(observations, fact["provider_code"], on)):
        fail("转换时供应商观察已变化，不能继续采用旧时段复核。")
    prior = {"suspended": row.get("suspended"), "opening_blocked": row.get("opening_blocked"),
             "issue": issues.get("suspended"), "source_refs": list(refs.get("suspended", []))}
    combined = sorted(set(refs.get("suspended", []) + fact["source_refs"]
                          + [value["source_ref"] for value in observations]))
    row["suspension_resolution"] = {"kind": "official_exact_day_session_reconstruction",
        **deepcopy(fact), "prior_provider_observation": prior,
        "status": "official_session_verified"}
    refs["suspended"] = combined
    refs["opening_blocked"] = combined
    row["opening_blocked"] = fact["opening_blocked"]
    if fact["suspended"] and observed_trading:
        row["suspended"] = None
        issues["suspended"] = "official_suspension_conflicts_with_market_observation"
        row["suspension_resolution"]["status"] = "conflict_retained"
    else:
        row["suspended"] = fact["suspended"]
        issues.pop("suspended", None)
