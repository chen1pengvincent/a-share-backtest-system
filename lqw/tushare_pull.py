"""Explicit, resumable provider downloads for the local research workspace."""
import asyncio
from collections import Counter
from datetime import date, datetime, timedelta
import hashlib
import hmac
import json
from pathlib import Path
from starlette.requests import Request
import re
import time
import uuid

from . import precision_bootstrap as precision
from .contracts import ResearchBlocked
from .tushare_account import TIER_PROBES, account_details, confirmed_probe_floor, validate_reported_points
from .curated_facts import load_security_aliases, load_smoke30_codes
from .data import TushareClient
from .security import Keychain, CredentialError
from .historical_access import require_legacy_network_allowed
from .store import utcnow

# https://tushare.pro/document/1?doc_id=290 and the individual endpoint contracts.
GROUPS = {
    "daily": ("股票日线", ("daily",)), "index": ("指数日线", ("index_daily",)),
    "basic": ("证券资料与交易日历", ("stock_basic", "trade_cal", "namechange")),
    "adj": ("复权因子", ("adj_factor",)), "valuation": ("每日估值指标", ("daily_basic",)),
    "trading": ("涨跌停与停复牌", ("stk_limit", "suspend_d")),
    "dividend": ("分红送转", ("dividend",)), "finance": ("财务报表与指标", ("balancesheet", "fina_indicator")),
}
FIELDS = {
    "daily": precision.DAILY_FIELDS, "index_daily": precision.INDEX_FIELDS,
    "stock_basic": precision.STOCK_BASIC_FIELDS, "trade_cal": "exchange,cal_date,is_open,pretrade_date",
    "namechange": precision.NAMECHANGE_FIELDS, "adj_factor": precision.ADJ_FIELDS,
    "daily_basic": precision.DAILY_BASIC_FIELDS, "stk_limit": precision.STK_LIMIT_FIELDS,
    "suspend_d": precision.SUSPEND_FIELDS, "dividend": precision.DIVIDEND_FIELDS,
    "balancesheet": precision.BALANCE_FIELDS, "fina_indicator": precision.BPS_FIELDS,
    "balancesheet_vip": precision.BALANCE_FIELDS, "fina_indicator_vip": precision.BPS_FIELDS,
}
FIELDS.update({api: probe["fields"] for api, probe in TIER_PROBES.items()})
CAPS = {"stock_basic": 6000, "namechange": 1000, "stk_limit": 5800, "suspend_d": 5000,
        "dividend": 2000, "balancesheet": 100, "fina_indicator": 100, "balancesheet_vip": 2000,
        "fina_indicator_vip": 2000, "index_daily": 8000}
TEMPORARY = {"rate_limited", "network_timeout", "network_error", "service_unavailable"}
MESSAGES = {"rate_limited": "服务商限频", "network_timeout": "连接超时", "network_error": "网络暂不可用",
            "service_unavailable": "数据服务暂不可用", "permission_denied": "所选接口权限不足",
            "credential_invalid": "Token 已失效", "quota": "当天请求配额已用完，可在下个北京时间日期继续"}
FINANCE_VIP = ("balancesheet_vip", "fina_indicator_vip")
# Only endpoints with a documented, points-based admission threshold can establish a tier.
# Official endpoint docs 25/26/28/32/95/103/183/214 and 36/79 (regular vs all-company quarterly).
POINTS_ENDPOINTS = {
    "stock_basic": 2000, "trade_cal": 2000, "adj_factor": 2000, "daily_basic": 2000,
    "index_daily": 2000, "dividend": 2000, "stk_limit": 2000, "suspend_d": 2000,
    "balancesheet": 2000, "fina_indicator": 2000,
    "balancesheet_vip": 5000, "fina_indicator_vip": 5000,
}
TERMINAL = {"completed", "raw", "partial", "unavailable"}
JOB = "tushare_pull_current"
PROFILE = "tushare_pull_profile"


def fail(code, message):
    raise ResearchBlocked("tushare_pull_" + code, message)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def directory(store, identity):
    if not isinstance(identity, str) or not re.fullmatch(r"pull-[a-f0-9]{32}", identity):
        fail("unknown", "找不到这个数据拉取记录。")
    return store.root / "tushare-pulls" / identity


def ready_panels(store):
    entries = []
    for path in (store.root / "tushare-pulls").glob("pull-*/ready.json"):
        panel = path.parent / "panel"
        if (panel / "manifest.json").is_file():
            entries.append({**read(path), "id": path.parent.name, "data_path": str(panel)})
    return sorted(entries, key=lambda row: row["created_at"], reverse=True)


def resolve_pull_panel(store, identity):
    path = directory(store, identity)
    if not (path / "ready.json").is_file() or not (path / "panel" / "manifest.json").is_file():
        fail("panel", "该版本尚未完成数据整理和核验。")
    return path / "panel"


def client_for(token):
    return TushareClient(token, max_attempts=1, min_interval=0, field_contract=FIELDS)


def credential_id(store, token):
    return hmac.new(store.meta("instance_id").encode(), token.encode(), hashlib.sha256).hexdigest()


def progress(job):
    if job.get("version") == 2:
        if job["status"] in TERMINAL:
            return 1
        if job.get("purpose") == "panel":
            return job["done"] / (job["total"] + 1) if job["total"] else 0
        position = job.get("batch_index", 0) / max(1, job.get("batch_total", 0))
        return min(.999, (job["completed_groups"] + position) / max(1, len(job["groups"])))
    # A complete download also has a local panel build and verification step.
    full = set(job["groups"]) == set(GROUPS)
    return (job["done"] + int(full and job["status"] == "completed")) / (job["total"] + int(full))


def rate_policy(verified_floor):
    if verified_floor is None or verified_floor < 2000:
        return {"rpm": 50, "daily_total": 8000, "daily_per_api": None}
    if verified_floor < 5000:
        return {"rpm": 200, "daily_total": None, "daily_per_api": 100000}
    return {"rpm": 500, "daily_total": None, "daily_per_api": None}


def reserve(store, api, policy, stopped=lambda: False):
    ledger_key = "tushare_pull_requests" + policy.get("credential_id", "")
    while True:
        if stopped():
            fail("paused", "拉取已暂停，已写入的批次保留。")
        now = time.time()
        today = datetime.fromtimestamp(now, precision.SHANGHAI_TZ).date().isoformat()
        with store.freeze():
            ledger = store.meta(ledger_key, {})
            if ledger.get("date") != today:
                ledger = {"date": today, "calls": {}, "last": ledger.get("last", 0),
                          "last_by_api": ledger.get("last_by_api", {}), "cooldown": ledger.get("cooldown", {})}
            calls, last_by_api = ledger["calls"], ledger["last_by_api"]
            cooldown = ledger.get("cooldown", {}).get(api, {})
            if cooldown.get("until", 0) > now:
                fail("quota", "服务商暂时限制本接口，请在 " + datetime.fromtimestamp(
                    cooldown["until"], precision.SHANGHAI_TZ).strftime("%m-%d %H:%M") + " 后继续。")
            if (policy["daily_total"] and sum(calls.values()) >= policy["daily_total"] or
                    policy["daily_per_api"] and calls.get(api, 0) >= policy["daily_per_api"] or
                    policy.get("endpoint_per_day") and calls.get(api, 0) >= policy["endpoint_per_day"]):
                fail("quota", MESSAGES["quota"])
            api_rpm = min(50, policy["rpm"]) if api == "stock_basic" else policy["rpm"]
            api_rpm = min(api_rpm, cooldown.get("rpm", api_rpm), policy.get("endpoint_rpm") or api_rpm)
            due = max(ledger["last"] + 60 / policy["rpm"], last_by_api.get(api, 0) + 60 / api_rpm,
                      cooldown.get("retry_after", 0))
            if due <= now:
                calls[api] = calls.get(api, 0) + 1
                ledger["last"] = last_by_api[api] = now
                store.set_meta(ledger_key, ledger)
                return
        time.sleep(min(due - now, 0.5))


def honor_provider_limit(store, api, result, policy=None):
    hint = result.get("rate_hint", {})
    if not hint:
        return
    with store.freeze():
        ledger_key = "tushare_pull_requests" + (policy or {}).get("credential_id", "")
        ledger = store.meta(ledger_key)
        if not ledger:
            return
        entry = ledger.setdefault("cooldown", {}).setdefault(api, {})
        now = datetime.now(precision.SHANGHAI_TZ)
        if hint["period"] == "minute":
            entry["rpm"] = hint["maximum"]
            entry["retry_after"] = now.timestamp() + 60
        else:
            next_time = ((now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
                         if hint["period"] == "day" else now + timedelta(hours=1))
            entry["until"] = next_time.timestamp()
        store.set_meta(ledger_key, ledger)


def permissions(store, token):
    cases = {api: {"ts_code": "600000.SH", "trade_date": "20240102"} for api in FIELDS}
    cases.update(stock_basic={"ts_code": "600000.SH", "list_status": "L"},
                 trade_cal={"exchange": "SSE", "start_date": "20240102", "end_date": "20240102"},
                 index_daily={"ts_code": "000300.SH", "trade_date": "20240102"},
                 dividend={"ts_code": "600000.SH"}, namechange={"ts_code": "600000.SH"})
    for api in (*GROUPS["finance"][1], *FINANCE_VIP):
        cases[api] = {"period": "20231231"} if api in FINANCE_VIP else {"ts_code": "600000.SH", "period": "20231231"}
    cases.update({api: probe["params"] for api, probe in TIER_PROBES.items()})
    accepted, denied, confirmed, proven, transient = set(), set(), [], [], False
    key = credential_id(store, token)
    previous = store.meta(PROFILE) or {}
    previous_floor = previous.get("verified_floor") if previous.get("credential_id") == key else None
    # Probe gently even when rechecking a previously verified account after a large download.
    policy = {**rate_policy(previous_floor), "rpm": 50, "credential_id": key}
    with client_for(token) as client:
        for api, args in cases.items():
            reserve(store, api, policy)
            result = client.request(api, args, limit=1)
            if result["accepted"]:
                accepted.add(api)
                if higher := confirmed_probe_floor(api, result):
                    confirmed.append(api)
                    proven.append(higher)
                if api in POINTS_ENDPOINTS and result["rows"]:
                    proven.append(POINTS_ENDPOINTS[api])
            elif result["status"] == "permission_denied":
                denied.add(api)
            elif result["status"] == "credential_invalid":
                fail("token", "Tushare 未接受这个 Token，请检查后重试。")
            elif result["status"] in TEMPORARY:
                honor_provider_limit(store, api, result, policy)
                transient = True
    if not accepted:
        fail("probe", "暂时未能连接 Tushare，请稍后重新校验。" if transient else "没有接口通过权限核验，原有凭据保留。")
    groups = [key for key, (_, apis) in GROUPS.items()
              if set(apis) <= accepted or key == "finance" and set(FINANCE_VIP) <= accepted]
    floor = max(proven, default=None)
    return {"checked_at": utcnow(), "points": None, "verified_floor": floor,
            "groups": groups, "apis": sorted(accepted), "denied_apis": sorted(denied), "verified_probes": confirmed,
            "limits": rate_policy(floor),
            "partial_probe": transient, "credential_id": key}


def scope_codes(active_panel=None):
    path = Path(active_panel) / "meta.json" if active_panel else None
    if path and path.is_file():
        codes = sorted({r["code"] for r in read(path).get("securities", [])
                        if re.fullmatch(r"[0-9]{6}[.](SH|SZ)", str(r.get("code", "")))})
        if codes:
            return codes, "当前日线面板"
    return load_smoke30_codes()[1], "内置 30 股样本"


def build_plan(groups, profile, start, end, targets):
    aliases = load_security_aliases()[0]
    codes = sorted(set(targets) | {entry["code"] for code in targets for entry in aliases.get(code, []) if entry.get("code")})
    dates = {"start_date": start.replace("-", ""), "end_date": end.replace("-", "")}
    batches = []

    def add(group, api, params, dest):
        batches.append({"group": group, "api": api, "params": params, "dest": dest})

    for group in groups:
        for api in GROUPS[group][1]:
            if api == "trade_cal":
                add(group, api, {"exchange": "SSE", "is_open": "1", **dates}, "meta/trade_cal")
            elif api == "stock_basic":
                for status in ("L", "D", "P"):
                    add(group, api, {"list_status": status}, "master/" + status)
            elif api == "index_daily":
                for name, code in (("CSI300", "000300.SH"), ("CSI_ALL", "000985.CSI")):
                    add(group, api, {"ts_code": code, **dates}, "benchmarks/" + name)
            elif group == "finance" and set(FINANCE_VIP) <= set(profile["apis"]) and (len(codes) > 150 or api not in profile["apis"]):
                table = "balancesheet" if api == "balancesheet" else "bps"
                for period in precision._quarter_periods(start, end):
                    args = {"period": period}
                    if api == "balancesheet":
                        args["report_type"] = "1"
                    add(group, api + "_vip", args, table + "/q_" + period)
            else:
                table = "bps" if api == "fina_indicator" else api
                for code in codes:
                    args = {"ts_code": code}
                    if group in {"daily", "adj", "valuation", "trading"}:
                        args.update(dates)
                    if api == "balancesheet":
                        args["report_type"] = "1"
                    add(group, api, args, table + "/" + code)
    return batches


def save(store, job):
    job["progress"] = progress(job)
    precision._atomic_write_json(directory(store, job["id"]) / "job.json", job)
    store.set_meta(JOB, job["id"])
    return job


def effective_job(store, identity=None):
    identity = identity or store.meta(JOB)
    if not identity:
        return None
    job_path = directory(store, identity) / "job.json"
    if not job_path.is_file():
        fail("unknown", "找不到该拉取记录。")
    job = read(job_path)
    if job["status"] in {"queued", "running", "pausing"}:
        try:
            task = store.task(job["task_id"])
        except KeyError:
            return {**job, "status": "paused", "message": "上次排队中断，已写入的批次保留，可继续。"}
        if task["status"] in {"interrupted", "cancelled", "failed", "blocked"}:
            return {**job, "status": "paused", "message": task.get("message") or "任务已中断，可继续。"}
    return job


def queue(store, job):
    with store.document_transaction():
        sequence = job.get("sequence", 0) + 1
        task = store.enqueue("tushare_pull", {"job_id": job["id"]}, f"{job['id']}-{sequence}")
        job.update(task_id=task["id"], sequence=sequence, status="queued", message="等待后台读取下一批。")
        return save(store, job)


def start(store, body, active_panel=None):
    require_legacy_network_allowed(store)
    groups = body.get("groups")
    request_id = body.get("request_id")
    if request_id is not None and (not isinstance(request_id, str) or not re.fullmatch(r"[0-9a-f]{32}", request_id)):
        fail("request", "请求标识无效，请重新发起拉取。")
    try:
        first, last = date.fromisoformat(body["start"]), date.fromisoformat(body["end"])
        if first > last or last > date.fromisoformat(precision.default_end_date()) or first < date(1990, 1, 1):
            raise ValueError
    except (KeyError, ValueError, TypeError):
        fail("date", "请选择有效的历史区间，结束日期不能晚于最近可采集的日期。")
    with store.freeze():
        profile = store.meta(PROFILE) or {}
        if not profile.get("credential_id") or profile.get("account") != Keychain(store).current_account():
            fail("unverified", "请先校验当前 Token 的接口权限。")
        if not isinstance(groups, list) or not groups or not all(isinstance(x, str) and x in profile["groups"] for x in groups):
            fail("groups", "请至少选择一种已通过权限核验的数据。")
        groups = [key for key in GROUPS if key in groups]
        identity = "pull-" + (request_id or uuid.uuid4().hex)
        path = directory(store, identity)
        if (path / "job.json").exists():
            saved = effective_job(store, identity)
            if (saved["groups"], saved["start"], saved["end"]) != (groups, first.isoformat(), last.isoformat()):
                fail("request", "该请求已绑定另一组参数。请重新提交。")
            if read(path / "plan.json").get("credential_id") != profile["credential_id"]:
                fail("request", "该请求已使用另外的 Token 登记。请重新提交。")
            return saved
        old = effective_job(store)
        if old and old["status"] not in TERMINAL | {"paused", "blocked"}:
            fail("busy", "当前拉取正在进行，请待它结束或先暂停。")
        codes, scope = scope_codes(active_panel)
        plan = build_plan(groups, profile, first.isoformat(), last.isoformat(), codes)
        precision._atomic_write_json(path / "plan.json", {"batches": plan, "codes": codes, "groups": groups,
                                    "start": first.isoformat(), "end": last.isoformat(), "scope": scope,
                                    "credential_id": profile["credential_id"]})
        job = {"id": identity, "groups": groups, "status": "queued", "start": first.isoformat(), "end": last.isoformat(),
               "total": len(plan), "done": 0, "group": plan[0]["group"], "completed_groups": 0,
               "counts": dict(Counter(item["group"] for item in plan)), "created_at": utcnow(), "scope": scope,
               "securities": len(codes), "raw_path": str(path / "raw")}
        return queue(store, job)


def state(store, active_panel=None):
    profile = store.meta(PROFILE)
    if profile and (not profile.get("credential_id") or profile["account"] != Keychain(store).current_account()):
        profile = None
    job = effective_job(store)
    past = [effective_job(store, p.parent.name) for p in (store.root / "tushare-pulls").glob("pull-*/job.json")
            if not job or p.parent.name != job["id"]]
    end = date.fromisoformat(precision.default_end_date())
    sample=store.meta("tushare_roster_preview") or {}
    preview=sample.get("result") if profile and sample.get("owner")==profile["credential_id"] else None
    return {"roster_preview":preview,"profile": ({**{key: val for key, val in profile.items() if key not in {"account", "credential_id"}},
                         "selection_key": profile["credential_id"][:16], "account_details": account_details(profile)} if profile else None),
            "groups": {key: value[0] for key, value in GROUPS.items()}, "job": job,
            "history": sorted(past, key=lambda row: row["created_at"], reverse=True),
            "restricted": bool(store.meta("historical_data_mode", False)),
            "scope": "所选 A 股市场全量", "securities": None, "end": end.isoformat(),
            "start": (end - timedelta(days=365)).isoformat(), "credential_present": Keychain(store).status()["configured"]}


def control(store, identity, operation):
    with store.freeze():
        current, job = effective_job(store), effective_job(store, identity)
        if operation == "pause":
            if not current or current["id"] != identity or job["status"] not in {"running", "queued", "pausing"}:
                fail("state", "这次拉取当前没有运行。")
            task = store.cancel(job["task_id"])
            job.update(status="paused" if task["status"] == "cancelled" else "pausing",
                       message="当前请求结束后暂停，完成的批次保留。")
            return save(store, job)
        if job["status"] not in {"paused", "blocked"} or (current and current["id"] != identity and current["status"] in {"running", "queued", "pausing"}):
            fail("state", "请先暂停当前拉取，再继续这次记录。")
        require_legacy_network_allowed(store)
        checked_profile(store, read(directory(store, identity) / "plan.json"))
        return queue(store, job)


def checked_profile(store, plan):
    profile = store.meta(PROFILE) or {}
    if not plan.get("credential_id"):
        fail("keychain", "这份早期记录没有凭据归属信息，原始资料已保留。请开始新的拉取。")
    if profile.get("credential_id") != plan["credential_id"] or profile.get("account") != Keychain(store).current_account():
        fail("keychain", "这次拉取绑定了开始时的 Token。请重新校验原 Token 后继续，或使用当前 Token 开始新的拉取。")
    return profile


def finish_panel(path, plan):
    raw = path / "raw"
    if set(plan["groups"]) != set(GROUPS):
        return None
    calendar = read(raw / "meta/trade_cal.json")["calendar"]
    if not calendar:
        fail("calendar", "区间内没有交易日，所选资料已保存。")
    master = {r["ts_code"]: r for filename in (raw / "master").glob("*.json") for r in read(filename)["rows"]}
    if set(plan["codes"]) - master.keys():
        fail("master", "证券主表未覆盖全部目标股票，已保留原始资料。")
    precision._atomic_write_json(raw / "meta/stock_basic.json", {"end": calendar[-1], "securities": list(master.values())})
    precision._atomic_write_json(raw / "collection-summary.json",
                                 {"schema": "ashare-raw-collection-v1", "profile": "custom", "start": plan["start"],
                                  "end": calendar[-1], "target_codes": plan["codes"], "calendar_days": len(calendar)})
    panel = path / "panel"
    if not (path / "ready.json").is_file():
        precision.build_panel_from_raw(raw, panel, quiet=True)
        checked = precision.verify_panel(panel, run_backtest_smoke=False, quiet=True)
        saved = {"dataset_identity": checked["dataset_identity"], "start": calendar[0], "end": calendar[-1],
                 "securities": checked["securities"], "name": f"Tushare · {len(plan['codes'])} 股 · {calendar[-1]}",
                 "created_at": utcnow()}
        precision._atomic_write_json(path / "ready.json", saved)
    return read(path / "ready.json")


def request_page(store, client, api, args, limit, offset, policy, stopped, notify, fields=None):
    for attempt in range(4):
        reserve(store, api, policy, stopped)
        result = client.request(api, args, limit=limit, offset=offset, **({"fields": fields} if fields is not None else {}))
        if result["accepted"]:
            return result
        problem = result["status"]
        honor_provider_limit(store, api, result, policy)
        if problem not in TEMPORARY or attempt == 3:
            fail(problem, MESSAGES.get(problem, "接口响应未通过校验") + "，已保留检查点。")
        hint = result.get("rate_hint", {})
        if hint.get("period") in {"day", "hour"}:
            fail("quota", "服务商已触发" + ("当日" if hint["period"] == "day" else "小时") + "配额，已保留进度。")
        delay = 60 if hint.get("period") == "minute" else min(60, (8 if problem == "rate_limited" else 2) * 2**attempt)
        notify(f"{MESSAGES[problem]}，{delay} 秒后重试。")
        deadline = time.monotonic() + delay
        while time.monotonic() < deadline:
            if stopped():
                fail("paused", "拉取已暂停，已写入的批次保留。")
            time.sleep(min(.5, max(0, deadline - time.monotonic())))


def pull_batch(store, job, client, batch, policy, stopped, notify):
    path = directory(store, job["id"])
    destination = path / "raw" / (batch["dest"] + ".json")
    if destination.exists():
        return
    api, args = batch["api"], batch["params"]
    pages = path / "pages" / str(job["done"])
    rows, offset, signatures = [], 0, set()
    while True:
        page = pages / f"{offset}.json"
        if not page.exists():
            result = request_page(store, client, api, args, CAPS.get(api, 6000), offset, policy, stopped, notify)
            precision._atomic_write_json(page, {"rows": result["rows"], "more": result["at_limit"],
                                               "response_sha256": result["response_sha256"]})
        value = read(page)
        new = value["rows"]
        signature = hashlib.sha256(json.dumps(new, sort_keys=True).encode()).digest()
        if signature in signatures or (not new and value["more"]):
            fail("pagination", "供应商分页没有推进，已保留原始结果，无法确认该批完整。")
        signatures.add(signature)
        rows.extend(new)
        if not value["more"]:
            break
        offset += len(new)
    out = {"api": api, "params": args, "rows": rows}
    if api == "trade_cal":
        out["calendar"] = sorted({date.fromisoformat(str(r["cal_date"])).isoformat() for r in rows if str(r["is_open"]) == "1"})
    if api == "index_daily":
        out.update(name=batch["dest"].split("/")[-1], ts_code=args["ts_code"])
    precision._atomic_write_json(destination, out)


def run_task(store, task):
    identity = task["payload"]["job_id"]
    job = effective_job(store, identity)
    if job["task_id"] != task["id"] or job["status"] not in {"queued", "running"}:
        store.publish_result(task["id"], None, status="cancelled")
        return
    path = directory(store, identity)
    plan = read(path / "plan.json")
    if plan.get("version") == 2:
        from .tushare_catalog_jobs import run_catalog
        return run_catalog(store, task, job, path, plan)
    def stopped():
        return store.task(task["id"])["cancel_requested"]

    def notify(message):
        with store.freeze():
            if not stopped():
                job.update(status="running", message=message)
                save(store, job)
                store.update_task(task["id"], progress=job["progress"], message=message)

    try:
        require_legacy_network_allowed(store)
        profile = checked_profile(store, plan)
        if not set(job["groups"]) <= set(profile.get("groups", [])):
            fail("permissions", "原 Token 缺少已选类别的权限。请核对权限后重试，或用其他 Token 开始新的拉取。")
        started = time.monotonic()
        token = Keychain(store).get()
        if credential_id(store, token) != plan["credential_id"]:
            fail("keychain", "钥匙串中的 Token 已发生变化，请重新校验原 Token 后继续。")
        policy = {**profile["limits"], "credential_id": plan["credential_id"]}
        def stop_before_request():
            if Keychain(store).current_account() != profile["account"]:
                fail("keychain", "钥匙串凭据已切换。请重新校验本次任务原先使用的 Token 后继续。")
            return stopped()
        with client_for(token) as client:
            while job["done"] < job["total"]:
                if stopped():
                    fail("paused", "拉取已暂停。")
                batch = plan["batches"][job["done"]]
                job["group"] = batch["group"]
                notify("正在读取" + GROUPS[batch["group"]][0])
                pull_batch(store, job, client, batch, policy, stop_before_request, notify)
                job["done"] += 1
                if job["done"] == job["total"] or batch["group"] != plan["batches"][job["done"]]["group"]:
                    job["completed_groups"] += 1
                with store.freeze():
                    if stopped():
                        fail("paused", "拉取已暂停。")
                    save(store, job)
                    if time.monotonic() - started >= 55 and job["done"] < job["total"]:
                        queue(store, job)
                        store.publish_result(task["id"], {"pull_id": identity}, message="本批已完成，后续批次已排队。")
                        return
        notify("正在整理原始分区并检查数据版本。")
        result = finish_panel(path, plan)
        job.update(status="completed" if result else "raw",
                   message="新版本已核验，可在运行研究时选择。" if result else "所选类别的原始分区已保存。要生成可选的日线研究版本，需拉取完整八类资料。")
        with store.freeze():
            if stopped():
                fail("paused", "拉取已暂停。")
            save(store, job)
            store.publish_result(task["id"], {"pull_id": identity, "status": job["status"]}, message=job["message"])
    except (CredentialError, ResearchBlocked) as error:
        with store.freeze():
            job.update(status="paused" if stopped() else "blocked", message=str(error))
            save(store, job)
            store.publish_result(task["id"], {"pull_id": identity}, status="cancelled" if stopped() else "blocked", message=str(error))


def attach_routes(app, store):
    from .app import payload
    from .tushare_catalog_jobs import attach_catalog_routes, start_catalog
    attach_catalog_routes(app, store)

    def panel():
        return app.state.daily_backtests.data

    @app.get("/api/v1/tushare-pull")
    def current():
        return state(store, panel())

    @app.post("/api/v1/tushare-pull/verify")
    async def verify(request: Request):
        require_legacy_network_allowed(store)
        body = await payload(request, allowed={"token"})
        token = body.get("token")
        if token is not None and (not isinstance(token, str) or not 8 <= len(token.strip()) <= 512 or any(c.isspace() for c in token.strip())):
            fail("token", "请填写完整的 Tushare Token。")
        def check():
            current = effective_job(store)
            if current and current["status"] in {"running", "queued", "pausing"}:
                fail("busy", "请先暂停当前拉取再校验凭据。")
            keychain = Keychain(store)
            original = keychain.current_account()
            value = token.strip() if token is not None else keychain.get()
            checked = permissions(store, value)
            with store.freeze():
                job = effective_job(store)
                if job and job["status"] in {"running", "queued", "pausing"}:
                    fail("busy", "请先暂停当前拉取再校验凭据。")
                if keychain.current_account() != original:
                    fail("changed", "已有其他操作更换凭据，请重新校验。")
                if token is not None:
                    keychain.save_verified(value)
                previous = store.meta(PROFILE) or {}
                if previous.get("credential_id") == checked["credential_id"]:
                    checked["reported_points"] = previous.get("reported_points")
                    checked["reported_floor"] = previous.get("reported_floor")
                checked["account"] = keychain.current_account()
                store.set_meta(PROFILE, checked)
            return state(store, panel())
        return await asyncio.to_thread(check)

    @app.post("/api/v1/tushare-pull/points")
    async def update_points(request: Request):
        body = await payload(request, allowed={"points", "checked_at", "at_least"})
        value = validate_reported_points(body.get("points"))
        at_least = body.get("at_least", False)
        if type(at_least) is not bool:
            fail("points", "请选择精确积分或已知下限。")
        with store.freeze():
            profile = store.meta(PROFILE) or {}
            if not profile.get("credential_id") or profile.get("account") != Keychain(store).current_account() or body.get("checked_at") != profile.get("checked_at"):
                fail("unverified", "当前凭据已更换，请刷新后登记此账户的积分。")
            profile["reported_points"] = None if at_least else value
            profile["reported_floor"] = value if at_least else None
            store.set_meta(PROFILE, profile)
        return account_details(profile)

    @app.post("/api/v1/tushare-pull/start")
    async def create(request: Request):
        body = await payload(request, allowed={"groups", "start", "end", "request_id", "selections", "markets", "purpose"})
        if "selections" in body or "markets" in body or "purpose" in body:
            return await asyncio.to_thread(start_catalog, store, body)
        return start(store, body, panel())

    @app.post("/api/v1/tushare-pull/{identity}/{operation}")
    async def action(identity: str, operation: str, request: Request):
        await payload(request, allowed=set())
        if operation not in {"pause", "resume"}:
            fail("action", "不支持该操作。")
        return control(store, identity, operation)
