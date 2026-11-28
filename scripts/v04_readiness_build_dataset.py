"""Offline, loss-aware conversion of preserved provider responses.

The input is an explicit source-index snapshot. This script does not download,
infer historical listing eligibility from price availability, or backdate a
2026 receipt. Missing or conflicting fields remain missing. Every accepted
field cites the exact response body in the portable source manifest.
"""
from __future__ import annotations

import argparse
from bisect import bisect_left, bisect_right
from collections import Counter, OrderedDict, defaultdict
from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
import gzip
import hashlib
import json
import os
import resource
from pathlib import Path
import shutil
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lqw.contracts import ResearchBlocked, iso_date
from lqw.corporate_scope import load_scope_review, apply_scope_reviews
from lqw.corporate_price_review import load_price_reviews, apply_price_reviews
from lqw.store import Store, canonical, digest, utcnow
from lqw.v04_inputs import timestamp, dataset_json_chunks, normalize_dataset_metadata
from lqw.v04_ingestion import _suspension
from lqw.v04_corporate import normalize_dividend_rows, merge_actions, mechanical_reference
from lqw.v04_historical_rules import (compile_rules, load_reviewed_catalog, prepare_calendar,
                                      resolve_rule, resolve_next_session_rule)

DAILY_APIS = ("daily", "adj_factor", "daily_basic", "stk_limit", "stock_st", "suspend_d")
FIELDS = {"daily": ("open", "high", "low", "close", "vol", "amount"),
          "adj_factor": ("adj_factor",), "daily_basic": ("circ_mv",),
          "stk_limit": ("pre_close", "up_limit", "down_limit")}


def day(value):
    if value in (None, ""):
        return None
    value = str(value)
    return iso_date(value[:4] + "-" + value[4:6] + "-" + value[6:] if len(value) == 8 else value)


def sha(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def eligible(source):
    # Supplemental history intentionally is not signal-visible. That is not
    # the same as an incomplete/capped request and does not make it unusable
    # for explicitly labelled latest-series exploration.
    return (source.get("accepted") is True and not source.get("at_limit")
            and source.get("wire_has_more") is not True
            and not any(word in source.get("availability_disposition", "")
                        for word in ("capped_parent", "superseded_by")))


def source_proof(source):
    acquired = source["captured_at"]
    timestamp(acquired)
    return {"id": source["body_sha256"], "evidence_kind": "latest_series",
            "published_at": None, "publication_time_status": "unknown",
            "acquired_at": acquired, "validated_at": source["validated_at"],
            "availability_evidence": {"kind": "observed_provider_response",
                "available_no_later_than": acquired, "source_ref": source["body_sha256"]}}


class Originals:
    """Indexed requests plus a bounded decoded-response cache."""
    def __init__(self, index_paths, *, start=None, end=None, cache_bytes=192 * 1024**2):
        self.sources, seen = [], set()
        self.indexes = []
        self.cache, self.cache_size, self.cache_limit = OrderedDict(), 0, cache_bytes
        self.verified, self.used = set(), set()
        self.by_api = defaultdict(list)
        self.by_day = defaultdict(list)
        for index_path in index_paths:
            path = Path(index_path).resolve()
            original = path.read_bytes()
            self.indexes.append({"path": str(path), "sha256": hashlib.sha256(original).hexdigest(),
                                 "bytes": original})
            values = json.loads(original)
            if not isinstance(values, list):
                raise ValueError("source-index must be a list")
            for rank, value in enumerate(values):
                if not eligible(value):
                    continue
                if value["api"] in DAILY_APIS and start and end:
                    params = value["params"]
                    first = day(params.get("trade_date") or params.get("start_date"))
                    last = day(params.get("trade_date") or params.get("end_date"))
                    if (first and first > end) or (last and last < start):
                        continue
                key = (value["api"], canonical(value["params"]), value["body_sha256"])
                if key in seen:
                    continue
                seen.add(key)
                source = dict(value, priority=len(self.sources), validated_at=None)
                for name in ("body_path", "receipt_path"):
                    source[name] = str(Path(source[name]).resolve())
                self.sources.append(source)
                self.by_api[source["api"]].append(source)
                params = source["params"]
                if params.get("trade_date"):
                    self.by_day[(source["api"], day(params["trade_date"]))].append(source)
        self.interval_sources = {api: [s for s in values if not s["params"].get("trade_date")]
                                 for api, values in self.by_api.items()}
        self.validated_at = utcnow()  # all index snapshots now exist

    @staticmethod
    def mark_validated(source):
        if source.get("validated_at") is None:
            observed = utcnow()
            if timestamp(observed) < timestamp(source["captured_at"]):
                raise ResearchBlocked("readiness_capture_time", "响应取得时刻晚于当前实际校验时刻，不能改写时间后继续。")
            source["validated_at"] = observed

    def read(self, source):
        key = source["body_sha256"]
        self.used.add(source["priority"])
        receipt_key = (source["receipt_path"], source["receipt_sha256"])
        if receipt_key not in self.verified:
            if sha(source["receipt_path"]) != source["receipt_sha256"]:
                raise ResearchBlocked("readiness_receipt_hash", "原始请求回执摘要不一致，停止转换。")
            self.verified.add(receipt_key)
        if key in self.cache:
            result, size = self.cache.pop(key)
            self.cache[key] = (result, size)
            if len(result["rows"]) != source["row_count"]:
                raise ResearchBlocked("readiness_response", "共享原件的请求行数与已核正文不一致。")
            self.mark_validated(source)
            return result
        path = Path(source["body_path"])
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != key:
            raise ResearchBlocked("readiness_original_hash", "原始响应摘要不一致，停止转换。")
        wire = json.loads(raw)
        data = wire.get("data", wire)
        if wire.get("code", 0) != 0 or not isinstance(data, dict):
            raise ResearchBlocked("readiness_response", "索引称成功，但原始响应不成功。")
        if data.get("has_more") is not None and data["has_more"] is not False:
            raise ResearchBlocked("readiness_response_incomplete", "原始响应仍有后续分页，不能因索引遗漏标志而当作完整资料。")
        fields, items = data.get("fields"), data.get("items")
        if (not isinstance(fields, list) or len(fields) != len(set(fields)) or not isinstance(items, list)
                or len(items) != source["row_count"] or any(not isinstance(r, list) or len(r) != len(fields) for r in items)):
            raise ResearchBlocked("readiness_response", "原始响应字段或行数与索引不一致。")
        rows, dates = [], defaultdict(list)
        for values in items:
            row = dict(zip(fields, values))
            rows.append(row)
            if row.get("trade_date"):
                dates[day(row["trade_date"])].append(row)
        result = {"rows": rows, "dates": dict(dates)}
        self.mark_validated(source)
        size = max(len(raw) * 10, 1024)
        if size <= self.cache_limit:
            while self.cache and self.cache_size + size > self.cache_limit:
                _, (_, removed) = self.cache.popitem(last=False)
                self.cache_size -= removed
            self.cache[key] = (result, size)
            self.cache_size += size
        return result

    def requests(self, api, on):
        values = list(self.by_day.get((api, on), []))
        for source in self.interval_sources.get(api, []):
            params = source["params"]
            start, end = day(params.get("start_date")), day(params.get("end_date"))
            if (start is None or start <= on) and (end is None or on <= end):
                values.append(source)
        return sorted(values, key=lambda s:s["priority"])

    def daily(self, api, on):
        values, coverage = defaultdict(list), {}
        for source in self.requests(api, on):
            body = self.read(source)
            scope = source["params"].get("ts_code") or "*"
            coverage.setdefault(scope, []).append(source)
            for row in body["dates"].get(on, []):
                code = row.get("ts_code")
                if code:
                    values[code].append((row, source))
        return values, coverage

    def calendar(self, start, end):
        markets = defaultdict(dict)
        refs = set()
        for source in self.by_api.get("trade_cal", []):
            for row in self.read(source)["rows"]:
                on, market, opened = day(row.get("cal_date")), row.get("exchange"), row.get("is_open")
                if on is None or not start <= on <= end or market not in {"SSE", "SZSE"}:
                    continue
                if type(opened) is not int or opened not in (0, 1):
                    raise ResearchBlocked("readiness_calendar", "交易日历开闭状态无效。")
                if on in markets[market] and markets[market][on] != opened:
                    raise ResearchBlocked("readiness_calendar", "交易日历原件存在冲突。")
                markets[market][on] = opened
                refs.add(source["body_sha256"])
        on, dates = date.fromisoformat(start), []
        while on <= date.fromisoformat(end):
            value = on.isoformat()
            if any(value not in markets[m] for m in ("SSE", "SZSE")) or markets["SSE"].get(value) != markets["SZSE"].get(value):
                raise ResearchBlocked("readiness_calendar", "指定范围缺少一致、完整的沪深交易日历：" + value)
            if markets["SSE"][value]:
                dates.append(value)
            on += timedelta(days=1)
        return dates, sorted(refs)


def consistent(records, field):
    """A later original may fill a missing cell, but cannot overwrite a value."""
    values, refs = {}, []
    for row, source in records:
        value = row.get(field)
        if value is not None:
            key = ("number", Decimal(str(value))) if isinstance(value, (int, float)) and not isinstance(value, bool) else ("json", canonical(value))
            values.setdefault(key, value)
            refs.append(source["body_sha256"])
    if len(values) > 1:
        return None, sorted(set(refs)), "original_values_conflict"
    return (next(iter(values.values())), sorted(set(refs)), None) if values else (None, [], "field_missing")


def coverage_refs(coverage, code):
    return sorted({s["body_sha256"] for s in coverage.get("*", []) + coverage.get(code, [])})


def market_records(sets, api, codes):
    values = sets[api][0]
    if len(codes) == 1:
        return values.get(codes[0], [])
    return [record for address in codes for record in values.get(address, [])]


def reviewed_aliases(path, qualification_sha256):
    """Load only issuer-verified stock-code chains, not business continuity."""
    path = Path(path)
    raw = path.read_bytes()
    review = json.loads(raw)
    if (review.get("schema") != "v04-official-alias-source-reuse-review-1"
            or review["qualification"]["sha256"] != qualification_sha256):
        raise ResearchBlocked("readiness_alias_review", "换码复用须绑定同一份独立资格审查。")
    details_path = ROOT / review["details"]["path"]
    if sha(details_path) != review["details"]["sha256"]:
        raise ResearchBlocked("readiness_alias_review", "换码逐日核验明细摘要不一致。")
    official = {source["sha256"] for source in review["official_identity_sources"]}
    aliases = {}
    with gzip.open(details_path, "rt") as stream:
        for line in stream:
            item = json.loads(line)
            value = {"codes": sorted(item["verified_aliases"]), "source_refs": sorted(item["official_alias_source_refs"])}
            if (len(value["codes"]) < 2 or not value["source_refs"] or not set(value["source_refs"]) <= official
                    or item["historical_exchange_address"] not in value["codes"]
                    or item["current_display_code"] not in value["codes"]):
                raise ResearchBlocked("readiness_alias_review", "换码映射与发行人原件或历史地址不一致。")
            prior = aliases.setdefault(item["security_id"], value)
            if prior != value:
                raise ResearchBlocked("readiness_alias_review", "同一证券的已审地址链存在冲突。")
    if len(aliases) != review["multi_address_security_count"]:
        raise ResearchBlocked("readiness_alias_review", "换码复用证券数量与独立核验不一致。")
    support = {"alias_review": {"path": str(path), "bytes": raw},
        "alias_target_review": {"path": str(details_path), "bytes": details_path.read_bytes(), "suffix": ".jsonl.gz"}}
    for index, source in enumerate(review["official_identity_sources"]):
        if sha(ROOT / source["path"]) != source["sha256"]:
            raise ResearchBlocked("readiness_alias_review", "换码发行人原件摘要不一致。")
        if source.get("source_index_path"):
            original_index = ROOT / source["source_index_path"]
            if sha(original_index) != source["source_index_sha256"]:
                raise ResearchBlocked("readiness_alias_review", "发行人原件取得记录摘要不一致。")
            support["alias_source_index_" + str(index)] = {"path": str(original_index), "bytes": original_index.read_bytes()}
    for value in support.values():
        value["sha256"] = hashlib.sha256(value["bytes"]).hexdigest()
    return aliases, review, support


def reviewed_suspensions(paths, qualification_sha256):
    """Verify bounded official facts; an empty vendor response is not proof."""
    intervals, reviews, support = defaultdict(list), [], {}
    for index, name in enumerate(paths or []):
        path = Path(name)
        raw = path.read_bytes()
        review = json.loads(raw)
        review_sha = hashlib.sha256(raw).hexdigest()
        if (review.get("schema") != "lqw-official-suspension-review-v1"
                or review.get("qualification_sha256") != qualification_sha256
                or review.get("qualification", {}).get("sha256") != qualification_sha256
                or sha(ROOT / review["qualification"]["path"]) != qualification_sha256
                or review.get("historical_signal_visibility_granted") is not False
                or review.get("review_status") != "verified_for_listed_intervals_only"):
            raise ResearchBlocked("readiness_suspension_review", "官方暂停区间须绑定同一份历史资格，且不能取得历史可见性资格。")
        window = review["reviewed_window"]
        first, end = day(window["start"]), day(window["end_exclusive"])
        official = {}
        for source in review["sources"]:
            identity = source["sha256"]
            if (identity in official or source.get("id") != identity
                    or source.get("authority") not in {"issuer_official_disclosure", "exchange_official_disclosure"}
                    or source.get("historical_known_at") is not None
                    or sha(ROOT / source["path"]) != identity
                    or sha(ROOT / source["receipt_path"]) != source["receipt_sha256"]):
                raise ResearchBlocked("readiness_suspension_review", "官方暂停原件或取得回执不一致。")
            receipt = json.loads((ROOT / source["receipt_path"]).read_text())
            if (receipt.get("body_sha256") != identity or receipt.get("acquired_at") != source.get("acquired_at")
                    or receipt.get("request_url") != source.get("url") or receipt.get("accepted_transport") is not True):
                raise ResearchBlocked("readiness_suspension_review", "官方暂停原件的取得时刻、网址或响应不一致。")
            timestamp(source["acquired_at"])
            official[identity] = source
        if review.get("interval_count") != len(review["intervals"]):
            raise ResearchBlocked("readiness_suspension_review", "官方暂停区间数量不一致。")
        for item in review["intervals"]:
            start, until = day(item["start"]), day(item["end_exclusive"])
            refs = item.get("source_refs", [])
            if (item.get("state") != "full_session_suspended" or not first <= start < until <= end
                    or item.get("historical_signal_visibility_granted") is not False
                    or not isinstance(item.get("security_id"), str) or not item["security_id"]
                    or not refs or not set(refs) <= set(official) or not item.get("explanation")):
                raise ResearchBlocked("readiness_suspension_review", "官方暂停事实的身份、日期或依据不完整。")
            for endpoint in ("start_evidence", "end_evidence"):
                evidence = item.get(endpoint, {})
                source = official.get(evidence.get("source_ref"), {})
                page = evidence.get("physical_page")
                if (evidence.get("source_ref") not in refs or type(page) is not int or page < 1
                        or page not in source.get("physical_pages", []) or page not in source.get("visual_reviewed_pages", [])):
                    raise ResearchBlocked("readiness_suspension_review", "暂停起止日期须有已核对的明确原文页码。")
            value = {**deepcopy(item), "review_sha256": review_sha}
            intervals[item["security_id"]].append(value)
        support["suspension_review_" + str(index)] = {"path":str(path),"bytes":raw,"sha256":review_sha}
        for role in ("matched_target_days", "gap_input"):
            value = review.get(role)
            if value:
                origin = ROOT / value["path"]
                if sha(origin) != value["sha256"]:
                    raise ResearchBlocked("readiness_suspension_review", "官方暂停核对明细发生变化。")
                if role == "matched_target_days":
                    support["suspension_targets_" + str(index)] = {"path":str(origin),"bytes":origin.read_bytes(),
                        "sha256":value["sha256"],"suffix":".jsonl.gz"}
        reviews.append(review)
    for values in intervals.values():
        values.sort(key=lambda item:(item["start"], item["end_exclusive"]))
        for left, right in zip(values, values[1:]):
            if right["start"] < left["end_exclusive"]:
                raise ResearchBlocked("readiness_suspension_review", "暂停复核区间重叠；须先明确一份一致的区间依据。")
    return dict(intervals), reviews, support


def frozen_rule_catalog(value):
    if not isinstance(value,dict) or "entries" not in value or "sources" not in value:
        raise ResearchBlocked("readiness_rule_catalog", "--rules 需要有原件目录的已核分段规则。")
    entries = deepcopy(value["entries"])
    for entry in entries:
        entry.pop("id",None)
        entry["rule"].pop("identity",None)
    special = deepcopy(value.get("special_listing_rules",[]))
    result = compile_rules(entries,value["sources"],special_listing_rules=special,risk_rules=value.get("risk_rules",[]),
                           delisting_rules=value.get("delisting_rules",[]))
    if result["id"] != value.get("id") or result["entries"] != value["entries"]:
        raise ResearchBlocked("readiness_rule_catalog", "冻结规则目录身份与条款、原件摘要不一致。")
    return result


def security_metadata(addresses, qualification=None):
    qualification = qualification or {}
    review = qualification if isinstance(qualification, dict) and "securities" in qualification else None
    if isinstance(qualification, dict) and "securities" in qualification:
        qualification = qualification["securities"]
    if isinstance(qualification, list):
        qualification = {x["security_id"]: x for x in qualification}
    if review:
        addresses = dict(addresses)
        retained = {x["security_id"] for x in addresses.values()}
        for sid in sorted(set(qualification) - retained):
            known = qualification[sid]
            code = known.get("historical_provider_code") or known.get("code")
            intervals = known.get("membership_intervals", [])
            wholly_excluded = (len(intervals)==1 and intervals[0].get("status")=="excluded"
                and intervals[0].get("start")<=review["reviewed_window"]["start"]
                and intervals[0].get("end_exclusive")>=review["reviewed_window"]["end_exclusive"])
            if (not code or code in addresses or known.get("market") not in {"SSE","SZSE","BSE"}
                    or (not known.get("provider_addresses") and not wholly_excluded) or not known.get("source_refs")):
                raise ResearchBlocked("readiness_qualification_identity", "官方新增身份缺少明确市场、地址分段或来源，不能漏掉后继续转换。")
            # The independent complete universe may retain pre-window or
            # post-window instruments absent from a provider collection map.
            addresses[code] = {"security_id":sid,"venue":known["market"],
                               "aliases":known["provider_addresses"],"venue_listing_interval":{}}
    result = []
    for code, address in sorted(addresses.items(), key=lambda kv:kv[1]["security_id"]):
        sid = address["security_id"]
        provider, venue = address.get("provider_listing_interval", {}), address.get("venue_listing_interval", {})
        starts = [x for x in (provider.get("start"), venue.get("start")) if x]
        ends = [provider.get("end"), venue.get("end")]
        known = qualification.get(sid, qualification.get(code, {}))
        if not known and review and review.get("scope_closed_for_window") is True:
            known = {"membership_intervals":[{**review["reviewed_window"],"status":"excluded",
                "source_refs":[s["id"] for s in review["sources"]],
                "reason":"独立交易所年并集与全期边界已闭合，该候选不属于审核年度普通A股范围"}]}
        if known.get("membership_status") == "known" and not known.get("source_refs"):
            raise ResearchBlocked("readiness_qualification", "资格升级缺少独立依据。")
        row = {"security_id": sid, "code": code, "market": address["venue"],
               "list_date": min(starts) if starts else None,
               "delist_date": max(ends) if all(ends) else None,
               "membership_status": "unknown", "source_refs": venue.get("source_refs", []),
               "qualification_note": "供应商候选及保守收集边界；不代表逐日历史资格已核验",
               "provider_addresses":address.get("aliases", [])}
        for key in ("membership_status", "membership_intervals", "list_date", "delist_date", "board", "source_refs", "membership_known_at", "provider_addresses", "relisting_date", "transfer_date", "transfer_evidence", "listing_method"):
            if key in known:
                row[key] = known[key]
        if row.get("board") == "main":
            row["board"] = "SH_MAIN" if row["market"] == "SSE" else "SZ_MAIN"
        elif row.get("board") in {"chinext", "star"}:
            row["board"] = row["board"].upper()
        result.append(row)
    if len({s["security_id"] for s in result}) != len(result):
        raise ResearchBlocked("readiness_alias", "多个地址映射同一身份，须先提供分期地址关系，不能重复计数。")
    return result


from lqw.v04_scope import full_membership_evidence


def archive_support_sources(review, folder, store, validated_at, *, role="historical_qualification_original", materialize=True):
    """Copy exact official originals and receipts cited by an independent review."""
    manifest = []
    if not isinstance(review, dict):
        return manifest
    sources = review.get("sources", [])
    for source in sources.values() if isinstance(sources, dict) else sources:
        identity = source["sha256"]
        origin = Path(source["path"])
        if not origin.is_absolute():
            origin = ROOT / origin
        if sha(origin) != identity:
            raise ResearchBlocked("readiness_official_hash", "独立资格核验所引官方原件摘要不符。")
        target = folder / (identity + origin.suffix)
        if target.exists() and sha(target) != identity:
            raise ResearchBlocked("readiness_official_hash", "已有官方原件摘要冲突。")
        if materialize and not target.exists():
            try:
                os.link(origin,target)
            except OSError:
                shutil.copyfile(origin,target)
        item = {"id":identity,"body_sha256":identity,"body_path":target.relative_to(store.root).as_posix(),
                "api":"official_support_original","role":role,"original_alias":source["id"],
                "published_at":None,"publication_time_status":"unknown","validated_at":validated_at,
                "url":source.get("url"),"historical_vintage":False}
        captured = source.get("acquired_at") or source.get("actual_acquired_at")
        if captured:
            timestamp(captured)
            item["acquired_at"] = captured
            item["availability_evidence"] = {"kind":"observed_original_upload",
                "available_no_later_than":captured,"source_ref":identity}
        for prefix in ("receipt", "text"):
            value = source.get(prefix + "_path")
            if not value:
                continue
            origin = Path(value)
            if not origin.is_absolute():
                origin = ROOT / origin
            expected = source[prefix + "_sha256"]
            if sha(origin) != expected:
                raise ResearchBlocked("readiness_official_hash", "官方原件回执或文本摘要不符。")
            target = folder / (expected + origin.suffix)
            if target.exists() and sha(target) != expected:
                raise ResearchBlocked("readiness_official_hash", "已有官方原件回执摘要冲突。")
            if materialize and not target.exists():
                try:
                    os.link(origin,target)
                except OSError:
                    shutil.copyfile(origin,target)
            item[prefix + "_path"] = target.relative_to(store.root).as_posix()
            item[prefix + "_sha256"] = expected
            if prefix == "receipt":
                receipt = json.loads(origin.read_text())
                captured = next((receipt.get(k) for k in ("acquired_at","finished_at","retained_at","captured_at") if receipt.get(k)),None)
                if captured:
                    timestamp(captured)
                    item["acquired_at"] = captured
                    item["availability_evidence"] = {"kind":"observed_provider_response",
                        "available_no_later_than":captured,"source_ref":identity}
        manifest.append(item)
    return manifest


class Converter:
    def __init__(self, originals, securities, calendar, *, rules=None, rule_calendar=None, alias_reuse=None, suspension_intervals=None, session_facts=None, corporate_scope_reviews=None, corporate_price_reviews=None):
        self.originals, self.securities, self.calendar = originals, securities, calendar
        self.rules = rules
        self.rule_calendar = prepare_calendar(rule_calendar or calendar)
        self.rule_calendar_set = set(self.rule_calendar)
        self.rule_cache = {}
        if rules is not None and (not isinstance(rules, dict) or "entries" not in rules or "sources" not in rules):
            raise ResearchBlocked("readiness_rule_catalog", "转换须使用已核验分段规则目录，不能混用旧的规则字段列表。")
        self.by_code = {s["code"]:s for s in securities}
        self.alias_to_security = {a["code"]:s for s in securities for a in s.get("provider_addresses", [])}
        self.alias_to_security.update(self.by_code)
        self.security_map = {s["security_id"]:sorted({s["code"], *[a["code"] for a in s.get("provider_addresses", [])]}) for s in securities}
        self.names, self.name_coverage = defaultdict(list), set()
        self.action_coverage, self.action_issues = set(), defaultdict(list)
        self.action_coverage_sources = defaultdict(set)
        self.alias_reuse = alias_reuse or {}
        self.suspension_intervals = suspension_intervals or {}
        self.session_facts = session_facts or {}
        self.corporate_scope_reviews = corporate_scope_reviews or []
        self.corporate_price_reviews = corporate_price_reviews or []
        self.corporate_scope_exclusions = []
        by_sid = {security["security_id"]:security for security in securities}
        for sid, intervals in self.suspension_intervals.items():
            if sid not in by_sid or any(item["provider_code"] not in self.security_map[sid] for item in intervals):
                raise ResearchBlocked("readiness_suspension_scope", "暂停复核地址不属于本次证券身份，不能沿用。")
        for (sid, on), fact in self.session_facts.items():
            if (sid not in by_sid or self.address(by_sid[sid], on) != fact["provider_code"]
                    or sid in self.alias_reuse
                    or any(item["start"] <= on < item["end_exclusive"] for item in self.suspension_intervals.get(sid, []))):
                raise ResearchBlocked("readiness_session_review", "每日时段事实与当前地址、换码复用或已有整段复核重叠。")
        for security in securities:
            reviewed = self.alias_reuse.get(security["security_id"])
            if reviewed and set(reviewed["codes"]) != {security["code"], *[item["code"] for item in security.get("provider_addresses", [])]}:
                raise ResearchBlocked("readiness_alias_scope", "已审换码链与本次证券资格地址不一致。")
        self.no_distributions = []
        self.actions_by_date = defaultdict(list)
        self.issues, self.rows_count = Counter(), 0
        self._events()

    @staticmethod
    def observed_trading(records):
        # Conflicting originals become unknown in the normalized row, but
        # their positive prices or trades still contradict a full-day halt.
        for record, _ in records:
            for field in ("open", "high", "low", "close", "vol", "amount"):
                try:
                    number = Decimal(str(record.get(field)))
                except (InvalidOperation, ValueError, TypeError):
                    continue
                if number.is_finite() and number > 0:
                    return True
        return False

    def apply_suspension_review(self, security, on, row, issues, refs, matches, daily_matches):
        matches_review = [item for item in self.suspension_intervals.get(security["security_id"], [])
            if item["start"] <= on < item["end_exclusive"]]
        if not matches_review:
            return
        if len(matches_review) != 1 or self.membership(security, on) != "known":
            raise ResearchBlocked("readiness_suspension_scope", "暂停事实不能替代上市资格或从重叠区间选择版本。")
        item = matches_review[0]
        prior = {"suspended":row.get("suspended"),"opening_blocked":row.get("opening_blocked"),
            "issue":issues.get("suspended"),"source_refs":list(refs.get("suspended", []))}
        per_original = defaultdict(list)
        for record, source in matches:
            per_original[source["body_sha256"]].append(record)
        conflicting_observation = any(_suspension(records)[0] is not True for records in per_original.values())
        conflicting_price = self.observed_trading(daily_matches)
        row["suspension_resolution"] = {"kind":"official_interval_reconstruction", "review_sha256":item["review_sha256"],
            "start":item["start"],"end_exclusive":item["end_exclusive"],"source_refs":list(item["source_refs"]),
            "prior_provider_observation":prior,"historical_signal_visibility_granted":False}
        refs["suspended"] = sorted(set(refs.get("suspended", []) + item["source_refs"]))
        row["opening_blocked"] = True
        if conflicting_observation or conflicting_price:
            row["suspended"] = None
            issues["suspended"] = "official_suspension_conflicts_with_market_observation"
            row["suspension_resolution"]["status"] = "conflict_retained"
        else:
            row["suspended"] = True
            issues.pop("suspended", None)
            row["suspension_resolution"]["status"] = "official_interval_verified"

    def _events(self):
        groups = []
        for source in self.originals.by_api.get("namechange", []):
            rows = self.originals.read(source)["rows"]
            params = source["params"]
            if params.get("ts_code") and not any(params.get(k) for k in ("start_date", "end_date")):
                self.name_coverage.add(params["ts_code"])
            for row in rows:
                security = self.alias_to_security.get(row.get("ts_code"))
                if security:
                    self.names[security["security_id"]].append((row, source))
        for source in self.originals.by_api.get("dividend", []):
            params = source["params"]
            if params.get("ts_code") and not any(params.get(k) for k in ("start_date", "end_date", "ann_date", "ex_date", "imp_ann_date", "record_date")):
                self.action_coverage.add(params["ts_code"])
                self.action_coverage_sources[params["ts_code"]].add(source["body_sha256"])
            parsed = normalize_dividend_rows(self.originals.read(source)["rows"],
                        security_map=self.security_map, source=source_proof(source))
            groups.append(parsed["actions"])
            for issue in parsed["issues"]:
                if self.affects_window(issue):
                    self.action_issues[issue["security_id"]].append(issue)
            self.no_distributions.extend(row for row in parsed["no_distributions"] if self.affects_window(row.get("dates", {})))
        groups = [apply_price_reviews(group, self.corporate_price_reviews) for group in groups]
        merged = merge_actions(*groups)
        reviewed_actions, self.corporate_scope_exclusions = apply_scope_reviews(merged["actions"], self.corporate_scope_reviews)
        self.actions = [action for action in reviewed_actions if self.affects_window(action)]
        for issue in merged["issues"]:
            # A conflicting event cannot be silently removed by date filtering.
            self.action_issues[issue["security_id"]].append(issue)
        for action in self.actions:
            self.actions_by_date[(action["security_id"], action["ex_date"])].append(action)

    def affects_window(self, values, start=None, end=None):
        observed = values.get("dates", values)
        dates = [day(observed.get(key)) for key in ("record_date", "ex_date", "pay_date", "div_listdate", "share_available_date") if observed.get(key)]
        if not dates:
            return True
        start, end = start or self.calendar[0], end or self.calendar[-1]
        # An unknown amount or unpaid/unavailable entitlement may extend past
        # the last known economic date. A generic dataset does not assume its
        # future research account starts empty or has no pre-window holdings.
        open_end = bool(values.get("code")) or (
            Decimal(str(values.get("cash_gross_per_share") or 0)) > 0 and not values.get("pay_date")) or (
            Decimal(str(values.get("bonus_ratio") or 0)) > 0 and not values.get("share_available_date"))
        return min(dates) <= end and (open_end or max(dates) >= start)

    def event_problem(self, sid, on, tomorrow):
        from lqw.v04_corporate_evidence import issue_affects_market
        dates = {on, tomorrow or on}
        return any(issue_affects_market(issue, date) for issue in self.action_issues.get(sid, []) for date in dates)

    def delisting(self, sid, on):
        active = [(r, s) for r, s in self.names.get(sid, [])
                  if day(r.get("start_date")) and day(r["start_date"]) <= on
                  and (not r.get("end_date") or on <= day(r["end_date"]))]
        if not active:
            return None, [], "historical_name_interval_missing"
        values = {"退" in str(r.get("name", "")) or "退市整理" in str(r.get("change_reason", "")) for r, _ in active}
        refs = sorted({s["body_sha256"] for _, s in active})
        if len(values) != 1:
            return None, refs, "historical_name_conflict"
        # A directly sourced interval can prove this day even when a monthly
        # announcement query cannot prove an exhaustive lifetime name history.
        return values.pop(), refs, None

    def delisting_period(self, sid, on):
        """An explicit initial interval plus uninterrupted retiring sessions.

        A later rename cannot restart the first-session exemption. Unknown
        dates, conflicting normal names and an unproven initial reason retain
        the engine's unknown state instead of manufacturing an entry date.
        """
        values = [(day(r.get("start_date")),day(r.get("end_date")),r,s)
                  for r,s in self.names.get(sid,[]) if r.get("start_date") and day(r["start_date"])<=on
                  and r.get("ann_date") and day(r["ann_date"])<on]
        retiring = [v for v in values if "退" in str(v[2].get("name","")) or "退市整理" in str(v[2].get("change_reason",""))]
        active = [v for v in retiring if v[1] is None or v[1]>=on]
        if not active:
            return None
        beginning = min(v[0] for v in active)
        while True:
            position = bisect_left(self.rule_calendar,beginning)
            prior = self.rule_calendar[position-1] if position else beginning
            linked = [v for v in retiring if v[0]<=beginning and (v[1] is None or v[1]>=prior)]
            earlier = min(v[0] for v in linked)
            if earlier==beginning:
                break
            beginning=earlier
        # The date must be an observed exchange session and explicitly called
        # the start of the delisting consolidation period by the original.
        if beginning not in self.rule_calendar_set or not any(v[0]==beginning and v[2].get("change_reason")=="退市整理期" for v in retiring):
            return None
        for first,last,row,_ in values:
            if "退" in str(row.get("name","")) or "退市整理" in str(row.get("change_reason","")):
                continue
            if bisect_left(self.rule_calendar,max(first,beginning)) < bisect_right(self.rule_calendar,min(last or on,on)):
                return None
        related=[v for v in retiring if (v[1] is None or v[1]>=beginning) and v[0]<=on]
        return {"start_date":beginning,"basis":"historical_name_interval_with_explicit_delisting_reason",
                "availability":"announcement_date_strictly_before_decision_date",
                "source_refs":sorted({v[3]["body_sha256"] for v in related})}

    @staticmethod
    def address(security, on):
        aliases = security.get("provider_addresses", [])
        if len(aliases) < 2:
            return security["code"]
        active = {a["code"] for a in aliases if (not a.get("start") or a["start"] <= on)
                  and (not a.get("end") or on < a["end"])}
        return next(iter(active)) if len(active) == 1 else None

    def rule(self, security, on, st, delisting):
        if self.rules is None or self.membership(security,on) != "known":
            return {"status":"unknown","gaps":[{"code":"effective_rule_or_eligibility_missing"}]}
        key = self.rule_cache_key(security,on,st,delisting,"actual")
        if key is not None and key in self.rule_cache:
            return self.rule_cache[key]
        state=self.rule_state(security,st,delisting,on)
        result = resolve_rule(self.rules, security, on, self.rule_calendar,state=state, as_of=on)
        self.attach_delisting_evidence(result,state)
        if key is not None and result["status"] != "unknown":
            self.rule_cache[key] = result
        return result

    def rule_state(self,security,st,delisting,on=None):
        state = {"st":st,"delisting":delisting}
        if delisting is True and on is not None:
            period=self.delisting_period(security["security_id"],on)
            if period is not None:
                state.update(delisting_start_date=period["start_date"],delisting_interval=period)
        if security.get("relisting_date"):
            state.update(special_state="relisting",relisting_date=security["relisting_date"])
        if security.get("transfer_date"):
            state.update(special_state="transfer",transfer_date=security["transfer_date"])
        return state

    @staticmethod
    def attach_delisting_evidence(result,state):
        if result.get("status")!="unknown" and state.get("delisting_interval"):
            evidence=result["rule_evidence"]
            evidence["delisting_interval"]=state["delisting_interval"]
            evidence["source_refs"]=sorted(set(evidence["source_refs"])|set(state["delisting_interval"]["source_refs"]))
            result["source_refs"]=evidence["source_refs"]

    def rule_cache_key(self, security, on, st, delisting, purpose):
        # Reviewed normal/ST rules are identical after the first five exchange
        # sessions. Never reuse IPO, relisting or delisting determinations.
        position = bisect_left(self.rule_calendar,on)
        listing = security.get("list_date")
        if (type(st) is not bool or delisting is not False or not listing or position < 6
                or security.get("relisting_date") or security.get("transfer_date")
                or listing >= self.rule_calendar[position-5]
                or (listing >= self.rule_calendar[0] and listing not in self.rule_calendar_set)
                or (security.get("delist_date") and on >= security["delist_date"])):
            return None
        return (purpose,on,security.get("market"),security.get("board"),st)

    def next_rule(self, security, on, tomorrow, st, delisting):
        if self.rules is None or self.membership(security,on) != "known":
            return None
        key = self.rule_cache_key(security,tomorrow,st,delisting,"planned")
        if key is not None and key in self.rule_cache:
            return self.rule_cache[key]
        state=self.rule_state(security,st,delisting,on)
        result = resolve_next_session_rule(self.rules,security,on,tomorrow,self.rule_calendar,state=state,as_of=on)
        self.attach_delisting_evidence(result,state)
        if key is not None and result["status"] != "unknown":
            self.rule_cache[key] = result
        return result

    @staticmethod
    def compact_rule_evidence(value):
        # Full clauses are retained once in frozen metadata. This proof keeps
        # every temporal and original dependency used by the execution gate.
        return {key:item for key,item in value.items() if key != "clauses"}

    @staticmethod
    def membership(security, on):
        if not security.get("membership_intervals"):
            return security["membership_status"]
        return next((r["status"] for r in security["membership_intervals"] if r["start"] <= on < r["end_exclusive"]), "unknown")

    def rows(self, gap_stream, *, progress=None):
        for i, on in enumerate(self.calendar):
            sets = {api:self.originals.daily(api, on) for api in DAILY_APIS}
            next_day = self.calendar[i + 1] if i + 1 < len(self.calendar) else None
            for security in self.securities:
                sid, code = security["security_id"], self.address(security, on)
                if (security.get("list_date") and on < security["list_date"]) or (security.get("delist_date") and on > security["delist_date"]):
                    continue
                # Keep the candidate denominator even when every observation is
                # absent. BSE remains in metadata and is explicitly out of scope.
                if security["market"] == "BSE":
                    continue
                if self.membership(security,on) == "excluded":
                    continue
                issues, refs = {}, {}
                reviewed = self.alias_reuse.get(sid)
                codes = reviewed["codes"] if reviewed and code is not None else [code]
                alias_refs = reviewed["source_refs"] if reviewed and code is not None else []
                row = {"security_id":sid, "date":on, "revision":"preserved-originals-1", "circ_mv_unit":"wan_yuan"}
                if code is None:
                    issues["provider_address"] = "historical_address_missing_or_ambiguous"
                if self.membership(security,on) == "unknown":
                    issues["membership"] = "historical_qualification_unproven"
                source_rows = market_records(sets, "daily", codes)
                selected = source_rows[0][1] if source_rows else next(iter(sets["daily"][1].get("*", [])), None)
                if selected:
                    proof = source_proof(selected)
                    row.update({k:v for k,v in proof.items() if k not in {"id", "evidence_kind"}})
                    row["source_ref"] = selected["body_sha256"]
                for api, fields in FIELDS.items():
                    records = market_records(sets, api, codes)
                    for field in fields:
                        value, source_refs, issue = consistent(records, field)
                        target = {"vol":"volume", "up_limit":"limit_up", "down_limit":"limit_down", "pre_close":"provider_reference_price"}.get(field, field)
                        if value is not None:
                            number = Decimal(str(value))
                            if not number.is_finite() or number < 0 or (field in {"open","high","low","close","adj_factor","pre_close","up_limit","down_limit"} and number == 0):
                                value, issue = None, "invalid_source_number"
                            else:
                                value = str(number * (100 if field == "vol" else 1000 if field == "amount" else 1))
                        row[target] = value
                        if source_refs:
                            refs[target] = sorted(set(source_refs + alias_refs))
                        if issue:
                            issues[target] = issue
                for api, target in (("stock_st", "st"), ("suspend_d", "suspended")):
                    records, coverage = sets[api]
                    matches = market_records(sets, api, codes)
                    if len(codes) == 1:
                        proof_refs = coverage_refs(coverage, code)
                    else:
                        # An empty query for an obsolete code cannot prove
                        # identity-wide absence under all verified aliases.
                        scope_sources = coverage.get("*", []) + [source for address in codes for source in coverage.get(address, [])]
                        positive = {source["body_sha256"] for _, source in matches}
                        proof_refs = sorted({source["body_sha256"] for source in scope_sources
                            if not source["params"].get("ts_code") or source["body_sha256"] in positive})
                        if not proof_refs and all(coverage.get(address) for address in codes):
                            proof_refs = sorted({source["body_sha256"] for source in scope_sources})
                    if not proof_refs:
                        row[target], issues[target] = None, "complete_request_missing"
                    else:
                        observations = []
                        for ref in proof_refs:
                            observations.append([r for r, source in matches if source["body_sha256"] == ref])
                        if api == "stock_st":
                            states = {bool(records) for records in observations}
                            row[target] = states.pop() if len(states) == 1 else None
                        else:
                            states = {_suspension(records, daily_rows=[r for r, _ in source_rows]) for records in observations}
                            row[target], row["opening_blocked"] = states.pop() if len(states) == 1 else (None, True)
                        if row[target] is None:
                            issues[target] = "state_originals_conflict_or_interval_unresolved"
                    if proof_refs:
                        refs[target] = sorted(set(proof_refs + alias_refs))
                if len(codes) > 1 and row.get("circ_mv") is not None:
                    basic_close, _, basic_issue = consistent(market_records(sets, "daily_basic", codes), "close")
                    if basic_issue or row.get("close") is None or Decimal(str(basic_close)) != Decimal(row["close"]):
                        row["circ_mv"] = None
                        issues["circ_mv"] = "aliased_daily_basic_close_not_verified"
                if row.get("suspended") is True and self.observed_trading(source_rows):
                    row["suspended"], issues["suspended"] = None, "full_day_suspension_price_conflict"
                if self.suspension_intervals:
                    self.apply_suspension_review(security, on, row, issues, refs, market_records(sets, "suspend_d", codes), source_rows)
                if (sid, on) in self.session_facts:
                    from scripts.v04_readiness_session_reviews import apply_session_fact
                    apply_session_fact(self.session_facts[(sid, on)], security, on, row, issues, refs,
                        sets["suspend_d"], observed_trading=self.observed_trading(source_rows))
                delisting, name_refs, name_issue = self.delisting(sid, on)
                row["delisting"] = delisting
                if name_refs:
                    refs["delisting"] = name_refs
                if name_issue:
                    issues["delisting"] = name_issue
                resolution = self.rule(security, on, row.get("st"), delisting)
                if resolution["status"] != "unknown":
                    row["rule"] = resolution["rule"]
                    row["rule_evidence"] = self.compact_rule_evidence(resolution["rule_evidence"])
                else:
                    issues["rule"] = ";".join(gap["code"] for gap in resolution["gaps"])
                if resolution["status"] == "known_unrestricted":
                    row["price_limit_status"] = "unlimited"
                elif row.get("limit_up") is not None and row.get("limit_down") is not None:
                    row["price_limit_status"] = "limited"
                else:
                    row["price_limit_status"] = "unknown"
                event_addresses = {security["code"], *[v["code"] for v in security.get("provider_addresses", [])
                    if (not v.get("start") or v["start"] <= self.calendar[-1])
                    and (not v.get("end") or self.calendar[0] < v["end"])]}
                event_covered = event_addresses <= self.action_coverage
                event_problem = not event_covered or self.event_problem(sid,next_day or on,next_day)
                current_event_problem = not event_covered or self.event_problem(sid,on,on)
                if event_problem:
                    issues["corporate_action"] = "complete_event_request_missing" if not event_covered else "unresolved_corporate_rows"
                tomorrow = self.next_rule(security,on,next_day,row.get("st"),delisting) if next_day else None
                tomorrow_known = tomorrow and tomorrow["status"] != "unknown"
                actions = self.actions_by_date.get((sid, next_day), [])
                known_actions = all(a.get("implementation_announcement_date") and a["implementation_announcement_date"] < on for a in actions)
                # Current ST/name status is not proof of a future change. Only
                # unchanged normal-state model is used and disclosed; official
                # event coverage must be complete before calculating terms.
                if (next_day and tomorrow_known and row.get("close") and not event_problem and known_actions
                        and tomorrow["price_limits"]["limited"]):
                    terms = mechanical_reference(actions, row["close"], tick=tomorrow["rule"]["price_tick"],
                                up_ratio=tomorrow["price_limits"]["up_ratio"], down_ratio=tomorrow["price_limits"]["down_ratio"],
                                low_price_policy=tomorrow["price_limits"].get("low_price_policy"))
                    dependency = self.compact_rule_evidence(tomorrow["rule_evidence"])
                    dependency["id"] = tomorrow["rule"]["identity"]
                    row["next_session"] = {**terms, "execute_date":next_day, "rule":tomorrow["rule"],
                        "planning_basis":tomorrow["planning_basis"],"dependency_sources":[dependency],
                        "source_refs": sorted(set(terms["source_refs"] + tomorrow["source_refs"])),
                        "corporate_action_policy":"latest_series_historical_announcement_date_model; not contemporaneous capture"}
                elif next_day:
                    issues["next_session"] = "t_visible_rule_or_event_terms_missing"
                current_actions = self.actions_by_date.get((sid,on), [])
                row["corporate_action_pending"] = bool(current_actions) or current_event_problem
                row["share_unit_changed"] = any(Decimal(a["bonus_ratio"]) or Decimal(a["retained_ratio"]) != 1 for a in current_actions)
                corporate_refs = sorted({ref for address in event_addresses for ref in self.action_coverage_sources[address]})
                if corporate_refs:
                    from lqw.v04_corporate_evidence import MARKET_CHECK, issue_identity, issue_affects_market
                    row["corporate_action_check"] = {"schema_version": MARKET_CHECK, "date": on,
                        "effect_revisions": sorted({a["revision_id"] for a in current_actions}),
                        "unresolved": current_event_problem, "source_refs": corporate_refs, "coverage_complete": event_covered,
                        "unresolved_issue_ids": sorted({issue_identity(issue) for issue in self.action_issues.get(sid, []) if issue_affects_market(issue, on)})}
                    refs["corporate_action_check"] = corporate_refs
                row["field_source_refs"] = refs
                if issues:
                    gap_stream.write(canonical({"date":on,"security_id":sid,"code":code,"issues":issues}) + "\n")
                    self.issues.update((field, reason) for field, reason in issues.items())
                self.rows_count += 1
                yield row
            if progress and (i % 20 == 0 or i + 1 == len(self.calendar)):
                progress({"phase":"convert", "date":on, "completed_days":i + 1,
                          "calendar_days":len(self.calendar), "row_count":self.rows_count})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-index", action="append", required=True)
    parser.add_argument("--address-map", required=True)
    parser.add_argument("--qualification")
    parser.add_argument("--alias-review", help="Independent issuer-verified stock-code reuse review bound to this qualification")
    parser.add_argument("--suspension-review", action="append", help="Official exact suspension intervals; repeat for non-overlapping reviewed batches")
    parser.add_argument("--session-review", help="Exact-day exchange tables resolving only reviewed untimed S/R observations")
    parser.add_argument("--distribution-price-review", action="append", help="Portable issuer-reviewed ex-price formula bundle")
    parser.add_argument("--distribution-scope-review", action="append", help="Portable issuer-reviewed wrong-security distribution bundle; repeat for independent events")
    parser.add_argument("--benchmark-review", help="Exact identity and response hashes for the four required benchmark series")
    rule_options = parser.add_mutually_exclusive_group()
    rule_options.add_argument("--rules", help="Frozen reviewed catalog JSON, not the legacy rule list")
    rule_options.add_argument("--reviewed-rules", action="store_true", help="Load and freeze the retained independently reviewed official-rule catalog")
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--warmup-start",help="Earlier retained observation start; research decisions still begin at --start")
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--name", default="2012—2026 全范围原件历史探索")
    parser.add_argument("--preflight-only",action="store_true",help="Read and validate existing originals, write only a small metadata-size report; no dataset or original copies")
    parser.add_argument("--max-file-bytes",type=int,help="Explicit approved per-dataset byte budget, enforced by SQLite page limit")
    args = parser.parse_args(argv)
    start, end = day(args.start), day(args.end)
    if start > end:
        parser.error("start must not exceed end")
    input_start = day(args.warmup_start) if args.warmup_start else start
    if input_start > start:
        parser.error("warmup-start must not follow research start")
    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    code_paths = [Path(__file__), *[ROOT / "lqw" / name for name in
        ("corporate_scope.py","corporate_price_review.py","v04_inputs.py","v04_partitioned.py","v04_corporate_partitions.py","v04_immutable.py","v04_corporate.py","v04_corporate_evidence.py","v04_ingestion.py","v04_price_limits.py","v04_historical_rules.py","v04_scope.py","v04_service.py")]]
    if args.benchmark_review:
        code_paths.append(ROOT / "scripts/v04_readiness_benchmarks.py")
    if args.session_review:
        code_paths.extend(ROOT / "scripts" / name for name in
            ("v04_readiness_session_reviews.py", "v04_readiness_sse_sessions.py", "v04_readiness_szse_sessions.py",
             "v04_readiness_szse_disclosures.py"))
    code_snapshot = {path.name:{"bytes":path.read_bytes(),"path":str(path)} for path in code_paths}
    for value in code_snapshot.values():
        value["sha256"] = hashlib.sha256(value["bytes"]).hexdigest()
    support_inputs = {role:{"path":value,"bytes":Path(value).read_bytes()}
        for role,value in (("security_address_map",args.address_map),("qualification",args.qualification),
            ("rule_catalog",args.rules),("benchmark_review",args.benchmark_review)) if value}
    for value in support_inputs.values():
        value["sha256"] = hashlib.sha256(value["bytes"]).hexdigest()
    corporate_scope_reviews, corporate_scope_originals = [], []
    for index, path in enumerate(args.distribution_scope_review or []):
        compiled, original = load_scope_review(path)
        corporate_scope_reviews.append(compiled); corporate_scope_originals.append(original)
        raw = Path(path).read_bytes()
        support_inputs["corporate_scope_review_"+str(index)] = {"path":path,"bytes":raw,"sha256":hashlib.sha256(raw).hexdigest()}
    corporate_price_reviews, corporate_price_originals = [], []
    for index, path in enumerate(args.distribution_price_review or []):
        compiled, original = load_price_reviews(path)
        corporate_price_reviews.extend(compiled); corporate_price_originals.append(original)
        raw = Path(path).read_bytes()
        support_inputs["corporate_price_review_"+str(index)] = {"path":path,"bytes":raw,"sha256":hashlib.sha256(raw).hexdigest()}
    originals = Originals(args.source_index, start=input_start, end=end)
    addresses = json.loads(support_inputs["security_address_map"]["bytes"])
    qualification = json.loads(support_inputs["qualification"]["bytes"]) if args.qualification else None
    alias_reuse, alias_review = {}, None
    if args.alias_review:
        if not args.qualification:
            raise ResearchBlocked("readiness_alias_review", "换码复用需要独立历史资格审查。")
        alias_reuse, alias_review, alias_support = reviewed_aliases(args.alias_review, support_inputs["qualification"]["sha256"])
        support_inputs.update(alias_support)
    suspension_intervals, suspension_reviews = {}, []
    if args.suspension_review:
        if not args.qualification:
            raise ResearchBlocked("readiness_suspension_review", "官方暂停复核需要独立历史资格。")
        suspension_intervals, suspension_reviews, suspension_support = reviewed_suspensions(args.suspension_review, support_inputs["qualification"]["sha256"])
        support_inputs.update(suspension_support)
    if args.reviewed_rules:
        rules = load_reviewed_catalog(ROOT, checked_at=originals.validated_at)
        frozen = canonical(rules).encode("utf-8")
        support_inputs["rule_catalog"] = {"path":"retained_official_rule_catalog","bytes":frozen,"sha256":hashlib.sha256(frozen).hexdigest()}
    elif args.rules:
        value = json.loads(support_inputs["rule_catalog"]["bytes"])
        rules = frozen_rule_catalog(value)
    else:
        rules = None
    calendar, calendar_refs = originals.calendar(input_start, end)
    benchmarks = {}
    if args.benchmark_review:
        from scripts.v04_readiness_benchmarks import load_reviewed_benchmarks
        required_dates = [on for on in calendar if start <= on <= end]
        preceding = [on for on in calendar if on < start]
        if not required_dates or not preceding:
            raise ResearchBlocked("readiness_benchmark_dates", "基准比较须保留完整研究观察日和明确的前一交易日基点。")
        required_dates.insert(0, preceding[-1])
        benchmarks = load_reviewed_benchmarks(originals, json.loads(support_inputs["benchmark_review"]["bytes"]),
            required_dates=required_dates)
    rule_calendar, rule_calendar_refs = originals.calendar(min(input_start,"2012-01-01"),end) if rules else (calendar,calendar_refs)
    securities = security_metadata(addresses, qualification)
    session_facts, session_sources = {}, None
    if args.session_review:
        if not args.qualification:
            raise ResearchBlocked("readiness_session_review", "每日时段复核需要独立历史资格。")
        from scripts.v04_readiness_session_reviews import load_session_review
        session_facts, session_sources, session_support = load_session_review(args.session_review,
            support_inputs["qualification"]["sha256"], originals, securities)
        support_inputs.update(session_support)
    converter = Converter(originals, securities, calendar, rules=rules,rule_calendar=rule_calendar,
        alias_reuse=alias_reuse,suspension_intervals=suspension_intervals,session_facts=session_facts,
        corporate_scope_reviews=corporate_scope_reviews,corporate_price_reviews=corporate_price_reviews)
    # Snapshot the exact input index before newer supplemental requests arrive.
    if not args.preflight_only:
        for i, index in enumerate(originals.indexes):
            (output / f"source-index-{i}.json").write_bytes(index["bytes"])
    store = Store(args.workspace)
    source_identity = "v04-independent-evidence-" + digest({"collection_contract":"provider-and-official-originals-2",
        "indexes":[x["sha256"] for x in originals.indexes], "range":[input_start,end],"research_range":[start,end],
        "support_inputs":{key:value["sha256"] for key,value in support_inputs.items()},
        "converter_sha256":code_snapshot[Path(__file__).name]["sha256"]})
    folder = store.root / "v04-originals" / source_identity
    if not args.preflight_only:
        folder.mkdir(parents=True, exist_ok=True)
    support_manifest = []
    for i, index in enumerate(originals.indexes):
        target = folder / (index["sha256"] + ".source-index.json")
        if target.exists() and sha(target) != index["sha256"]:
            raise ResearchBlocked("readiness_original_hash", "已有来源索引快照摘要冲突。")
        if not args.preflight_only and not target.exists():
            target.write_bytes(index["bytes"])
        support_manifest.append({"role":"source_index", "path":target.relative_to(store.root).as_posix(), "sha256":index["sha256"]})
    for role, value in support_inputs.items():
        if value:
            identity = value["sha256"]
            target = folder / (identity + "." + role + value.get("suffix", ".json"))
            if target.exists() and sha(target) != identity:
                raise ResearchBlocked("readiness_original_hash", "已有转换依据摘要冲突。")
            if not args.preflight_only and not target.exists():
                target.write_bytes(value["bytes"])
            support_manifest.append({"role":role,"path":target.relative_to(store.root).as_posix(),"sha256":identity})
    for name,value in code_snapshot.items():
        target = folder / (value["sha256"] + "." + name)
        if not args.preflight_only and not target.exists():
            target.write_bytes(value["bytes"])
        support_manifest.append({"role":"conversion_source_snapshot","path":target.relative_to(store.root).as_posix(),"sha256":value["sha256"]})
    manifest = archive_support_sources(qualification,folder,store,originals.validated_at,materialize=not args.preflight_only)
    if rules:
        manifest.extend(archive_support_sources(rules,folder,store,originals.validated_at,
                        role="historical_rule_original",materialize=not args.preflight_only))
    if alias_review:
        manifest.extend(archive_support_sources({"sources":alias_review["official_identity_sources"]},folder,store,originals.validated_at,
                        role="stock_code_identity_original",materialize=not args.preflight_only))
    for review in suspension_reviews:
        manifest.extend(archive_support_sources(review,folder,store,originals.validated_at,
                        role="official_suspension_original",materialize=not args.preflight_only))
    if session_sources:
        manifest.extend(archive_support_sources(session_sources,folder,store,originals.validated_at,
                        role="official_daily_session_original",materialize=not args.preflight_only))
    for original in corporate_scope_originals:
        manifest.extend(archive_support_sources(original,folder,store,originals.validated_at,
            role="corporate_security_scope_original",materialize=not args.preflight_only))
    for original in corporate_price_originals:
        manifest.extend(archive_support_sources(original,folder,store,originals.validated_at,
            role="corporate_price_formula_original",materialize=not args.preflight_only))
    # Several reviewed clauses can cite the same exact original. The source
    # manifest uses content identity once, retaining its human-readable aliases.
    unique = {}
    for source in manifest:
        if source["id"] in unique:
            prior = unique[source["id"]]
            prior.setdefault("aliases",[prior.get("original_alias")]).append(source.get("original_alias"))
            if source.get("receipt_path") and source.get("receipt_sha256") != prior.get("receipt_sha256"):
                receipts = prior.setdefault("retained_request_receipts", [])
                for item in (prior, source):
                    receipt = {key:item[key] for key in ("receipt_path", "receipt_sha256", "url", "acquired_at") if key in item}
                    if receipt not in receipts:
                        receipts.append(receipt)
        else:
            unique[source["id"]] = source
    manifest = list(unique.values())
    # All complete index responses are archived. A used flag is reported after
    # conversion; retaining extras never grants them a historical timestamp.
    for source in originals.sources:
        portable = {}
        for kind, suffix in (("body", ".bin"), ("receipt", ".json")):
            origin = Path(source[kind + "_path"])
            expected = source[kind + "_sha256"]
            target = folder / (expected + suffix)
            if sha(origin) != expected:
                raise ResearchBlocked("readiness_original_hash", "封存前原件摘要不一致。")
            if target.exists():
                if sha(target) != expected:
                    raise ResearchBlocked("readiness_original_hash", "已有封存原件摘要不一致。")
            elif not args.preflight_only:
                try:
                    os.link(origin, target)
                except OSError:
                    shutil.copyfile(origin, target)
            portable[kind + "_path"] = target.relative_to(store.root).as_posix()
            portable[kind + "_sha256"] = expected
        originals.mark_validated(source)
        portable.update(source_proof(source),api=source["api"], params=source["params"], receipt_id=source["id"],
                        original_request_priority=source["priority"], row_count=source["row_count"])
        manifest.append(portable)
    if not args.preflight_only:
        store.add_document("v04_independent_evidence", {"purpose":"preserved_provider_response_collection",
            "source_index_sha256":[x["sha256"] for x in originals.indexes], "source_count":len(manifest),
            "historical_signal_eligibility":False}, source_identity)
        store.register_files(source_identity, folder)
    metadata = {"name":args.name, "source_family":"readiness-preserved-originals-2012-2026", "evidence_kind":"latest_series",
        "calendar":calendar, "calendar_coverage":{"start_date":input_start,"end_date":end,"source_refs":calendar_refs},
        "research_calendar_coverage":{"start_date":start,"end_date":end},
        "securities":securities,"corporate_actions":converter.actions,
        "corporate_action_issues":[issue for values in converter.action_issues.values() for issue in values],
        "corporate_no_distribution_observation_count":len(converter.no_distributions),
        "source_manifest":manifest,"source_evidence_id":source_identity,
        "conversion_support_manifest":support_manifest,
        "field_source_refs_contract":"v04-latest-field-origins-1: exact response references, not historical availability",
        "warnings":["当前取得的历史序列只能用于最新序列探索；不能伪装同期保存或正式前瞻输入。",
            "资格、公告、规则或字段缺失均保留未知并逐证券逐日期列出；未用有行情的证券缩小应纳范围。",
            "历史实施公告仅有日期时，从其下一自然日起建模可用；没有虚构首次发布时间。"]}
    membership_proof = full_membership_evidence(qualification, securities, manifest,
        support_inputs.get("qualification", {}).get("sha256"))
    if membership_proof:
        metadata["full_shsz_membership_evidence"] = membership_proof
    if rules:
        metadata["historical_rule_catalog"] = {key:value for key,value in rules.items() if key != "sources"}
        metadata["historical_rule_catalog"]["original_hashes"] = {key:value["sha256"] for key,value in rules["sources"].items()}
        metadata["rule_calendar_coverage"] = {"start_date":rule_calendar[0],"end_date":rule_calendar[-1],"source_refs":rule_calendar_refs}
    if alias_review:
        metadata["provider_alias_reuse"] = {"review_sha256":support_inputs["alias_review"]["sha256"], "securities":alias_reuse,
            "scope":"same dated stock observations only; no financial-business, restructuring entitlement or factor-boundary certification",
            "response_codes_preserved_in_originals":True,"historical_exchange_addresses_preserved_in_qualification":True}
    if suspension_reviews:
        metadata["official_suspension_intervals"] = suspension_intervals
    if session_facts:
        metadata["official_daily_session_facts"] = list(session_facts.values())
    if benchmarks:
        metadata["benchmarks"] = benchmarks
    if corporate_scope_reviews:
        metadata["corporate_scope_reviews"] = corporate_scope_reviews
        metadata["corporate_scope_exclusions"] = converter.corporate_scope_exclusions
    if corporate_price_reviews:
        metadata["corporate_price_reviews"] = corporate_price_reviews
    metadata = normalize_dataset_metadata(metadata)
    from lqw.v04_partitioned import MAX_METADATA_BYTES
    from lqw.v04_corporate_partitions import COLLECTIONS
    metadata_sizes = {key:sum(len(block) for block in dataset_json_chunks(value)) for key,value in metadata.items()}
    metadata_bytes = sum(len(block) for block in dataset_json_chunks(metadata))
    header_bytes = sum(len(block) for block in dataset_json_chunks({k:v for k,v in metadata.items() if k not in COLLECTIONS}))
    preflight = {"metadata_bytes":metadata_bytes,"metadata_limit_bytes":MAX_METADATA_BYTES,
                 "storage_metadata_header_bytes":header_bytes,"company_collections_partitioned":True,
                 "metadata_section_bytes":metadata_sizes,"corporate_action_count":len(converter.actions),
                 "corporate_issue_count":sum(len(values) for values in converter.action_issues.values()),
                 "source_count":len(manifest),"security_count":len(securities),
                 "range":[start,end],"preflight_only":args.preflight_only,
                 "history_range":[input_start,end],"research_range":[start,end],
                 "warmup_calendar_days":sum(on<start for on in calendar),
                 "source_index_sha256":[value["sha256"] for value in originals.indexes],
                 "support_input_sha256":{key:value["sha256"] for key,value in support_inputs.items()},
                 "code_sha256":{key:value["sha256"] for key,value in code_snapshot.items()},
                 "status":"within_limit" if header_bytes<=MAX_METADATA_BYTES else "blocked"}
    (output / "metadata-preflight.json").write_text(canonical(preflight))
    print(json.dumps({"phase":"metadata_preflight",**preflight},ensure_ascii=False),flush=True)
    if header_bytes > MAX_METADATA_BYTES:
        raise ResearchBlocked("readiness_metadata_capacity", "完整范围、来源与公司事件元数据超过64MiB；须改进存储结构，不能删事件或裁分母。")
    if args.preflight_only:
        return preflight
    from lqw.v04_service import save_partitioned_dataset
    with gzip.open(output / "exact-gaps.jsonl.gz", "wt", encoding="utf-8", compresslevel=3) as gaps:
        budget_options = {"max_file_bytes":args.max_file_bytes} if args.max_file_bytes is not None else {}
        record = save_partitioned_dataset(store, metadata, converter.rows(gaps,
                    progress=lambda x:print(json.dumps(x,ensure_ascii=False),flush=True)),**budget_options)
    gap_folder = store.root / "v04-evidence" / record["id"]
    gap_folder.mkdir(parents=True,exist_ok=True)
    gap_target = gap_folder / "exact-gaps.jsonl.gz"
    if not gap_target.exists():
        os.link(output / "exact-gaps.jsonl.gz",gap_target)
    elif sha(gap_target) != sha(output / "exact-gaps.jsonl.gz"):
        raise ResearchBlocked("readiness_gap_collision", "同一资料的缺口证据已存在且不同。")
    store.register_files(record["id"],gap_folder)
    from lqw.migration import seal_v04_files
    sealed = seal_v04_files(store, source_identity) + seal_v04_files(store,record["id"])
    summary = {"dataset":record,"source_evidence_id":source_identity,"source_manifest_ids":[x["id"] for x in sealed],
        "source_count":len(manifest), "used_source_count":len(originals.used), "row_count":converter.rows_count,
        "security_count":len(securities), "calendar_days":len(calendar), "corporate_action_count":len(converter.actions),
        "metadata_preflight":preflight,
        "issue_counts":[{"field":field,"reason":reason,"count":count} for (field,reason),count in sorted(converter.issues.items())],
        "elapsed_seconds":time.monotonic()-started,"script_sha256":code_snapshot[Path(__file__).name]["sha256"],
        "source_files_changed_during_run":[name for name,value in code_snapshot.items() if sha(value["path"])!=value["sha256"]],
        "peak_resident_set_size_bytes":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform=="darwin" else 1024)}
    (output / "summary.json").write_text(canonical(summary))
    print(json.dumps({"phase":"completed","dataset_id":record["id"],"rows":converter.rows_count,
                      "elapsed_seconds":summary["elapsed_seconds"]},ensure_ascii=False),flush=True)
    return summary


if __name__ == "__main__":
    main()
