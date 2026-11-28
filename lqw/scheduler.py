"""Conservative launchd trigger and persistent, calendar-backed catch-up plans.

launchd interprets StartCalendarInterval in the Mac's system timezone. A TZ
environment override is not a conversion; this first version refuses to create
an enabled schedule outside Asia/Shanghai. No installation occurs here.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from copy import deepcopy
import hashlib
import os
from pathlib import Path
import plistlib
import re
import subprocess
import uuid
from zoneinfo import ZoneInfo

from .data import open_snapshot
from .errors import public_blocked
from .store import utcnow

SHANGHAI = ZoneInfo("Asia/Shanghai")


def system_timezone():
    path = Path("/etc/localtime")
    try:
        resolved = str(path.resolve(strict=True))
    except OSError:
        return None
    marker = "/zoneinfo/"
    return resolved.split(marker, 1)[1] if marker in resolved else None


def _launchd_config(store, executable=None):
    from .worker import entry_command
    instance = store.meta("instance_id")
    if str(uuid.UUID(instance)) != instance:
        raise ValueError("工作区实例标识无效。")
    command = [str(Path(executable).resolve()), "--workspace", str(store.root), "--daily"] if executable else entry_command("--workspace", store.root, "--daily")
    content = {"Label": "local.quant.workbench." + instance,
               "ProgramArguments": command, "StartCalendarInterval": {"Hour": 21, "Minute": 30},
               "WorkingDirectory": str(store.root), "RunAtLoad": False, "ProcessType": "Background"}
    if "-m" in command:
        content["WorkingDirectory"] = str(Path(__file__).resolve().parents[1])
    return content


def launchd_template(store, *, executable=None):
    """Return an inert template, never load it into launchd or enable settings."""
    zone = system_timezone()
    if zone != "Asia/Shanghai":
        return {"status": "blocked", "code": "SYSTEM_TIMEZONE_UNSUPPORTED", "timezone": zone,
                "message": "系统时区不是 Asia/Shanghai。launchd 按系统时区触发；此版本不自动换算夏令时，请先设置北京时间后再生成模板。"}
    content = _launchd_config(store, executable)
    destination = store.root / "diagnostics" / "launchd-template.plist"
    with store.freeze():
        destination.write_bytes(plistlib.dumps(content, sort_keys=True))
    return {"status": "template_only", "path": str(destination), "installed": False, "enabled": False,
            "timezone": "Asia/Shanghai", "time": "21:30",
            "message": "已生成北京时间 21:30 模板；未安装，调度仍关闭。每日原始更新须在计划中明确开启，研究仍须使用已验收真实快照。"}


def _blocked(code, message):
    return {"status": "blocked", "task_status": "blocked", "code": code, "message": message}


def _calendar_snapshot(store, snapshot_id, *, reader=None):
    doc = store.get_document(snapshot_id)
    if doc["kind"] != "snapshot":
        raise ValueError("snapshot kind")
    reader = reader or open_snapshot(store.root / "snapshots", snapshot_id)
    reader.verify()
    snapshot = reader.metadata
    quality, coverage = snapshot.get("quality", {}), snapshot.get("calendar_coverage", {})
    if snapshot.get("evidence") != "verified" or quality.get("complete") is not True or "calendar" not in quality.get("validated_contracts", []):
        return None, _blocked("VERIFIED_CALENDAR_REQUIRED", "每日流程需要验收通过的真实交易日历；合成工作日和代表样本不能用于补跑。")
    if coverage.get("verified") is not True or set(coverage.get("exchanges", [])) != {"SSE", "SZSE", "BSE"} or not coverage.get("source"):
        return None, _blocked("CALENDAR_COVERAGE_UNVERIFIED", "缺少沪深北交易日历的明确覆盖范围和来源，无法判断哪些日期确实没有开市。")
    try:
        start, end = date.fromisoformat(coverage["start_date"]), date.fromisoformat(coverage["end_date"])
        calendar = snapshot["calendar"]
        if start > end or not calendar or calendar != sorted(set(calendar)) or any(not start <= date.fromisoformat(day) <= end for day in calendar):
            raise ValueError()
    except (KeyError, TypeError, ValueError):
        return None, _blocked("CALENDAR_COVERAGE_INVALID", "交易日历覆盖范围或日期列表不完整。")
    return snapshot, None


def _selected_snapshot(store, settings):
    identity = settings.get("daily_snapshot_id")
    if identity:
        return store.get_document(identity)
    return next((doc for doc in store.documents("snapshot") if doc.get("evidence") == "verified"), None)


def _activation_ready(store, now=None):
    if system_timezone() != "Asia/Shanghai":
        return _blocked("SYSTEM_TIMEZONE_UNSUPPORTED", "系统时区不是 Asia/Shanghai，不能启用北京时间自动调度。")
    settings = store.meta("settings")
    _, error = validate_daily_plan(store, settings.get("daily_plan"))
    if error:
        return error
    try:
        doc = _selected_snapshot(store, settings)
        if not doc:
            return _blocked("VERIFIED_CALENDAR_REQUIRED", "须先建立验收通过的真实完整快照，不能使用合成或代表样本启用调度。")
        snapshot, error = _calendar_snapshot(store, doc["id"])
        if error:
            return error
        current = (now or datetime.now(SHANGHAI)).astimezone(SHANGHAI)
        due = current.date() if current.time() >= time(21, 30) else current.date() - timedelta(days=1)
        if snapshot["calendar_coverage"]["end_date"] < due.isoformat():
            return _blocked("CALENDAR_NOT_CURRENT", "真实交易日历尚未覆盖当前应检查日期，不能启用自动调度。")
        from .engine import make_view
        from .evidence import require_snapshot_review
        from .contracts import ResearchBlocked
        try:
            reader = open_snapshot(store.root / "snapshots", doc["id"])
            require_snapshot_review(store, reader)
            view = make_view(reader)
            view.validate_days(view.calendar)
        except ResearchBlocked as exc:
            return {**_blocked("DAILY_SNAPSHOT_NOT_READY", "真实快照尚未通过完整账户输入验收，不能启用调度。"), "reason": public_blocked(exc)}
    except (KeyError, ValueError, TypeError, OSError):
        return _blocked("DAILY_SNAPSHOT_NOT_READY", "每日快照不存在、损坏或格式不完整，不能启用调度。")
    return None


def _launchctl(arguments, runner):
    try:
        result = runner(["/bin/launchctl", *arguments], stdin=subprocess.DEVNULL, capture_output=True,
                        timeout=15, check=False)
        return result.returncode
    except (OSError, subprocess.TimeoutExpired):
        return None


def _schedule_paths(store, launch_agents_dir):
    config = _launchd_config(store)
    directory = Path(launch_agents_dir) if launch_agents_dir is not None else Path.home() / "Library" / "LaunchAgents"
    label = config["Label"]
    return config, directory, directory / (label + ".plist"), f"gui/{os.getuid()}", label


def _set_schedule_enabled(store, enabled):
    settings = store.meta("settings")
    store.set_meta("settings", {**settings, "schedule_enabled": enabled})


def activate_schedule(store, *, launch_agents_dir=None, runner=subprocess.run, now=None):
    """Explicit future UI action only. Merely importing this module installs nothing.

    Caller must be an authenticated, CSRF-protected user action. The optional
    directory and runner are for isolated tests, never accepted from the API.
    """
    readiness = _activation_ready(store, now)
    if readiness:
        return readiness
    config, directory, destination, domain, label = _schedule_paths(store, launch_agents_dir)
    content = plistlib.dumps(config, sort_keys=True)
    sha = hashlib.sha256(content).hexdigest()
    service = domain + "/" + label
    with store.freeze():
        # Recheck under the same lock as settings/snapshot publication.
        readiness = _activation_ready(store, now)
        if readiness:
            return readiness
        if directory.is_symlink() or destination.is_symlink():
            return _blocked("LAUNCHD_PATH_UNSAFE", "调度目录或文件是符号链接，未安装或修改。")
        exists = destination.exists()
        if exists and (not destination.is_file() or destination.read_bytes() != content):
            return _blocked("LAUNCHD_FILE_CONFLICT", "该实例调度文件已有不同内容；未覆盖已有文件。")
        loaded = _launchctl(["print", service], runner)
        if loaded == 0:
            registration = store.meta("schedule_registration", {})
            if not exists or registration.get("sha256") != sha or registration.get("label") != label:
                return _blocked("LAUNCHD_SERVICE_CONFLICT", "同名调度服务已存在，但尚无法核对本实例的安装记录；未覆盖或替换。")
            _set_schedule_enabled(store, True)
            return {"status": "enabled", "enabled": True, "already_enabled": True, "label": label,
                    "path": str(destination), "message": "本实例调度已经启用。"}
        if loaded != 113:
            return _blocked("LAUNCHD_STATUS_UNVERIFIED", "无法核实本用户调度服务状态，未安装新任务。")
        _set_schedule_enabled(store, False)
        created = False
        temporary = directory / ("." + label + "-" + uuid.uuid4().hex + ".partial")
        try:
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            if not exists:
                with temporary.open("xb") as stream:
                    os.chmod(temporary, 0o600)
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                # Atomic publish without replacing another file in a race.
                os.link(temporary, destination)
                created = True
            bootstrapped = _launchctl(["bootstrap", domain, str(destination)], runner)
            if bootstrapped != 0 or _launchctl(["print", service], runner) != 0:
                # The application gate remains disabled even if launchctl's
                # cleanup cannot be verified; a leftover trigger is a no-op.
                _launchctl(["bootout", service], runner)
                if created and destination.is_file() and not destination.is_symlink() and destination.read_bytes() == content:
                    destination.unlink()
                return _blocked("LAUNCHD_BOOTSTRAP_FAILED", "调度服务未能完成安装核验，自动任务保持关闭。")
            registration = {"label": label, "domain": domain, "path": str(destination), "sha256": sha, "installed_at": utcnow()}
            store.set_meta("schedule_registration", registration)
            if store.meta("daily_start_date") is None:
                # First activation begins monitoring now; it does not silently
                # schedule years of historical daily observations.
                store.set_meta("daily_start_date", (now or datetime.now(SHANGHAI)).astimezone(SHANGHAI).date().isoformat())
            _set_schedule_enabled(store, True)
            return {"status": "enabled", "enabled": True, "installed": True, "path": str(destination), "label": label,
                    "message": "已启用本实例北京时间 21:30 调度；只执行已确认家族和明确开启的原始更新，缺少已验收研究快照时受阻。"}
        except OSError:
            _set_schedule_enabled(store, False)
            _launchctl(["bootout", service], runner)
            if created and destination.is_file() and not destination.is_symlink() and destination.read_bytes() == content:
                destination.unlink()
            return _blocked("LAUNCHD_WRITE_FAILED", "无法安全写入本实例调度文件，自动任务保持关闭。")
        finally:
            temporary.unlink(missing_ok=True)


def deactivate_schedule(store, *, launch_agents_dir=None, runner=subprocess.run):
    """Remove only this instance's recorded file/service; never scan other jobs."""
    config, directory, destination, domain, label = _schedule_paths(store, launch_agents_dir)
    service = domain + "/" + label
    with store.freeze():
        if directory.is_symlink() or destination.is_symlink():
            return _blocked("LAUNCHD_PATH_UNSAFE", "调度路径是符号链接，未移除文件或其他服务。")
        registration = store.meta("schedule_registration", {})
        known_registration = registration.get("label") == label and registration.get("domain") == domain and registration.get("path") == str(destination)
        expected_sha = registration.get("sha256") if known_registration else hashlib.sha256(plistlib.dumps(config, sort_keys=True)).hexdigest()
        if destination.exists() and (not destination.is_file() or hashlib.sha256(destination.read_bytes()).hexdigest() != expected_sha):
            return _blocked("LAUNCHD_FILE_CONFLICT", "调度文件已被外部修改，未移除该文件或同名服务。")
        loaded = _launchctl(["print", service], runner)
        if loaded == 0:
            if not known_registration:
                return _blocked("LAUNCHD_SERVICE_CONFLICT", "未能确认同名服务属于本实例，未停止其他服务。")
            if _launchctl(["bootout", service], runner) != 0 and _launchctl(["print", service], runner) != 113:
                return _blocked("LAUNCHD_BOOTOUT_FAILED", "未能确认调度服务已停止，未报告关闭成功。")
        elif loaded != 113:
            return _blocked("LAUNCHD_STATUS_UNVERIFIED", "当前无法核验调度服务状态，未报告关闭成功。")
        if destination.exists():
            destination.unlink()
        _set_schedule_enabled(store, False)
        store.set_meta("schedule_registration", {"label": label, "domain": domain, "removed_at": utcnow(), "installed": False})
        return {"status": "disabled", "enabled": False, "label": label, "message": "已关闭并移除本工作区实例的调度任务。"}


def validate_daily_plan(store, plan):
    """Freeze user-declared candidates; no generated rule or paid call is implied."""
    if not isinstance(plan, dict) or plan.get("confirmed") is not True:
        return None, _blocked("DAILY_PLAN_REQUIRED", "尚未确认每日研究计划；请明确基线、候选策略、参数和家族标识。")
    allowed = {"baseline_strategy_id", "candidate_strategy_ids", "parameters", "family_id", "confirmed", "data_update", "adoption_criteria"}
    if set(plan) - allowed or not isinstance(plan.get("family_id"), str) or not 1 <= len(plan["family_id"].strip()) <= 128:
        return None, _blocked("DAILY_FAMILY_REQUIRED", "每日计划需要明确的研究家族标识，且不能包含未支持字段。")
    candidates = plan.get("candidate_strategy_ids")
    limit = min(10, store.meta("settings").get("max_candidates", 10))
    if not isinstance(candidates, list) or not 1 <= len(candidates) <= limit or any(not isinstance(item, str) for item in candidates) or len(candidates) != len(set(candidates)) or plan.get("baseline_strategy_id") in candidates:
        return None, _blocked("DAILY_CANDIDATE_FAMILY", "每日计划需要 1 至上限数量的不重复候选策略，基线不能同时作为候选。")
    parameters = plan.get("parameters", {})
    if not isinstance(parameters, dict) or set(parameters) - {"initial_cash", "commission_rate", "minimum_commission", "slippage_bps", "max_participation", "start_date", "corporate_action_policy"}:
        return None, _blocked("DAILY_PARAMETERS_INVALID", "每日参数只能设定账户参数和研究起点；结束日期由该日任务固定。")
    update = plan.get("data_update", {"enabled": False})
    if not isinstance(update, dict) or set(update) - {"enabled", "benchmark_codes", "max_requests", "evidence_pack_id", "base_collection_ids"} or type(update.get("enabled")) is not bool:
        return None, _blocked("DAILY_DATA_UPDATE_INVALID", "每日原始更新须明确开启或关闭，只能配置基准、请求预算和已登记来源。")
    if update["enabled"] and not {"enabled", "benchmark_codes", "max_requests"} <= set(update):
        return None, _blocked("DAILY_DATA_UPDATE_INVALID", "开启每日原始更新时，须同时明确基准代码和 1 至 500 次的单轮请求预算。")
    benchmarks, budget = update.get("benchmark_codes", ["000300.SH"]), update.get("max_requests", 100)
    if not isinstance(benchmarks, list) or not 1 <= len(benchmarks) <= 100 or any(not isinstance(code, str) or not re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", code) for code in benchmarks) or len(set(benchmarks)) != len(benchmarks) or type(budget) is not int or not 1 <= budget <= 500:
        return None, _blocked("DAILY_DATA_UPDATE_INVALID", "基准代码须明确且不重复，单轮请求预算须为 1 至 500 的整数。")
    pack_id, base_ids = update.get("evidence_pack_id"), update.get("base_collection_ids", [])
    if (pack_id is not None and (not isinstance(pack_id, str) or not re.fullmatch(r"evidence-pack-[a-f0-9]{64}", pack_id))) or (not isinstance(base_ids, list) or len(base_ids) > 9999 or any(not isinstance(item, str) or not re.fullmatch(r"collection-[a-f0-9]{64}", item) for item in base_ids) or len(base_ids) != len(set(base_ids))):
        return None, _blocked("DAILY_DATA_UPDATE_INVALID", "每日来源须引用已登记证据包和不重复的历史原始集合。")
    try:
        for identity in [plan["baseline_strategy_id"], *candidates]:
            if store.get_document(identity)["kind"] != "strategy":
                raise KeyError(identity)
    except (KeyError, TypeError):
        return None, _blocked("DAILY_STRATEGY_MISSING", "每日计划引用的基线或候选策略版本不存在。")
    from .contracts import ResearchBlocked
    from .research_policy import normalize_adoption_criteria
    try:
        criteria = normalize_adoption_criteria(plan.get("adoption_criteria", {}))
    except ResearchBlocked:
        return None, _blocked("DAILY_ADOPTION_CRITERIA_INVALID", "每日采用门槛仅支持最低总收益、最低相对基线收益增量与最大回撤上限，必须是有限有效数值。")
    normalized = {**plan, "parameters": parameters, "adoption_criteria": criteria}
    if "data_update" in plan:
        normalized["data_update"] = {"enabled": update["enabled"], "benchmark_codes": sorted(benchmarks), "max_requests": budget}
        for key in ("evidence_pack_id", "base_collection_ids"):
            if key in update:
                normalized["data_update"][key] = update[key]
    return deepcopy(normalized), None


def _maturity_counts(calendar, cutoff, start):
    from .research import make_label_ends
    dates = [day for day in calendar if day <= cutoff]
    anchors = [day for day in dates if day >= start]
    rows = []
    for horizon in (1, 3, 5, 7, 10):
        ends = make_label_ends(dates, horizon)
        mature = sum(ends[day] is not None for day in anchors)
        rows.append({"horizon_trading_days": horizon, "mature_anchor_dates": mature,
                     "immature_anchor_dates": len(anchors) - mature, "total_anchor_dates": len(anchors)})
    return {"definition": "T 日收盘后观察，T+1 开盘至 T+h 交易日收盘；只统计结束日期已到的日期锚点。",
            "unit": "trading_date_anchor", "security_return_labels_computed": False,
            "message": "成熟日期数不等于有可交易价格的股票样本数；此处不计算复权收益标签，也不把标签当成账户收益。", "horizons": rows}


def _daily_raw_update(store, plan, day, *, task_id=None):
    """Collect one date's raw evidence without promoting it to a snapshot."""
    from .data import TushareClient
    from .ingestion import collect_raw, DATASETS
    from .security import CredentialError, Keychain
    from .store import digest

    configured = plan["data_update"]
    config = {"start_date": day, "end_date": day, "benchmark_codes": configured["benchmark_codes"], "datasets": sorted(DATASETS)}
    job_id = "collect-" + digest({"instance_id": store.meta("instance_id"), "family_id": plan["family_id"], "date": day, "config": config})[:32]
    update = {"enabled": True, "mode": "daily_raw_collection", "job_id": job_id, "config": config,
              "max_requests": configured["max_requests"], "incremental_fetch_executed": False,
              "http_attempts_this_run": 0, "converted_to_verified_snapshot": False,
              "used_snapshot_id": None, "raw_evidence": "real_unverified"}
    cancelled = (lambda: bool(store.task(task_id)["cancel_requested"])) if task_id else (lambda: False)
    if cancelled():
        return update, {"status": "cancelled", "task_status": "cancelled", "code": "DAILY_CANCELLED", "message": "每日任务已取消，未开始原始更新或研究。"}
    try:
        # Recover a missing journal for this same workspace instance. A migrated
        # instance has a new UUID and does not automatically take over old jobs;
        # those remain resumable through the explicit raw-collection interface.
        resumed_from_collection = False
        if not (store.root / ".ingestion-staging" / job_id).exists():
            resumed_from_collection = any(doc.get("job_id") == job_id for doc in store.iter_documents("data_collection"))
        with TushareClient(Keychain(store).get(), max_attempts=1) as client:
            raw = collect_raw(store, None if resumed_from_collection else config, client=client,
                              job_id=job_id, max_requests=configured["max_requests"], cancel=cancelled)
        update.update(collection_status=raw["status"], progress=raw["progress"], quality=raw["quality"],
                      coverage=raw["coverage"], manifest_id=raw["manifest_id"],
                      http_attempts_this_run=raw["http_attempts_this_run"],
                      incremental_fetch_executed=raw["http_attempts_this_run"] > 0)
        registered = store.publish_collection(raw["manifest_id"])
        update["collection_id"] = registered["id"]
        if registered.get("evidence") != "real_unverified" or registered.get("quality", {}).get("complete") is not False:
            return update, _blocked("DAILY_RAW_EVIDENCE_INVALID", "原始集合的证据级别无法核对，未执行研究。")
        if raw.get("cancelled") or cancelled():
            return update, {"status": "cancelled", "task_status": "cancelled", "code": "DAILY_CANCELLED", "message": "每日任务已取消；原始采集版本及断点保留，未执行研究。"}
        if raw["status"] != "completed":
            return update, _blocked("DAILY_RAW_UPDATE_INCOMPLETE", "当日原始更新尚未完成：可能已用完本轮预算，或存在受阻请求；断点和质量缺口已保留，未执行研究。")
        update["message"] = "当日原始请求已完成并保存，接下来核对来源、历史规则和当时可知条件。"
        return update, None
    except CredentialError as error:
        reason = public_blocked(error)
        return {**update, "reason": reason}, _blocked("DAILY_RAW_CREDENTIAL_REQUIRED", reason["message"])
    except Exception:
        return update, _blocked("DAILY_RAW_UPDATE_FAILED", "当日原始更新未完成核验，已保存的原始版本和断点保持不变；未记录原始异常文本，未执行研究。")


def execute_daily(store, payload, *, task_id=None):
    """Collect, normalize and certify this exact version before new research."""
    submitted = payload.get("plan", store.meta("settings").get("daily_plan"))
    configured = submitted.get("data_update") if isinstance(submitted, dict) else None
    if configured is None:
        return _execute_daily_research(store, payload, task_id=task_id)
    plan, error = validate_daily_plan(store, submitted)
    if error:
        return error
    if not plan["data_update"]["enabled"]:
        return _execute_daily_research(store, {**payload, "plan": plan}, task_id=task_id)
    if payload.get("development_mode") is True:
        return _blocked("DEVELOPMENT_NETWORK_UPDATE_FORBIDDEN", "合成开发模式不能开启真实网络更新；请关闭每日原始更新后使用合成测试链。")
    try:
        day = date.fromisoformat(payload["date"]).isoformat()
    except (KeyError, TypeError, ValueError):
        return _blocked("DAILY_DATE_REQUIRED", "每日任务必须绑定明确日期，未进行网络更新。")
    update, error = _daily_raw_update(store, plan, day, task_id=task_id)
    if error:
        return {**error, "date": day, "family_id": plan["family_id"], "data_update": update,
                "collection_id": update.get("collection_id"), "job_id": update["job_id"],
                "progress": update.get("progress"), "run_ids": [], "candidate_ids": [], "automatic_adoption": False}
    from .normalization import normalize_collections
    from .evidence import publish_normalization
    try:
        collection_ids = list(dict.fromkeys([*plan["data_update"].get("base_collection_ids", []), update["collection_id"]]))
        normalized = normalize_collections(store, collection_ids,
            evidence_pack_id=plan["data_update"].get("evidence_pack_id"),
            cancel=(lambda: bool(store.task(task_id)["cancel_requested"])) if task_id else None,
            max_rows=50_000_000)
        report = publish_normalization(store, normalized)
        update.update(normalization_id=report["id"], normalization_status=normalized["status"],
                      normalization_contracts=normalized["report"].get("contracts", {}),
                      source_relationship="normalized_from_this_collection_and_declared_base_collections",
                      normalized_collection_ids=collection_ids,
                      converted_to_verified_snapshot=normalized["status"] == "completed")
        if normalized["status"] != "completed":
            cancelled = normalized["status"] == "cancelled"
            return {"status": "cancelled" if cancelled else "blocked", "task_status": "cancelled" if cancelled else "blocked",
                    "code": "DAILY_CANCELLED" if cancelled else "DAILY_NORMALIZATION_BLOCKED",
                    "message": "当日原始数据已保存；来源、规则或时点证据尚未通过，缺口报告已保留，未开始新研究。",
                    "date": day, "family_id": plan["family_id"], "data_update": update, "normalization_id": report["id"],
                    "collection_id": update["collection_id"], "job_id": update["job_id"], "run_ids": [], "candidate_ids": [], "automatic_adoption": False}
        payload = {**payload, "snapshot_id": normalized["snapshot_id"]}
    except (KeyError, ValueError, TypeError, OSError):
        return {**_blocked("DAILY_NORMALIZATION_FAILED", "当日原始数据已保存，但来源规范化未完成核验；未回用旧快照开始研究。"),
                "date": day, "family_id": plan["family_id"], "data_update": update, "collection_id": update["collection_id"],
                "job_id": update["job_id"], "run_ids": [], "candidate_ids": [], "automatic_adoption": False}
    try:
        output = _execute_daily_research(store, {**payload, "date": day, "plan": plan}, task_id=task_id, data_update=update)
    except (KeyError, ValueError, TypeError, OSError):
        output = _blocked("DAILY_VERIFIED_SNAPSHOT_REQUIRED", "本轮整理结果未能通过完整研究输入核验，未开始账户研究。")
    if "data_update" not in output:
        output = {**output, "data_update": update}
    if output.get("task_status") == "blocked":
        output.update(collection_id=update.get("collection_id"), job_id=update["job_id"], progress=update.get("progress"))
        if not output.get("run_ids"):
            output["requirements_missing"] = ["VERIFIED_SNAPSHOT_COVERING_REQUESTED_DATE", "RAW_DATA_NORMALIZATION_AND_RULE_ACCEPTANCE"]
    return output


def _execute_daily_research(store, payload, *, task_id=None, data_update=None):
    """Run an explicit finite exploratory family on an already validated snapshot.

    Each completed or rejected account is preserved. Repeating this observation
    never produces a new confirmatory p-value or silently adopts a candidate.
    """
    if not payload.get("snapshot_id"):
        return _blocked("DAILY_DATA_REQUIRED", "每日流程尚无验收通过的完整数据快照；不会把接口连通或代表样本当成全市场数据更新成功。")
    development = payload.get("development_mode") is True
    reader = open_snapshot(store.root / "snapshots", payload["snapshot_id"])
    reader.verify()
    if development:
        doc = store.get_document(payload["snapshot_id"])
        snapshot = reader.metadata
        if doc["kind"] != "snapshot" or snapshot.get("evidence") != "synthetic" or snapshot.get("quality", {}).get("complete") is not True:
            return _blocked("DEVELOPMENT_SNAPSHOT_REQUIRED", "开发模式只接受明确完整的合成快照，不用于降低真实数据验收要求。")
        error = None
    else:
        snapshot, error = _calendar_snapshot(store, payload["snapshot_id"], reader=reader)
    if error:
        return error
    try:
        day = date.fromisoformat(payload["date"]).isoformat()
    except (KeyError, TypeError, ValueError):
        return _blocked("DAILY_DATE_REQUIRED", "每日任务必须绑定明确日期。")
    coverage = {"start_date": snapshot["calendar"][0], "end_date": snapshot["calendar"][-1]} if development else snapshot["calendar_coverage"]
    if not coverage["start_date"] <= day <= coverage["end_date"]:
        return _blocked("DAILY_DATE_UNCOVERED", "该日期不在已验证交易日历覆盖范围内。")
    if day not in snapshot["calendar"]:
        return {"status": "no_trading", "task_status": "succeeded", "date": day,
                "snapshot_id": snapshot["id"], "message": "官方日历确认该日不开市，已保留无需研究记录。"}
    plan, error = validate_daily_plan(store, payload.get("plan", store.meta("settings").get("daily_plan")))
    if error:
        return error
    start = plan["parameters"].get("start_date", snapshot["calendar"][0])
    try:
        if date.fromisoformat(start).isoformat() != start or start > day or start < snapshot["calendar"][0]:
            raise ValueError()
    except (TypeError, ValueError):
        return _blocked("DAILY_START_UNCOVERED", "研究起点无效或不在截至该日的快照覆盖范围内。")
    from .build_info import build_identity
    from .contracts import ResearchBlocked
    from .engine import run_backtest, make_view
    from .evidence import require_snapshot_review, EvidenceError
    from .detail_store import DetailSink
    from .store import digest
    try:
        require_snapshot_review(store, reader)
        view = make_view(reader)
        view.validate_days([value for value in view.calendar if start <= value <= day])
    except (ResearchBlocked, EvidenceError) as exc:
        return {**_blocked("DAILY_VERIFIED_SNAPSHOT_REQUIRED", "快照尚未通过本机来源和当日账户输入验收；未执行研究。"), "reason": public_blocked(exc)}
    decision_time = snapshot.get("decision_time", "21:30")
    observed = datetime.now(SHANGHAI)
    if day == observed.date().isoformat():
        # A minute-resolution model must never round forward into a time that
        # has not happened. Later publications remain unavailable this run.
        rounded = observed.replace(second=0, microsecond=0)
        if rounded.date() != observed.date() or rounded.time() < time(15) or rounded.strftime("%H:%M") < decision_time:
            return _blocked("DAILY_DECISION_WINDOW_NOT_READY", "当前时间未到该资料声明的收盘观察时点，或已跨越当日观察窗口；未提前使用资料。")
        decision_time = rounded.strftime("%H:%M")
    if data_update is not None:
        data_update = {**data_update, "used_snapshot_id": snapshot["id"], "used_snapshot_evidence": snapshot["evidence"],
                       "source_relationship": "normalized_from_this_collection_and_declared_base_collections"}
    frozen = {"date": day, "snapshot_id": snapshot["id"], "plan": plan, "development_mode": development,
              "evaluation_kind": "exploratory_observation", "confirmatory_test": False,
              "decision_time": decision_time, "decision_timezone": "Asia/Shanghai", "observed_at": observed.isoformat()}
    if data_update is not None:
        frozen["data_update"] = data_update
    plan_doc = store.add_document("daily_plan", frozen)
    operation_id = task_id or "standalone-" + digest(frozen)[:24]
    run_ids, observations = [], []
    provenance = build_identity()
    baseline_metrics = None
    use_details = reader.verify()["rows"]["bars"] > 10_000
    for index, strategy_id in enumerate([plan["baseline_strategy_id"], *plan["candidate_strategy_ids"]]):
        if task_id and store.task(task_id)["cancel_requested"]:
            return {"status": "cancelled", "task_status": "cancelled", "message": "每日研究已取消；已完成试验仍保留。", "run_ids": run_ids}
        strategy = store.get_document(strategy_id)
        parameters = {**plan["parameters"], "end_date": day, "decision_time": decision_time}
        sink = DetailSink(store.root / "research-details", owner_id=task_id) if use_details else None
        try:
            spec = deepcopy(strategy["spec"])
            if "strategy" not in spec:
                spec = {"strategy": spec}
            spec.update(parameters)
            output = run_backtest(spec, view, detail_sink=sink) if sink is not None else run_backtest(spec, view)
            if output.get("detail_refs"):
                published = store.publish_detail_files(output["detail_refs"]["detail_id"])
                if any(published.get(key) != value for key, value in output["detail_refs"].items()):
                    raise ValueError("detail reference mismatch")
        except ResearchBlocked as exc:
            # Codes emitted by the built-in contracts carry the rejection
            # category; user-code exception text is never persisted.
            output = {"status": "blocked", "evidence": snapshot["evidence"], "reason": public_blocked(exc)}
        except Exception:
            output = {"status": "failed", "evidence": snapshot["evidence"], "reason": {
                "code": "DAILY_ACCOUNT_FAILED", "message": "账户执行失败，已保留此次试验；未记录原始异常内容。"}}
        finally:
            if sink is not None:
                sink.abort()
        identity = f"run-{operation_id}-{index}"
        run = store.add_document("run", {"task_id": task_id, "run_kind": "backtest", "strategy_id": strategy_id,
            "snapshot_id": snapshot["id"], "parameters": parameters, "daily_plan_id": plan_doc["id"],
            "evidence": snapshot["evidence"], "result": output, "provenance": provenance}, identity)
        run_ids.append(run["id"])
        completed = output.get("status") == "completed"
        metrics = output.get("metrics", {})
        if index == 0 and completed:
            baseline_metrics = metrics
        delta = None
        if index and completed and baseline_metrics is not None:
            delta = {key: metrics[key] - baseline_metrics[key] for key in ("total_return", "max_drawdown", "average_exposure")
                     if isinstance(metrics.get(key), (int, float)) and isinstance(baseline_metrics.get(key), (int, float))}
        observation = {"role": "baseline" if index == 0 else "candidate", "strategy_id": strategy_id, "run_id": run["id"],
            "status": output.get("status"), "zero_trades": completed and output.get("detail_counts", {}).get("fills", len(output.get("fills", []))) == 0, "metrics": metrics,
            "increment_against_baseline": delta, "last_account_day": output.get("equity_curve", [{}])[-1].get("date"),
            "last_account_return": output.get("equity_curve", [{}])[-1].get("return")}
        observations.append(observation)
    # Cancellation and final report publication share the same lock as
    # Store.cancel. Completed account trials remain useful evidence, but a
    # cancelled family must not acquire a successful daily report afterwards.
    from .labels import build_label_report, LabelError
    eligible_anchors = [value for value in snapshot["calendar"] if start <= value <= day]
    try:
        security_labels = build_label_report(reader, as_of=day, decision_time=decision_time,
            anchor_start=eligible_anchors[-10:][0], anchor_end=day, include_rows=False,
            cancelled=(lambda: store.task(task_id)["cancel_requested"]) if task_id else None)
        security_labels["scope"] = "most_recent_10_signal_dates_per_report_not_cumulative"
    except LabelError as exc:
        security_labels = {"status": "blocked", "message": str(exc), "evidence": snapshot["evidence"]}
    with store.freeze():
        if task_id:
            current = store.task(task_id)
            if current["status"] != "running" or current["cancel_requested"]:
                return {"status": "cancelled", "task_status": "cancelled", "message": "每日研究已取消；已完成试验仍保留。", "run_ids": run_ids}
        return _publish_daily_report(store, task_id, operation_id, plan, snapshot, plan_doc, run_ids, observations, day, development, start, security_labels, data_update)


def _publish_daily_report(store, task_id, operation_id, plan, snapshot, plan_doc, run_ids, observations, day, development, start, security_labels, data_update=None):
    """Caller holds the publication lock across candidates, report and task."""
    from .research_policy import assess_adoption
    candidates = []
    assessments = []
    baseline_account = store.get_document(run_ids[0]).get("result")
    for index, observation in enumerate(observations[1:], 1):
        assessment = assess_adoption(plan.get("adoption_criteria", {}), store.get_document(observation["run_id"]).get("result"),
                                    baseline_account, account_mode="daily_exploratory_account")
        observation["adoption_assessment"] = assessment
        candidate = store.add_document("candidate", {"strategy_id": observation["strategy_id"], "run_id": observation["run_id"],
            "baseline_run_id": run_ids[0], "snapshot_id": snapshot["id"], "daily_plan_id": plan_doc["id"],
            "family_id": plan["family_id"], "status": observation["status"], "evidence": snapshot["evidence"],
            "evaluation_kind": "exploratory_observation", "confirmatory_test": False, "adopted": False,
            "adoption_assessment": assessment,
            "observation": observation, "note": "已预登记候选的观察记录；不表示优于基线，必须人工决定是否采用。"},
            f"candidate-{operation_id}-{index}")
        candidates.append(candidate["id"])
        assessments.append({"candidate_id": candidate["id"], **assessment})
    criteria = plan.get("adoption_criteria", {})
    assessment_status = "not_registered" if not criteria else "blocked" if any(row["status"] == "blocked" for row in assessments) else "completed"
    all_complete = (all(row["status"] == "completed" for row in observations) and security_labels["status"] == "completed"
                    and assessment_status != "blocked")
    output = {"status": "completed" if all_complete else "partial", "task_status": "succeeded" if all_complete else "blocked",
        "message": "有限每日观察完成；候选未自动采用。" if all_complete else "部分账户、标签或采用门槛无法核验；所有试验均已保留，未宣称完整成功。",
        "date": day, "snapshot_id": snapshot["id"], "evidence": snapshot["evidence"], "development_mode": development,
        "daily_plan_id": plan_doc["id"], "family_id": plan["family_id"], "run_ids": run_ids, "candidate_ids": candidates,
        "observations": observations, "label_maturity": _maturity_counts(snapshot["calendar"], day, start),
        "security_price_labels": security_labels,
        "adoption_assessment": {"criteria": criteria, "account_mode": "daily_exploratory_account", "status": assessment_status,
            "candidates": assessments, "automatic_adoption": False, "significance_used": False,
            "definition": "执行本次运行前登记的数值采用门槛；每日结果仍是探索记录，没有新的确认检验，也不会自动采用。"},
        "confirmatory_test": False, "automatic_adoption": False,
        "data_update": data_update or {"enabled": False, "mode": "existing_frozen_snapshot", "incremental_fetch_executed": False,
                        "message": "本次未开启原始更新，只读取已有完整快照。"},
        "warnings": ["每日重复观察是探索性记录，不是新的独立确认实验，不产生自动显著性结论。"]}
    if development:
        output["warnings"].append("全部结果来自显式合成开发数据，不能用于真实市场结论或自动补跑。")
    if data_update is not None:
        output["warnings"].append("账户输入来自本次原始集合与明示历史集合的已审规范化版本；原始响应、审查来源及缺口报告均保留。")
    identity = "daily-report-" + operation_id
    result = {"id": identity, **output}
    if task_id:
        store.publish_result(task_id, result, kind="daily_report", payload=output, document_id=identity,
                             status=output["task_status"], message=output["message"])
    else:
        store.add_document("daily_report", output, identity)
    return result


def enqueue_daily(store, *, now=None, limit=31):
    """Both triggers freeze the same per-day plan without replaying old work."""
    settings = store.meta("settings")
    result = {"checked_at": utcnow(), "task_ids": []}
    def finish(extra):
        result.update(extra)
        store.set_meta("last_daily_check", result)
        return result
    if not settings.get("schedule_enabled"):
        return finish({"status": "disabled", "message": "调度默认关闭，未创建自动任务。"})
    if system_timezone() != "Asia/Shanghai":
        return finish(_blocked("SYSTEM_TIMEZONE_UNSUPPORTED", "系统时区不是 Asia/Shanghai，自动调度暂停。"))
    plan, error = validate_daily_plan(store, settings.get("daily_plan"))
    if error:
        return finish(error)
    current = now or datetime.now(SHANGHAI)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("补跑检查时间必须包含时区。")
    if type(limit) is not int or not 1 <= limit <= 31:
        raise ValueError("每次补跑上限须在 1 至 31 之间。")
    current = current.astimezone(SHANGHAI)
    due = current.date() if current.time() >= time(21, 30) else current.date() - timedelta(days=1)
    try:
        selected = _selected_snapshot(store, settings)
        if not selected:
            return finish(_blocked("VERIFIED_CALENDAR_REQUIRED", "尚无已验收真实快照和完整交易日历，无法判断遗漏交易日。"))
        snapshot, error = _calendar_snapshot(store, selected["id"])
    except (KeyError, TypeError, ValueError, OSError):
        return finish(_blocked("DAILY_SNAPSHOT_NOT_READY", "所选每日快照缺失、损坏或格式不完整。"))
    if error:
        return finish(error)
    if snapshot["calendar_coverage"]["end_date"] < due.isoformat():
        return finish(_blocked("CALENDAR_NOT_CURRENT", "官方日历尚未覆盖本次检查日期，不能猜测缺失日期或按周一至周五补跑。"))
    start = store.meta("daily_start_date", snapshot["calendar_coverage"]["start_date"])
    try:
        if date.fromisoformat(start).isoformat() != start:
            raise ValueError()
    except (TypeError, ValueError):
        return finish(_blocked("CALENDAR_START_INVALID", "补跑起点不是有效的日期。"))
    if start < snapshot["calendar_coverage"]["start_date"]:
        return finish(_blocked("CALENDAR_START_UNCOVERED", "补跑起点早于已验证日历的覆盖起点。"))
    missing = []
    with store.freeze():
        for day in snapshot["calendar"]:
            if not start <= day <= due.isoformat():
                continue
            key = "daily:" + day
            with store.connect() as db:
                old = db.execute("SELECT id FROM tasks WHERE idempotency_key=?", (key,)).fetchone()
            if old:
                continue
            missing.append(day)
            if len(result["task_ids"]) < limit:
                task = store.enqueue("daily", {"date": day, "snapshot_id": snapshot["id"], "plan": deepcopy(plan)}, key)
                result["task_ids"].append(task["id"])
    return finish({"status": "queued" if result["task_ids"] else "up_to_date", "due_date": due.isoformat(),
        "remaining_dates": max(0, len(missing) - len(result["task_ids"])),
        "message": "遗漏日期已生成持久任务；执行是否成功取决于数据和研究验收。" if result["task_ids"] else "已验证日历范围内没有未记录的遗漏交易日。"})
