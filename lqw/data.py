"""Evidence-aware market access and immutable, content-addressed snapshots.

No SDK, credential persistence, implicit missing-row suspension or market-rule defaults.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
import math
import os
from pathlib import Path
import random
import re
import shutil
import ssl
import tempfile
import time

SCHEMA_VERSION = "lqw-snapshot-v1"
TUSHARE_ENDPOINT = "https://api.tushare.pro"
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
# The non-VIP balancesheet endpoint returned 100 rows despite limit=5000,
# with additional distinct rows available at offset=100 (2026-11-16 capture).
# This cap is specific to that endpoint; it must not be applied to VIP tables.
TUSHARE_OBSERVED_PAGE_CAPS = {"balancesheet": 100}
# The requested fields are a minimal, explicit contract, not all vendor columns.
API_FIELDS = {
    "trade_cal": "exchange,cal_date,is_open,pretrade_date",
    "stock_basic": "ts_code,symbol,name,market,exchange,list_status,list_date,delist_date",
    "daily": "ts_code,trade_date,open,high,low,close,pre_close,vol,amount",
    "adj_factor": "ts_code,trade_date,adj_factor",
    "daily_basic": "ts_code,trade_date,close,total_share,float_share,free_share",
    "stk_limit": "ts_code,trade_date,pre_close,up_limit,down_limit",
    "suspend_d": "ts_code,trade_date,suspend_timing,suspend_type",
    "namechange": "ts_code,name,start_date,end_date,ann_date,change_reason",
    "dividend": "ts_code,end_date,ann_date,div_proc,stk_div,stk_bo_rate,stk_co_rate,cash_div_tax,record_date,ex_date,pay_date,div_listdate,imp_ann_date",
    "stock_st": "ts_code,name,trade_date,type,type_name",
    "index_daily": "ts_code,trade_date,open,high,low,close,pre_close,vol,amount",
    "bak_basic": "trade_date,ts_code,name,industry,area,list_date",
    "bse_mapping": "name,o_code,n_code,list_date",
}


class DataError(ValueError):
    """Fixed diagnostics; vendor error messages and credentials never escape."""


def canonical(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _sha(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _day(value: str) -> date:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise DataError("INVALID_DATE")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise DataError("INVALID_DATE") from None


def _no_duplicate_keys(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise DataError("DUPLICATE_JSON_KEY")
        out[key] = value
    return out


def _decode(raw: bytes):
    try:
        return json.loads(raw, object_pairs_hook=_no_duplicate_keys,
                          parse_constant=lambda _: (_ for _ in ()).throw(DataError("NONFINITE_JSON")))
    except (UnicodeError, json.JSONDecodeError):
        raise DataError("INVALID_JSON") from None


def _safe_error(status, *, api, attempts, code=None, http_status=None):
    return {"api": api, "status": status, "accepted": False, "attempts": attempts,
            "business_code": code, "http_status": http_status, "rows": [], "row_count": 0}


def _business_status(code, message):
    # Only positive evidence maps credentials/rate. Other 2002 means permission,
    # as documented by Tushare; novel messages remain unknown, never invalid token.
    if not isinstance(message, str):
        return "business_unknown"
    if re.search(r"(?:token|TOKEN).{0,10}(?:不正确|无效|失效|错误)|(?:无效|错误).{0,6}(?:token|TOKEN)", message):
        return "credential_invalid"
    if re.search(r"每(?:分钟|小时|天|日).{0,12}最多访问|访问频率|请求过于频繁|频次超", message):
        return "rate_limited"
    if code == 2002:
        return "permission_denied"
    # Separately licensed endpoints use 40203 (observed on anns_d and
    # stk_premarket). Require the explicit denial as well: an unfamiliar use of
    # this code must not be misreported as a credential or permission verdict.
    if code == 40203 and re.search(r"没有接口\([^)]*\)访问权限", message):
        return "permission_denied"
    return "business_unknown"


def response_has_continuation(value):
    """A short page can still be incomplete. Unknown nonempty flags fail closed."""
    for obj in (value, value.get("data"), value.get("pagination")):
        if not isinstance(obj, dict):
            continue
        for key in ("has_more", "hasMore", "next", "next_page", "next_cursor", "nextPageToken",
                    "is_truncated", "truncated"):
            if key in obj and obj[key] not in (None, False, 0, "", "0", "false", "False", [], {}):
                return True
    data = value.get("data")
    if isinstance(data, dict) and isinstance(data.get("pagination"), dict):
        return response_has_continuation(data)
    return False


class TushareClient:
    """Fixed HTTPS endpoint, no redirects, bounded waits and sanitized receipts.

    transport/sleep/clock injection exists for deterministic offline tests.
    """
    def __init__(self, token: str, *, transport=None, max_attempts=3,
                 min_interval=0.35, sleep=time.sleep, clock=time.monotonic,
                 field_contract=None, raw_sink=None):
        if not isinstance(token, str) or not token.strip() or len(token) > 512 or any(c.isspace() for c in token):
            raise DataError("TOKEN_REQUIRED_OR_INVALID_FORMAT")
        if type(max_attempts) is not int or not 1 <= max_attempts <= 3:
            raise DataError("INVALID_RETRY_BUDGET")
        if not isinstance(min_interval, (int, float)) or not math.isfinite(min_interval) or not 0 <= min_interval <= 5:
            raise DataError("INVALID_RATE_INTERVAL")
        import httpx
        self._token = token
        self._fields = dict(API_FIELDS if field_contract is None else field_contract)
        if any(not isinstance(k, str) or not isinstance(v, str) or not v or len(v) > 65536
               or not re.fullmatch(r"[a-zA-Z0-9_,]+", v) for k, v in self._fields.items()):
            raise DataError("INVALID_FIELD_CONTRACT")
        self._raw_sink = raw_sink
        self._client = httpx.Client(transport=transport, verify=True, follow_redirects=False,
                                    trust_env=False, timeout=httpx.Timeout(20.0, connect=10.0))
        self._attempts = max_attempts
        self._interval = float(min_interval)
        self._sleep, self._clock = sleep, clock
        self._last_request = None

    def __repr__(self):
        return "TushareClient(endpoint='https://api.tushare.pro', credentials='<redacted>')"

    def close(self):
        self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def request(self, api: str, params: dict, *, limit=1000, offset=None, fields=None) -> dict:
        import httpx
        if api not in self._fields or type(params) is not dict or type(limit) is not int or not 1 <= limit <= 10000:
            raise DataError("UNSUPPORTED_REQUEST")
        if set(params) & {"token", "api_name", "fields", "limit", "offset"}:
            raise DataError("RESERVED_REQUEST_PARAMETER")
        if offset is not None and (type(offset) is not int or offset < 0):
            raise DataError("INVALID_PAGE_OFFSET")
        try:
            encoded = canonical(params)
        except (TypeError, ValueError):
            raise DataError("INVALID_REQUEST_PARAMETER") from None
        if len(encoded) > 4096 or self._token.encode() in encoded:
            raise DataError("INVALID_REQUEST_PARAMETER")
        requested = self._fields[api]
        if fields is not None:
            if (not isinstance(fields, (list, tuple)) or not fields or
                    any(not isinstance(name, str) for name in fields) or
                    len(fields) != len(set(fields)) or not set(fields) <= set(requested.split(","))):
                raise DataError("INVALID_FIELD_SELECTION")
            requested = ",".join(fields)
        payload = {"api_name": api, "token": self._token, "params": {**params, "limit": limit}, "fields": requested}
        if offset is not None:
            payload["params"]["offset"] = offset
        result = None
        for attempt in range(1, self._attempts + 1):
            status = None
            if self._last_request is not None:
                wait = self._interval - (self._clock() - self._last_request)
                if wait > 0:
                    self._sleep(wait)
            self._last_request = self._clock()
            try:
                with self._client.stream("POST", TUSHARE_ENDPOINT, json=payload) as response:
                    status = response.status_code
                    chunks, size = [], 0
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > MAX_RESPONSE_BYTES:
                            raise DataError("RESPONSE_TOO_LARGE")
                        chunks.append(chunk)
                    raw = b"".join(chunks)
                    # Preserve safe error bodies too, but never reflected credentials.
                    probe = raw.decode("utf-8", errors="replace")
                    decoded_probe = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m[1], 16)), probe)
                    fragments = [probe, decoded_probe.replace(r"\/", "/")]
                    for match in re.finditer(r'"(?:\\.|[^"\\])*"', probe):
                        try:
                            fragments.append(json.loads(match[0]))
                        except ValueError:
                            pass
                    if any(self._token in fragment for fragment in fragments):
                        raise DataError("CREDENTIAL_REFLECTION")
                    if self._raw_sink is not None:
                        self._raw_sink(raw, {"api": api, "params": params, "limit": limit,
                                            "fields": requested, "http_status": status})
                    if 300 <= status < 400:
                        result = _safe_error("redirect_forbidden", api=api, attempts=attempt, http_status=status)
                    elif status == 429:
                        result = _safe_error("rate_limited", api=api, attempts=attempt, http_status=status)
                    elif status >= 500:
                        result = _safe_error("service_unavailable", api=api, attempts=attempt, http_status=status)
                    elif status != 200:
                        # HTTP auth failures need not be a Tushare token verdict.
                        result = _safe_error("http_error", api=api, attempts=attempt, http_status=status)
                    else:
                        value = _decode(raw)
                        if type(value) is not dict or type(value.get("code")) is not int:
                            raise DataError("RESPONSE_ENVELOPE")
                        # Reject reflection both before and after JSON decoding.
                        if self._token.encode() in raw or self._token.encode() in canonical(value):
                            raise DataError("CREDENTIAL_REFLECTION")
                        code = value["code"]
                        if code:
                            result = _safe_error(_business_status(code, value.get("msg")), api=api,
                                                 attempts=attempt, code=code)
                            if result["status"] == "rate_limited":
                                # Only a unit and numeric cap leave this provider diagnostic.
                                hint = re.search(r"每(分钟|小时|天|日)[^0-9]{0,32}([1-9][0-9]{0,6})\s*次", str(value.get("msg", "")))
                                if hint:
                                    result["rate_hint"] = {"period": {"分钟": "minute", "小时": "hour", "天": "day", "日": "day"}[hint[1]],
                                                           "maximum": int(hint[2])}
                        else:
                            data = value.get("data")
                            fields = data.get("fields") if isinstance(data, dict) else None
                            items = data.get("items") if isinstance(data, dict) else None
                            expected = requested.split(",")
                            if not isinstance(fields, list) or len(fields) != len(set(fields)) or set(fields) != set(expected) \
                                    or not isinstance(items, list) or len(items) > limit:
                                raise DataError("RESPONSE_SCHEMA")
                            if any(not isinstance(row, list) or len(row) != len(fields)
                                   or any(isinstance(v, (dict, list)) for v in row) for row in items):
                                raise DataError("RESPONSE_ROW_SCHEMA")
                            rows = [dict(zip(fields, row)) for row in items]
                            # Reaching a cap is not evidence of completeness.
                            page_limit = min(limit, TUSHARE_OBSERVED_PAGE_CAPS.get(api, limit))
                            truncated = len(rows) >= page_limit or response_has_continuation(value)
                            result = {"api": api, "status": "accepted_empty" if not rows else "accepted",
                                      "accepted": True, "attempts": attempt, "business_code": 0,
                                      "http_status": 200, "rows": rows, "row_count": len(rows),
                                      "at_limit": truncated, "response_sha256": _sha(raw),
                                      "request": {"api_name": api, "params": params, "fields": expected, "limit": limit}}
                            if offset is not None:
                                result["request"]["offset"] = offset
            except httpx.TimeoutException:
                result = _safe_error("network_timeout", api=api, attempts=attempt, http_status=status)
            except httpx.TransportError as exc:
                cause = exc
                tls = False
                for _ in range(8):
                    if isinstance(cause, ssl.SSLError):
                        tls = True
                        break
                    cause = getattr(cause, "__cause__", None)
                    if cause is None:
                        break
                result = _safe_error("tls_error" if tls else "network_error", api=api, attempts=attempt, http_status=status)
            except DataError as exc:
                result = _safe_error("response_unrecognized", api=api, attempts=attempt, http_status=status)
                result["diagnostic"] = exc.args[0]
            except (ValueError, TypeError):
                result = _safe_error("response_unrecognized", api=api, attempts=attempt, http_status=status)
            if result.get("http_status") in {401, 403, 429} or result["status"] not in {"rate_limited", "service_unavailable", "network_timeout", "network_error"}:
                break
            if attempt < self._attempts:
                self._sleep(min(2 ** (attempt - 1), 4))
        return result

    def probe(self) -> dict:
        requests = {
            "trade_cal": {"exchange": "SSE", "start_date": "20240102", "end_date": "20240102"},
            "stock_basic": {"ts_code": "600000.SH", "list_status": "L"},
            "daily": {"ts_code": "600000.SH", "trade_date": "20240102"},
            "adj_factor": {"ts_code": "600000.SH", "trade_date": "20240102"},
            "daily_basic": {"ts_code": "600000.SH", "trade_date": "20240102"},
            "stk_limit": {"ts_code": "600000.SH", "trade_date": "20240102"},
            "suspend_d": {"ts_code": "600000.SH", "trade_date": "20240102"},
            "namechange": {"ts_code": "600000.SH", "start_date": "20240101", "end_date": "20240102"},
            "dividend": {"ts_code": "600000.SH", "ann_date": "20240102"},
            "index_daily": {"ts_code": "000300.SH", "trade_date": "20240102"},
            "bak_basic": {"ts_code": "600000.SH", "trade_date": "20240102"},
            "bse_mapping": {"o_code": "430047.BJ"},
        }
        capabilities = {}
        for api, params in requests.items():
            response = self.request(api, params, limit=10)
            capabilities[api] = {k: v for k, v in response.items() if k not in {"rows", "request"}}
        return {"status": "checked", "endpoint": TUSHARE_ENDPOINT, "capabilities": capabilities,
                "coverage_verified": False,
                "credential_verified": any(item["accepted"] for item in capabilities.values()),
                "checked_at": datetime.now(timezone.utc).isoformat()}

    def representative_sample(self) -> dict:
        # Fixed, small, reproducible scope. Raw identifiers are vendor identifiers,
        # not silently promoted to historically stable securities.
        symbols = ("600000.SH", "000001.SZ", "430047.BJ")
        tables, receipts, issues = {}, [], []
        for symbol in symbols:
            for api in ("daily", "adj_factor", "stk_limit", "suspend_d", "dividend"):
                params = {"ts_code": symbol, "start_date": "20240102", "end_date": "20240112"}
                if api == "dividend":
                    params = {"ts_code": symbol, "ann_date": "20240102"}
                result = self.request(api, params, limit=100)
                tables[f"{api}:{symbol}"] = result.get("rows", [])
                receipts.append({k: v for k, v in result.items() if k != "rows"})
                if not result["accepted"]:
                    issues.append({"code": "INTERFACE_UNAVAILABLE", "api": api, "symbol": symbol, "status": result["status"]})
                elif result.get("at_limit"):
                    issues.append({"code": "POSSIBLE_TRUNCATION", "api": api, "symbol": symbol})
                elif not result["rows"] and api in {"daily", "adj_factor", "stk_limit"}:
                    issues.append({"code": "EXPECTED_MARKET_ROWS_MISSING", "api": api, "symbol": symbol})
        for exchange in ("SSE", "SZSE", "BSE"):
            result = self.request("trade_cal", {"exchange": exchange, "start_date": "20240102", "end_date": "20240112"}, limit=100)
            tables[f"trade_cal:{exchange}"] = result.get("rows", [])
            receipts.append({k: v for k, v in result.items() if k != "rows"})
            if not result["accepted"] or result.get("at_limit") or not result["rows"]:
                issues.append({"code": "CALENDAR_UNVERIFIED", "exchange": exchange})
        for status in ("L", "D", "P"):
            result = self.request("stock_basic", {"ts_code": "600000.SH", "list_status": status}, limit=10)
            tables[f"stock_basic:{status}"] = result.get("rows", [])
            receipts.append({k: v for k, v in result.items() if k != "rows"})
        mapping = self.request("bse_mapping", {"o_code": "430047.BJ"}, limit=10)
        tables["bse_mapping"] = mapping.get("rows", [])
        receipts.append({k: v for k, v in mapping.items() if k != "rows"})
        # A vendor's current alias may be required to retrieve historical rows.
        # Preserve it as a separate raw sample; never infer its effective date.
        mappings = [row for row in mapping.get("rows", []) if row.get("o_code") == "430047.BJ"]
        if mapping["accepted"] and not mapping.get("at_limit") and len(mappings) == 1 and re.fullmatch(r"[0-9]{6}\.BJ", str(mappings[0].get("n_code", ""))):
            current_code = mappings[0]["n_code"]
            alias_result = self.request("daily", {"ts_code": current_code, "start_date": "20240102", "end_date": "20240112"}, limit=100)
            tables[f"daily_vendor_alias:{current_code}"] = alias_result.get("rows", [])
            receipts.append({k: v for k, v in alias_result.items() if k != "rows"})
        issues.append({"code": "BSE_CODE_EFFECTIVE_DATE_UNPROVEN", "detail": "供应商映射中的 list_date 只是上市日，不是换码生效日；原代码与新代码样本分别保留。"})
        sample_coverage = {}
        for symbol in symbols:
            exchange = {"SH": "SSE", "SZ": "SZSE", "BJ": "BSE"}[symbol[-2:]]
            calendar_rows = tables.get(f"trade_cal:{exchange}", [])
            expected = {row["cal_date"] for row in calendar_rows if row.get("is_open") == 1}
            daily_rows = tables[f"daily:{symbol}"]
            observed = [row["trade_date"] for row in daily_rows]
            if len(observed) != len(set(observed)):
                issues.append({"code": "DUPLICATE_DAILY_DATE", "symbol": symbol})
            for api in ("daily", "adj_factor", "stk_limit", "suspend_d"):
                for row in tables[f"{api}:{symbol}"]:
                    if row.get("ts_code") != symbol or not isinstance(row.get("trade_date"), str) or not "20240102" <= row["trade_date"] <= "20240112":
                        issues.append({"code": "RESPONSE_OUTSIDE_REQUEST", "api": api, "symbol": symbol})
            missing = sorted(expected - set(observed))
            if missing:
                issues.append({"code": "MISSING_DAILY_NOT_ASSUMED_SUSPENSION", "symbol": symbol, "dates": missing})
            for api in ("adj_factor", "stk_limit"):
                available = {row["trade_date"] for row in tables[f"{api}:{symbol}"]}
                absent = sorted(set(observed) - available)
                if absent:
                    issues.append({"code": "DAILY_COMPANION_MISSING", "api": api, "symbol": symbol, "dates": absent})
            sample_coverage[symbol] = {"calendar_open_dates": sorted(expected), "daily_dates": sorted(set(observed)),
                                       "missing_daily_dates": missing, "daily_rows": len(daily_rows)}
        issues.extend({"code": code} for code in ["HISTORICAL_IDENTITY_UNVERIFIED", "HISTORICAL_RULES_UNVERIFIED",
                                                   "CORPORATE_ACTION_COMPLETENESS_UNVERIFIED", "UNIVERSE_COVERAGE_UNVERIFIED",
                                                   "SUSPENSION_COMPLETENESS_UNVERIFIED", "NOT_A_BACKTEST_SNAPSHOT"])
        return {"schema_version": "lqw-representative-sample-v1", "status": "sample_only", "evidence": "real_unverified",
                "scope": {"symbols": list(symbols), "start_date": "2024-01-02", "end_date": "2024-01-12"},
                "retrieved_at": datetime.now(timezone.utc).isoformat(), "sources": receipts, "tables": tables, "coverage": sample_coverage,
                "quality": {"complete": False, "issues": issues},
                "units": {"daily.prices": "CNY/unadjusted share", "daily.vol": "100 shares", "daily.amount": "1000 CNY"},
                "warning": "真实代表取数样本；历史身份、制度和公司行为未闭合，不可直接用于账户回测。"}


def historical_universe(securities: list[dict], day: str) -> list[str]:
    from .listing_intervals import checked_intervals, interval_at
    _day(day)
    seen, result = set(), []
    for security in securities:
        identity = security.get("security_id")
        if not isinstance(identity, str) or not identity or identity in seen:
            raise DataError("DUPLICATE_OR_INVALID_SECURITY_ID")
        seen.add(identity)
        listed = security.get("list_date")
        _day(listed)
        delisted = security.get("delist_date")
        if delisted:
            _day(delisted)
            if delisted < listed:
                raise DataError("INVALID_LISTING_INTERVAL")
        # Delist date is first date not eligible. Proven source semantics required.
        if interval_at(checked_intervals(security), day) is not None:
            result.append(identity)
    return sorted(result)


def resolve_code(aliases: list[dict], code: str, day: str) -> str:
    """A code map needs proven effective dates; listing date cannot substitute."""
    _day(day)
    matches = []
    for alias in aliases:
        if alias.get("code") != code:
            continue
        start, end = alias.get("effective_from"), alias.get("effective_to")
        if not start or not alias.get("source") or not alias.get("security_id"):
            raise DataError("UNPROVEN_CODE_EFFECTIVE_DATE")
        _day(start)
        if end:
            _day(end)
        if start <= day and (not end or day < end):
            matches.append(alias["security_id"])
    if len(matches) != 1:
        raise DataError("CODE_IDENTITY_MISSING_OR_AMBIGUOUS")
    return matches[0]


def coverage_report(snapshot: dict) -> dict:
    issues = []
    calendar = snapshot.get("calendar", [])
    if not isinstance(calendar, list) or not calendar or any(type(day) is not str for day in calendar) or calendar != sorted(set(calendar)):
        raise DataError("INVALID_CALENDAR")
    for day in calendar:
        _day(day)
    expected = {(day, identity) for day in calendar for identity in historical_universe(snapshot["securities"], day)}
    actual = set()
    for row in snapshot.get("bars", []):
        key = row.get("date"), row.get("security_id")
        if key in actual:
            issues.append({"code": "DUPLICATE_BAR", "date": key[0], "security_id": key[1]})
        actual.add(key)
        if key not in expected:
            issues.append({"code": "BAR_OUTSIDE_HISTORICAL_UNIVERSE", "date": key[0], "security_id": key[1]})
        if type(row.get("suspended")) is not bool:
            issues.append({"code": "SUSPENSION_STATUS_UNKNOWN", "date": key[0], "security_id": key[1]})
        elif not row["suspended"]:
            try:
                prices = [Decimal(str(row[field])) for field in ("open", "high", "low", "close")]
                if any(not p.is_finite() or p <= 0 for p in prices) or not prices[2] <= min(prices[0], prices[3]) <= max(prices[0], prices[3]) <= prices[1]:
                    raise ValueError()
            except (KeyError, ValueError, ArithmeticError):
                issues.append({"code": "INVALID_OHLC", "date": key[0], "security_id": key[1]})
    for day, identity in sorted(expected - actual):
        issues.append({"code": "MISSING_BAR_NOT_SUSPENSION", "date": day, "security_id": identity})
    return {"complete": not issues, "issues": issues, "expected_rows": len(expected), "actual_rows": len(actual),
            "calendar_days": len(calendar), "start_date": calendar[0], "end_date": calendar[-1],
            "coverage_kind": "synthetic_fixture" if snapshot.get("evidence") == "synthetic" else "declared_universe_only"}


def make_demo_snapshot() -> dict:
    rng = random.Random(20261004)
    start, end = date(2012, 1, 2), date(2016, 12, 30)
    days = []
    while start <= end:
        if start.weekday() < 5:
            days.append(start.isoformat())
        start += timedelta(days=1)
    securities = [{"security_id": f"DEMO_{market}", "code": f"SYN-{market}", "board": f"synthetic_{market.lower()}",
                   "list_date": "2012-01-02", "delist_date": None, "name": f"合成证券 {market}"} for market in ("SH", "SZ", "BJ")]
    bars, prices = [], [Decimal("20"), Decimal("35"), Decimal("50")]
    for i, day in enumerate(days):
        for j, security in enumerate(securities):
            opening = (prices[j] * Decimal(str(1 + rng.uniform(-0.007, 0.007)))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            closing = (opening * Decimal(str(1 + 0.00015 + 0.007 * math.sin(i / (17 + j * 3)) + rng.uniform(-0.008, 0.008)))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            bars.append({"date": day, "security_id": security["security_id"], "open": str(opening),
                         "high": str(max(opening, closing) + Decimal("0.12")), "low": str(min(opening, closing) - Decimal("0.12")),
                         "close": str(closing), "volume": 1000000 + rng.randrange(300000), "suspended": False,
                         "limit_up": str((prices[j] * Decimal("1.1")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
                         "limit_down": str((prices[j] * Decimal("0.9")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
                         "known_at": day + "T15:00:00+08:00"})
            prices[j] = closing
    snapshot = {"schema_version": SCHEMA_VERSION, "evidence": "synthetic", "price_basis": "raw", "volume_unit": "shares", "calendar": days,
                "securities": securities, "bars": bars, "rules": [{"effective_from": days[0], "effective_to": None,
                    "board": item["board"], "buy_min": 100, "buy_step": 100, "sell_step": 1, "stamp_tax_sell": "0.001",
                    "transfer_fee": "0.00001", "t_plus": 1, "price_tick": "0.01", "evidence": "synthetic"} for item in securities],
                "corporate_actions": [], "benchmark_kind": "synthetic_price_index", "benchmark": [{"date": day, "close": f"{1000 * (1.00012 ** i) * (1 + 0.025 * math.sin(i / 30)):.6f}"} for i, day in enumerate(days)],
                "source": {"kind": "synthetic", "seed": 20261004, "generator": "lqw-demo-v1"},
                "warnings": ["全部价格、工作日日历、证券、板块和费率均为合成测试假设，不是历史市场事实。", "仅覆盖 3 个虚构证券和 2012—2016 年合成日期，不能证明全市场覆盖。"]}
    snapshot["quality"] = coverage_report(snapshot)
    snapshot["coverage"] = {"start_date": days[0], "end_date": days[-1], "securities": len(securities), "rows": len(bars)}
    snapshot = _normalise(snapshot)
    snapshot["id"] = _sha(canonical(snapshot))
    return snapshot


def _normalise(snapshot):
    copied = _decode(canonical(snapshot))
    copied.pop("id", None)
    if copied.get("schema_version", SCHEMA_VERSION) != SCHEMA_VERSION:
        raise DataError("SNAPSHOT_VERSION_UNSUPPORTED")
    copied["schema_version"] = SCHEMA_VERSION
    if copied.get("evidence") not in {"synthetic", "real_unverified", "verified", "research_model"}:
        raise DataError("SNAPSHOT_EVIDENCE_INVALID")
    for table in ("bars", "benchmark"):
        rows = copied.get(table, [])
        if type(rows) is not list or any(type(row) is not dict for row in rows):
            raise DataError("SNAPSHOT_TABLE_INVALID")
        fields = sorted({field for row in rows for field in row})
        copied[table] = sorted([{field: row.get(field) for field in fields} for row in rows], key=lambda row: (row["date"], row.get("security_id", "")))
        for row in copied[table]:
            _day(row["date"])
    return copied


def _checked_path(root: Path, relative: str) -> Path:
    if not isinstance(relative, str) or not relative or Path(relative).is_absolute() or any(p in {"..", ".", ""} for p in relative.split("/")):
        raise DataError("SNAPSHOT_PATH_INVALID")
    result = root
    if root.is_symlink():
        raise DataError("SNAPSHOT_SYMLINK_FORBIDDEN")
    for part in relative.split("/"):
        result = result / part
        if result.is_symlink():
            raise DataError("SNAPSHOT_SYMLINK_FORBIDDEN")
    return result


def write_snapshot(root: Path, snapshot: dict) -> dict:
    import pyarrow as pa
    import pyarrow.parquet as pq
    root = Path(root)
    if root.is_symlink():
        raise DataError("SNAPSHOT_SYMLINK_FORBIDDEN")
    root.mkdir(parents=True, exist_ok=True)
    normal = _normalise(snapshot)
    identity = _sha(canonical(normal))
    destination = root / identity
    if destination.exists():
        read_snapshot(root, identity)
        return {"id": identity, "path": str(destination), "existing": True}
    temporary = Path(tempfile.mkdtemp(prefix=".snapshot-", dir=root))
    try:
        metadata = {k: v for k, v in normal.items() if k not in {"bars", "benchmark"}}
        files = []
        for table_name in ("bars", "benchmark"):
            years = defaultdict(list)
            for row in normal[table_name]:
                years[row["date"][:4]].append(row)
            for year, rows in sorted(years.items()):
                relative = f"{table_name}/year={year}/part-000.parquet"
                path = temporary / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                pq.write_table(pa.Table.from_pylist(rows), path, compression="zstd", compression_level=3,
                               use_dictionary=False, write_statistics=True, version="2.6", row_group_size=65536)
                files.append({"path": relative, "sha256": _sha(path.read_bytes()), "bytes": path.stat().st_size,
                              "rows": len(rows), "table": table_name})
        manifest = {"schema_version": SCHEMA_VERSION, "id": identity, "metadata": metadata, "files": files,
                    "format": {"partition": "dataset/year", "compression": "zstd", "level": 3, "parquet_version": "2.6"}}
        with (temporary / "manifest.json").open("xb") as stream:
            stream.write(canonical(manifest))
            stream.flush()
            os.fsync(stream.fileno())
        # Local single-worker writer; rename to existing nonempty dir must fail.
        try:
            temporary.rename(destination)
        except FileExistsError:
            read_snapshot(root, identity)
            shutil.rmtree(temporary)
        read_snapshot(root, identity)
        return {"id": identity, "path": str(destination), "existing": False}
    except Exception:
        if temporary.exists():
            shutil.rmtree(temporary)
        raise


class SnapshotReader:
    """Repeatable bounded-memory snapshot access; filters never change identity.

    A complete physical/logical verification is cached only while inode, size,
    mtime and ctime are unchanged. Iteration checks those fingerprints again.
    """
    MAX_MANIFEST = 64 * 1024**2
    MAX_ROW_GROUP = 128 * 1024**2

    def __init__(self, root, snapshot_id):
        if not isinstance(snapshot_id, str) or not re.fullmatch(r"[a-f0-9]{64}", snapshot_id):
            raise DataError("SNAPSHOT_ID_INVALID")
        self.root, self.identity = Path(root), snapshot_id
        self.directory = _checked_path(self.root, snapshot_id)
        path = _checked_path(self.directory, "manifest.json")
        if not path.is_file() or path.stat().st_size > self.MAX_MANIFEST:
            raise DataError("SNAPSHOT_MANIFEST_INVALID")
        self._manifest = _decode(path.read_bytes())
        if (type(self._manifest) is not dict or self._manifest.get("schema_version") != SCHEMA_VERSION
                or self._manifest.get("id") != snapshot_id or type(self._manifest.get("metadata")) is not dict
                or type(self._manifest.get("files")) is not list):
            raise DataError("SNAPSHOT_MANIFEST_INVALID")
        self._metadata = _decode(canonical(self._manifest["metadata"]))
        if self._metadata.get("schema_version") != SCHEMA_VERSION or self._metadata.get("evidence") not in {"synthetic", "real_unverified", "verified", "research_model"} or {"id", "bars", "benchmark"} & set(self._metadata):
            raise DataError("SNAPSHOT_METADATA_INVALID")
        self._files, seen = {"bars": [], "benchmark": []}, set()
        for item in self._manifest["files"]:
            if type(item) is dict and isinstance(item.get("path"), str):
                _checked_path(self.directory, item["path"])
            if (type(item) is not dict or item.get("table") not in self._files
                    or not isinstance(item.get("path"), str)
                    or not re.fullmatch(r"(bars|benchmark)/year=\d{4}/part-\d+\.parquet", item["path"])
                    or item["path"].split("/")[0] != item["table"] or item["path"] in seen
                    or type(item.get("bytes")) is not int or item["bytes"] < 12
                    or type(item.get("rows")) is not int or item["rows"] < 0
                    or not re.fullmatch(r"[a-f0-9]{64}", str(item.get("sha256")))):
                raise DataError("SNAPSHOT_FILE_LIST_INVALID")
            seen.add(item["path"])
            self._files[item["table"]].append(item)
        for items in self._files.values():
            items.sort(key=lambda item: item["path"])
        self._declared = seen | {"manifest.json"}
        self._verified = None
        self._fingerprints = None
        self._input_hash = None
        self._manifest_fingerprint = self._fingerprint(path)

    @staticmethod
    def _fingerprint(path):
        stat = path.stat()
        return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)

    @property
    def metadata(self):
        return {**_decode(canonical(self._metadata)), "id": self.identity}

    @property
    def input_hash(self):
        self.verify()
        return self._input_hash

    def _current_fingerprints(self):
        result, actual = {}, set()
        if self.root.is_symlink() or self.directory.is_symlink():
            raise DataError("SNAPSHOT_SYMLINK_FORBIDDEN")
        for entry in self.directory.rglob("*"):
            if entry.is_symlink():
                raise DataError("SNAPSHOT_SYMLINK_FORBIDDEN")
            if entry.is_file():
                relative = entry.relative_to(self.directory).as_posix()
                actual.add(relative)
                result[relative] = self._fingerprint(entry)
        if actual != self._declared:
            raise DataError("SNAPSHOT_UNLISTED_FILE")
        if result.get("manifest.json") != self._manifest_fingerprint:
            raise DataError("SNAPSHOT_CHANGED_DURING_READ")
        return result

    def _parquet(self, item):
        import pyarrow.parquet as pq
        path = _checked_path(self.directory, item["path"])
        if path.stat().st_size != item["bytes"]:
            raise DataError("SNAPSHOT_FILE_HASH_MISMATCH")
        with path.open("rb") as f:
            if f.read(4) != b"PAR1":
                raise DataError("SNAPSHOT_PARQUET_FOOTER")
            f.seek(-8, 2)
            footer = f.read(8)
        size = int.from_bytes(footer[:4], "little")
        if footer[4:] != b"PAR1" or size > 16 * 1024**2 or size + 12 > item["bytes"]:
            raise DataError("SNAPSHOT_PARQUET_FOOTER")
        parquet = pq.ParquetFile(path, thrift_string_size_limit=16 * 1024**2, thrift_container_size_limit=1_000_000)
        if parquet.metadata.num_rows != item["rows"]:
            raise DataError("SNAPSHOT_ROW_COUNT_MISMATCH")
        if "date" not in parquet.schema_arrow.names:
            raise DataError("SNAPSHOT_TABLE_INVALID")
        for index in range(parquet.metadata.num_row_groups):
            group = parquet.metadata.row_group(index)
            if (group.num_rows > 65536 or group.total_byte_size > self.MAX_ROW_GROUP
                    or sum(group.column(i).total_uncompressed_size for i in range(group.num_columns)) > self.MAX_ROW_GROUP):
                raise DataError("SNAPSHOT_ROW_GROUP_TOO_LARGE")
        return parquet

    def _iter_rows(self, table, start=None, end=None, security_ids=None, columns=None, batch_size=8192):
        previous = None
        for item in self._files[table]:
            year = item["path"].split("/")[1][5:]
            if (start and year < start[:4]) or (end and year > end[:4]):
                continue
            parquet = self._parquet(item)
            requested = None if columns is None else list(dict.fromkeys([*columns, "date", *( ["security_id"] if "security_id" in parquet.schema_arrow.names else [])]))
            if requested is not None and set(requested) - set(parquet.schema_arrow.names):
                raise DataError("SNAPSHOT_COLUMN_UNKNOWN")
            for batch in parquet.iter_batches(batch_size=batch_size, columns=requested):
                for row in batch.to_pylist():
                    day = row.get("date")
                    _day(day)
                    if day[:4] != year:
                        raise DataError("SNAPSHOT_PARTITION_DATE")
                    key = (day, row.get("security_id", ""))
                    if previous is not None and key < previous:
                        raise DataError("SNAPSHOT_ROW_ORDER")
                    previous = key
                    if (start and day < start) or (end and day > end) or (security_ids is not None and row.get("security_id") not in security_ids):
                        continue
                    yield row if columns is None else {field: row[field] for field in columns}

    def verify(self):
        before = self._current_fingerprints()
        if self._verified is not None and self._fingerprints == before:
            return dict(self._verified)
        for items in self._files.values():
            for item in items:
                h = hashlib.sha256()
                with _checked_path(self.directory, item["path"]).open("rb") as stream:
                    for block in iter(lambda: stream.read(1024**2), b""):
                        h.update(block)
                if h.hexdigest() != item["sha256"]:
                    raise DataError("SNAPSHOT_FILE_HASH_MISMATCH")
                self._parquet(item)
        # Build exactly canonical(normalised_snapshot), and its legacy
        # canonical(snapshot_with_id), while retaining only one Arrow batch.
        logical, full = hashlib.sha256(), hashlib.sha256()
        logical.update(b"{")
        full.update(b"{")
        logical_count = full_count = 0
        rows = {}
        for key in sorted(set(self._metadata) | {"bars", "benchmark", "id"}):
            prefix = canonical(key) + b":"
            targets = [full] if key == "id" else [logical, full]
            if key != "id":
                if logical_count:
                    logical.update(b",")
                logical_count += 1
            if full_count:
                full.update(b",")
            full_count += 1
            for h in targets:
                h.update(prefix)
            if key in {"bars", "benchmark"}:
                for h in targets:
                    h.update(b"[")
                count, fields = 0, None
                for row in self._iter_rows(key):
                    current_fields = set(row)
                    if fields is None:
                        fields = current_fields
                    elif fields != current_fields:
                        raise DataError("SNAPSHOT_TABLE_FIELDS")
                    raw = canonical(row)
                    for h in targets:
                        if count:
                            h.update(b",")
                        h.update(raw)
                    count += 1
                for h in targets:
                    h.update(b"]")
                rows[key] = count
            else:
                raw = canonical(self.identity if key == "id" else self._metadata[key])
                for h in targets:
                    h.update(raw)
        logical.update(b"}")
        full.update(b"}")
        if logical.hexdigest() != self.identity:
            raise DataError("SNAPSHOT_CONTENT_HASH_MISMATCH")
        if before != self._current_fingerprints():
            raise DataError("SNAPSHOT_CHANGED_DURING_READ")
        self._fingerprints = before
        self._input_hash = full.hexdigest()
        self._verified = {"snapshot_id": self.identity, "logical_sha256": self.identity,
                          "files_verified": sum(len(items) for items in self._files.values()), "rows": rows}
        return dict(self._verified)

    def iter_rows(self, table="bars", start=None, end=None, security_ids=None, columns=None, batch_size=8192):
        if table not in self._files or type(batch_size) is not int or not 1 <= batch_size <= 65536:
            raise DataError("SNAPSHOT_ITERATOR_OPTIONS")
        if start is not None:
            _day(start)
        if end is not None:
            _day(end)
        if start and end and start > end:
            raise DataError("SNAPSHOT_ITERATOR_OPTIONS")
        if columns is not None and (type(columns) not in {list, tuple} or any(not isinstance(x, str) for x in columns) or len(set(columns)) != len(columns)):
            raise DataError("SNAPSHOT_ITERATOR_OPTIONS")
        if security_ids is not None:
            if type(security_ids) not in {list, tuple, set, frozenset} or any(not isinstance(x, str) for x in security_ids):
                raise DataError("SNAPSHOT_ITERATOR_OPTIONS")
            security_ids = frozenset(security_ids)
        self.verify()
        if security_ids is not None and not security_ids:
            return
        try:
            yield from self._iter_rows(table, start, end, security_ids, columns, batch_size)
        finally:
            if self._fingerprints != self._current_fingerprints():
                raise DataError("SNAPSHOT_CHANGED_DURING_READ")

    def iter_days(self, start=None, end=None, batch_size=8192):
        rows = iter(self.iter_rows(start=start, end=end, batch_size=batch_size))
        pending = next(rows, None)
        for day in self._metadata.get("calendar", []):
            if (start and day < start) or (end and day > end):
                continue
            batch = []
            while pending is not None and pending["date"] == day:
                batch.append(pending)
                pending = next(rows, None)
            if pending is not None and pending["date"] < day:
                raise DataError("SNAPSHOT_BAR_OUTSIDE_CALENDAR")
            yield day, batch
        if pending is not None:
            raise DataError("SNAPSHOT_BAR_OUTSIDE_CALENDAR")


def open_snapshot(root: Path, snapshot_id: str) -> SnapshotReader:
    return SnapshotReader(root, snapshot_id)


def read_snapshot(root: Path, snapshot_id: str) -> dict:
    """Compatibility for small inputs; large consumers should use open_snapshot."""
    reader = open_snapshot(root, snapshot_id)
    reader.verify()
    return {**reader.metadata, "bars": list(reader.iter_rows("bars")), "benchmark": list(reader.iter_rows("benchmark"))}


def write_snapshot_stream(root, metadata, tables, *, schemas=None, batch_size=8192, max_rows=50_000_000, cancel=None):
    """Publish sorted table iterators without collecting the market in Python.

    Each table is an iterable or zero-argument iterator factory. Rows must have
    a fixed set of fields and be ordered by (date, security_id). No source row,
    missing field, or evidence level is silently inferred by this writer.
    """
    import pyarrow as pa
    import pyarrow.parquet as pq

    if type(metadata) is not dict or {"id", "bars", "benchmark"} & set(metadata) or set(tables) != {"bars", "benchmark"}:
        raise DataError("SNAPSHOT_STREAM_CONTRACT")
    normal_meta = _normalise({**metadata, "bars": [], "benchmark": []})
    normal_meta = {key: value for key, value in normal_meta.items() if key not in {"bars", "benchmark"}}
    if type(batch_size) is not int or not 1 <= batch_size <= 65536 or type(max_rows) is not int or max_rows < 1:
        raise DataError("SNAPSHOT_STREAM_BUDGET")
    root = Path(root)
    if root.is_symlink():
        raise DataError("SNAPSHOT_SYMLINK_FORBIDDEN")
    root.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=".snapshot-", dir=root))
    digest, files, total = hashlib.sha256(), [], 0
    writer = None
    try:
        digest.update(b"{")
        for position, key in enumerate(sorted(set(normal_meta) | {"bars", "benchmark"})):
            if position:
                digest.update(b",")
            digest.update(canonical(key) + b":")
            if key not in tables:
                digest.update(canonical(normal_meta[key]))
                continue
            digest.update(b"[")
            source = tables[key]() if callable(tables[key]) else tables[key]
            buffer, previous, fields, count, year, file_rows = [], None, None, 0, None, 0
            table_schema = (schemas or {}).get(key)
            path = None

            def flush():
                nonlocal writer, table_schema, file_rows
                if not buffer:
                    return
                table = pa.Table.from_pylist(buffer, schema=table_schema)
                if table_schema is None:
                    table_schema = table.schema
                if writer is None:
                    writer = pq.ParquetWriter(path, table_schema, version="2.6", compression="zstd", compression_level=3,
                                              use_dictionary=False, write_statistics=True, data_page_version="1.0")
                writer.write_table(table, row_group_size=batch_size)
                file_rows += len(buffer)
                buffer.clear()

            def close_part():
                nonlocal writer, file_rows
                flush()
                if writer is None:
                    return
                writer.close()
                writer = None
                with path.open("rb") as f:
                    os.fsync(f.fileno())
                    h = hashlib.sha256()
                    for block in iter(lambda: f.read(1024**2), b""):
                        h.update(block)
                files.append({"path": path.relative_to(temporary).as_posix(), "sha256": h.hexdigest(),
                              "bytes": path.stat().st_size, "rows": file_rows, "table": key})
                path.chmod(0o444)
                file_rows = 0

            for row in source:
                if total % batch_size == 0 and cancel is not None and cancel():
                    raise DataError("SNAPSHOT_CANCELLED")
                if type(row) is not dict or type(row.get("date")) is not str:
                    raise DataError("SNAPSHOT_TABLE_INVALID")
                _day(row["date"])
                order = (row["date"], row.get("security_id", ""))
                if previous is not None and order < previous:
                    raise DataError("SNAPSHOT_ROW_ORDER")
                previous = order
                if fields is None:
                    fields = set(row)
                elif set(row) != fields:
                    raise DataError("SNAPSHOT_TABLE_FIELDS")
                if row["date"][:4] != year:
                    close_part()
                    year = row["date"][:4]
                    path = temporary / key / ("year=" + year) / "part-000.parquet"
                    path.parent.mkdir(parents=True, exist_ok=True)
                if count:
                    digest.update(b",")
                digest.update(canonical(row))
                buffer.append(row)
                count += 1
                total += 1
                if total > max_rows:
                    raise DataError("SNAPSHOT_ROW_BUDGET")
                if len(buffer) >= batch_size:
                    flush()
            close_part()
            digest.update(b"]")
        digest.update(b"}")
        identity = digest.hexdigest()
        manifest = {"schema_version": SCHEMA_VERSION, "id": identity, "metadata": normal_meta, "files": files,
                    "format": {"partition": "dataset/year", "compression": "zstd", "level": 3, "parquet_version": "2.6",
                               "data_page_version": "1.0", "row_group_size": batch_size, "use_dictionary": False}}
        with (temporary / "manifest.json").open("xb") as f:
            f.write(canonical(manifest))
            f.flush()
            os.fsync(f.fileno())
        destination = root / identity
        existed = destination.exists()
        if existed:
            open_snapshot(root, identity).verify()
            shutil.rmtree(temporary)
        else:
            temporary.rename(destination)
            directory_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
            open_snapshot(root, identity).verify()
        return {"id": identity, "path": str(destination), "existing": existed, "metadata": normal_meta, "files": files}
    finally:
        if writer is not None:
            writer.close()
        if temporary.exists():
            shutil.rmtree(temporary)
