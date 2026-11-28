"""Explicit v0.4 scheduling from locally registered, recorded input versions.

No download, source switch, launchd installation or notification occurs merely
by importing this module. Every automatic action retains an immutable record.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta
from collections import OrderedDict
import hashlib
import json
import os
from pathlib import Path
import plistlib
import subprocess
import threading
import time as monotonic_time
import uuid
from types import SimpleNamespace

from .contracts import ResearchBlocked, iso_date
from .store import digest
from .v04_inputs import ZONE, cutoff, timestamp
from .v04_execution import get_account, recover_publications, _Runtime
from .scheduler import _launchctl


def _now(value=None):
    result = value or datetime.now(ZONE)
    if not isinstance(result, datetime) or result.tzinfo is None:
        raise ResearchBlocked("v04_schedule_clock", "自动检查须使用带时区的服务端时刻。")
    return result.astimezone(ZONE)


def _current(store):
    latest = {}
    for value in store.iter_documents("v04_schedule"):
        key = value["account_id"]
        if key not in latest or (value["sequence"], value["id"]) > (latest[key]["sequence"], latest[key]["id"]):
            latest[key] = value
    return latest


def configure_schedule(store, account_id, value, *, now=None):
    """Authenticated explicit user action; `now` is internal/test-only."""
    if not isinstance(value, dict) or set(value) - {"enabled", "source_family", "reason", "start_date", "signal_end_date", "end_date", "update_config_id"}:
        raise ResearchBlocked("v04_schedule_config", "自动计划只接受启停、固定来源家族、起止日、更新配置和操作原因。")
    if type(value.get("enabled")) is not bool or not isinstance(value.get("reason"), str) or not value["reason"].strip():
        raise ResearchBlocked("v04_schedule_config", "请明确开启或关闭自动计算，并保存操作原因。")
    family = value.get("source_family")
    if not isinstance(family, str) or not family.strip() or len(family) > 128:
        raise ResearchBlocked("v04_schedule_source", "必须明确选择固定资料来源家族。")
    current = _now(now)
    update_config_id = value.get("update_config_id")
    if update_config_id is not None:
        update = store.get_document(update_config_id)
        if update["kind"] != "v04_update_config" or update["definition"]["source_family"] != family:
            raise ResearchBlocked("v04_schedule_update", "自动更新配置必须属于选定资料来源，不能隐式切换来源。")
    with store.freeze():
        account = get_account(store, account_id)
        if account["mode"] != "live":
            raise ResearchBlocked("v04_schedule_mode", "自动日常计划只接受正式模拟账户，历史回放请用研究入口。")
        binding = store.get_document("v04-binding-" + digest(account_id))
        if binding["kind"] != "v04_account_binding":
            raise ResearchBlocked("v04_schedule_binding", "账户缺少明确策略绑定。")
        previous = _current(store).get(account_id)
        previous_end = previous.get("end_date") if previous else None
        start = iso_date(value.get("start_date", previous["start_date"] if previous_end else current.date().isoformat()))
        end = value.get("end_date", previous_end)
        if end is not None:
            end = iso_date(end)
            if end < start:
                raise ResearchBlocked("v04_schedule_dates", "自动计划截止日期不能早于开始日期。")
        signal_end = value.get("signal_end_date", previous.get("signal_end_date") if previous else None)
        if signal_end is not None:
            signal_end = iso_date(signal_end)
            if end is None or not start <= signal_end <= end:
                raise ResearchBlocked("v04_schedule_dates", "最后生成新计划日须在开始日期与最后处理旧计划日之间。")
        payload = {"schema_version": "v04-schedule-1", "account_id": account_id, "enabled": value["enabled"],
            "source_family": family, "start_date": start, "reason": value["reason"], "instance_id": store.meta("instance_id"),
            "sequence": 0 if previous is None else previous["sequence"] + 1, "previous_event_id": previous["id"] if previous else None,
            "registered_at": current.isoformat(), "automatic_download": update_config_id is not None,
            "update_config_id": update_config_id, "automatic_source_switch": False}
        if end is not None:
            payload["end_date"] = end
        if signal_end is not None:
            payload["signal_end_date"] = signal_end
        return store.add_document("v04_schedule", payload, "v04-schedule-" + digest(payload))


def schedule_state(store):
    instance = store.meta("instance_id")
    schedules = []
    for item in _current(store).values():
        schedules.append({**item, "enabled": item["enabled"] and item["instance_id"] == instance,
            "requires_reconfirmation": item["instance_id"] != instance})
    dispatches = []
    for item in store.iter_documents("v04_schedule_dispatch"):
        task = _task_for_key(store, item["task_key"])
        current_task = None if task is None else {"id": task["id"], "status": task["status"],
            "root_task_id": task["retry_root_task_id"], "verified_retry_chain": task["verified_retry_chain"],
            "technical_retry_count": len(task["verified_retry_chain"]) - 1}
        dispatches.append({**item, "current_task": current_task})
    return {"schedules": schedules, "alerts": store.documents("v04_schedule_alert"),
            "notification_dispatches": store.documents("v04_notification_dispatch"),
            "notification_attempts": store.documents("v04_notification_attempt"),
            "dispatches": dispatches,
            "monitor": store.meta("v04_scheduler_monitor_status", {"status": "not_started"}),
            "launchd": store.meta("v04_launchd_registration", {"installed": False})}


def _alert(store, config, day, code, message, now):
    identity = "v04-schedule-alert-" + digest([config["id"], day, code])
    try:
        result = store.get_document(identity)
    except KeyError:
        payload = {"schema_version": "v04-schedule-alert-1", "schedule_id": config["id"], "account_id": config["account_id"],
                   "date": day, "code": code, "message": message, "recorded_at": now.isoformat(), "in_app_persisted": True}
        result = store.add_document("v04_schedule_alert", payload, identity)
    return result


def _notify(store, alert, now, runner):
    identity, message = alert["id"], alert["message"]
    dispatch_id = "v04-notification-dispatch-" + digest(identity)
    # Commit a claim before touching the OS, then release the account lock. A
    # crash after this point remains an unconfirmed attempt, never a delivery.
    with store.freeze():
        try:
            store.get_document("v04-notification-" + digest(identity))
            return
        except KeyError:
            pass
        try:
            store.get_document(dispatch_id)
            return
        except KeyError:
            pass
        store.add_document("v04_notification_dispatch", {"schema_version": "v04-notification-dispatch-1",
            "alert_id": identity, "claimed_at": now.isoformat(), "delivery_confirmed": False,
            "status": "dispatch_claimed_delivery_unknown"}, dispatch_id)
    # Use an identified app. osascript can exit successfully even when macOS
    # rejects its anonymous notification sender; exit status is not a receipt.
    from .native_notifications import run_notification_helper
    receipt = {"schema_version": "v04-notification-attempt-1", "alert_id": identity, "attempted_at": now.isoformat(),
               "dispatch_id": dispatch_id,
               "delivery_confirmed": False, "status": "unavailable", "return_code": None}
    receipt.update(run_notification_helper("send", request_id="v04-notification-" + digest(identity), message=message, runner=runner))
    store.add_document("v04_notification_attempt", receipt, "v04-notification-" + digest(identity))


_CALENDAR_CACHE = OrderedDict()
_CALENDAR_CACHE_LOCK = threading.Lock()
MAX_LEGACY_CALENDAR_LOADS = 1


def _calendar_view(store, record, budget):
    from .v04_service import load_dataset
    key = (str(store.root), record["id"], record.get("file_sha256"))
    calendar = record.get("trading_calendar")
    if calendar is not None:
        if not isinstance(calendar, list) or not calendar or calendar != sorted(set(calendar)):
            raise ResearchBlocked("v04_schedule_calendar", "已登记日历摘要无效。")
        for day in calendar:
            iso_date(day)
        return SimpleNamespace(calendar=calendar, data={"source_family": record.get("source_family"), "calendar_coverage": record.get("calendar_coverage")})
    with _CALENDAR_CACHE_LOCK:
        if key in _CALENDAR_CACHE:
            _CALENDAR_CACHE.move_to_end(key)
            return _CALENDAR_CACHE[key]
    if budget[0] <= 0:
        return None
    budget[0] -= 1
    # Old documents lack calendar metadata. Parse at most one per pass, always
    # outside the publishing lock; retain only their small calendar projection.
    data = load_dataset(store, record["id"])
    view = SimpleNamespace(calendar=list(data.calendar), data={"source_family": data.data.get("source_family"),
        "calendar_coverage": data.data.get("calendar_coverage")})
    del data
    with _CALENDAR_CACHE_LOCK:
        _CALENDAR_CACHE[key] = view
        while len(_CALENDAR_CACHE) > 32:
            _CALENDAR_CACHE.popitem(last=False)
    return view


def _datasets(store, family, wanted, markets, current, budget):
    records = []
    for record in store.iter_documents("v04_dataset"):
        if record.get("evidence_kind") != "recorded":
            continue
        if record.get("source_family") is not None and record["source_family"] != family:
            continue
        records.append({key: record.get(key) for key in ("id", "created_at", "source_family", "evidence_kind", "calendar_coverage", "file_sha256", "trading_calendar")})
    records.sort(key=lambda row: (timestamp(row["created_at"]), row["id"]), reverse=True)
    selected = {}
    for day, purpose in wanted:
        for record in records:
            if timestamp(record["created_at"]) > (cutoff(day) if purpose == "signal" else current):
                continue
            coverage = record.get("calendar_coverage")
            if coverage is not None and (coverage.get("verified") is not True or not set(markets).issubset(coverage.get("exchanges", []))
                    or not coverage.get("start_date", "9999") <= day <= coverage.get("end_date", "0000")):
                continue
            view = _calendar_view(store, record, budget)
            if view is None:
                continue
            if view.data["source_family"] != family or not _calendar(view, markets, day):
                continue
            if purpose == "signal" and day in view.calendar and view.calendar.index(day) + 1 >= len(view.calendar):
                continue
            if purpose == "opening" and day not in view.calendar:
                continue
            selected[record["id"]] = (record, view)
            break
    return sorted(selected.values(), key=lambda pair: (timestamp(pair[0]["created_at"]), pair[0]["id"]), reverse=True)


def _daily_selection(store, config, day):
    identity = "v04-schedule-dispatch-" + digest([config["id"], "v04_daily", day, "one-selection-per-day"])
    try:
        return store.get_document(identity)
    except KeyError:
        return None


def _dataset_generation(store):
    with store.connect() as db:
        return db.execute("SELECT COALESCE(MAX(rowid),0) FROM documents WHERE kind='v04_dataset'").fetchone()[0]


def _calendar(data, required_markets, day):
    coverage = data.data.get("calendar_coverage", {})
    if (coverage.get("verified") is not True or not coverage.get("source")
            or not set(required_markets).issubset(set(coverage.get("exchanges", [])))
            or not isinstance(coverage.get("start_date"), str) or not isinstance(coverage.get("end_date"), str)
            or not coverage["start_date"] <= day <= coverage["end_date"]):
        return False
    return True


def _select_signal(candidates, markets, day, now):
    for record, data in candidates:
        if not _calendar(data, markets, day) or timestamp(record["created_at"]) > cutoff(day):
            continue
        if day not in data.calendar:
            return record, data, "closed_market"
        if data.calendar.index(day) + 1 >= len(data.calendar):
            continue
        # The actual strategy and each held lot decide which fields they need.
        # A missing field on an unrelated security must not block old exits.
        return record, data, "ready"
    return None, None, "waiting_input"


def _select_macro_source(store, day):
    # Selecting a source set does not validate or bless its observations. The
    # bound macro rule evaluates every required series against the same cutoff.
    sources = [row for row in store.iter_documents("v04_macro_source") if timestamp(row["created_at"]) <= cutoff(day)]
    return max(sources, key=lambda row: (timestamp(row["created_at"]), row["id"]))["id"] if sources else None


def _task_for_key(store, key, *, task_id=None):
    """Follow only unchanged, causal retries of the task actually dispatched.

    A claimed root is insufficient: every parent must already be part of this
    chain, have a retryable terminal state, and precede its child in the task
    ledger. The latest valid insertion supplies current status; the original
    task, fixed dispatch, and historical alerts remain untouched.
    """
    with store.connect() as db:
        origin = db.execute("SELECT rowid AS ledger_order,id,kind,payload,status FROM tasks WHERE idempotency_key=?", (key,)).fetchone()
        if origin is None:
            return None
        origin = dict(origin)
        rows = [dict(row) for row in db.execute("""SELECT rowid AS ledger_order,id,kind,payload,status FROM tasks
            WHERE kind=? AND json_extract(payload,'$.root_task_id')=? ORDER BY rowid""", (origin["kind"], origin["id"]))]
    technical_keys = {"technical_retry_of", "root_task_id"}
    def business_signature(payload):
        return digest({name: value for name, value in payload.items() if name not in technical_keys})
    payload = json.loads(origin["payload"])
    expected = business_signature(payload)
    valid = {origin["id"]: {**origin, "chain": [origin["id"]]}}
    latest = valid[origin["id"]]
    for row in rows:
        retry = json.loads(row["payload"])
        parent_id = retry.get("technical_retry_of") if isinstance(retry, dict) else None
        parent = valid.get(parent_id) if isinstance(parent_id, str) else None
        if (parent is None or row["id"] in valid or row["ledger_order"] <= parent["ledger_order"]
                or parent["status"] not in {"interrupted", "failed", "cancelled", "blocked"}
                or retry.get("root_task_id") != origin["id"] or business_signature(retry) != expected):
            continue
        latest = {**row, "chain": [*parent["chain"], row["id"]]}
        valid[row["id"]] = latest
    if task_id is not None:
        latest = valid.get(task_id)
        if latest is None:
            return None
    task = store.task(latest["id"])
    return {**task, "retry_root_task_id": origin["id"], "verified_retry_chain": latest["chain"]}


def _check_dispatch_dates(config, day, kind, payload):
    if config.get("end_date") is not None:
        if not config["start_date"] <= day <= config["end_date"] or payload.get("date") != day:
            raise ResearchBlocked("v04_schedule_dates", "任务日期不一致或超出已确认的自动计划起止范围，未派发。")
    signal_end = config.get("signal_end_date", config.get("end_date"))
    if signal_end is not None and (kind == "v04_daily" or (kind == "v04_update" and payload.get("purpose") == "signal")) and day > signal_end:
        raise ResearchBlocked("v04_schedule_dates", "任务日期已超过最后生成新计划日，未派发。")


def guard_scheduled_task(store, task):
    """Check a saved automatic authorization when its queued work actually starts."""
    origin = task
    seen = {task["id"]}
    while not str(origin.get("idempotency_key", "")).startswith("v04-schedule-dispatch-"):
        parent_id = origin["payload"].get("technical_retry_of")
        if not isinstance(parent_id, str) or parent_id in seen:
            return  # Separate manual tasks and their retries retain their own authorization.
        seen.add(parent_id)
        try:
            origin = store.task(parent_id)
        except KeyError:
            return
    key = origin.get("idempotency_key")
    dispatch = store.get_document(key)
    config = store.get_document(dispatch["schedule_id"])
    if config.get("end_date") is None:
        return
    proven = _task_for_key(store, key, task_id=task["id"])
    business = {k: v for k, v in task["payload"].items() if k not in {"technical_retry_of", "root_task_id"}}
    if (dispatch["kind"] != "v04_schedule_dispatch" or config["kind"] != "v04_schedule"
            or dispatch.get("task_key") != key or dispatch.get("task_kind") != task["kind"]
            or dispatch.get("account_id") != config["account_id"] or proven is None
            or business != dispatch.get("payload")):
        raise ResearchBlocked("v04_schedule_task_binding", "任务与原自动派发或技术重试链无法对应，未执行。")
    _check_dispatch_dates(config, dispatch["date"], task["kind"], business)
    today = _now().date().isoformat()
    if not config["start_date"] <= today <= config["end_date"]:
        raise ResearchBlocked("v04_schedule_expired" if today > config["end_date"] else "v04_schedule_not_started",
            "当前日期不在原自动计划范围内，排队任务未执行；原计划和待卖义务继续保留。")


def _dispatch(store, config, day, kind, payload, now, *, identity_key):
    _check_dispatch_dates(config, day, kind, payload)
    identity = "v04-schedule-dispatch-" + digest([config["id"], kind, day, identity_key])
    try:
        selection = store.get_document(identity)
    except KeyError:
        selection = store.add_document("v04_schedule_dispatch", {"schema_version": "v04-schedule-dispatch-1",
            "schedule_id": config["id"], "account_id": config["account_id"], "date": day, "task_kind": kind,
            "payload": payload, "task_key": identity, "selected_at": now.isoformat(), "dataset_id": payload.get("dataset_id")}, identity)
    before = _task_for_key(store, selection["task_key"])
    # Enqueue still checks the original immutable request. A manual retry is
    # never used to replace that request or automatically enqueue another one.
    store.enqueue(selection["task_kind"], selection["payload"], idempotency_key=selection["task_key"])
    task = _task_for_key(store, selection["task_key"])
    return task, before is None


def _opening_due(account, candidates, today, now):
    due = []
    for plan in account["active_plans"].values():
        if plan["status"] in {"effective", "waiting_commit_proof"} and any(o["status"] in {"pending", "unknown"} for o in plan["orders"]):
            due.append(plan["execute_date"])
    for obligation in account["pending_sells"].values():
        last = obligation.get("last_attempt_date")
        if last and obligation.get("last_attempt_status") == "unknown":
            due.append(last)
        else:
            days = sorted({day for _, data in candidates for day in data.calendar if day > (last or obligation["execute_date"])})
            if days:
                due.append(days[0])
    due = sorted(day for day in set(due) if day < today or (day == today and now.time() >= time(9, 30)))
    return due[0] if due else None


def tick(store, *, now=None, notification_runner=subprocess.run):
    """One bounded scheduling pass; caller may run it every 30 seconds."""
    current = _now(now); today = current.date().isoformat()
    report = {"status": "idle", "checked_at": current.isoformat(), "accounts": [], "enqueued": [], "alerts": []}
    notifications = {}
    from .v04_service import active_version, document
    configs = [item for item in _current(store).values() if item["enabled"] and item["instance_id"] == store.meta("instance_id")]
    if not configs:
        report["status"] = "disabled"
        return report
    active = []
    for config in configs:
        if config.get("end_date") is not None and not config["start_date"] <= today <= config["end_date"]:
            report["accounts"].append({"account_id": config["account_id"], "date": today,
                "status": "schedule_expired" if today > config["end_date"] else "schedule_not_started",
                "start_date": config["start_date"], "end_date": config["end_date"]})
        else:
            active.append(config)
    configs = active
    if not configs:
        report["status"] = "checked"
        return report
    prepared, budget = {}, [MAX_LEGACY_CALENDAR_LOADS]
    for config in configs:
        try:
            account = get_account(store, config["account_id"])
            spec = document(store, active_version(store, config["account_id"], today)["strategy_id"], "v04_strategy")["definition"]
            end = current.date() if current.time() >= time(21, 30) else current.date() - timedelta(days=1)
            signal_end = config.get("signal_end_date", config.get("end_date"))
            if signal_end is not None:
                end = min(end, datetime.fromisoformat(signal_end).date())
            start = datetime.fromisoformat(config["start_date"]).date()
            wanted = []
            if 0 <= (end - start).days <= 366:
                for index in range((end - start).days + 1):
                    day = (start + timedelta(days=index)).isoformat()
                    if _daily_selection(store, config, day) is None:
                        wanted.append((day, "signal"))
            for plan in account["active_plans"].values():
                if plan["execute_date"] <= today and plan["status"] in {"effective", "waiting_commit_proof"} and any(o["status"] in {"pending", "unknown"} for o in plan["orders"]):
                    wanted.append((plan["execute_date"], "opening"))
            for obligation in account["pending_sells"].values():
                wanted.extend([(obligation.get("last_attempt_date") or obligation["execute_date"], "calendar"), (today, "opening")])
            generation = _dataset_generation(store)
            opening_wants = sorted(set(item for item in wanted if item[1] != "signal"))
            signal_wants = sorted(set(item for item in wanted if item[1] == "signal"), reverse=True)
            candidates = _datasets(store, config["source_family"], opening_wants + signal_wants, spec["universe"]["markets"], current, budget)
            prepared[config["id"]] = {"revision": account["revision"], "candidates": candidates, "spec_version": spec["version"], "dataset_generation": generation}
        except (ResearchBlocked, KeyError, ValueError, OSError):
            prepared[config["id"]] = {"error": True}
    with store.freeze():
        current_configs = _current(store)
        for config in configs:
            account_id = config["account_id"]
            if current_configs.get(account_id, {}).get("id") != config["id"] or config["instance_id"] != store.meta("instance_id"):
                report["accounts"].append({"account_id": account_id, "status": "configuration_changed_retry_next_pass"})
                continue
            def warn(day, code, message):
                warning = _alert(store, config, day, code, message, current)
                report["alerts"].append(warning["id"])
                notifications[warning["id"]] = warning
            try:
                account = get_account(store, account_id)
                ready = prepared[config["id"]]
                if ready.get("error"):
                    raise ResearchBlocked("v04_schedule_inputs", "锁外日历选择无法验证。")
                if ready["revision"] != account["revision"]:
                    report["accounts"].append({"account_id": account_id, "status": "account_changed_retry_next_pass"})
                    continue
                if ready["dataset_generation"] != _dataset_generation(store):
                    report["accounts"].append({"account_id": account_id, "status": "new_input_registered_retry_next_pass"})
                    continue
                if any(plan["status"] == "waiting_commit_proof" for plan in account["active_plans"].values()):
                    runtime = None
                    if now is not None:  # deterministic test clock only
                        class TickClock(_Runtime):
                            def now(self):
                                return current
                        runtime = TickClock()
                    recovered = recover_publications(store, account_id, _runtime=runtime)
                    for plan in recovered:
                        if plan["status"] != "effective":
                            warn(plan["signal_date"], "commit_proof_unavailable", "中断计划无法证明在23:00前完成提交，已经永久失效，不能补发。")
                    account = get_account(store, account_id)
                spec = document(store, active_version(store, account_id, today)["strategy_id"], "v04_strategy")["definition"]
                if spec["version"] != ready["spec_version"]:
                    report["accounts"].append({"account_id": account_id, "status": "strategy_changed_retry_next_pass"})
                    continue
                candidates = ready["candidates"]
                markets = spec["universe"]["markets"]
                update_config = store.get_document(config["update_config_id"]) if config.get("update_config_id") else None
                signal_end = config.get("signal_end_date", config.get("end_date"))
                if update_config and current.time() >= time.fromisoformat(update_config["definition"]["refresh_time"]) and current < cutoff(today) and today >= config["start_date"] and (signal_end is None or today <= signal_end):
                    request = {"config_id": update_config["id"], "date": today, "purpose": "signal"}
                    task, created = _dispatch(store, config, today, "v04_update", request, current, identity_key="signal:" + update_config["id"])
                    report["accounts"].append({"account_id": account_id, "date": today, "status": "update_" + task["status"], "task_id": task["id"]})
                    if created:
                        report["enqueued"].append(task["id"])
                    if task["status"] in {"failed", "blocked", "cancelled", "interrupted"}:
                        warn(today, "update_task_" + task["status"], "已授权的数据更新未完成；保留原始响应和累计请求计数，请查看更新缺口后重试。")
                # Process existing obligations first; their original plan and
                # lot version remain authoritative, even after 23:00.
                opening_day = _opening_due(account, candidates, today, current)
                if opening_day:
                    updating = False
                    if update_config and (opening_day < today or current.time() >= time.fromisoformat(update_config["definition"]["refresh_time"])):
                        request = {"config_id": update_config["id"], "date": opening_day, "purpose": "opening"}
                        task, created = _dispatch(store, config, opening_day, "v04_update", request, current, identity_key="opening:" + update_config["id"])
                        if created:
                            report["enqueued"].append(task["id"])
                        updating = task["status"] in {"queued", "running"}
                    selected = next(((record, data) for record, data in candidates if _calendar(data, markets, opening_day)
                        and opening_day in data.calendar and timestamp(record["created_at"]) <= current), None)
                    if updating:
                        report["accounts"].append({"account_id": account_id, "date": opening_day, "status": "opening_update_pending"})
                    elif selected:
                        payload = {"account_id": account_id, "dataset_id": selected[0]["id"], "date": opening_day}
                        task, created = _dispatch(store, config, opening_day, "v04_execute", payload, current, identity_key=selected[0]["id"])
                        report["accounts"].append({"account_id": account_id, "date": opening_day, "status": "opening_" + task["status"], "task_id": task["id"], "dataset_id": selected[0]["id"]})
                        if created:
                            report["enqueued"].append(task["id"])
                        if task["status"] in {"failed", "blocked", "interrupted", "cancelled"}:
                            warn(opening_day, "opening_task_" + task["status"] + ":" + task["id"], "旧计划开盘处理未完成；已保留待卖与冻结股份，请检查该任务的错误记录。")
                    else:
                        warn(opening_day, "opening_input_missing", "旧计划或待卖义务的开盘资料缺失，保留原指令等待补齐。")
                due_end = current.date() if current.time() >= time(21, 30) else current.date() - timedelta(days=1)
                if signal_end is not None:
                    due_end = min(due_end, datetime.fromisoformat(signal_end).date())
                start = datetime.fromisoformat(config["start_date"]).date()
                # One pass covers at most 366 business dates; a distant start
                # remains explicitly visible instead of creating an unbounded queue.
                if (due_end - start).days > 366:
                    warn(today, "catchup_range_too_large", "自动补查范围超过366日，请明确缩小起始日后再继续。")
                    continue
                day = start
                while day <= due_end:
                    label = day.isoformat(); day += timedelta(days=1)
                    previous_selection = _daily_selection(store, config, label)
                    if previous_selection:
                        record, data, readiness = {"id": previous_selection["dataset_id"]}, None, "ready"
                    else:
                        record, data, readiness = _select_signal(candidates, markets, label, current)
                    if readiness == "closed_market":
                        continue
                    if not record:
                        report["accounts"].append({"account_id": account_id, "date": label, "status": "waiting_input"})
                        warn(label, "input_before_freeze_missing", "没有在21:30前登记并完成校验的同来源资料或正式交易日历；本次等待，未生成替代输入。")
                        if current > cutoff(label).replace(hour=23, minute=0):
                            warn(label, "publication_deadline_missed", "23:00前没有取得可冻结的正式资料，新买入与新退出不能补发；旧待卖义务继续保留。")
                        continue
                    late = current > cutoff(label).replace(hour=23, minute=0)
                    payload = {"account_id": account_id, "dataset_id": record["id"], "date": label, "late_computation_only": late}
                    binding = document(store, "v04-binding-" + digest(account_id), "v04_account_binding")
                    if binding.get("micro_mode", "independent") == "linked":
                        payload["macro_source_id"] = _select_macro_source(store, label)
                    task, created = _dispatch(store, config, label, "v04_daily", payload, current, identity_key="one-selection-per-day")
                    status = ("late_" if late else "") + task["status"]
                    report["accounts"].append({"account_id": account_id, "date": label, "status": status, "task_id": task["id"], "dataset_id": task["payload"]["dataset_id"]})
                    if created:
                        report["enqueued"].append(task["id"])
                    if late and task["status"] not in {"succeeded"}:
                        warn(label, "publication_deadline_missed", "恢复时已经超过23:00；仅补做迟到计算，新的买卖信号不能补发，旧待卖继续独立处理。")
                    if task["status"] in {"failed", "blocked", "interrupted", "cancelled"}:
                        warn(label, "task_" + task["status"] + ":" + task["id"], "自动日常计算未完成，原计划未替换；请查看任务错误和保留的输入版本。")
            except (ResearchBlocked, KeyError, ValueError, OSError) as exc:
                warn(today, "schedule_input_invalid", "自动检查的账户或本机资料无法验证，已保留失败记录；未切换来源。")
                report["accounts"].append({"account_id": account_id, "date": today, "status": "blocked", "reason": getattr(exc, "code", type(exc).__name__)})
    for warning in notifications.values():
        _notify(store, warning, current, notification_runner)
    report["status"] = "enqueued" if report["enqueued"] else "waiting" if report["alerts"] else "checked"
    return report


def start_monitor(store, stop_event, *, interval_seconds=30):
    """Keep scheduling off the worker timeout/heartbeat supervision thread."""
    if not 0 < interval_seconds <= 30:
        raise ValueError("调度检查间隔须大于0且不超过30秒。")
    def watch():
        while not stop_event.is_set():
            started = monotonic_time.monotonic()
            try:
                result = tick(store)
                store.set_meta("v04_scheduler_monitor_status", {"status": "running", "checked_at": result["checked_at"], "last_result": result["status"]})
            except Exception:
                # Keep the app and task supervisor alive; no untrusted exception
                # text is copied into a visible diagnostic.
                try:
                    store.set_meta("v04_scheduler_monitor_status", {"status": "failed", "checked_at": _now().isoformat(), "code": "schedule_monitor_failed"})
                except Exception:
                    pass
            remaining = max(0, interval_seconds - (monotonic_time.monotonic() - started))
            if stop_event.wait(remaining):
                break
    thread = threading.Thread(target=watch, name="v04-schedule-monitor", daemon=True)
    thread.start()
    return thread


def _launchd_config(store, executable=None):
    from .worker import entry_command
    instance = store.meta("instance_id")
    if str(uuid.UUID(instance)) != instance:
        raise ValueError("工作区实例身份无效。")
    command = [str(Path(executable).resolve()), "--workspace", str(store.root), "--v04-tick"] if executable else entry_command("--workspace", store.root, "--v04-tick")
    return {"Label": "local.quant.workbench.v04." + instance, "ProgramArguments": command,
        "WorkingDirectory": str(Path(__file__).resolve().parents[1]) if "-m" in command else str(store.root),
        "StartInterval": 30, "ThrottleInterval": 30, "RunAtLoad": True, "ProcessType": "Background"}


def launchd_template(store, *, executable=None):
    content = _launchd_config(store, executable)
    path = store.root / "diagnostics" / "v04-launchd-template.plist"
    with store.freeze():
        if path.is_symlink():
            raise ResearchBlocked("v04_launchd_path", "模板路径为符号链接，未写入。")
        path.write_bytes(plistlib.dumps(content, sort_keys=True))
    return {"status": "template_only", "path": str(path), "installed": False, "label": content["Label"],
        "interval_seconds": 30, "business_timezone": "Asia/Shanghai", "enabled": False}


def _paths(store, directory):
    config = _launchd_config(store)
    parent = Path(directory) if directory is not None else Path.home() / "Library" / "LaunchAgents"
    return config, parent, parent / (config["Label"] + ".plist"), "gui/" + str(os.getuid())


def activate_schedule(store, *, launch_agents_dir=None, runner=subprocess.run):
    """Explicit UI action only; never called by tick or merely opening the app."""
    if not any(item["enabled"] for item in schedule_state(store)["schedules"]):
        return {"status": "blocked", "code": "schedule_not_confirmed", "installed": False}
    config, directory, path, domain = _paths(store, launch_agents_dir)
    content = plistlib.dumps(config, sort_keys=True); sha = hashlib.sha256(content).hexdigest(); service = domain + "/" + config["Label"]
    with store.freeze():
        if directory.is_symlink() or path.is_symlink() or (path.exists() and (not path.is_file() or path.read_bytes() != content)):
            return {"status": "blocked", "code": "launchd_path_conflict", "installed": False}
        registration = store.meta("v04_launchd_registration", {})
        loaded = _launchctl(["print", service], runner)
        if loaded == 0:
            if not path.exists() or registration.get("sha256") != sha or registration.get("label") != config["Label"]:
                return {"status": "blocked", "code": "launchd_service_conflict", "installed": False}
            return {"status": "installed", "installed": True, "already_installed": True, "path": str(path), "label": config["Label"]}
        if loaded != 113:
            return {"status": "blocked", "code": "launchd_status_unverified", "installed": False}
        temporary = directory / ("." + config["Label"] + "-" + uuid.uuid4().hex + ".partial")
        created = False
        try:
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            if not path.exists():
                with temporary.open("xb") as stream:
                    os.chmod(temporary, 0o600); stream.write(content); stream.flush(); os.fsync(stream.fileno())
                os.link(temporary, path); created = True
            if _launchctl(["bootstrap", domain, str(path)], runner) != 0 or _launchctl(["print", service], runner) != 0:
                _launchctl(["bootout", service], runner)
                if created and path.exists() and path.read_bytes() == content:
                    path.unlink()
                return {"status": "blocked", "code": "launchd_bootstrap_unverified", "installed": False}
            value = {"installed": True, "label": config["Label"], "domain": domain, "path": str(path), "sha256": sha, "installed_at": _now().isoformat()}
            store.set_meta("v04_launchd_registration", value)
            return {"status": "installed", **value}
        except OSError:
            return {"status": "blocked", "code": "launchd_write_failed", "installed": False}
        finally:
            temporary.unlink(missing_ok=True)


def deactivate_schedule(store, *, launch_agents_dir=None, runner=subprocess.run):
    config, directory, path, domain = _paths(store, launch_agents_dir); service = domain + "/" + config["Label"]
    with store.freeze():
        # The local account gate closes even if operating-system removal fails.
        for value in schedule_state(store)["schedules"]:
            if value["enabled"]:
                configure_schedule(store, value["account_id"], {"enabled": False, "source_family": value["source_family"], "reason": "用户关闭后台自动计划"})
        registration = store.meta("v04_launchd_registration", {})
        if directory.is_symlink() or path.is_symlink() or (path.exists() and (not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != registration.get("sha256"))):
            return {"status": "blocked", "code": "launchd_path_conflict", "enabled": False, "removal_confirmed": False}
        loaded = _launchctl(["print", service], runner)
        if loaded == 0:
            if registration.get("label") != config["Label"] or registration.get("domain") != domain:
                return {"status": "blocked", "code": "launchd_service_conflict", "enabled": False, "removal_confirmed": False}
            _launchctl(["bootout", service], runner)
            loaded = _launchctl(["print", service], runner)
        if loaded != 113:
            return {"status": "blocked", "code": "launchd_removal_unverified", "enabled": False, "removal_confirmed": False}
        if path.exists():
            path.unlink()
        store.set_meta("v04_launchd_registration", {"installed": False, "label": config["Label"], "removed_at": _now().isoformat()})
        return {"status": "disabled", "enabled": False, "installed": False, "removal_confirmed": True}
