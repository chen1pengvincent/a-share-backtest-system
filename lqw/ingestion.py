"""Resumable vendor-raw collection; deliberately never a verified backtest input.

The durable request journal is independent of the workspace catalogue. Published
versions contain every response attempt and remain immutable across resumptions.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from . import _filelock as fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
import time
import uuid

from .data import API_FIELDS, canonical, _decode
from .research_scope import collection_scope, ScopeError

SCHEMA_VERSION = "lqw-collection-v1"
REQUEST_LIMIT = 10000
PLANNER_VERSION = "dated-vendor-coverage-v2"
SCOPED_PLANNER_VERSION = "frozen-case-coverage-v1"
MODERN_PLANNERS = {PLANNER_VERSION, SCOPED_PLANNER_VERSION}
MAX_MANIFEST = 64 * 1024**2
MAX_ROW_GROUP = 32 * 1024**2
DATASETS = ("daily", "adj_factor", "stk_limit", "suspend_d", "index_daily")
EVIDENCE_DATASETS = ("namechange", "dividend", "stock_st", "bse_mapping")
SUPPORTED_DATASETS = (*DATASETS, *EVIDENCE_DATASETS)
API_ROW_LIMITS = {"dividend": 2000, "stock_st": 1000, "bse_mapping": 1000}
V2_ROW_LIMITS = {**API_ROW_LIMITS, "daily": 6000, "adj_factor": 6000, "stk_limit": 5800}
TRANSIENT = {"rate_limited", "service_unavailable", "network_timeout", "network_error"}
STATUSES = TRANSIENT | {"accepted", "accepted_empty", "credential_invalid", "permission_denied",
                       "business_unknown", "redirect_forbidden", "http_error", "tls_error",
                       "response_unrecognized", "client_error"}
BASE_ISSUES = ["RAW_DATA_NOT_ACCOUNTING_VALIDATED", "HISTORICAL_UNIVERSE_NOT_CERTIFIED",
               "COMPANY_ACTIONS_NOT_RECONCILED", "POINT_IN_TIME_RULES_NOT_CERTIFIED",
               "BSE_CODE_EFFECTIVE_DATES_NOT_CERTIFIED", "MISSING_BAR_NOT_SUSPENSION"]


class IngestionError(ValueError):
    """Fixed public diagnostic codes, never vendor messages or credential text."""


def _hash(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def _file_hash(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024**2), b""):
            h.update(block)
    return h.hexdigest()


def _sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _utcnow():
    return datetime.now(timezone.utc).isoformat()


def _day(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise IngestionError("COLLECT_INVALID_DATE")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise IngestionError("COLLECT_INVALID_DATE") from None


def _vendor_code(value, suffix=r"(?:SH|SZ|BJ)"):
    # Historical supplier identities can carry a prefix, e.g. T600018.SH.
    # The code is opaque here; board/identity belongs to dated evidence.
    return isinstance(value, str) and re.fullmatch(r"[A-Z0-9]{1,12}\." + suffix, value) is not None


def _vendor_day(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{8}", value):
        raise IngestionError("COLLECT_INVALID_VENDOR_DATE")
    return _day(value[:4] + "-" + value[4:6] + "-" + value[6:])


def _config(config):
    if type(config) is not dict or set(config) - {"start_date", "end_date", "benchmark_codes", "datasets", "research_scope"}:
        raise IngestionError("COLLECT_CONFIG_FIELDS")
    start, end = _day(config.get("start_date")), _day(config.get("end_date"))
    if start > end or (end - start).days > 366 * 40:
        raise IngestionError("COLLECT_DATE_RANGE")
    datasets = config.get("datasets", list(DATASETS))
    benchmarks = config.get("benchmark_codes", ["000300.SH"])
    if not isinstance(datasets, list) or not datasets or any(x not in SUPPORTED_DATASETS for x in datasets) or len(set(datasets)) != len(datasets):
        raise IngestionError("COLLECT_DATASETS")
    if not isinstance(benchmarks, list) or not 1 <= len(benchmarks) <= 100 or any(
        not isinstance(x, str) or not re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", x) for x in benchmarks
    ) or len(set(benchmarks)) != len(benchmarks):
        raise IngestionError("COLLECT_BENCHMARKS")
    result = {"start_date": start.isoformat(), "end_date": end.isoformat(),
              "datasets": sorted(datasets), "benchmark_codes": sorted(benchmarks)}
    if "research_scope" in config:
        if config["research_scope"] is None:
            raise IngestionError("COLLECT_SCOPE_REQUIRED")
        try:
            result["research_scope"] = collection_scope({**result, "research_scope": config["research_scope"]})
        except ScopeError as exc:
            raise IngestionError(str(exc)) from None
        if "bse_mapping" in datasets:
            raise IngestionError("COLLECT_SCOPE_DATASET")
    return result


def _chunks(start, end, span):
    while start <= end:
        last = min(end, start + timedelta(days=span - 1))
        yield start.strftime("%Y%m%d"), last.strftime("%Y%m%d")
        start = last + timedelta(days=1)


def _meta(db, key, value=None):
    if value is not None:
        db.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (key, canonical(value).decode()))
        return value
    row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else None


def _add(db, stage, api, params, parent=None):
    limits = _meta(db, "request_limits")
    limit = limits.get(api, 5000) if limits is not None else min(5000, API_ROW_LIMITS.get(api, 5000))
    request = {"api": api, "params": params, "limit": min(REQUEST_LIMIT, limit)}
    identity = _hash(request)
    db.execute("INSERT OR IGNORE INTO requests(id,stage,request,status,parent_id) VALUES(?,?,?,'pending',?)",
               (identity, stage, canonical(request).decode(), parent))
    return identity


def _load_receipt(directory, row):
    path = directory / "receipts" / (row["id"] + ".json")
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 10 * 1024**2 or _file_hash(path) != row["sha256"]:
        raise IngestionError("COLLECT_CHECKPOINT_RECEIPT_CORRUPT")
    value = _decode(path.read_bytes())
    if value.get("id") != row["id"] or _hash({k: v for k, v in value.items() if k != "id"}) != row["id"]:
        raise IngestionError("COLLECT_CHECKPOINT_RECEIPT_CORRUPT")
    if _hash(value.get("rows")) != value.get("rows_sha256"):
        raise IngestionError("COLLECT_CHECKPOINT_RECEIPT_CORRUPT")
    return value


def _effective_rows(db, directory, stage):
    sql = "SELECT r.* FROM receipts r JOIN requests q ON q.receipt_id=r.id WHERE q.stage=? AND q.status IN ('completed','seeded') ORDER BY q.id"
    for row in db.execute(sql, (stage,)):
        receipt = _load_receipt(directory, row)
        yield from receipt["rows"]


def _dated_codes(db, day):
    lifetimes = _meta(db, "code_lifetimes")
    if lifetimes is None:
        return _meta(db, "codes") or []
    result = []
    for row in lifetimes:
        dates = {}
        for field in ("list_date", "delist_date"):
            try:
                _vendor_day(row.get(field))
                dates[field] = row[field]
            except IngestionError:
                dates[field] = None
        if ((dates["delist_date"] and dates["delist_date"] <= day)
                or (dates["list_date"] and dates["list_date"] > day) or row.get("list_status") in {"G", "UN"}):
            continue
        result.append(row["ts_code"])
    return result


def _check_dated_coverage(db, directory, config):
    """Repair only demonstrated vendor-scope gaps, including hidden row caps.

    Full-history rows stay in a temporary index. A complete known-code set is
    still not certification of the historical universe or any accounting fact.
    """
    apis = set(config["datasets"]) & {"daily", "adj_factor", "stk_limit"}
    if not apis:
        return True
    db.execute("CREATE TEMP TABLE IF NOT EXISTS vendor_coverage(api TEXT,day TEXT,code TEXT,PRIMARY KEY(api,day,code)) WITHOUT ROWID")
    db.execute("DELETE FROM vendor_coverage")
    for receipt in db.execute("SELECT r.*,q.request FROM receipts r JOIN requests q ON q.receipt_id=r.id WHERE q.stage='market' AND q.status IN ('completed','seeded')"):
        api = json.loads(receipt["request"])["api"]
        if api not in apis | {"suspend_d"}:
            continue
        values = _load_receipt(directory, receipt)["rows"]
        db.executemany("INSERT OR IGNORE INTO vendor_coverage VALUES(?,?,?)",
            ((api, item["trade_date"], item["ts_code"]) for item in values
             if api != "suspend_d" or (item.get("suspend_type") == "S" and item.get("suspend_timing") in {None, ""})))
    days = _meta(db, "calendar")["trading_dates"]
    summaries, unresolved, generated = [], [], 0
    for day in days:
        expected = set(_dated_codes(db, day))
        suspended = {row[0] for row in db.execute("SELECT code FROM vendor_coverage WHERE api='suspend_d' AND day=?", (day,))}
        for api in sorted(apis):
            actual = {row[0] for row in db.execute("SELECT code FROM vendor_coverage WHERE api=? AND day=?", (api, day))}
            missing = expected - actual - (suspended if api == "daily" else set())
            summaries.append({"api": api, "date": day, "expected_vendor_codes": len(expected), "returned_codes": len(actual),
                              "full_day_suspensions": len(expected & suspended) if api == "daily" else 0,
                              "missing_codes": len(missing), "extra_codes_preserved": len(actual - expected)})
            for code in sorted(missing):
                params = {"trade_date": day, "ts_code": code}
                request_id = _add(db, "market", api, params)
                request = db.execute("SELECT status FROM requests WHERE id=?", (request_id,)).fetchone()
                if request["status"] in {"pending", "running"}:
                    generated += 1
                else:
                    db.execute("UPDATE requests SET status='blocked',error='DATED_VENDOR_CODE_MISSING' WHERE id=?", (request_id,))
                    if len(unresolved) < 12:
                        unresolved.append({"api": api, "date": day, "code": code})
    db.execute("DROP TABLE vendor_coverage")
    _meta(db, "vendor_coverage", {"scope": "dated_vendor_master_only_not_certified_historical_universe", "by_date": summaries,
                                   "unresolved_examples": unresolved, "generated_missing_requests": generated,
                                   "complete": not generated and not unresolved})
    if unresolved:
        _meta(db, "block_reason", "DATED_VENDOR_COVERAGE_INCOMPLETE")
        _meta(db, "stage", "blocked")
        return False
    return not generated


def _validate_rows(request, rows):
    api, params = request["api"], request["params"]
    if api in {"daily", "adj_factor", "stk_limit"} and params.get("trade_date") and not params.get("ts_code") and not rows:
        return "OPEN_DATE_GLOBAL_RESPONSE_EMPTY"
    keys = set(API_FIELDS[api].split(","))
    seen = set()
    for row in rows:
        if type(row) is not dict or set(row) != keys:
            return "RAW_RESPONSE_SCHEMA"
        if api == "trade_cal":
            key = (row.get("exchange"), row.get("cal_date"))
            if row.get("exchange") != params["exchange"] or type(row.get("is_open")) is not int or row["is_open"] not in (0, 1):
                return "CALENDAR_INVALID_ROW"
            value = row.get("cal_date")
        elif api == "stock_basic":
            key = row.get("ts_code")
            suffix = {"SSE": "SH", "SZSE": "SZ", "BSE": "BJ"}[params["exchange"]]
            if not _vendor_code(key, suffix) or row.get("exchange") != params["exchange"] or row.get("list_status") != params["list_status"]:
                return "STOCK_MASTER_INVALID_ROW"
            if params.get("ts_code") and key != params["ts_code"]:
                return "RAW_SECURITY_OUT_OF_SCOPE"
            value = None
        elif api == "bse_mapping":
            key = (row.get("o_code"), row.get("n_code"))
            if any(not isinstance(code, str) or not re.fullmatch(r"\d{6}\.BJ", code) for code in key):
                return "RAW_SECURITY_INVALID"
            value = None
        else:
            value = row.get("trade_date")
            code = row.get("ts_code")
            if not _vendor_code(code):
                return "RAW_SECURITY_INVALID"
            if params.get("ts_code") and code not in params["ts_code"].split(","):
                return "RAW_SECURITY_OUT_OF_SCOPE"
            if api == "suspend_d":
                key = (code, value, row.get("suspend_type"), row.get("suspend_timing"))
            elif api == "namechange":
                key = (code, row.get("start_date"), row.get("end_date"), row.get("ann_date"), row.get("name"))
            elif api == "dividend":
                key = tuple(row.get(field) for field in API_FIELDS[api].split(","))
            else:
                key = (code, value)
        if key in seen:
            return "RAW_DUPLICATE_KEY"
        seen.add(key)
        if value is not None:
            try:
                _vendor_day(value)
            except IngestionError:
                return "RAW_DATE_INVALID"
            lower = params.get("trade_date", params.get("start_date"))
            upper = params.get("trade_date", params.get("end_date"))
            if (lower and value < lower) or (upper and value > upper):
                return "RAW_DATE_OUT_OF_SCOPE"
    return None


def _validate_request_scope(request, config):
    """A portable journal may resume only the frozen, documented request shape."""
    api, params = request["api"], request["params"]
    keys = set(params)
    scope = config.get("research_scope")
    selected = set(scope["plan"]["selection"]["vendor_codes"]) if scope else None
    valid = False
    if api == "trade_cal":
        valid = keys == {"exchange", "start_date", "end_date"} and params["exchange"] in {"SSE", "SZSE"}
    elif api == "stock_basic":
        valid = keys == ({"exchange", "list_status", "ts_code"} if scope else {"exchange", "list_status"}) and params["exchange"] in {"SSE", "SZSE", "BSE"} and params["list_status"] in {"L", "D", "P", "G", "UN"}
        if valid and scope:
            valid = params["ts_code"] in selected and params["exchange"] == {"SH": "SSE", "SZ": "SZSE"}[params["ts_code"].split(".")[-1]]
    elif api in config["datasets"]:
        if api in {"namechange", "dividend"}:
            valid = keys == {"ts_code"}
        elif api == "bse_mapping":
            valid = not keys
        elif api == "stock_st":
            valid = keys in ({"trade_date"}, {"trade_date", "ts_code"})
        elif api == "index_daily":
            valid = keys == {"ts_code", "start_date", "end_date"} and params["ts_code"] in config["benchmark_codes"]
        elif api in {"daily", "suspend_d"}:
            valid = keys in (({"trade_date", "ts_code"}, {"ts_code", "start_date", "end_date"}) if scope else ({"trade_date"}, {"trade_date", "ts_code"}))
        else:
            valid = keys in ({"trade_date"}, {"trade_date", "ts_code"}, {"ts_code", "start_date", "end_date"})
    if not valid or any(not isinstance(value, str) for value in params.values()) or len(canonical(params)) > 4096:
        raise IngestionError("COLLECTION_REQUEST_SCOPE")
    if "ts_code" in params:
        codes = params["ts_code"].split(",")
        if any(not _vendor_code(code) for code in codes) or len(set(codes)) != len(codes) or (api not in {"daily", "suspend_d"} and len(codes) != 1):
            raise IngestionError("COLLECTION_REQUEST_SCOPE")
        if scope and api != "index_daily" and not set(codes) <= selected:
            raise IngestionError("COLLECTION_REQUEST_SCOPE")
    elif scope and api != "trade_cal":
        raise IngestionError("COLLECTION_REQUEST_SCOPE")
    for key in ("trade_date", "start_date", "end_date"):
        if key in params:
            day = _vendor_day(params[key]).isoformat()
            if not config["start_date"] <= day <= config["end_date"]:
                raise IngestionError("COLLECTION_REQUEST_SCOPE")
    if "start_date" in params and params["start_date"] > params["end_date"]:
        raise IngestionError("COLLECTION_REQUEST_SCOPE")


def _advance(db, directory, config):
    """Freeze each next stage only after its prerequisite rows pass validation."""
    stage = _meta(db, "stage")
    if stage in {"done", "blocked"}:
        return
    if db.execute("SELECT 1 FROM requests WHERE stage=? AND status IN ('pending','running') LIMIT 1", (stage,)).fetchone():
        return
    if stage in {"calendar", "master"} and db.execute("SELECT 1 FROM requests WHERE stage=? AND status='blocked' LIMIT 1", (stage,)).fetchone():
        _meta(db, "stage", "blocked")
        return
    if stage == "calendar":
        rows = list(_effective_rows(db, directory, "calendar"))
        calendars = {"SSE": {}, "SZSE": {}}
        issue = None
        for row in rows:
            exchange, day = row["exchange"], row["cal_date"]
            if day in calendars[exchange]:
                issue = "CALENDAR_DUPLICATE_DATE"
            calendars[exchange][day] = row["is_open"]
        expected = {a for a, _ in _chunks(_day(config["start_date"]), _day(config["end_date"]), 1)}
        if any(set(value) != expected for value in calendars.values()):
            issue = "CALENDAR_RANGE_INCOMPLETE"
        elif calendars["SSE"] != calendars["SZSE"]:
            issue = "CALENDAR_EXCHANGES_DISAGREE"
        if issue:
            _meta(db, "block_reason", issue)
            _meta(db, "stage", "blocked")
            return
        days = sorted(day for day, is_open in calendars["SSE"].items() if is_open)
        _meta(db, "calendar", {"status": "vendor_dates_structurally_validated", "exchanges": ["SSE", "SZSE"],
                               "trading_dates": days, "natural_days": len(expected),
                               "bse_basis": "vendor_documented_reference_to_sse_szse_not_independent_verification",
                               "source_url": "https://tushare.pro/document/2?doc_id=26"})
        scope = config.get("research_scope")
        if scope:
            for code in scope["plan"]["selection"]["vendor_codes"]:
                exchange = {"SH": "SSE", "SZ": "SZSE"}[code.split(".")[-1]]
                for status in ("L", "D", "P", "G", "UN"):
                    _add(db, "master", "stock_basic", {"exchange": exchange, "list_status": status, "ts_code": code})
        else:
            for exchange in ("SSE", "SZSE", "BSE"):
                for status in ("L", "D", "P", "G", "UN"):
                    _add(db, "master", "stock_basic", {"exchange": exchange, "list_status": status})
        _meta(db, "stage", "master")
    elif stage == "master":
        codes = {}
        issue = None
        for row in _effective_rows(db, directory, "master"):
            code = row["ts_code"]
            if code in codes:
                issue = "STOCK_MASTER_DUPLICATE_CODE"
            codes[code] = row
        if issue or not codes:
            _meta(db, "block_reason", issue or "STOCK_MASTER_EMPTY")
            _meta(db, "stage", "blocked")
            return
        _meta(db, "codes", sorted(codes))
        modern = _meta(db, "planner_version") in MODERN_PLANNERS
        if modern:
            _meta(db, "code_lifetimes", [{key: row.get(key) for key in ("ts_code", "list_date", "delist_date", "list_status")}
                                         for _, row in sorted(codes.items())])
        days = _meta(db, "calendar")["trading_dates"]
        scope = config.get("research_scope")
        if scope:
            # Preserve each frozen vendor key even if today's master omits it.
            # That absence blocks the collection; it never selects a replacement.
            selected = set(scope["plan"]["selection"]["vendor_codes"])
            if set(codes) != selected:
                _meta(db, "block_reason", "FROZEN_CASE_MASTER_INCOMPLETE")
                _meta(db, "stage", "blocked")
                return
            _meta(db, "planning", {"planner_version": SCOPED_PLANNER_VERSION,
                "scope": "frozen_historical_case_not_full_market", "plan_sha256": scope["plan_sha256"],
                "dated_requests": "one_frozen_vendor_code_per_366_natural_day_block", "max_attempts_per_block": 3})
            for api in config["datasets"]:
                api_codes = config["benchmark_codes"] if api == "index_daily" else sorted(selected)
                for code in api_codes:
                    if api in {"namechange", "dividend"}:
                        _add(db, "market", api, {"ts_code": code})
                    elif api == "stock_st":
                        for day in days:
                            _add(db, "market", api, {"ts_code": code, "trade_date": day})
                    else:
                        for first, last in _chunks(_day(config["start_date"]), _day(config["end_date"]), 366):
                            _add(db, "market", api, {"ts_code": code, "start_date": first, "end_date": last})
            _meta(db, "stage", "market")
            return
        short_range = modern or (_day(config["end_date"]) - _day(config["start_date"])).days < 31
        _meta(db, "planning", {"daily_and_suspension": "whole_market_by_verified_trading_date",
                               "planner_version": PLANNER_VERSION if modern else "legacy-v1",
                               "factor_and_limits": "whole_market_by_date_then_missing_dated_codes" if modern else "whole_market_by_date_then_single_code_on_cap" if short_range else "single_code_366_natural_day_blocks",
                               "single_day_cap_fallback_requests": len(codes),
                               "cap_fallback_scope": "known_vendor_stock_master_only_not_certified_historical_universe",
                               "max_attempts_per_block": 3})
        for day in days:
            for api in ("daily", "suspend_d", "adj_factor", "stk_limit") if short_range else ("daily", "suspend_d"):
                if api in config["datasets"]:
                    _add(db, "market", api, {"trade_date": day})
        # One security per dated request where the vendor does not document
        # comma-separated identifiers; 366 natural dates stay below the cap.
        for api in ("adj_factor", "stk_limit", "index_daily"):
            if api not in config["datasets"] or (short_range and api != "index_daily"):
                continue
            for code in config["benchmark_codes"] if api == "index_daily" else sorted(codes):
                for first, last in _chunks(_day(config["start_date"]), _day(config["end_date"]), min(366, REQUEST_LIMIT - 1)):
                    _add(db, "market", api, {"ts_code": code, "start_date": first, "end_date": last})
        for api in ("namechange", "dividend"):
            if api in config["datasets"]:
                # A status effective before the requested range may still be
                # active on its first date; fetch the complete per-code history.
                for code in sorted(codes):
                    _add(db, "market", api, {"ts_code": code})
        if "bse_mapping" in config["datasets"]:
            _add(db, "market", "bse_mapping", {})
        if "stock_st" in config["datasets"]:
            for day in days:
                _add(db, "market", "stock_st", {"trade_date": day})
        _meta(db, "stage", "market")
    elif stage == "market":
        if _meta(db, "planner_version") in MODERN_PLANNERS and not db.execute("SELECT 1 FROM requests WHERE stage='market' AND status='blocked' LIMIT 1").fetchone():
            if not _check_dated_coverage(db, directory, config):
                return
        _meta(db, "stage", "done")


def _split(db, row, returned_rows):
    req = json.loads(row["request"])
    api, params = req["api"], req["params"]
    children = []
    modern = _meta(db, "planner_version") in MODERN_PLANNERS
    seeded = modern and api in {"daily", "adj_factor", "stk_limit"} and params.get("trade_date") and not params.get("ts_code")
    if seeded:
        available = {item["ts_code"] for item in returned_rows}
        missing = sorted(set(_dated_codes(db, params["trade_date"])) - available)
        size = 200 if api == "daily" else 1
        children = [{**params, "ts_code": ",".join(missing[i:i + size])} for i in range(0, len(missing), size)]
        for child in children:
            _add(db, row["stage"], api, child, row["id"])
        return "seeded"
    if "start_date" in params and params["start_date"] < params["end_date"]:
        first, last = _vendor_day(params["start_date"]), _vendor_day(params["end_date"])
        middle = first + (last - first) // 2
        children = [{**params, "end_date": middle.strftime("%Y%m%d")},
                    {**params, "start_date": (middle + timedelta(days=1)).strftime("%Y%m%d")}]
    elif api in {"daily", "suspend_d"}:
        codes = params.get("ts_code", "").split(",") if params.get("ts_code") else _dated_codes(db, params["trade_date"])
        if codes and len(codes) > 1:
            # Every request stays under the transport's 4096-byte parameter bound.
            size = min(200, max(1, len(codes) // 2))
            children = [{**params, "ts_code": ",".join(codes[i:i + size])} for i in range(0, len(codes), size)]
        elif codes and not params.get("ts_code"):
            children = [{**params, "ts_code": codes[0]}]
    elif api in {"adj_factor", "stk_limit", "stock_st"} and params.get("trade_date") and not params.get("ts_code"):
        children = [{**params, "ts_code": code} for code in _dated_codes(db, params["trade_date"])]
    if not children:
        return False
    for params in children:
        _add(db, row["stage"], api, params, row["id"])
    return "split"


@contextmanager
def _checkpoint(root, job_id, config):
    staging = root / ".ingestion-staging"
    if staging.is_symlink():
        raise IngestionError("COLLECT_UNSAFE_STAGING")
    staging.mkdir(exist_ok=True, mode=0o700)
    directory = staging / job_id
    exists = directory.exists()
    if directory.is_symlink() or (not exists and config is None):
        raise IngestionError("COLLECT_JOB_NOT_FOUND")
    directory.mkdir(exist_ok=True, mode=0o700)
    lock_path = directory / ".lock"
    if lock_path.is_symlink():
        raise IngestionError("COLLECT_UNSAFE_STAGING")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    db = None
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise IngestionError("COLLECT_JOB_BUSY") from None
        path = directory / "checkpoint.sqlite3"
        if path.is_symlink() or (directory / "receipts").is_symlink():
            raise IngestionError("COLLECT_UNSAFE_STAGING")
        (directory / "receipts").mkdir(exist_ok=True, mode=0o700)
        db = sqlite3.connect(path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS requests(id TEXT PRIMARY KEY,stage TEXT NOT NULL,request TEXT NOT NULL,
              status TEXT NOT NULL,parent_id TEXT,attempts INTEGER NOT NULL DEFAULT 0,receipt_id TEXT,error TEXT);
            CREATE TABLE IF NOT EXISTS receipts(id TEXT PRIMARY KEY,request_id TEXT NOT NULL,sha256 TEXT NOT NULL);
        """)
        frozen = _meta(db, "config")
        if frozen is None:
            if config is None:
                raise IngestionError("COLLECT_JOB_NOT_FOUND")
            with db:
                _meta(db, "schema", SCHEMA_VERSION)
                _meta(db, "config", config)
                _meta(db, "job_id", job_id)
                _meta(db, "created_at", _utcnow())
                _meta(db, "planner_version", SCOPED_PLANNER_VERSION if config.get("research_scope") else PLANNER_VERSION)
                _meta(db, "request_limits", {api: min(REQUEST_LIMIT, V2_ROW_LIMITS.get(api, 5000)) for api in API_FIELDS})
                _meta(db, "stage", "calendar")
                for exchange in ("SSE", "SZSE"):
                    for first, last in _chunks(_day(config["start_date"]), _day(config["end_date"]), 366):
                        _add(db, "calendar", "trade_cal", {"exchange": exchange, "start_date": first, "end_date": last})
        elif _meta(db, "schema") != SCHEMA_VERSION or _meta(db, "job_id") != job_id or (config is not None and frozen != config):
            raise IngestionError("COLLECT_FROZEN_PLAN_MISMATCH")
        # Verify old immutable receipts before allowing any new external request.
        for row in db.execute("SELECT * FROM receipts"):
            _load_receipt(directory, row)
        with db:
            db.execute("UPDATE requests SET status='pending',error='INTERRUPTED_ATTEMPT' WHERE status='running'")
        yield db, directory, _meta(db, "config")
    finally:
        if db is not None:
            db.close()
        os.close(fd)


def _record(db, directory, row, result, *, captured_at=None):
    req = json.loads(row["request"])
    status = result.get("status") if result.get("status") in STATUSES else "response_unrecognized"
    accepted = result.get("accepted") is True and status in {"accepted", "accepted_empty"}
    rows = result.get("rows", []) if accepted else []
    if not isinstance(rows, list) or len(rows) > req["limit"]:
        rows, accepted, status = [], False, "response_unrecognized"
    if captured_at is not None:
        try:
            if datetime.fromisoformat(captured_at).utcoffset() is None:
                raise ValueError()
        except (ValueError, TypeError):
            raise IngestionError("COLLECT_RECORDED_TIMESTAMP") from None
    receipt = {"request_id": row["id"], "captured_at": captured_at or _utcnow(), "status": status,
               "accepted": accepted, "row_count": len(rows), "rows_sha256": _hash(rows), "rows": rows,
               "response_sha256": result.get("response_sha256") if re.fullmatch(r"[a-f0-9]{64}", str(result.get("response_sha256"))) else None}
    receipt["id"] = _hash(receipt)
    raw = canonical(receipt)
    path = directory / "receipts" / (receipt["id"] + ".json")
    with path.open("xb") as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    _sync_directory(path.parent)
    issue = _validate_rows(req, rows) if accepted else status.upper()
    if accepted and issue is None and len(rows) >= req["limit"]:
        success = _split(db, row, rows)
        state, issue = (success, "ROW_LIMIT_RETAINED_SEED" if success == "seeded" else "ROW_LIMIT_SPLIT") if success else ("blocked", "ROW_LIMIT_UNSPLITTABLE")
    elif accepted and issue is None:
        state = "completed"
    elif not accepted and status in TRANSIENT and row["attempts"] < 3:
        state = "pending"
    else:
        state = "blocked"
    db.execute("INSERT INTO receipts VALUES(?,?,?)", (receipt["id"], row["id"], hashlib.sha256(raw).hexdigest()))
    db.execute("UPDATE requests SET status=?,receipt_id=?,error=? WHERE id=?", (state, receipt["id"], issue, row["id"]))
    return status


def _scope_job(store, config, job_id):
    """One journal per frozen plan: a new button press cannot reset its budget."""
    scope = config.get("research_scope") if config else None
    if scope is None:
        return job_id
    existing = {doc["job_id"] for doc in store.iter_documents("data_collection")
                if doc.get("config", {}).get("research_scope", {}).get("plan_sha256") == scope["plan_sha256"]}
    if len(existing) > 1:
        raise IngestionError("COLLECT_SCOPE_MULTIPLE_JOURNALS")
    expected = next(iter(existing)) if existing else "collect-" + scope["plan_sha256"][:32]
    if job_id is not None and job_id != expected:
        raise IngestionError("COLLECT_SCOPE_JOB_MISMATCH")
    return expected


def collect_raw(store, config=None, *, client, job_id=None, cancel=None, max_requests=100, retry_failed=False):
    """Run at most max_requests network attempts; pass the same job_id to resume.

    client must be TushareClient(max_attempts=1), so its retry policy cannot spend
    more than the caller's explicit HTTP request budget. No credential is read here.
    """
    if type(max_requests) is not int or not 1 <= max_requests <= 10000 or type(retry_failed) is not bool:
        raise IngestionError("COLLECT_INVALID_BUDGET")
    if getattr(client, "_attempts", None) != 1:
        raise IngestionError("COLLECT_SINGLE_ATTEMPT_CLIENT_REQUIRED")
    if config is not None:
        config = _config(config)
    job_id = _scope_job(store, config, job_id)
    if job_id is None:
        if config is None:
            raise IngestionError("COLLECT_CONFIG_REQUIRED")
        job_id = "collect-" + uuid.uuid4().hex
    if not isinstance(job_id, str) or not re.fullmatch(r"collect-[a-f0-9]{32}", job_id):
        raise IngestionError("COLLECT_JOB_ID")
    if not (store.root / ".ingestion-staging" / job_id).exists():
        # The transfer package contains the published raw evidence, not a live
        # SQLite journal. Recover locally before any new network operation.
        for document in store.iter_documents("data_collection"):
            if document.get("job_id") == job_id:
                restore_checkpoint_from_collection(store, document["id"])
                break
    cancelled, used = False, 0
    with _checkpoint(store.root, job_id, config) as (db, directory, config):
        _scope_job(store, config, job_id)
        scope = config.get("research_scope")
        resources = scope["plan"]["resources"] if scope else None
        daily_family = bool(scope and scope["plan"]["selection"]["security_ids"] == ["CN_A_SZ_SDB_1991"])
        if resources and store.meta("migration_origin") is not None:
            raise IngestionError("COLLECT_SCOPE_IMPORTED_READ_ONLY")
        if resources and retry_failed:
            raise IngestionError("COLLECT_SCOPE_RETRY_REQUIRES_NEW_PLAN")
        if retry_failed:
            with db:
                db.execute("UPDATE requests SET status='pending',attempts=0,error=NULL WHERE status='blocked'")
                if _meta(db, "stage") in {"blocked", "done"}:
                    next_stage = db.execute("SELECT stage FROM requests WHERE status='pending' ORDER BY CASE stage WHEN 'calendar' THEN 0 WHEN 'master' THEN 1 ELSE 2 END LIMIT 1").fetchone()
                    if next_stage:
                        _meta(db, "stage", next_stage[0])
                        db.execute("DELETE FROM meta WHERE key='block_reason'")
        while True:
            if cancel is not None and cancel():
                cancelled = True
                break
            with db:
                _advance(db, directory, config)
            if _meta(db, "stage") in {"done", "blocked"} or used >= max_requests:
                break
            if resources:
                if daily_family:
                    from .akshare_provider import budget_status
                    family = budget_status()["tushare"]
                    if family["attempts"] >= family["cap"] or family["stopped_on_denial"]:
                        with db:
                            _meta(db, "stage", "blocked")
                            _meta(db, "block_reason", "FROZEN_CASE_GLOBAL_BUDGET_OR_PROVIDER_STOP")
                        break
                reserved = db.execute("SELECT COALESCE(SUM(attempts),0) FROM requests").fetchone()[0]
                prior_stop = any(row["error"] in {"RATE_LIMITED", "PERMISSION_DENIED", "CREDENTIAL_INVALID"}
                                 for row in db.execute("SELECT error FROM requests"))
                if reserved >= resources["new_batch_http_attempt_cap"] or prior_stop:
                    with db:
                        _meta(db, "stage", "blocked")
                        _meta(db, "block_reason", "FROZEN_CASE_REQUEST_BUDGET_EXHAUSTED" if not prior_stop else "FROZEN_CASE_PROVIDER_STOP")
                    break
            row = db.execute("SELECT * FROM requests WHERE status='pending' ORDER BY rowid LIMIT 1").fetchone()
            if row is None:
                continue
            if resources:
                previous = _meta(db, "resource_last_attempt_at")
                interval = float(resources["minimum_request_interval_seconds"])
                if previous:
                    elapsed = (datetime.now(timezone.utc) - datetime.fromisoformat(previous)).total_seconds()
                    time.sleep(max(0, min(interval, interval - elapsed)))
                if cancel is not None and cancel():
                    cancelled = True
                    break
            with db:
                db.execute("UPDATE requests SET status='running',attempts=attempts+1 WHERE id=?", (row["id"],))
                if resources:
                    _meta(db, "resource_last_attempt_at", _utcnow())
            row = db.execute("SELECT * FROM requests WHERE id=?", (row["id"],)).fetchone()
            req = json.loads(row["request"])
            try:
                if daily_family:
                    from .akshare_provider import request_tushare_in_family
                    result = request_tushare_in_family(client, req)
                else:
                    result = client.request(req["api"], req["params"], limit=req["limit"])
            except Exception:
                result = {"status": "client_error", "accepted": False, "rows": []}
            used += 1
            with db:
                status = _record(db, directory, row, result)
                if resources and status in {"rate_limited", "permission_denied", "credential_invalid"}:
                    _meta(db, "stage", "blocked")
                    _meta(db, "block_reason", "FROZEN_CASE_PROVIDER_STOP")
                    db.execute("UPDATE requests SET status='blocked' WHERE id=?", (row["id"],))
            if resources and _meta(db, "stage") == "blocked":
                break
            if status in TRANSIENT and used < max_requests:
                # Short, bounded retry delay; the transport also enforces its
                # minimum interval. Cancellation is checked before the next call.
                time.sleep(min(2 ** (row["attempts"] - 1), 4))
        with db:
            _advance(db, directory, config)
        return _publish(store.root, db, directory, config, used, cancelled)


def seal_checkpoint(store, job_id):
    """Publish current reservations and receipts locally; never read a key."""
    class NoNetwork:
        _attempts = 1

        def request(self, *args, **kwargs):
            raise IngestionError("OFFLINE_SEAL_NETWORK_FORBIDDEN")

    output = collect_raw(store, client=NoNetwork(), job_id=job_id, cancel=lambda: True)
    output["offline_checkpoint_sealed"] = True
    return output


def _receipt_shards(directory, row, api):
    """Write each immutable response once; later versions share its inode."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    cache = directory / "receipt-shards"
    if cache.is_symlink():
        raise IngestionError("COLLECT_UNSAFE_STAGING")
    cache.mkdir(exist_ok=True, mode=0o700)
    destination = cache / row["id"]
    if destination.exists():
        manifest_path = destination / "shards.json"
        if destination.is_symlink() or manifest_path.is_symlink() or not manifest_path.is_file() or manifest_path.stat().st_size > MAX_MANIFEST:
            raise IngestionError("COLLECT_SHARD_CACHE_CORRUPT")
        manifest = _decode(manifest_path.read_bytes())
        if manifest.get("receipt_sha256") != row["sha256"] or manifest.get("receipt", {}).get("id") != row["id"]:
            raise IngestionError("COLLECT_SHARD_CACHE_CORRUPT")
        # No compressed bytes are rewritten. Recheck stored bytes before linking.
        paths = set()
        for item in manifest.get("files", []):
            if (type(item) is not dict or not re.fullmatch(r"dataset=" + api + r"/year=\d{4}/part-[a-f0-9]{64}\.parquet", str(item.get("path")))
                    or item["path"] in paths or item.get("table") != api):
                raise IngestionError("COLLECT_SHARD_CACHE_CORRUPT")
            paths.add(item["path"])
            path = destination / item["path"]
            if path.is_symlink() or not path.is_file() or path.stat().st_size != item["bytes"] or _file_hash(path) != item["sha256"]:
                raise IngestionError("COLLECT_SHARD_CACHE_CORRUPT")
        return manifest, destination
    receipt = _load_receipt(directory, row)
    output = Path(tempfile.mkdtemp(prefix=".building-", dir=cache))
    schema = pa.schema([("request_id", pa.string()), ("receipt_id", pa.string()),
                        ("row_index", pa.int64()), ("record_json", pa.string())])
    partitions = defaultdict(list)
    for index, record in enumerate(receipt["rows"]):
        value = record.get("trade_date", record.get("cal_date"))
        year = value[:4] if isinstance(value, str) and re.fullmatch(r"\d{8}", value) else receipt["captured_at"][:4]
        partitions[year].append({"request_id": receipt["request_id"], "receipt_id": receipt["id"],
                                 "row_index": index, "record_json": canonical(record).decode()})
    files = []
    try:
        for year, records in sorted(partitions.items()):
            shard_id = _hash({"receipt_id": receipt["id"], "api": api, "year": year})
            relative = f"dataset={api}/year={year}/part-{shard_id}.parquet"
            path = output / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            with pq.ParquetWriter(path, schema, version="2.6", compression="zstd", compression_level=3,
                                  use_dictionary=False, write_statistics=True, data_page_version="1.0") as writer:
                for offset in range(0, len(records), 128):
                    writer.write_table(pa.Table.from_pylist(records[offset:offset + 128], schema=schema), row_group_size=128)
            with path.open("rb") as f:
                os.fsync(f.fileno())
            path.chmod(0o444)
            files.append({"path": relative, "sha256": _file_hash(path), "bytes": path.stat().st_size,
                          "rows": len(records), "table": api})
        manifest = {"receipt_sha256": row["sha256"], "receipt": {k: v for k, v in receipt.items() if k != "rows"}, "files": files}
        with (output / "shards.json").open("xb") as stream:
            stream.write(canonical(manifest))
            stream.flush()
            os.fsync(stream.fileno())
        for folder in sorted((x for x in output.rglob("*") if x.is_dir()), key=lambda x: len(x.parts), reverse=True):
            _sync_directory(folder)
        _sync_directory(output)
        output.rename(destination)
        _sync_directory(cache)
        return manifest, destination
    finally:
        if output.exists():
            shutil.rmtree(output)


def _publish(root, db, directory, config, used, cancelled):
    import pyarrow as pa
    import pyarrow.parquet as pq

    requests = []
    for row in db.execute("SELECT * FROM requests ORDER BY id"):
        requests.append({"id": row["id"], **json.loads(row["request"]), "stage": row["stage"],
                         "status": row["status"], "parent_id": row["parent_id"], "attempts": row["attempts"],
                         "receipt_id": row["receipt_id"], "error": row["error"]})
    counts = Counter(row["status"] for row in requests)
    blocked = bool(counts["blocked"] or _meta(db, "stage") == "blocked")
    status = "partial" if cancelled or counts["pending"] or counts["running"] else "blocked" if blocked else "completed"
    if config.get("research_scope") and blocked:
        status = "blocked"
    if _meta(db, "stage") != "done" and not blocked and status == "completed":
        status = "partial"
    receipts, files, row_counts = [], [], Counter()
    collection_root = root / "collections"
    if collection_root.is_symlink():
        raise IngestionError("COLLECT_UNSAFE_OUTPUT")
    collection_root.mkdir(exist_ok=True, mode=0o700)
    output = Path(tempfile.mkdtemp(prefix=".building-", dir=collection_root))
    try:
        api_by_id = {row["id"]: row["api"] for row in requests}
        for row in db.execute("SELECT * FROM receipts ORDER BY id"):
            cached, source = _receipt_shards(directory, row, api_by_id[row["request_id"]])
            receipts.append(cached["receipt"])
            row_counts[api_by_id[row["request_id"]]] += cached["receipt"]["row_count"]
            for item in cached["files"]:
                path = output / item["path"]
                path.parent.mkdir(parents=True, exist_ok=True)
                # Never overwrite or mutate a published inode. Independent
                # manifests retain full closure; export expands ordinary files.
                os.link(source / item["path"], path, follow_symlinks=False)
                files.append(item)
        issues = sorted(set(BASE_ISSUES + [row["error"] for row in requests if row["status"] == "blocked" and row["error"]]
                            + ([_meta(db, "block_reason")] if _meta(db, "block_reason") else [])))
        progress = {"request_blocks": len(requests), "completed": counts["completed"], "split": counts["split"],
                    "retained_seed_requests": counts["seeded"],
                    "blocked": counts["blocked"], "pending": counts["pending"], "attempts": len(receipts),
                    "rows_by_dataset_all_attempts": dict(sorted(row_counts.items()))}
        metadata = {"job_id": _meta(db, "job_id"), "created_at": _meta(db, "created_at"), "status": status,
                    "evidence": "real_unverified", "config": config, "cancelled": cancelled,
                    "journal_state": {"stage": _meta(db, "stage"), "block_reason": _meta(db, "block_reason")},
                    "coverage": {"start_date": config["start_date"], "end_date": config["end_date"],
                                 "requested_datasets": config["datasets"], "known_security_count": len(_meta(db, "codes") or []),
                                 "complete": False}, "quality": {"complete": False, "issues": issues},
                    "calendar_evidence": _meta(db, "calendar"), "planning": _meta(db, "planning"), "progress": progress,
                    "requests": requests, "receipts": receipts}
        if _meta(db, "planner_version") is not None:
            metadata["planner_version"] = _meta(db, "planner_version")
            metadata["request_limits"] = _meta(db, "request_limits")
            metadata["vendor_coverage"] = _meta(db, "vendor_coverage")
        if _meta(db, "recorded_response_import") is not None:
            metadata["recorded_response_import"] = _meta(db, "recorded_response_import")
        if config.get("research_scope"):
            metadata["scoped_resource_usage"] = {
                "attempts_reserved": sum(row["attempts"] for row in requests),
                "last_attempt_at": _meta(db, "resource_last_attempt_at")}
        manifest = {"schema_version": SCHEMA_VERSION, "metadata": metadata, "files": sorted(files, key=lambda x: x["path"]),
                    "format": {"container": "parquet", "record_encoding": "canonical-json", "raw_rows_preserved": True,
                               "parquet_version": "2.6", "compression": "zstd", "compression_level": 3,
                               "use_dictionary": False, "write_statistics": True, "data_page_version": "1.0",
                               "row_group_size": 128, "buffer_flush_bytes": 4 * 1024**2, "pyarrow_version": pa.__version__,
                               "partition_mode": "immutable_receipt_year_shards", "local_reuse": "readonly_hardlinks",
                               "analytical_selection": "Latest completed requests and v2 retained saturated seeds; missing-code children never replace or duplicate seed rows; raw data remains unverified."}}
        manifest["id"] = _hash(manifest)
        raw = canonical(manifest)
        if len(raw) > MAX_MANIFEST:
            raise IngestionError("COLLECT_MANIFEST_TOO_LARGE_CHECKPOINT_PRESERVED")
        with (output / "manifest.json").open("wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        for folder in sorted((item for item in output.rglob("*") if item.is_dir()), key=lambda item: len(item.parts), reverse=True):
            _sync_directory(folder)
        _sync_directory(output)
        destination = collection_root / manifest["id"]
        if destination.exists():
            validate_collection(root, manifest["id"])
            shutil.rmtree(output)
        else:
            output.rename(destination)
            _sync_directory(collection_root)
            validate_collection(root, manifest["id"])
        return {"job_id": metadata["job_id"], "manifest_id": manifest["id"], "collection_id": "collection-" + manifest["id"],
                "path": str(destination), "status": status, "cancelled": cancelled, "evidence": "real_unverified",
                "coverage": metadata["coverage"], "quality": metadata["quality"], "progress": progress,
                "http_attempts_this_run": used, "files": manifest["files"]}
    finally:
        if output.exists():
            shutil.rmtree(output)


def validate_collection(workspace_root, manifest_id):
    """Validate file hashes and bounded Parquet rows against every receipt hash."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    if not isinstance(manifest_id, str) or not re.fullmatch(r"[a-f0-9]{64}", manifest_id):
        raise IngestionError("COLLECTION_ID_INVALID")
    root = Path(workspace_root)
    directory = root / "collections" / manifest_id
    path = directory / "manifest.json"
    if (root / "collections").is_symlink() or directory.is_symlink() or path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_MANIFEST:
        raise IngestionError("COLLECTION_MANIFEST_UNSAFE")
    manifest = _decode(path.read_bytes())
    if type(manifest) is not dict or manifest.get("schema_version") != SCHEMA_VERSION or manifest.get("id") != manifest_id or _hash({k: v for k, v in manifest.items() if k != "id"}) != manifest_id:
        raise IngestionError("COLLECTION_MANIFEST_HASH")
    metadata, files = manifest.get("metadata"), manifest.get("files")
    if type(metadata) is not dict or metadata.get("evidence") != "real_unverified" or metadata.get("quality", {}).get("complete") is not False or metadata.get("status") not in {"partial", "completed", "blocked"} or not isinstance(files, list):
        raise IngestionError("COLLECTION_EVIDENCE_CONTRACT")
    if not re.fullmatch(r"collect-[a-f0-9]{32}", str(metadata.get("job_id"))) or metadata.get("config") != _config(metadata.get("config")) or metadata.get("coverage", {}).get("complete") is not False:
        raise IngestionError("COLLECTION_METADATA_CONTRACT")
    journal_state = metadata.get("journal_state")
    if type(journal_state) is not dict or set(journal_state) != {"stage", "block_reason"} or journal_state["stage"] not in {"calendar", "master", "market", "done", "blocked"} or (journal_state["block_reason"] is not None and not re.fullmatch(r"[A-Z_]{1,100}", str(journal_state["block_reason"]))):
        raise IngestionError("COLLECTION_JOURNAL_STATE")
    requests, receipts = metadata.get("requests"), metadata.get("receipts")
    if not isinstance(requests, list) or not isinstance(receipts, list):
        raise IngestionError("COLLECTION_REQUEST_CONTRACT")
    request_map, receipt_map = {}, {}
    modern = metadata.get("planner_version") in MODERN_PLANNERS
    if "planner_version" in metadata and not modern:
        raise IngestionError("COLLECTION_PLANNER_VERSION")
    if bool(metadata["config"].get("research_scope")) != (metadata.get("planner_version") == SCOPED_PLANNER_VERSION):
        raise IngestionError("COLLECTION_SCOPE_PLANNER_MISMATCH")
    if modern:
        limits = metadata.get("request_limits")
        if (type(limits) is not dict or set(limits) != set(API_FIELDS)
                or any(type(value) is not int or not 1 <= value <= V2_ROW_LIMITS.get(api, 5000) for api, value in limits.items())):
            raise IngestionError("COLLECTION_REQUEST_LIMITS")
    for req in requests:
        if type(req) is not dict or set(req) != {"id", "api", "params", "limit", "stage", "status", "parent_id", "attempts", "receipt_id", "error"} or req.get("api") not in {"trade_cal", "stock_basic", *SUPPORTED_DATASETS} or type(req.get("params")) is not dict or type(req.get("limit")) is not int or not 1 <= req["limit"] <= (limits[req["api"]] if modern else 5000) or req.get("id") != _hash({k: req[k] for k in ("api", "params", "limit")}) or req["id"] in request_map or req.get("status") not in ({"pending", "completed", "split", "seeded", "blocked", "running"} if modern else {"pending", "completed", "split", "blocked", "running"}) or type(req.get("attempts")) is not int or req["attempts"] < 0:
            raise IngestionError("COLLECTION_REQUEST_CONTRACT")
        expected_stage = "calendar" if req["api"] == "trade_cal" else "master" if req["api"] == "stock_basic" else "market"
        if req["stage"] != expected_stage:
            raise IngestionError("COLLECTION_REQUEST_STAGE")
        _validate_request_scope(req, metadata["config"])
        request_map[req["id"]] = req
    if metadata["config"].get("research_scope"):
        reserved = sum(req["attempts"] for req in requests)
        cap = metadata["config"]["research_scope"]["plan"]["resources"]["new_batch_http_attempt_cap"]
        if reserved > cap:
            raise IngestionError("COLLECTION_SCOPE_BUDGET_EXCEEDED")
        usage = metadata.get("scoped_resource_usage")
        if usage is not None:
            try:
                if (set(usage) != {"attempts_reserved", "last_attempt_at"}
                        or type(usage["attempts_reserved"]) is not int or usage["attempts_reserved"] != reserved
                        or (usage["last_attempt_at"] is not None
                            and datetime.fromisoformat(usage["last_attempt_at"]).utcoffset() is None)):
                    raise ValueError
            except (ValueError, TypeError, KeyError):
                raise IngestionError("COLLECTION_SCOPE_RESOURCE_USAGE") from None
    for receipt in receipts:
        if type(receipt) is not dict or not re.fullmatch(r"[a-f0-9]{64}", str(receipt.get("id"))) or receipt["id"] in receipt_map or receipt.get("request_id") not in request_map or type(receipt.get("row_count")) is not int or not 0 <= receipt["row_count"] <= request_map[receipt["request_id"]]["limit"] or not re.fullmatch(r"[a-f0-9]{64}", str(receipt.get("rows_sha256"))):
            raise IngestionError("COLLECTION_RECEIPT_CONTRACT")
        if set(receipt) != {"id", "request_id", "captured_at", "status", "accepted", "row_count", "rows_sha256", "response_sha256"} or type(receipt["accepted"]) is not bool or receipt["status"] not in STATUSES or receipt["accepted"] != (receipt["status"] in {"accepted", "accepted_empty"}) or (not receipt["accepted"] and receipt["row_count"] != 0) or (receipt["response_sha256"] is not None and not re.fullmatch(r"[a-f0-9]{64}", str(receipt["response_sha256"]))):
            raise IngestionError("COLLECTION_RECEIPT_CONTRACT")
        try:
            if datetime.fromisoformat(receipt["captured_at"]).utcoffset() is None:
                raise ValueError()
        except (ValueError, TypeError):
            raise IngestionError("COLLECTION_RECEIPT_TIMESTAMP") from None
        receipt_map[receipt["id"]] = receipt
    children = Counter(req.get("parent_id") for req in requests)
    for req in requests:
        selected = receipt_map.get(req.get("receipt_id"))
        if req["status"] in {"completed", "split", "seeded", "blocked"} and (selected is None or selected["request_id"] != req["id"]):
            raise IngestionError("COLLECTION_REQUEST_RECEIPT_CLOSURE")
        if req["status"] == "completed" and (not selected["accepted"] or selected["row_count"] >= req["limit"]):
            raise IngestionError("COLLECTION_INCOMPLETE_REQUEST")
        if req["status"] == "split" and (not selected["accepted"] or selected["row_count"] != req["limit"] or not children[req["id"]]):
            raise IngestionError("COLLECTION_SPLIT_CONTRACT")
        if req["status"] == "seeded" and (not modern or req["api"] not in {"daily", "adj_factor", "stk_limit"} or set(req["params"]) != {"trade_date"} or not selected["accepted"] or selected["row_count"] != req["limit"]):
            raise IngestionError("COLLECTION_SEED_CONTRACT")
        if req.get("parent_id") is not None and (req["parent_id"] not in request_map or request_map[req["parent_id"]]["status"] not in {"split", "seeded"}):
            raise IngestionError("COLLECTION_REQUEST_PARENT_CLOSURE")
    declared = {"manifest.json"}
    receipt_bytes = Counter()
    # A temporary on-disk unique index validates arbitrary receipt/year ordering
    # without materializing historical market rows in process memory.
    with tempfile.TemporaryDirectory(prefix="lqw-collection-verify-") as temporary:
        db = sqlite3.connect(Path(temporary) / "rows.sqlite3")
        try:
            db.execute("CREATE TABLE rows(receipt TEXT,idx INTEGER,record TEXT,PRIMARY KEY(receipt,idx)) WITHOUT ROWID")
            for item in files:
                relative = item.get("path") if type(item) is dict else None
                if not isinstance(relative, str) or not re.fullmatch(r"dataset=[a-z_]+/year=\d{4}/part-(?:\d{5}|[a-f0-9]{64})\.parquet", relative) or relative in declared:
                    raise IngestionError("COLLECTION_FILE_PATH")
                declared.add(relative)
                file = directory / relative
                api = relative.split("/")[0].split("=")[1]
                if item.get("table") != api or api not in API_FIELDS or any(p.is_symlink() for p in (file, file.parent, file.parent.parent)) or not file.is_file() or type(item.get("bytes")) is not int or file.stat().st_size != item["bytes"] or _file_hash(file) != item.get("sha256"):
                    raise IngestionError("COLLECTION_FILE_HASH")
                if file.stat().st_size < 12:
                    raise IngestionError("COLLECTION_PARQUET_FOOTER")
                with file.open("rb") as f:
                    if f.read(4) != b"PAR1":
                        raise IngestionError("COLLECTION_PARQUET_FOOTER")
                    f.seek(-8, 2)
                    footer = f.read(8)
                footer_size = int.from_bytes(footer[:4], "little")
                if footer[4:] != b"PAR1" or footer_size > 16 * 1024**2 or footer_size + 12 > file.stat().st_size:
                    raise IngestionError("COLLECTION_PARQUET_FOOTER")
                parquet = pq.ParquetFile(file, thrift_string_size_limit=16 * 1024**2, thrift_container_size_limit=1_000_000)
                expected_schema = pa.schema([("request_id", pa.string()), ("receipt_id", pa.string()),
                                             ("row_index", pa.int64()), ("record_json", pa.string())])
                if not parquet.schema_arrow.equals(expected_schema, check_metadata=False) or type(item.get("rows")) is not int or parquet.metadata.num_rows != item["rows"] or parquet.metadata.num_row_groups > 1_000_000:
                    raise IngestionError("COLLECTION_PARQUET_SCHEMA")
                for index in range(parquet.metadata.num_row_groups):
                    group = parquet.metadata.row_group(index)
                    if group.total_byte_size > MAX_ROW_GROUP or sum(group.column(i).total_uncompressed_size for i in range(group.num_columns)) > MAX_ROW_GROUP or group.num_rows > 128:
                        raise IngestionError("COLLECTION_PARQUET_ROW_GROUP")
                    for record in parquet.read_row_group(index).to_pylist():
                        receipt = receipt_map.get(record["receipt_id"])
                        if receipt is None or record["request_id"] != receipt["request_id"] or request_map[record["request_id"]]["api"] != api or type(record["row_index"]) is not int or not 0 <= record["row_index"] < receipt["row_count"] or not isinstance(record["record_json"], str) or len(record["record_json"].encode()) > 8 * 1024**2:
                            raise IngestionError("COLLECTION_ROW_REFERENCE")
                        parsed = _decode(record["record_json"].encode())
                        if type(parsed) is not dict or canonical(parsed).decode() != record["record_json"]:
                            raise IngestionError("COLLECTION_ROW_ENCODING")
                        receipt_bytes[record["receipt_id"]] += len(record["record_json"].encode()) + 1
                        if receipt_bytes[record["receipt_id"]] > 10 * 1024**2:
                            raise IngestionError("COLLECTION_RECEIPT_SIZE")
                        try:
                            db.execute("INSERT INTO rows VALUES(?,?,?)", (record["receipt_id"], record["row_index"], record["record_json"]))
                        except sqlite3.IntegrityError:
                            raise IngestionError("COLLECTION_DUPLICATE_ROW") from None
            actual = set()
            for file in directory.rglob("*"):
                if file.is_symlink():
                    raise IngestionError("COLLECTION_FILE_PATH")
                if file.is_file():
                    actual.add(file.relative_to(directory).as_posix())
            if actual != declared:
                raise IngestionError("COLLECTION_FILE_CLOSURE")
            for receipt_id, receipt in receipt_map.items():
                h, count = hashlib.sha256(), 0
                h.update(b"[")
                for index, raw in db.execute("SELECT idx,record FROM rows WHERE receipt=? ORDER BY idx", (receipt_id,)):
                    if index != count:
                        raise IngestionError("COLLECTION_ROW_SEQUENCE")
                    if count:
                        h.update(b",")
                    h.update(raw.encode())
                    count += 1
                h.update(b"]")
                if count != receipt["row_count"] or h.hexdigest() != receipt["rows_sha256"]:
                    raise IngestionError("COLLECTION_RECEIPT_ROWS_HASH")
                # Receipt identity also binds status, observation time and wire
                # digest. Stream the canonical object, including its rows array.
                identity_hash = hashlib.sha256()
                identity_hash.update(b"{")
                for position, key in enumerate(sorted((set(receipt) - {"id"}) | {"rows"})):
                    if position:
                        identity_hash.update(b",")
                    identity_hash.update(canonical(key) + b":")
                    if key != "rows":
                        identity_hash.update(canonical(receipt[key]))
                        continue
                    identity_hash.update(b"[")
                    for position, (raw,) in enumerate(db.execute("SELECT record FROM rows WHERE receipt=? ORDER BY idx", (receipt_id,))):
                        if position:
                            identity_hash.update(b",")
                        identity_hash.update(raw.encode())
                    identity_hash.update(b"]")
                identity_hash.update(b"}")
                if identity_hash.hexdigest() != receipt_id:
                    raise IngestionError("COLLECTION_RECEIPT_IDENTITY")
            for parent in requests:
                if parent["status"] != "seeded":
                    continue
                present = {_decode(raw.encode()).get("ts_code") for (raw,) in db.execute("SELECT record FROM rows WHERE receipt=?", (parent["receipt_id"],))}
                selected_codes = set()
                for child in requests:
                    if child.get("parent_id") != parent["id"]:
                        continue
                    params = child["params"]
                    child_codes = set(params.get("ts_code", "").split(","))
                    if (child["api"] != parent["api"] or set(params) != {"trade_date", "ts_code"}
                            or params["trade_date"] != parent["params"]["trade_date"]
                            or child_codes & (present | selected_codes)):
                        raise IngestionError("COLLECTION_SEED_CHILD_OVERLAP")
                    selected_codes |= child_codes
        finally:
            db.close()
    return manifest


def restore_checkpoint_from_collection(store, collection_id):
    """Recreate a missing local journal solely from a registered raw collection.

    A temporary directory and final rename prevent crashes from leaving a
    partially reconstructed job. Existing jobs are never overwritten.
    """
    import pyarrow.parquet as pq

    if not isinstance(collection_id, str) or not re.fullmatch(r"collection-[a-f0-9]{64}", collection_id):
        raise IngestionError("COLLECTION_ID_INVALID")
    with store.freeze():
        document = store.get_document(collection_id)
        manifest_id = collection_id.removeprefix("collection-")
        if document.get("kind") != "data_collection" or document.get("manifest_id") != manifest_id:
            raise IngestionError("COLLECTION_NOT_REGISTERED")
        manifest = validate_collection(store.root, manifest_id)
        metadata = manifest["metadata"]
        expected = {"manifest_id": manifest_id, **metadata, "files": manifest["files"], "format": manifest["format"]}
        if any(document.get(key) != value for key, value in expected.items() if key != "created_at"):
            raise IngestionError("COLLECTION_REGISTERED_METADATA_MISMATCH")
        job_id = metadata["job_id"]
        staging = store.root / ".ingestion-staging"
        if staging.is_symlink():
            raise IngestionError("COLLECT_UNSAFE_STAGING")
        staging.mkdir(exist_ok=True, mode=0o700)
        destination = staging / job_id
        if destination.exists() or destination.is_symlink():
            raise IngestionError("COLLECT_CHECKPOINT_ALREADY_EXISTS")
        temporary_id = "collect-" + uuid.uuid4().hex
        temporary = staging / temporary_id
        try:
            with _checkpoint(store.root, temporary_id, metadata["config"]) as (db, directory, _):
                with db:
                    db.execute("DELETE FROM requests")
                    db.execute("DELETE FROM receipts")
                    db.execute("DELETE FROM meta")
                    for key, value in {"schema": SCHEMA_VERSION, "config": metadata["config"], "job_id": job_id,
                                       "created_at": metadata["created_at"], "restored_from_collection": collection_id}.items():
                        _meta(db, key, value)
                    if metadata.get("calendar_evidence") is not None:
                        _meta(db, "calendar", metadata["calendar_evidence"])
                    if metadata.get("planning") is not None:
                        _meta(db, "planning", metadata["planning"])
                    for key in ("planner_version", "request_limits", "vendor_coverage", "recorded_response_import"):
                        if metadata.get(key) is not None:
                            _meta(db, key, metadata[key])
                    if metadata.get("scoped_resource_usage", {}).get("last_attempt_at"):
                        _meta(db, "resource_last_attempt_at", metadata["scoped_resource_usage"]["last_attempt_at"])
                    stages = {row["stage"] for row in metadata["requests"]}
                    stage = metadata.get("journal_state", {}).get("stage") or next((stage for stage in ("market", "master", "calendar") if stage in stages), "calendar")
                    _meta(db, "stage", stage)
                    if metadata.get("journal_state", {}).get("block_reason"):
                        _meta(db, "block_reason", metadata["journal_state"]["block_reason"])
                    for request in metadata["requests"]:
                        db.execute("INSERT INTO requests VALUES(?,?,?,?,?,?,?,?)",
                                   (request["id"], request["stage"], canonical({k: request[k] for k in ("api", "params", "limit")}).decode(),
                                    request["status"], request["parent_id"], request["attempts"], request["receipt_id"], request["error"]))
                    db.execute("CREATE TABLE restore_rows(receipt TEXT,idx INTEGER,record TEXT,PRIMARY KEY(receipt,idx)) WITHOUT ROWID")
                    source = store.root / "collections" / manifest_id
                    for item in manifest["files"]:
                        parquet = pq.ParquetFile(source / item["path"], thrift_string_size_limit=16 * 1024**2, thrift_container_size_limit=1_000_000)
                        for batch in parquet.iter_batches(batch_size=128):
                            db.executemany("INSERT INTO restore_rows VALUES(?,?,?)", ((row["receipt_id"], row["row_index"], row["record_json"]) for row in batch.to_pylist()))
                    for summary in metadata["receipts"]:
                        rows = [json.loads(row[0]) for row in db.execute("SELECT record FROM restore_rows WHERE receipt=? ORDER BY idx", (summary["id"],))]
                        receipt = {**summary, "rows": rows}
                        if _hash({k: v for k, v in receipt.items() if k != "id"}) != summary["id"]:
                            raise IngestionError("COLLECT_RESTORE_RECEIPT_HASH")
                        raw = canonical(receipt)
                        path = directory / "receipts" / (summary["id"] + ".json")
                        with path.open("xb") as f:
                            f.write(raw)
                            f.flush()
                            os.fsync(f.fileno())
                        db.execute("INSERT INTO receipts VALUES(?,?,?)", (summary["id"], summary["request_id"], hashlib.sha256(raw).hexdigest()))
                    db.execute("DROP TABLE restore_rows")
                    master_rows = list(_effective_rows(db, directory, "master"))
                    codes = sorted({row["ts_code"] for row in master_rows})
                    if codes:
                        _meta(db, "codes", codes)
                        if metadata.get("planner_version") in MODERN_PLANNERS:
                            _meta(db, "code_lifetimes", [{key: row.get(key) for key in ("ts_code", "list_date", "delist_date", "list_status")}
                                                       for row in sorted(master_rows, key=lambda row: row["ts_code"])])
                _sync_directory(directory / "receipts")
                db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                db.execute("VACUUM")
            _sync_directory(temporary)
            if destination.exists() or destination.is_symlink():
                raise IngestionError("COLLECT_CHECKPOINT_ALREADY_EXISTS")
            temporary.rename(destination)
            _sync_directory(staging)
            return {"job_id": job_id, "collection_id": collection_id, "status": "restored", "network_requests": 0}
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)


def iter_collection_rows(workspace_root, manifest_id, *, datasets=None, selected_only=True, manifest=None):
    """Read bounded raw records with their immutable request/receipt provenance.

    Callers may pass only a manifest just returned by validate_collection in the
    same operation. The default validates all bytes before exposing any row.
    """
    import pyarrow.parquet as pq
    manifest = validate_collection(workspace_root, manifest_id) if manifest is None else manifest
    if manifest.get("id") != manifest_id:
        raise IngestionError("COLLECTION_MANIFEST_HASH")
    if datasets is not None and (type(datasets) not in {list, tuple, set, frozenset} or set(datasets) - set(API_FIELDS)):
        raise IngestionError("COLLECTION_DATASET_SELECTION")
    selected = {row["receipt_id"] for row in manifest["metadata"]["requests"] if row["status"] in {"completed", "seeded"}}
    receipts = {row["id"]: row for row in manifest["metadata"]["receipts"]}
    source = Path(workspace_root) / "collections" / manifest_id
    for item in manifest["files"]:
        if datasets is not None and item["table"] not in datasets:
            continue
        parquet = pq.ParquetFile(source / item["path"], thrift_string_size_limit=16 * 1024**2, thrift_container_size_limit=1_000_000)
        for batch in parquet.iter_batches(batch_size=128):
            for row in batch.to_pylist():
                if selected_only and row["receipt_id"] not in selected:
                    continue
                receipt = receipts[row["receipt_id"]]
                yield {"api": item["table"], "record": _decode(row["record_json"].encode()),
                       "provenance": {"collection_id": "collection-" + manifest_id, "request_id": row["request_id"],
                                      "receipt_id": row["receipt_id"], "row_index": row["row_index"],
                                      "retrieved_at": receipt["captured_at"], "response_sha256": receipt["response_sha256"]}}
