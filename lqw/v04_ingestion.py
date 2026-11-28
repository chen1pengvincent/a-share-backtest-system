"""Bounded Tushare refreshes with immutable raw receipts and observed availability.

A refresh never invents publication time or promotes old seed observations. The
seed provides identity scope and explicitly effective execution contracts only.
"""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from . import _filelock as fcntl
import hashlib
import json
import os
import re
import uuid

from .contracts import ResearchBlocked, decimal, iso_date
from .v04_execution import _rule
from .data import API_FIELDS, TushareClient, _decode, response_has_continuation
from .security import Keychain
from .store import canonical, digest
from .v04_inputs import ZONE, cutoff, timestamp
from .v04_corporate import normalize_dividend_rows, merge_actions, mechanical_reference
from .corporate_scope import apply_scope_reviews
from .corporate_price_review import apply_price_reviews
from .v04_price_limits import validate_low_price_policy
from . import multiyear_provider as shared_provider
from .research_fields import DAILY_BASIC_API_FIELDS, DAILY_BASIC_FIELDS, daily_basic_values

FIELDS = {**API_FIELDS, "daily_basic": DAILY_BASIC_API_FIELDS}
LIMITS = {"trade_cal": 10000, "stock_basic": 6000, "daily": 6000, "adj_factor": 6000,
          "daily_basic": 6000, "stk_limit": 6000, "stock_st": 1000, "suspend_d": 5000, "dividend": 2000}


def normalize_config(value):
    required = {"name", "source_family", "seed_dataset_id", "security_map", "history_sessions", "max_requests", "refresh_time"}
    if not isinstance(value, dict) or not required <= set(value) or set(value) - required - {"provider_budget_programme"}:
        raise ResearchBlocked("v04_update_config", "更新配置须明确名称、固定来源、证券范围、种子资料、回看窗口、累计请求上限及更新时间。")
    result = deepcopy(value)
    if "provider_budget_programme" in result and result["provider_budget_programme"] != shared_provider.PROGRAMME:
        raise ResearchBlocked("v04_update_budget", "更新须绑定已有共用请求总账，不能登记另一份额度。")
    if any(not isinstance(result[k], str) or not result[k].strip() or len(result[k]) > 256 for k in ("name", "source_family", "seed_dataset_id")):
        raise ResearchBlocked("v04_update_config", "更新名称、来源和种子资料身份不能为空。")
    for key, maximum in (("history_sessions", 120), ("max_requests", 500)):
        if type(result[key]) is not int or not 1 <= result[key] <= maximum:
            raise ResearchBlocked("v04_update_budget", "回看窗口须为1至120个交易日，累计请求上限须为1至500。")
    if not isinstance(result["refresh_time"], str) or not re.fullmatch(r"(?:1[5-9]|20):[0-5]\d|21:[0-2]\d", result["refresh_time"]):
        raise ResearchBlocked("v04_update_time", "自动更新时间须为上海时间15:00至21:29。")
    mapping = result["security_map"]
    if not isinstance(mapping, dict) or not mapping or len(mapping) > 10000 or any(not isinstance(sid, str) or not sid or not isinstance(code, str) or not re.fullmatch(r"\d{6}\.(SH|SZ)", code) for sid, code in mapping.items()) or len(set(mapping.values())) != len(mapping):
        raise ResearchBlocked("v04_update_scope", "须逐一指定沪深证券稳定身份与唯一供应商代码，不能从有行情的股票倒推范围。")
    result["security_map"] = dict(sorted(mapping.items()))
    return result


def save_update_config(store, value):
    from .v04_service import load_dataset
    config = normalize_config(value); seed = load_dataset(store, config["seed_dataset_id"])
    for sid, code in config["security_map"].items():
        if sid not in seed.securities or seed.securities[sid]["market"] != ("SSE" if code.endswith(".SH") else "SZSE"):
            raise ResearchBlocked("v04_update_identity", "更新证券必须属于已登记种子范围，且市场与供应商代码一致。")
        identities = [seed.securities[sid][key] for key in ("code", "ts_code", "provider_code") if seed.securities[sid].get(key) is not None]
        if any(existing != code for existing in identities):
            raise ResearchBlocked("v04_update_identity", "已登记证券代码与本次映射冲突。")
    payload = {"schema_version": "v04-update-config-1", "definition": config, "enabled": False, "automatic_adoption": False}
    return store.add_document("v04_update_config", payload, "v04-update-config-" + digest(payload))


def state(store):
    return {"configs": store.documents("v04_update_config"), "runs": store.documents("v04_update_run")}


def _now(clock):
    current = clock() if clock else datetime.now(ZONE)
    if not isinstance(current, datetime) or current.tzinfo is None:
        raise ResearchBlocked("v04_update_clock", "更新必须使用带时区的真实取得时钟。")
    return current.astimezone(ZONE)


def _date(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{8}", value):
        raise ValueError("date")
    return iso_date(value[:4] + "-" + value[4:6] + "-" + value[6:])


def _compact(day):
    return day.replace("-", "")


def observation_contract(day, refresh_time, call):
    """One exact request and fixed daily window, shared across workspaces."""
    from .historical_update import VERSION
    day = iso_date(day)
    if not isinstance(refresh_time,str) or not re.fullmatch(r"(?:1[5-9]|20):[0-5]\d|21:[0-2]\d",refresh_time):
        raise ResearchBlocked("v04_update_observation", "日常观察须使用配置中固定的刷新时刻。")
    after = datetime.fromisoformat(day + "T" + refresh_time + ":00").replace(tzinfo=ZONE).isoformat()
    plan = {"schema_version":VERSION,"programme_sha256":shared_provider.PROGRAMME,
        "observe_not_before":after,"reason":"v04_daily_fixed_refresh_window",
        "daily_refresh":{"business_date":day,"refresh_time":refresh_time},
        "requests":[{"provider":"tushare","request":deepcopy(call),"refresh":True}]}
    return {"schema_version":"v04-daily-observation-1","business_date":day,"refresh_time":refresh_time,
            "observe_not_before":after,"plan":plan,"id":digest(plan)}


def validate_observation_contract(value, call, *, day=None, refresh_time=None):
    if not isinstance(value,dict):
        raise ResearchBlocked("v04_update_observation", "日常观察合同缺失。")
    if (not isinstance(call,dict) or set(call) != {"api","params","limit","fields"}
            or call.get("api") not in LIMITS or call["fields"] != FIELDS[call["api"]]
            or call["limit"] != LIMITS[call["api"]]):
        raise ResearchBlocked("v04_update_observation", "日常观察必须绑定适配器规定的完整字段和行数上限。")
    expected = observation_contract(day or value.get("business_date"), refresh_time or value.get("refresh_time"), call)
    if value != expected:
        raise ResearchBlocked("v04_update_observation", "日常观察身份、固定时刻或精确请求不一致。")
    return expected


def _fresh_at(acquired_at, not_before):
    return acquired_at is not None and timestamp(acquired_at) >= timestamp(not_before)


def _observation_reusable(call, rows, security_map, day):
    """An accepted response is not necessarily the requested day's observation."""
    api, params = call["api"], call["params"]
    if api in {"daily", "adj_factor", "daily_basic", "stk_limit"}:
        required_date = params.get("trade_date", params.get("end_date", _compact(day)))
        required_codes = {params["ts_code"]} if params.get("ts_code") else set(security_map.values())
        observed = {row.get("ts_code") for row in rows if row.get("trade_date") == required_date}
        return bool(rows) and required_codes <= observed
    return bool(rows) or api in {"stock_basic", "stock_st", "suspend_d", "dividend"}


@contextmanager
def _job_lock(store, identity):
    folder = store.root / ".v04-update-locks"; folder.mkdir(exist_ok=True)
    if folder.is_symlink():
        raise ResearchBlocked("v04_update_path", "更新锁目录不能是符号链接。")
    fd = os.open(folder / (identity + ".lock"), os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ResearchBlocked("v04_update_running", "相同配置、日期和用途的更新仍在运行，未重复请求。") from None
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN); os.close(fd)


def _proof(receipt):
    return {"published_at": None, "publication_time_status": "unknown", "acquired_at": receipt["acquired_at"],
        "validated_at": receipt["validated_at"], "availability_evidence": {"kind": "observed_provider_response",
        "available_no_later_than": receipt["acquired_at"], "source_ref": receipt["raw_sha256"]}}


def validate_shared_receipt(payload, attempt, *, raw=None, expected_day=None, expected_refresh_time=None):
    """Portable proof of the shared reservation and exact cached observation."""
    receipt = payload.get("shared_provider_receipt")
    if not isinstance(receipt, dict):
        raise ResearchBlocked("v04_update_budget_proof", "共用额度回执缺失。")
    if (payload.get("request") != attempt["request"]
            or payload.get("request_key") != attempt.get("request_key")
            or attempt.get("request_key") != digest(attempt["request"])):
        raise ResearchBlocked("v04_update_budget_proof", "共用额度回执的精确请求与预留身份不一致。")
    call = {**attempt["request"], "provider": "tushare", "programme_sha256": shared_provider.PROGRAMME}
    observation = attempt.get("observation")
    if observation is not None:
        observation = validate_observation_contract(observation,attempt["request"],day=expected_day,refresh_time=expected_refresh_time)
        call["observation_version"] = observation["id"]
        if (payload.get("observation_id") != observation["id"]
                or timestamp(attempt["reserved_at"]) < timestamp(observation["observe_not_before"])
                or (payload.get("accepted") and not _fresh_at(payload.get("acquired_at"),observation["observe_not_before"]))):
            raise ResearchBlocked("v04_update_observation", "响应取得早于固定刷新时刻，或未绑定原观察。")
    if (receipt.get("call") != call or receipt.get("id") != digest({k:v for k,v in receipt.items() if k != "id"})
            or type(receipt.get("attempt")) is not int or receipt["attempt"] <= 0
            or timestamp(receipt["started_at"]) > timestamp(receipt["finished_at"])
            or timestamp(receipt["finished_at"]) != timestamp(payload["acquired_at"])
            or timestamp(payload["acquired_at"]) > timestamp(payload["validated_at"])
            or receipt.get("body_sha256") != payload.get("raw_sha256")
            or receipt.get("body_path") != "bodies/" + str(payload.get("raw_sha256")) + ".bin"):
        raise ResearchBlocked("v04_update_budget_proof", "共用额度回执与原请求、原件或实际取得时点不一致。")
    if payload.get("accepted") and (not receipt.get("result", {}).get("accepted")
            or receipt["result"].get("rows") != payload["rows"]):
        raise ResearchBlocked("v04_update_budget_proof", "共用回执中的完整观察与更新结果不一致。")
    if raw is not None and (len(raw) != receipt.get("body_size") or hashlib.sha256(raw).hexdigest() != receipt["body_sha256"]):
        raise ResearchBlocked("v04_update_budget_proof", "共用额度回执绑定的响应原件已变化。")
    return receipt


def _validated_rows(raw, result, request):
    envelope = _decode(raw)
    if not isinstance(envelope, dict) or envelope.get("code") != 0 or result.get("accepted") is not True:
        raise ValueError("provider_rejected")
    data = envelope.get("data", {}); fields, items = data.get("fields"), data.get("items")
    if (fields != FIELDS[request["api"]].split(",") or not isinstance(items, list)
            or any(not isinstance(item, list) or len(item) != len(fields) for item in items)):
        raise ValueError("response_schema")
    rows = [dict(zip(fields, item)) for item in items]
    if result.get("rows") != rows or result.get("response_sha256") != hashlib.sha256(raw).hexdigest():
        raise ValueError("response_mismatch")
    if result.get("at_limit") or len(rows) >= request["limit"] or response_has_continuation(envelope):
        raise ValueError("response_truncated")
    keys = set(); api = request["api"]; params = request["params"]
    for row in rows:
        if api == "trade_cal":
            key = row.get("exchange"), row.get("cal_date")
            date = _date(row.get("cal_date"))
            if row.get("exchange") != params["exchange"] or row.get("is_open") not in (0, 1, "0", "1"):
                raise ValueError("calendar_identity")
        elif api == "stock_basic":
            key = (row.get("ts_code"),)
            if row.get("list_status") != params["list_status"]:
                raise ValueError("security_status")
            date = None
        elif api == "dividend":
            key = tuple(row.get(k) for k in ("ts_code", "end_date", "ann_date", "ex_date", "div_proc"))
            date_key = "imp_ann_date" if params.get("imp_ann_date") else "ann_date"
            date = _date(row[date_key])
        elif api in {"stock_st", "suspend_d"}:
            key = tuple(row.get(k) for k in ("ts_code", "trade_date", "type", "suspend_type", "suspend_timing")); date = _date(row["trade_date"])
        else:
            key = row.get("ts_code"), row.get("trade_date"); date = _date(row.get("trade_date"))
        if key in keys:
            raise ValueError("response_duplicate")
        keys.add(key)
        if params.get("ts_code") and row.get("ts_code") != params["ts_code"]:
            raise ValueError("security_identity")
        if date and params.get("trade_date") and _compact(date) != params["trade_date"]:
            raise ValueError("response_date")
        if date and params.get("ann_date") and _compact(date) != params["ann_date"]:
            raise ValueError("response_date")
        if date and params.get("imp_ann_date") and _compact(date) != params["imp_ann_date"]:
            raise ValueError("response_date")
        if date and params.get("start_date") and not params["start_date"] <= _compact(date) <= params["end_date"]:
            raise ValueError("response_range")
    return rows


def _contract(seed, sid, day, next_day, at):
    """Only expressly effective, evidenced contracts can supply future terms."""
    matches = []
    for item in seed.data.get("refresh_contracts", {}).get(sid, []):
        try:
            if not item["effective_from"] <= day <= (next_day or day) <= item["effective_to"]:
                continue
            evidence = item["rule_evidence"]; corporate = item["corporate_coverage"]
            for proof in (evidence, corporate):
                if not isinstance(proof.get("source_refs"), list) or not proof["source_refs"] or any(not isinstance(ref, str) or not ref for ref in proof["source_refs"]) or any(timestamp(proof[k]) > at for k in ("known_at", "acquired_at", "validated_at")) or not timestamp(proof["known_at"]) <= timestamp(proof["acquired_at"]) <= timestamp(proof["validated_at"]):
                    raise ValueError("evidence")
            if not corporate["start_date"] <= day <= (next_day or day) <= corporate["end_date"] or not isinstance(corporate["events"], list):
                continue
            _rule(item["rule"])
            limits = item["price_limits"]
            if limits["rounding"] != "ROUND_HALF_UP" or not 0 < decimal(limits["up_ratio"]) < 1 or not 0 < decimal(limits["down_ratio"]) < 1:
                continue
            validate_low_price_policy(limits.get("low_price_policy"), item["rule"]["price_tick"])
            for event in corporate["events"]:
                if set(event) != {"ex_date", "cash_per_share"} or decimal(event["cash_per_share"]) < 0:
                    raise ValueError("unsupported_action")
                iso_date(event["ex_date"])
            if len({event["ex_date"] for event in corporate["events"]}) != len(corporate["events"]):
                raise ValueError("duplicate_corporate_event")
            matches.append(deepcopy(item))
        except (KeyError, TypeError, ValueError):
            continue
    return matches[0] if len(matches) == 1 else None


def _suspension(records, *, daily_rows=()):
    """Full-day suspension and the 09:30 opening condition are distinct."""
    if not records:
        return False, False
    # An untimed S only identifies a halt. Multiple observed trade prices
    # disprove a full-session halt but say nothing about trading at 09:30.
    # A single-price bar can be the 09:25 auction before a 09:30 halt.
    # Keep that unknown separately, rather than discarding valid indicators
    # or treating the first trade after a morning halt as the opening auction.
    if (daily_rows and any(r.get("suspend_type") == "S" for r in records)
            and all(r.get("suspend_type") in {"S", "R"} and r.get("suspend_timing") in (None, "") for r in records)):
        observations = set()
        for row in daily_rows:
            try:
                values = tuple(Decimal(str(row[k])) for k in ("open", "high", "low", "close", "vol", "amount"))
            except (KeyError, TypeError, ValueError, ArithmeticError):
                break
            op, hi, lo, cl, vol, amount = values
            if not all(v.is_finite() and v > 0 for v in values) or not lo <= min(op, cl) <= max(op, cl) <= hi:
                break
            observations.add(values)
        else:
            if len(observations) == 1:
                return (False, None) if hi > lo else (None, None)
    opening, full_day, resumed, uncertain_full_day = False, False, False, False
    all_intervals = []
    clock_pattern = r"[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?"
    interval_pattern = rf"({clock_pattern})\s*[-—–~至]\s*({clock_pattern})"
    def clock_minutes(value):
        if not isinstance(value, str) or not re.fullmatch(clock_pattern, value):
            return None
        parts = list(map(int, value.split(":")))
        hour, minute, second = (*parts, 0) if len(parts) == 2 else parts
        return hour * 60 + minute + second / 60 if hour < 24 and minute < 60 and second < 60 else None
    for row in records:
        kind, timing = row.get("suspend_type"), row.get("suspend_timing")
        if kind not in {"S", "R"} or (timing is not None and not isinstance(timing, str)):
            return None, True
        if kind == "R":
            resumed = True
            if timing:
                minute = clock_minutes(timing)
                if minute is None:
                    return None, True
                opening |= minute > 570
            # A daily resumption flag with no interval means resumed this day.
            continue
        if not timing:
            full_day = True
            continue
        start_only = re.fullmatch(rf"\s*({clock_pattern})\s*[-—–~至]\s*", timing)
        if start_only:
            start = clock_minutes(start_only[1])
            if start is None:
                return None, True
            opening |= start <= 570
            # A post-opening start cannot cover the whole session. If it
            # starts at/before opening, the absent end leaves duration unknown.
            uncertain_full_day |= start <= 570
            continue
        intervals = [(clock_minutes(a), clock_minutes(b)) for a,b in re.findall(interval_pattern, timing)]
        residue = re.sub(interval_pattern, "", timing)
        if not intervals or residue.strip(" ,，;；、") or any(a is None or b is None or a >= b for a,b in intervals):
            return None, True
        opening |= any(a <= 570 < b for a,b in intervals)
        all_intervals.extend(intervals)
    merged = []
    for start, end in sorted(all_intervals):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    full_day |= (any(a <= 570 and b >= 690 for a,b in merged)
                 and any(a <= 780 and b >= 900 for a,b in merged))
    if full_day and resumed:
        # The response gives no ordering/version proof for a full-day stop
        # alongside resumption. Its row order cannot decide the market state.
        return None, True
    if uncertain_full_day and not full_day:
        return None, opening
    return (True, True) if full_day else (False, opening)


def _safe_number(value, *, positive=False, multiplier=1):
    try:
        number = decimal(value)
        if number < 0 or (positive and number == 0):
            return None
        return str(number * multiplier)
    except (TypeError, ValueError):
        return None


def run_update(store, config_id, day, *, purpose="signal", task_id=None, cancelled=None, _client_factory=None, _now=None):
    from .v04_service import load_dataset, save_dataset
    from .migration import seal_v04_files
    day = iso_date(day)
    if purpose not in {"signal", "opening"}:
        raise ResearchBlocked("v04_update_purpose", "更新用途须明确为收盘信号资料或旧计划开盘记账。")
    config_doc = store.get_document(config_id)
    if config_doc["kind"] != "v04_update_config":
        raise ResearchBlocked("v04_update_config", "找不到已保存的更新配置。")
    config = normalize_config(config_doc["definition"]); seed = load_dataset(store, config["seed_dataset_id"])
    started = globals()["_now"](_now)
    not_before = datetime.fromisoformat(day+"T"+config["refresh_time"]+":00").replace(tzinfo=ZONE).isoformat()
    if day > started.date().isoformat():
        raise ResearchBlocked("v04_update_future", "不能请求尚未发生的业务日期。")
    session_payload = {"schema_version": "v04-update-session-1", "config_id": config_id, "date": day,
        "purpose": purpose, "request_limit": config["max_requests"]}
    session_id = "v04-update-session-" + digest(session_payload)
    with _job_lock(store, session_id):
        store.add_document("v04_update_session", session_payload, session_id)
        receipts = {}; all_receipts = []; gaps = []; cancelled_flag = False; client = None; capture = []
        attempts = [r for r in store.documents("v04_update_attempt") if r["session_id"] == session_id]
        for receipt in store.documents("v04_update_receipt"):
            if (receipt["session_id"] == session_id and receipt["accepted"] and receipt.get("reusable", True)
                    and _fresh_at(receipt.get("acquired_at"),not_before)
                    and timestamp(receipt["validated_at"]) <= started
                    and receipt.get("observation_id") == observation_contract(day,config["refresh_time"],receipt["request"])["id"]
                    and _observation_reusable(receipt["request"], receipt["rows"], config["security_map"], day)):
                receipts[receipt["request_key"]] = receipt
        def raw_sink(raw, metadata):
            capture.append((raw, deepcopy(metadata), globals()["_now"](_now).isoformat()))
        def request(api, params):
            nonlocal client, cancelled_flag
            call = {"api": api, "params": params, "limit": LIMITS[api], "fields": FIELDS[api]}; key = digest(call)
            observation = observation_contract(day,config["refresh_time"],call)
            if key in receipts:
                receipt = receipts[key]
                raw = (store.root / receipt["raw_path"]).read_bytes()
                if hashlib.sha256(raw).hexdigest() != receipt["raw_sha256"]:
                    raise ResearchBlocked("v04_update_original", "已登记响应原件发生变化，停止重用。")
                all_receipts.append(receipt)
                return receipt
            if cancelled and cancelled():
                cancelled_flag = True; gaps.append({"code": "cancelled", "api": api}); return None
            reserved = globals()["_now"](_now)
            if reserved < timestamp(not_before):
                gaps.append({"code":"refresh_window_not_reached","api":api,"not_before":not_before}); return None
            if len(attempts) >= config["max_requests"]:
                gaps.append({"code": "request_budget_exhausted", "api": api}); return None
            attempt = {"schema_version": "v04-update-attempt-1", "session_id": session_id, "sequence": len(attempts),
                "request": call, "request_key": key, "reserved_at": reserved.isoformat(),"observation":observation}
            attempt = store.add_document("v04_update_attempt", attempt, "v04-update-attempt-" + digest(attempt)); attempts.append(attempt)
            capture.clear(); rows = []; accepted = False; status = "request_failed"; acquired = None; raw = None; shared = None
            try:
                if _client_factory is not None:
                    if client is None:
                        client = _client_factory(raw_sink=raw_sink, field_contract=FIELDS)
                    result = client.request(api, params, limit=call["limit"])
                    if len(capture) != 1:
                        raise ValueError("raw_response_missing")
                    raw, metadata, acquired = capture[0]
                    if any(metadata.get(k) != call[k] for k in ("api", "params", "limit", "fields")) or metadata.get("http_status") != 200:
                        raise ValueError("response_metadata")
                else:
                    from .historical_update import register_plan
                    with shared_provider.ledger() as (db, _):
                        registered = register_plan(db,observation["plan"])
                    if registered != observation["id"]:
                        raise ResearchBlocked("v04_update_observation", "共用观察登记身份不一致。")
                    output = store.root / ".v04-provider-cache"
                    shared = shared_provider.request_tushare(lambda: Keychain(store).get(),
                        {key:call[key] for key in ("api", "params", "limit")}, output, fields=FIELDS,
                        observation=observation["id"],
                        cache_acceptable=lambda prior: _fresh_at(prior.get("finished_at"),not_before)
                            and _observation_reusable(call, prior["result"]["rows"], config["security_map"], day))
                    acquired = shared["finished_at"]
                    if shared.get("body_path"):
                        raw = (output / shared["body_path"]).read_bytes()
                    result = shared.get("result", {})
                    if raw is None:
                        raise ValueError("raw_response_missing")
                rows = _validated_rows(raw, result, call); accepted = True; status = "accepted" if rows else "accepted_empty"
            except Exception:
                # Provider messages and credentials never enter durable diagnostics.
                if capture:
                    raw, _, acquired = capture[-1]
                status = "response_unusable" if raw is not None else "request_failed"
            validated = globals()["_now"](_now).isoformat()
            if raw is not None:
                from .migration import _no_credentials, MigrationError
                try:
                    decoded = _decode(raw)
                except (ValueError, UnicodeDecodeError):
                    decoded = None
                if decoded is not None:
                    try:
                        _no_credentials(decoded)
                    except MigrationError:
                        raw = None; accepted = False; rows = []; status = "unsafe_response_not_retained"
            if acquired and not ((shared is not None or timestamp(attempt["reserved_at"]) <= timestamp(acquired)) and timestamp(acquired) <= timestamp(validated)):
                accepted = False; rows = []; status = "clock_invalid"
            if accepted and not _fresh_at(acquired,not_before):
                accepted = False; rows = []; status = "observation_too_early"
            payload = {"schema_version": "v04-update-receipt-1", "session_id": session_id, "attempt_id": attempt["id"],
                "request_key": key, "request": call, "accepted": accepted, "status": status, "rows": rows,
                "rows_sha256": digest(rows), "acquired_at": acquired, "validated_at": validated,
                "raw_path": None, "raw_sha256": None, "observation_id":observation["id"],
                "reusable": accepted and _fresh_at(acquired,not_before) and _observation_reusable(call, rows, config["security_map"], day)}
            if raw is not None:
                sha = hashlib.sha256(raw).hexdigest(); folder = store.root / "v04-originals" / session_id / attempt["id"]
                folder.mkdir(parents=True, exist_ok=True); path = folder / (sha + ".bin")
                if any(p.is_symlink() for p in (folder, folder.parent, folder.parent.parent, path)):
                    raise ResearchBlocked("v04_update_path", "响应原件路径不能是符号链接。")
                if not path.exists():
                    with path.open("xb") as out:
                        out.write(raw); out.flush(); os.fsync(out.fileno())
                elif path.read_bytes() != raw:
                    raise ResearchBlocked("v04_update_original", "响应原件身份冲突。")
                payload.update(raw_path=path.relative_to(store.root).as_posix(), raw_sha256=sha)
            if shared is not None and raw is not None:
                payload["shared_provider_receipt"] = shared
                validate_shared_receipt(payload, attempt, raw=raw,expected_day=day,expected_refresh_time=config["refresh_time"])
            receipt = store.add_document("v04_update_receipt", payload, "v04-update-receipt-" + digest(payload))
            if raw is not None:
                store.register_files(receipt["id"], folder); seal_v04_files(store, receipt["id"])
            all_receipts.append(receipt)
            if accepted:
                if receipt["reusable"]:
                    receipts[key] = receipt
                return receipt
            gaps.append({"code": status, "api": api, "receipt_id": receipt["id"]}); return None
        dataset_id = None; coverage = {}; formal = False
        try:
            # Calendar is shared by all securities; request partitions scale with
            # dates when the universe exceeds the history window.
            start = (datetime.fromisoformat(day).date() - timedelta(days=config["history_sessions"] * 3 + 40)).isoformat()
            end = (datetime.fromisoformat(day).date() + timedelta(days=31)).isoformat()
            exchanges = sorted({seed.securities[sid]["market"] for sid in config["security_map"]})
            calendars = [request("trade_cal", {"exchange": market, "start_date": _compact(start), "end_date": _compact(end)}) for market in exchanges]
            calendar = []
            if all(calendars):
                sets = []
                for receipt in calendars:
                    dates = [_date(row["cal_date"]) for row in receipt["rows"]]
                    if set(dates) != {(datetime.fromisoformat(start).date() + timedelta(days=i)).isoformat() for i in range((datetime.fromisoformat(end).date() - datetime.fromisoformat(start).date()).days + 1)}:
                        gaps.append({"code": "calendar_range_incomplete"}); break
                    sets.append({_date(row["cal_date"]) for row in receipt["rows"] if str(row["is_open"]) == "1"})
                if len(sets) == len(calendars) and all(s == sets[0] for s in sets):
                    calendar = sorted(sets[0])
                else:
                    gaps.append({"code": "calendar_market_mismatch"})
            history = [date for date in calendar if date <= day][-config["history_sessions"]:]
            if day not in history or len(history) != config["history_sessions"]:
                gaps.append({"code": "history_calendar_insufficient"})
            else:
                bars = {}; basics = []; sts = None; suspensions = None; limits = None
                for api in ("daily", "adj_factor"):
                    calls = [{"ts_code": code, "start_date": _compact(history[0]), "end_date": _compact(day)} for code in config["security_map"].values()] if len(config["security_map"]) < len(history) else [{"trade_date": _compact(date)} for date in history]
                    for params in calls:
                        receipt = request(api, params)
                        if receipt:
                            for row in receipt["rows"]:
                                key = row["ts_code"], _date(row["trade_date"])
                                if key in bars and api in bars[key]:
                                    raise ResearchBlocked("v04_update_duplicate", "多个请求返回相同观察，不能静默覆盖。")
                                bars.setdefault(key, {})[api] = (row, receipt)
                for status in ("L", "D", "P"):
                    receipt = request("stock_basic", {"exchange": "", "list_status": status})
                    if receipt:
                        basics.append(receipt)
                basic = request("daily_basic", {"trade_date": _compact(day)})
                sts = request("stock_st", {"trade_date": _compact(day)})
                suspensions = request("suspend_d", {"trade_date": _compact(day)})
                limits = request("stk_limit", {"trade_date": _compact(day)})
                next_day = next((d for d in calendar if d > day), None)
                applicable_contracts = {sid: _contract(seed, sid, day, next_day if purpose == "signal" else day, min(cutoff(day), globals()["_now"](_now))) for sid in config["security_map"]}
                knowledge_dates = [timestamp(c["corporate_coverage"]["acquired_at"]).astimezone(ZONE).date().isoformat() for c in applicable_contracts.values() if c]
                scan_start = min([day, *knowledge_dates]); scan_days = (datetime.fromisoformat(day) - datetime.fromisoformat(scan_start)).days + 1
                dividend_scans = []
                if scan_days * 2 > config["max_requests"]:
                    gaps.append({"code": "corporate_scan_window_exceeds_request_budget"})
                    dividend_scans.append(None)
                    dividend_scans.append(request("dividend", {"ann_date": _compact(day)}))
                    dividend_scans.append(request("dividend", {"imp_ann_date": _compact(day)}))
                else:
                    for index in range(scan_days):
                        date = (datetime.fromisoformat(scan_start) + timedelta(days=index)).date().isoformat()
                        dividend_scans.append(request("dividend", {"ann_date": _compact(date)}))
                        dividend_scans.append(request("dividend", {"imp_ann_date": _compact(date)}))
                dividends_complete = all(dividend_scans)
                announced_events = [row for receipt in dividend_scans if receipt for row in receipt["rows"]]
                corporate_scope = sorted(config["security_map"])
                corporate_groups = [list(seed.iter_corporate_actions(securities=corporate_scope))]
                # A fresh response does not resolve an older incomplete event.
                # Keep the configured scope's originals and unresolved issues.
                corporate_issues = list(seed.iter_corporate_issues(securities=corporate_scope))
                corporate_no_distributions = list(seed.iter_corporate_no_distributions(securities=corporate_scope))
                for dividend_receipt in dividend_scans:
                    if not dividend_receipt:
                        continue
                    normalized = normalize_dividend_rows(dividend_receipt["rows"], security_map=config["security_map"],
                        source={"id": dividend_receipt["raw_sha256"], "receipt_id": dividend_receipt["id"], "evidence_kind": "recorded", **_proof(dividend_receipt)})
                    corporate_groups.append(normalized["actions"]); corporate_issues.extend(normalized["issues"])
                    corporate_no_distributions.extend(normalized.get("no_distributions", []))
                corporate_groups = [apply_price_reviews(group, seed.data.get("corporate_price_reviews", [])) for group in corporate_groups]
                merged_corporate = merge_actions(*corporate_groups)
                corporate_actions, scope_exclusions = apply_scope_reviews(merged_corporate["actions"], seed.data.get("corporate_scope_reviews", []))
                corporate_issues.extend(merged_corporate["issues"])
                scope_excluded_rows = {row["row_sha256"] for item in scope_exclusions for row in item["action"].get("raw_rows", [])}
                from .v04_corporate_evidence import issue_affects_market, issue_identity, MARKET_CHECK
                gaps.extend(issue for issue in corporate_issues if issue_affects_market(issue, day)
                    or (purpose == "signal" and next_day and issue_affects_market(issue, next_day)))
                historical_halts = {}
                missing_dates = sorted({date for code in config["security_map"].values() for date in history if date != day and not bars.get((code, date), {}).get("daily")})
                for date in missing_dates:
                    historical_halts[date] = request("suspend_d", {"trade_date": _compact(date)})
                securities = []; output = []
                for sid, code in config["security_map"].items():
                    security = {"security_id": sid, "market": seed.securities[sid]["market"], "code": code, "membership_status": "unknown"}
                    matches = [(r, receipt) for receipt in basics for r in receipt["rows"] if r["ts_code"] == code]
                    if len(matches) == 1 and len(basics) == 3:
                        r, receipt = matches[0]
                        expected = "SSE" if code.endswith(".SH") else "SZSE"
                        try:
                            if r["exchange"] != expected or r["symbol"] != code[:6]:
                                raise ValueError("security_identity")
                            security.update(name=r["name"], list_date=_date(r["list_date"]), delist_date=_date(r["delist_date"]) if r.get("delist_date") else None,
                                membership_status="known", membership_known_at=receipt["acquired_at"], list_known_at=receipt["acquired_at"],
                                delist_known_at=receipt["acquired_at"], source_refs=[receipt["raw_sha256"]])
                        except (KeyError, ValueError):
                            gaps.append({"code": "security_identity_unverified", "security_id": sid})
                    else:
                        gaps.append({"code": "membership_unverified", "security_id": sid})
                    securities.append(security)
                    contract = applicable_contracts[sid]
                    sid_actions = [action for action in corporate_actions if action["security_id"] == sid]
                    sid_issues = [issue for issue in corporate_issues if issue.get("security_id") in (None, sid)]
                    current_unresolved = not dividends_complete or not contract or any(issue_affects_market(issue, day) for issue in sid_issues)
                    future_unresolved = any(issue_affects_market(issue, next_day or day) for issue in sid_issues)
                    corporate_pending = current_unresolved
                    corporate_future_valid = dividends_complete and not future_unresolved
                    if contract:
                        for event in announced_events:
                            if digest(event) in scope_excluded_rows:
                                continue
                            if event["ts_code"] != code or event.get("div_proc") != "实施":
                                continue
                            ex_date = _date(event["ex_date"]) if event.get("ex_date") else None
                            relevant = ex_date is None or day <= ex_date <= (next_day or day)
                            expected_events = contract["corporate_coverage"]["events"]
                            known_cash = ex_date and any(e["ex_date"] == ex_date and decimal(e["cash_per_share"]) == decimal(event.get("cash_div_tax") or 0) for e in expected_events)
                            has_stock = any(decimal(event.get(k) or 0) != 0 for k in ("stk_div", "stk_bo_rate", "stk_co_rate"))
                            normalized_match = any(action["ex_date"] == ex_date for action in sid_actions)
                            unresolved_events = any(issue_affects_market(issue, ex_date or day) for issue in sid_issues)
                            if relevant and (has_stock or not known_cash) and (not normalized_match or unresolved_events):
                                corporate_pending = corporate_pending or ex_date is None or ex_date <= day
                                corporate_future_valid = False
                                gaps.append({"code": "new_corporate_announcement_requires_review", "security_id": sid})
                                break
                    if not contract:
                        gaps.append({"code": "effective_rule_or_corporate_coverage_missing", "security_id": sid})
                    for date in history:
                        pieces = bars.get((code, date), {}); raw_daily = pieces.get("daily")
                        if not raw_daily:
                            halted = historical_halts.get(date) if date != day else suspensions
                            matches_halt = [r for r in halted["rows"] if r["ts_code"] == code] if halted else []
                            if halted and _suspension(matches_halt)[0] is True:
                                output.append({"security_id": sid, "date": date, "suspended": True, "opening_blocked": True,
                                    "source_ref": halted["raw_sha256"], "revision": halted["id"], **_proof(halted), "field_times": {"suspended": _proof(halted)}})
                                continue
                            gaps.append({"code": "daily_missing", "security_id": sid, "date": date}); continue
                        r, receipt = raw_daily
                        row = {"security_id": sid, "date": date, **{k: _safe_number(r.get(k), positive=True) for k in ("open", "high", "low", "close")},
                            "volume": _safe_number(r.get("vol"), multiplier=100), "amount": _safe_number(r.get("amount"), multiplier=1000), "source_ref": receipt["raw_sha256"],
                            "revision": receipt["id"], **_proof(receipt), "field_times": {}}
                        if pieces.get("adj_factor"):
                            adj, proof = pieces["adj_factor"]; row.update(adj_factor=_safe_number(adj["adj_factor"], positive=True), adj_known_at=proof["acquired_at"])
                            row["field_times"]["adj_factor"] = _proof(proof)
                        else:
                            gaps.append({"code": "adj_factor_missing", "security_id": sid, "date": date})
                        if date == day:
                            current_actions = [action for action in sid_actions if action["ex_date"] == day]
                            row["corporate_action_pending"] = bool(current_actions) or corporate_pending
                            row["share_unit_changed"] = any(decimal(action["bonus_ratio"]) != 0 or decimal(action["retained_ratio"]) != 1 for action in current_actions)
                            corporate_refs = sorted({ref for action in current_actions for ref in action["source_refs"]}
                                | {receipt["raw_sha256"] for receipt in dividend_scans if receipt}
                                | set(contract["corporate_coverage"]["source_refs"] if contract else []))
                            if corporate_refs:
                                current_issue_ids = sorted({issue_identity(issue) for issue in sid_issues if issue_affects_market(issue, day)})
                                current_coverage = bool(contract) and dividends_complete and not (corporate_pending and not current_issue_ids)
                                row["corporate_action_check"] = {"schema_version": MARKET_CHECK, "date": day,
                                    "effect_revisions": sorted({action["revision_id"] for action in current_actions}),
                                    "unresolved": not current_coverage or bool(current_issue_ids), "source_refs": corporate_refs,
                                    "coverage_complete": current_coverage, "unresolved_issue_ids": current_issue_ids}
                                all_proofs = [_proof(receipt) for receipt in dividend_scans if receipt]
                                all_proofs.extend(source for action in current_actions for source in action["sources"])
                                if all_proofs:
                                    latest = max(all_proofs, key=lambda proof: timestamp(proof["acquired_at"]))
                                    for field in ("corporate_action_pending", "share_unit_changed", "corporate_action_check"):
                                        row["field_times"][field] = {key: latest[key] for key in ("published_at", "acquired_at", "validated_at", "availability_evidence", "publication_time_status") if key in latest}
                                        row["field_times"][field]["validated_at"] = max((proof["validated_at"] for proof in all_proofs), key=timestamp)
                            if basic:
                                found = [r for r in basic["rows"] if r["ts_code"] == code]
                                if len(found) == 1:
                                    if _safe_number(found[0].get("close"), positive=True) == row.get("close"):
                                        if found[0].get("circ_mv") is not None:
                                            row.update(circ_mv=_safe_number(found[0]["circ_mv"]), circ_mv_unit="wan_yuan", circ_mv_known_at=basic["acquired_at"])
                                            row["field_times"]["circ_mv"] = _proof(basic)
                                        row.update(daily_basic_values(found[0]))
                                        for field in DAILY_BASIC_FIELDS:
                                            row["field_times"][field] = _proof(basic)
                                    else:
                                        gaps.append({"code": "daily_basic_close_conflict", "security_id": sid})
                            if sts:
                                row["st"] = any(r["ts_code"] == code for r in sts["rows"]); row["field_times"]["st"] = _proof(sts)
                            if suspensions:
                                records = [r for r in suspensions["rows"] if r["ts_code"] == code]
                                row["suspended"], row["opening_blocked"] = _suspension(records, daily_rows=[r])
                                row["field_times"]["suspended"] = _proof(suspensions)
                                row["field_times"]["opening_blocked"] = _proof(suspensions)
                                if row["suspended"] is True:
                                    # A full-day halt conflicts with a reported OHLC.
                                    gaps.append({"code": "daily_suspension_conflict", "security_id": sid})
                                    row["suspended"] = None
                            if security["membership_status"] == "known":
                                row["delisting"] = bool(security.get("delist_date") and security["delist_date"] <= day)
                                row["field_times"]["delisting"] = _proof(matches[0][1])
                            if limits:
                                found = [r for r in limits["rows"] if r["ts_code"] == code]
                                if len(found) == 1 and all(found[0].get(k) is not None for k in ("up_limit", "down_limit")):
                                    row.update(limit_up=_safe_number(found[0]["up_limit"], positive=True), limit_down=_safe_number(found[0]["down_limit"], positive=True))
                                    for key in ("limit_up", "limit_down"):
                                        row["field_times"][key] = _proof(limits)
                            if contract and row.get("close"):
                                row["rule"] = contract["rule"]
                                row["rule_evidence"] = {**contract["rule_evidence"], "effective_from": contract["effective_from"], "effective_to": contract["effective_to"]}
                                row["rule_known_at"] = contract["rule_evidence"]["known_at"]
                                if purpose == "signal" and next_day and corporate_future_valid:
                                    next_actions = [action for action in sid_actions if action["ex_date"] == next_day]
                                    covered_dates = {action["ex_date"] for action in next_actions}
                                    cash = sum((decimal(e["cash_per_share"]) for e in contract["corporate_coverage"]["events"] if e["ex_date"] == next_day and e["ex_date"] not in covered_dates), Decimal(0))
                                    ref = decimal(row["close"]) - cash; tick = decimal(contract["rule"]["price_tick"])
                                    if ref > 0:
                                        adjusted = mechanical_reference(next_actions, ref, tick=tick,
                                            up_ratio=contract["price_limits"]["up_ratio"], down_ratio=contract["price_limits"]["down_ratio"],
                                            low_price_policy=contract["price_limits"].get("low_price_policy"))
                                        evidence = contract["rule_evidence"]; corp = contract["corporate_coverage"]
                                        event_sources = [source for action in next_actions for source in action["sources"]]
                                        row["next_session"] = {"execute_date": next_day, "rule": contract["rule"], **adjusted,
                                            "source_refs": [receipt["raw_sha256"], *evidence["source_refs"], *corp["source_refs"], *adjusted["source_refs"]],
                                            "corporate_action_policy": "explicit_implemented_events_and_complete_coverage" if next_actions else "explicit_cash_events_complete_in_declared_window",
                                            "dependency_sources": [{"id": ref, "role": role, **{k: proof[k] for k in ("known_at", "acquired_at", "validated_at")}}
                                                for role, proof in (("execution_rule", evidence), ("corporate_coverage", corp)) for ref in proof["source_refs"]] + [{**source, "known_at": source["acquired_at"], "role": "corporate_action"} for source in event_sources],
                                            **{k: max([receipt["acquired_at"] if k == "known_at" else receipt[k], evidence[k], corp[k], *[source["acquired_at"] if k == "known_at" else source[k] for source in event_sources]], key=timestamp) for k in ("known_at", "acquired_at", "validated_at")}}
                            required = ["circ_mv", "st", "suspended", "delisting", "rule", "limit_up", "limit_down"]
                            if purpose == "signal":
                                required.append("next_session")
                            for key in required:
                                if row.get(key) is None:
                                    gaps.append({"code": "field_missing", "security_id": sid, "date": day, "field": key})
                        for key in ("open", "high", "low", "close", "volume", "amount", "adj_factor"):
                            if row.get(key) is None:
                                gaps.append({"code": "invalid_or_missing_number", "security_id": sid, "date": date, "field": key})
                        if all(row.get(k) is not None for k in ("open", "high", "low", "close")) and not decimal(row["low"]) <= min(decimal(row["open"]), decimal(row["close"])) <= max(decimal(row["open"]), decimal(row["close"])) <= decimal(row["high"]):
                            gaps.append({"code": "ohlc_conflict", "security_id": sid, "date": date})
                            for key in ("open", "high", "low", "close"):
                                row[key] = None
                            row.pop("next_session", None)
                        output.append(row)
                data = {"name": config["name"] + " " + day + " " + purpose, "evidence_kind": "recorded", "source_family": config["source_family"],
                    "calendar": calendar, "calendar_coverage": {"verified": True, "exchanges": exchanges, "start_date": start, "end_date": end,
                        "source": [receipt["raw_sha256"] for receipt in calendars]}, "securities": securities, "bars": output,
                    "source_manifest": [{"id": r["raw_sha256"], "receipt_id": r["id"], **_proof(r)} for r in all_receipts if r["accepted"]],
                    "update_session_id": session_id, "refresh_contracts": deepcopy(seed.data.get("refresh_contracts", {})),
                    "corporate_actions": corporate_actions, "corporate_action_issues": corporate_issues,
                    "corporate_no_distributions": list({digest(item): item for item in corporate_no_distributions}.values()),
                    "corporate_scan_coverage": {"start_date": scan_start, "end_date": day, "complete": dividends_complete,
                        "date_fields": ["ann_date", "imp_ann_date"], "source_refs": [r["raw_sha256"] for r in dividend_scans if r]},
                    "scope": {"security_ids": list(config["security_map"]), "selection": "explicit_configured_scope", "whole_market_claimed": False}}
                if seed.data.get("corporate_scope_reviews"):
                    data["corporate_scope_reviews"] = deepcopy(seed.data["corporate_scope_reviews"])
                    data["corporate_scope_exclusions"] = list({digest(item):item for item in [*seed.data.get("corporate_scope_exclusions", []),*scope_exclusions]}.values())
                    scope_refs = {r["source_sha256"] for r in data["corporate_scope_reviews"]}
                    data["source_manifest"].extend(deepcopy(s) for s in seed.data.get("source_manifest", []) if s["id"] in scope_refs)
                if seed.data.get("corporate_price_reviews"):
                    data["corporate_price_reviews"] = deepcopy(seed.data["corporate_price_reviews"])
                    price_refs = {r["original_sha256"] for r in data["corporate_price_reviews"]}
                    retained_sources = {s["id"]:s for s in data["source_manifest"]}
                    retained_sources.update({s["id"]:deepcopy(s) for s in seed.data.get("source_manifest", []) if s["id"] in price_refs})
                    data["source_manifest"] = list(retained_sources.values())
                dataset_id = save_dataset(store, data)["id"]
                formal = not gaps and globals()["_now"](_now) <= cutoff(day) and timestamp(store.get_document(dataset_id)["created_at"]) <= cutoff(day) and all(timestamp(r["validated_at"]) <= cutoff(day) for r in all_receipts if r["accepted"])
                coverage = {"expected_securities": len(securities), "expected_daily_rows": len(securities) * len(history),
                    "daily_rows": len(output), "expected_history_sessions": config["history_sessions"], "calendar_sessions": len(history)}
        except (ResearchBlocked, ValueError, KeyError, TypeError):
            gaps.append({"code": "normalization_blocked"})
        finally:
            if client is not None:
                client.close()
        finished = globals()["_now"](_now).isoformat()
        payload = {"schema_version": "v04-update-run-1", "session_id": session_id, "config_id": config_id, "date": day, "purpose": purpose,
            "status": "cancelled" if cancelled_flag else "completed" if dataset_id and not gaps else "partial" if dataset_id else "blocked",
            "dataset_id": dataset_id, "coverage": coverage, "gaps": gaps, "request_count": len(attempts), "request_limit": config["max_requests"],
            "receipt_ids": list(dict.fromkeys(r["id"] for r in all_receipts)), "source_refs": sorted({r["raw_sha256"] for r in all_receipts if r["raw_sha256"]}),
            "acquired_at": max((r["acquired_at"] for r in all_receipts if r["acquired_at"]), default=None, key=timestamp),
            "validated_at": finished, "formal_signal_eligible": formal and purpose == "signal" and timestamp(finished) <= cutoff(day), "automatic_adoption": False, "task_id": task_id,
            "run_nonce": uuid.uuid4().hex}
        return store.add_document("v04_update_run", payload, "v04-update-run-" + digest(payload))
