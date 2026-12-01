"""Same-origin local API. Computation is only enqueued here."""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime
import json
import platform
from pathlib import Path
import sqlite3
import sys
import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles

from .store import Store, StoreError, digest
from .security import SessionGuard, Keychain, CredentialError
from .build_info import build_identity
from .drafts import create_local_draft, local_contract_issues
from .macro import validate_macro, MacroError
from .contracts import ResearchBlocked
from .strategies import load_strategy
from .ai_budget import AIError
from .detail_store import DetailReader, DetailError
from .evidence import EvidenceError

MAX_BODY = 1024 * 1024
COOKIE = "lqw_session"
ENGINE_PARAMETERS = {"initial_cash", "commission_rate", "minimum_commission", "slippage_bps", "max_participation", "start_date", "end_date", "decision_time", "corporate_action_policy", "cash_payment_timing"}


class ApiError(ValueError):
    def __init__(self, code, message, status=400):
        self.code, self.status = code, status
        super().__init__(message)


def error(code, message, status=400):
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


async def payload(request, *, allowed=None):
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        raise ApiError("JSON_REQUIRED", "操作请求必须使用 JSON。", 415)
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > MAX_BODY:
            raise ApiError("BODY_TOO_LARGE", "输入超过 1 MiB，请缩小规格。", 413)
    def unique(pairs):
        output = {}
        for key, value in pairs:
            if key in output:
                raise ValueError()
            output[key] = value
        return output
    try:
        value = json.loads(raw, object_pairs_hook=unique, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (ValueError, UnicodeError):
        raise ApiError("INVALID_JSON", "输入不是合法的 JSON 对象。") from None
    if not isinstance(value, dict):
        raise ApiError("OBJECT_REQUIRED", "输入必须是对象。")
    if allowed is not None and set(value) - set(allowed):
        raise ApiError("UNKNOWN_FIELD", "存在未支持的字段；请核对当前规格，系统不会忽略它。")
    return value


def _id(body, field):
    value = body.get(field)
    if not isinstance(value, str) or not value or len(value) > 100:
        raise ApiError("MISSING_REFERENCE", f"请选择有效的 {field}。")
    return value


def create_app(store: Store, guard: SessionGuard, *, static_dir=None, environment=None, daily_data=None):
    @asynccontextmanager
    async def lifespan(application):
        try:
            yield
        finally:
            application.state.daily_backtests.close()

    app = FastAPI(title="本地量化工作台", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.store, app.state.guard = store, guard
    keychain = Keychain(store)
    # Cookies do not isolate by port. Each workspace/server needs its own name.
    cookie_name = COOKIE + "_" + digest({"instance": store.meta("instance_id"), "host": guard.host})[:16]

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        host, origin = request.headers.get("host"), request.headers.get("origin")
        is_api = request.url.path.startswith("/api/")
        if host != guard.host or (origin is not None and origin != guard.origin):
            return error("ORIGIN_DENIED", "拒绝不匹配的本机地址或跨站请求。", 403)
        if request.method == "OPTIONS":
            return error("CROSS_SITE_DISABLED", "应用不接受跨站调用。", 403)
        if is_api:
            try:
                guard.request_allowed(host=host, origin=origin, method=request.method, cookie=request.cookies.get(cookie_name), csrf=request.headers.get("x-csrf-token"), bootstrap=request.url.path == "/api/v1/session" and request.method == "POST")
            except PermissionError as exc:
                return error("SESSION_DENIED", str(exc), 403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        return response

    @app.exception_handler(ApiError)
    async def api_exception(_request, exc):
        return error(exc.code, str(exc), exc.status)

    @app.exception_handler(KeyError)
    async def missing(_request, _exc):
        return error("REFERENCE_NOT_FOUND", "所选版本、任务或结果不存在。", 404)

    @app.exception_handler(CredentialError)
    async def credential_error(_request, exc):
        return error(exc.code, str(exc), 409)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request, _exc):
        # Never reflect supplied input, especially credential request bodies.
        return error("VALIDATION_FAILED", "请求参数格式不正确。", 422)

    @app.exception_handler(StoreError)
    @app.exception_handler(ResearchBlocked)
    @app.exception_handler(MacroError)
    @app.exception_handler(AIError)
    @app.exception_handler(DetailError)
    @app.exception_handler(EvidenceError)
    async def domain_error(_request, exc):
        return error(getattr(exc, "code", type(exc).__name__), str(exc), 409)

    @app.exception_handler(Exception)
    async def unexpected(_request, _exc):
        return error("INTERNAL_ERROR", "操作失败；原记录保留。请查看任务状态或本机诊断。", 500)

    @app.get("/health")
    def health():
        return {"status": "ok", "instance_id": store.meta("instance_id")}

    @app.post("/api/v1/session")
    async def exchange(request: Request):
        data = await payload(request, allowed={"nonce"})
        try:
            token, csrf = guard.exchange(data.get("nonce"))
        except PermissionError as exc:
            return error("SESSION_DENIED", str(exc), 403)
        response = JSONResponse({"csrf": csrf})
        # HTTP is confined to loopback. Strict HttpOnly cookie is never exported.
        response.set_cookie(cookie_name, token, httponly=True, samesite="strict", path="/", max_age=guard.ttl)
        return response

    @app.get("/api/v1/session")
    def session(request: Request):
        return {"csrf": guard.validate(request.cookies.get(cookie_name)).csrf}

    @app.get("/api/v1/state")
    def state():
        runs = []
        for item in store.iter_documents("run"):
            result = item.get("result", {})
            runs.append({k: v for k, v in item.items() if k != "result"} | {"metrics": result.get("metrics", {}), "status": result.get("status", item.get("status")), "model": result.get("model"), "evidence": result.get("evidence", item.get("evidence")), "accounting_validated": result.get("accounting_validated", False)})
        collections = [{key: value for key, value in item.items() if key not in {"requests", "receipts", "files"}}
                       for item in store.iter_documents("data_collection")]
        from .evidence import review_status
        packs = [{key: value for key, value in item.items() if key != "pack"} |
                 {"source_count": len(item["pack"].get("sources", [])), "local_review": review_status(store, item)}
                 for item in store.iter_documents("evidence_pack")]
        normalizations = [{key: value for key, value in item.items() if key != "report"} |
                          {"contracts": item["report"].get("contracts", {}), "counts": item["report"].get("counts", {}),
                           "issues_count": len(item["report"].get("issues", []))}
                          for item in store.iter_documents("normalization")]
        from .ai import capability
        capabilities = keychain.status()
        probe = store.meta("last_probe", {})
        capabilities["interfaces"] = [{"name": name, **entry} for name, entry in probe.get("capabilities", {}).items()]
        capabilities["last_probe"] = probe
        return {"workspace": {"path": str(store.root), "instance_id": store.meta("instance_id"), "historical_data_mode": store.meta("historical_data_mode",False)}, "environment": environment or {"python": platform.python_version(), "sqlite": sqlite3.sqlite_version, "platform": platform.platform(), "arch": platform.machine(), "packaged": bool(getattr(sys, "frozen", False)), "checks": []}, "capabilities": {"tushare": capabilities, "ai": capability(), "schedule": {"enabled": store.meta("settings").get("schedule_enabled") is True, "reason": "默认关闭；仅在真实完整快照和明确计划通过检查后，才能显式启用"}}, "strategies": store.documents("strategy"), "snapshots": store.documents("snapshot"), "data_collections": collections, "daily_quality": [{k: v for k, v in item.items() if k != "report"} for item in store.iter_documents("daily_quality")], "scope_coverage": store.documents("scope_coverage"), "historical_data": store.documents("historical_data"), "historical_assessments": [{k:v for k,v in item.items() if k not in {"categories","retained_scope","account_blockers","fact_records"}} for item in store.iter_documents("historical_assessment")], "historical_compilations": store.documents("historical_compilation"), "evidence_packs": packs, "normalizations": normalizations, "evidence_reviews": store.documents("evidence_review"), "runs": runs, "tasks": store.tasks(), "macro_versions": store.documents("macro"), "candidates": store.documents("candidate"), "settings": store.meta("settings"), "worker": store.meta("worker_status", {"status": "unverified"}), "build": build_identity()}

    def queued(kind, body, key=None):
        from .historical_access import guard_task
        guard_task(store,kind,body)
        task = store.enqueue(kind, body, key)
        return {"task_id": task["id"], "status": task["status"]}

    @app.post("/api/v1/demo")
    async def demo(request: Request):
        await payload(request, allowed=set())
        return queued("demo", {}, "demo-v1")

    @app.post("/api/v1/strategy-drafts")
    async def draft(request: Request):
        body = await payload(request, allowed={"text", "template", "lookback", "weights"})
        result = create_local_draft(body)
        return store.add_document("draft", result)

    @app.post("/api/v1/strategy-drafts/{identity}/resolve")
    async def resolve_draft(identity: str, request: Request):
        body = await payload(request, allowed={"spec", "semantics_confirmed"})
        original = store.get_document(identity)
        if original["kind"] != "draft" or body.get("semantics_confirmed") is not True:
            raise ApiError("SEMANTICS_UNCONFIRMED", "请逐条核对草稿并明确确认本次人工修订。")
        spec = body.get("spec")
        if not isinstance(spec, dict) or set(spec) - (ENGINE_PARAMETERS | {"strategy"}) or not isinstance(spec.get("strategy"), dict) or spec["strategy"].get("kind") not in {"moving_average", "buy_hold", "targets"}:
            raise ApiError("DRAFT_DECLARATIVE_ONLY", "AI 草稿修订只接受明确的声明式策略；不接收模型代码。")
        load_strategy(spec["strategy"])
        return store.add_document("draft", {"status": "draft", "parent_draft_id": identity,
            "text": original.get("text", ""), "original_unresolved": original.get("unresolved", []),
            "suggested_spec": spec, "unresolved": [], "requires_confirmation": True,
            "human_revision": True, "semantics_confirmed": True, "uses_cloud_ai": False})

    @app.get("/api/v1/ai/status")
    def ai_status():
        from .ai import capability
        return capability()

    @app.post("/api/v1/ai/status/check")
    async def check_ai_status(request: Request):
        from .ai import capability
        from starlette.concurrency import run_in_threadpool
        await payload(request, allowed=set())
        return await run_in_threadpool(capability, interactive=True)

    @app.post("/api/v1/ai/previews")
    async def ai_preview(request: Request):
        from .ai_workflow import create_preview
        from starlette.concurrency import run_in_threadpool
        body = await payload(request, allowed={"purpose", "text", "run_id"})
        return await run_in_threadpool(create_preview, store, body)

    @app.post("/api/v1/ai/submit")
    async def submit_ai(request: Request):
        body = await payload(request, allowed={"preview_id", "external_send_confirmed"})
        preview = store.get_document(_id(body, "preview_id"))
        if preview["kind"] != "ai_preview" or body.get("external_send_confirmed") is not True:
            raise ApiError("AI_SEND_CONFIRMATION", "请先查看用途和完整待发送内容，再明确提交本次 AI 操作。")
        from .ai_budget import Budget
        from starlette.concurrency import run_in_threadpool
        status = await run_in_threadpool(Budget().summary)
        if status["closed"]:
            raise ApiError("AI_ROUND_CLOSED", "本轮付费授权已关闭。", 409)
        # The same preview click is idempotent. An explicit retry is a new attempt.
        return queued("ai", {"preview_id": preview["id"]}, "ai-preview-"+preview["id"])

    @app.get("/api/v1/ai/results/{identity}")
    def ai_result(identity: str):
        item = store.get_document(identity)
        if item["kind"] not in {"draft", "ai_explanation"}:
            raise ApiError("AI_RESULT_REQUIRED", "所选记录不是 AI 草稿或合成解释。")
        return item

    @app.post("/api/v1/credentials/deepseek")
    async def ai_credentials(request: Request):
        from starlette.concurrency import run_in_threadpool
        from .ai_workflow import stage_key
        body = await payload(request, allowed={"key"})
        account = await run_in_threadpool(stage_key, body.get("key"))
        return queued("ai_credential", {"candidate_account": account})

    @app.post("/api/v1/strategies")
    async def strategy(request: Request):
        body = await payload(request, allowed={"name", "description", "spec", "parent_id", "draft_id", "semantics_confirmed"})
        if not isinstance(body.get("name"), str) or not body["name"].strip() or len(body["name"]) > 100:
            raise ApiError("NAME_REQUIRED", "请输入不超过 100 字的策略名称。")
        spec = body.get("spec")
        if not isinstance(spec, dict) or not isinstance(spec.get("strategy"), dict) or set(spec) - (ENGINE_PARAMETERS | {"strategy"}):
            raise ApiError("SPEC_REQUIRED", "策略规格必须含 strategy，并仅使用已支持的研究参数。")
        if spec["strategy"].get("kind") not in {"buy_hold", "moving_average", "targets", "python", "factor_rules"}:
            raise ApiError("STRATEGY_KIND", "请选择买入持有、均线、明确目标、因子条件或 Python 策略；宏观覆层请从宏观研究入口生成。")
        if body.get("parent_id"):
            parent = store.get_document(body["parent_id"])
            if parent["kind"] != "strategy":
                raise ApiError("PARENT_INVALID", "父版本不是策略。")
        if body.get("draft_id"):
            draft = store.get_document(body["draft_id"])
            if draft["kind"] != "draft" or draft.get("unresolved") or body.get("semantics_confirmed") is not True:
                raise ApiError("SEMANTICS_UNCONFIRMED", "草稿仍有歧义或尚未确认，不能成为可执行版本。")
            if digest(spec) != digest(draft.get("suggested_spec")):
                raise ApiError("DRAFT_SPEC_CHANGED", "当前规格与已确认草稿不同；请先保存人工修订草稿再确认，不能沿用旧确认。")
            # Recheck old/imported records too; a stored empty unresolved list
            # or an old frontend confirmation cannot prove prose consistency.
            revised = draft.get("human_revision") is True and draft.get("semantics_confirmed") is True
            if revised:
                parent_id = draft.get("parent_draft_id")
                if not isinstance(parent_id, str) or store.get_document(parent_id)["kind"] != "draft":
                    raise ApiError("DRAFT_REVISION_REQUIRED", "人工修订缺少可核对的原草稿。")
            elif local_contract_issues(draft.get("text"), spec):
                raise ApiError("DRAFT_TEXT_CONFLICT", "原文与草稿规则尚未核对一致；请重新生成或保存明确的人工修订，不能沿用旧确认。")
        # Built-in strategies can be validated without executing user Python.
        if spec["strategy"].get("kind") == "python":
            if spec["strategy"].get("trusted_code_ack") is not True or not isinstance(spec["strategy"].get("source"), str):
                raise ApiError("TRUSTED_CODE_REQUIRED", "请确认这是你信任的本地 Python 代码。")
            try:
                compile(spec["strategy"]["source"], "<strategy>", "exec")
            except SyntaxError:
                raise ApiError("PYTHON_SYNTAX", "Python 代码存在语法错误，未保存为可运行版本。") from None
        elif spec["strategy"].get("kind") == "factor_rules":
            # Validate contracts without instantiating/importing Python factors.
            from .factors import normalize_factor_strategy
            normalize_factor_strategy(spec["strategy"], allow_unfitted=True)
            for factor in spec["strategy"].get("factors", []):
                if factor.get("kind") == "python":
                    try:
                        compile(factor["source"], "<factor>", "exec")
                    except SyntaxError:
                        raise ApiError("PYTHON_SYNTAX", "Python 因子有语法错误，未保存。") from None
        else:
            load_strategy(spec["strategy"])
        return store.add_document("strategy", body)

    def validate_run_request(body, *, purpose=None):
        strategy = store.get_document(_id(body, "strategy_id"))
        snapshot = store.get_document(_id(body, "snapshot_id"))
        if strategy["kind"] != "strategy" or snapshot["kind"] != "snapshot":
            raise ApiError("REFERENCE_KIND", "策略或快照引用类型不正确。")
        params = body.get("parameters", {})
        if not isinstance(params, dict) or set(params) - ENGINE_PARAMETERS:
            raise ApiError("PARAMETERS_INVALID", "研究参数包含未支持的字段。")
        quality = snapshot.get("quality")
        if not isinstance(quality, dict) or quality.get("complete") is not True:
            raise ApiError("DATA_INCOMPLETE", "所选快照有关键缺口，不能开始账户研究。", 409)
        from .evidence import require_snapshot_review
        from .multiyear_contract import VERSION as MULTIYEAR_VERSION
        contract = snapshot.get("daily_research")
        if (purpose == "backtest" and snapshot.get("evidence") == "research_model"
                and isinstance(contract, dict) and contract.get("schema_version") == MULTIYEAR_VERSION):
            # Admission is not qualification: the isolated worker always
            # replays the frozen sources before computing or publishing.
            # Replaying them here blocks the async service before a task exists.
            from .multiyear_inputs import VERSION as INPUT_VERSION
            source = snapshot.get("source")
            if not isinstance(source, dict):
                raise ApiError("MULTIYEAR_INPUT_REFERENCE", "多年快照缺少有效的原件登记。", 409)
            manifest = source.get("input_manifest_sha256")
            if (not isinstance(manifest, str) or len(manifest) != 64
                    or any(char not in "0123456789abcdef" for char in manifest)
                    or source.get("input_kind") != INPUT_VERSION
                    or source.get("daily_input_id") != "multiyear-input-" + manifest):
                raise ApiError("MULTIYEAR_INPUT_REFERENCE", "多年快照的原件身份或版本不一致。", 409)
            registered = store.get_document(source["daily_input_id"])
            if (registered.get("kind") != "daily_input" or registered.get("schema_version") != INPUT_VERSION
                    or registered.get("manifest_id") != manifest):
                raise ApiError("MULTIYEAR_INPUT_REFERENCE", "多年原件登记与快照不一致。", 409)
        else:
            require_snapshot_review(store, snapshot, purpose=purpose)
        from .research_scope import require_spec, ScopeError
        spec = strategy["spec"]
        if "strategy" not in spec:
            spec = {"strategy": spec}
        try:
            require_spec(snapshot.get("research_scope"), {**spec, **params})
        except ScopeError:
            raise ApiError("FROZEN_CASE_RESEARCH_MISMATCH", "所选资料仅支持已冻结的策略、账户参数和评价日期。", 409) from None
        if snapshot.get("evidence") == "research_model":
            from .daily_contract import check_spec
            check_spec(snapshot.get("daily_research"), {**spec, **params})

    @app.post("/api/v1/data/daily-research")
    async def daily_research(request: Request):
        body = await payload(request, allowed={"collection_id", "path"})
        if not isinstance(body.get("path"), str) or not Path(body["path"]).expanduser().is_dir():
            raise ApiError("DAILY_INPUT_REQUIRED", "请选择已冻结的研究输入目录。")
        if "collection_id" not in body:
            # Full source replay belongs to the bounded background task. Doing
            # it in this async route blocks the service before progress exists.
            # import_and_normalize checks all bytes before copying/publishing.
            return queued("daily_research", body)
        collection = store.get_document(_id(body, "collection_id"))
        if collection["kind"] != "data_collection" or not isinstance(body.get("path"), str) or not Path(body["path"]).expanduser().is_dir():
            raise ApiError("DAILY_INPUT_REQUIRED", "请选择已有Tushare采集版本及已冻结的AKShare核对资料目录。")
        return queued("daily_research", body)

    @app.post('/api/v1/data/historical-versions')
    async def historical_import(request: Request):
        body=await payload(request,allowed={'path'})
        if not isinstance(body.get('path'),str) or not Path(body['path']).expanduser().is_dir():
            raise ApiError('HISTORICAL_VERSION_REQUIRED','请选择已生成的历史资料版本目录。')
        return queued('historical_data_import',body)

    @app.get('/api/v1/data/historical-versions/{identity}/securities')
    def historical_securities(identity: str, query: str = ''):
        from .historical_data import search_securities
        document=store.get_document(identity)
        if document['kind'] != 'historical_data' or len(query)>80:
            raise ApiError('HISTORICAL_VERSION_REQUIRED','历史资料版本或查询条件不正确。')
        return {'records':search_securities(store.root/document['path'],query)}

    @app.post('/api/v1/data/historical-versions/{identity}/assess')
    async def historical_assess(identity: str, request: Request):
        body=await payload(request,allowed={'security_ids','start','end','purpose'})
        document=store.get_document(identity)
        securities=body.get('security_ids')
        if (document['kind']!='historical_data' or not isinstance(securities,list) or not 1<=len(securities)<=100
            or any(not isinstance(sid,str) for sid in securities)):
            raise ApiError('HISTORICAL_SELECTION','请选择1至100个明确的历史身份。')
        return queued('historical_data_assessment',{'version_id':identity,**body})

    @app.get('/api/v1/data/historical-assessments/{identity}')
    def historical_assessment(identity: str):
        document=store.get_document(identity)
        if document['kind'] not in {'historical_assessment','historical_compilation'}:
            raise ApiError('REFERENCE_KIND','该记录不是历史资料核验结果。')
        return document

    @app.get("/api/v1/data/daily-quality/{identity}")
    def daily_quality(identity: str):
        doc = store.get_document(identity)
        if doc["kind"] != "daily_quality":
            raise ApiError("REFERENCE_KIND", "该记录不是日频研究数据核对报告。")
        return doc

    @app.post("/api/v1/backtests")
    async def backtest(request: Request):
        body = await payload(request, allowed={"strategy_id", "snapshot_id", "parameters"})
        validate_run_request(body, purpose="backtest")
        return queued("backtest", body)

    @app.get("/api/v1/tasks/{identity}")
    def task(identity: str):
        return store.task(identity)

    @app.get("/api/v1/tasks/{identity}/trials")
    def task_trials(identity: str):
        store.task(identity)
        latest = {}
        for item in store.iter_documents("rolling_trial"):
            if item.get("task_id") != identity:
                continue
            attempt = item["attempt"]
            if attempt["attempt_index"] in latest:
                continue
            latest[attempt["attempt_index"]] = {"id": item["id"],
                **{key: value for key, value in attempt.items() if key != "result"},
                "result_saved": "result" in attempt}
        return {"task_id": identity, "trials": [latest[index] for index in sorted(latest)]}

    @app.get("/api/v1/trials/{identity}")
    def trial_detail(identity: str):
        item = store.get_document(identity)
        if item["kind"] != "rolling_trial":
            raise ApiError("TRIAL_REQUIRED", "所选版本不是滚动研究子试验。")
        return item

    @app.post("/api/v1/tasks/{identity}/cancel")
    async def cancel(identity: str, request: Request):
        await payload(request, allowed=set())
        return store.cancel(identity)

    @app.post("/api/v1/tasks/{identity}/release")
    async def release_task(identity: str, request: Request):
        await payload(request, allowed=set())
        return store.release_web_task(identity)

    @app.post("/api/v1/tasks/{identity}/retry")
    async def retry(identity: str, request: Request):
        await payload(request, allowed=set())
        old = store.task(identity)
        if old["status"] not in {"interrupted", "failed", "cancelled", "blocked"}:
            raise ApiError("RETRY_UNAVAILABLE", "只有中断、失败、取消或受阻任务可重新提交。")
        body = dict(old["payload"])
        if old["kind"].startswith("v04_"):
            body.update(technical_retry_of=identity, root_task_id=body.get("root_task_id", identity))
        if old["kind"] in {"ai", "ai_credential"}:
            count = body.get("manual_retry_count", 0)
            if type(count) is not int or count >= 2:
                raise ApiError("AI_RETRY_LIMIT", "此项 AI 操作已手动重试两次；请检查原因后重新明确提交内容，不能自动连续重试。")
            if old["kind"] == "ai_credential" and not body.get("candidate_account"):
                raise ApiError("AI_KEY_RECONFIGURE", "迁移后不能重用原机器候选凭据，请在本机重新安全配置。")
            body.update(manual_retry_count=count+1, root_task_id=body.get("root_task_id", old["id"]))
        return queued(old["kind"], body, "ai-retry-"+identity if old["kind"] in {"ai", "ai_credential"} else None)

    @app.post("/api/v1/worker/restart")
    async def restart_worker(request: Request):
        await payload(request, allowed=set())
        (store.root / ".worker-restart-request").touch(mode=0o600)
        return {"status": "requested", "message": "已请求恢复后台进程；工作区锁仍防止重复计算。"}

    @app.get("/api/v1/runs/{identity}")
    def run(identity: str):
        item = store.get_document(identity)
        if item["kind"] != "run":
            raise ApiError("NOT_RUN", "所选记录不是研究结果。")
        return item

    @app.get("/api/v1/research-details/{identity}/{table}")
    def research_detail_page(identity: str, table: str, offset: int = 0, limit: int = 100):
        item = store.get_document(identity)
        if item["kind"] != "research_detail":
            raise ApiError("DETAIL_REQUIRED", "所选记录不是研究明细。")
        reader = DetailReader(store.root / "research-details", identity)
        if any(item.get(key) != value for key, value in reader.refs.items()):
            raise ApiError("DETAIL_MISMATCH", "研究明细文件与登记信息不一致。")
        return reader.page(table, offset, limit)

    @app.post("/api/v1/runs/{identity}/replay")
    async def replay(identity: str, request: Request):
        await payload(request, allowed=set())
        item = store.get_document(identity)
        if item["kind"] != "run" or item.get("run_kind") != "backtest" or item.get("result", {}).get("status") != "completed":
            raise ApiError("REPLAY_ACCOUNT_REQUIRED", "仅已完成的独立账户运行可以按原输入复算。")
        if item.get("provenance", {}).get("source_sha256") != build_identity()["source_sha256"]:
            raise ApiError("REPLAY_CODE_MISMATCH", "当前程序与原运行源码身份不同。请使用原版本核对，或另建新回测保留差异。", 409)
        return queued("replay", {"run_id": identity})

    @app.post("/api/v1/research")
    async def research(request: Request):
        body = await payload(request, allowed={"baseline_run_id", "candidate_run_ids", "protocol"})
        baseline = store.get_document(_id(body, "baseline_run_id"))
        ids = body.get("candidate_run_ids")
        if baseline["kind"] != "run" or not isinstance(ids, list) or not 1 <= len(ids) <= 10 or len(ids) != len(set(ids)) or baseline["id"] in ids:
            raise ApiError("FAMILY_INVALID", "请选择一个基线和 1 至 10 个不重复候选，候选不能含基线。")
        for identity in ids:
            if store.get_document(identity)["kind"] != "run":
                raise ApiError("FAMILY_INVALID", "候选引用必须是账户运行。")
        for run_doc in [baseline, *(store.get_document(identity) for identity in ids)]:
            snapshot_doc = store.get_document(run_doc["snapshot_id"])
            if snapshot_doc.get("research_scope"):
                raise ApiError("FROZEN_CASE_PURPOSE", "冻结个案只支持规定的描述性回测和复算，不支持统计研究。", 409)
        protocol = body.get("protocol")
        if not isinstance(protocol, dict) or protocol.get("candidate_family") != ids:
            raise ApiError("FAMILY_NOT_FROZEN", "协议候选家族必须与本次完整候选列表及顺序一致。")
        return queued("research", body)

    @app.post("/api/v1/rolling-research")
    async def rolling_research(request: Request):
        body = await payload(request, allowed={"snapshot_id", "protocol"})
        snapshot = store.get_document(_id(body, "snapshot_id"))
        if snapshot["kind"] != "snapshot" or snapshot.get("quality", {}).get("complete") is not True:
            raise ApiError("DATA_INCOMPLETE", "滚动研究需要完整快照。", 409)
        if not isinstance(body.get("protocol"), dict):
            raise ApiError("PROTOCOL_REQUIRED", "请先完整登记滚动研究协议。")
        return queued("rolling", body)

    @app.post("/api/v1/factor-families")
    async def factor_family(request: Request):
        body = await payload(request, allowed={"family_id", "weights", "factors", "max_depth", "priority"})
        from .rolling_pipeline import generate_factor_family
        if any(key not in body for key in ("family_id", "weights", "factors")):
            raise ApiError("FACTOR_FAMILY_REQUIRED", "请明确家族名称、固定权重与全部均线因子。")
        generated = generate_factor_family(**body)
        return store.add_document("factor_family", generated)

    @app.post("/api/v1/labels")
    async def labels(request: Request):
        body = await payload(request, allowed={"snapshot_id", "as_of", "anchor_start", "anchor_end", "horizons", "decision_time"})
        snapshot = store.get_document(_id(body, "snapshot_id"))
        if snapshot["kind"] != "snapshot" or snapshot.get("quality", {}).get("complete") is not True:
            raise ApiError("DATA_INCOMPLETE", "股票标签需要完整快照。", 409)
        from .labels import _day, HORIZONS, LabelError
        try:
            for field in ("as_of", "anchor_start", "anchor_end"):
                _day(body.get(field))
        except LabelError:
            raise ApiError("LABEL_DATES", "请明确截止日、观察起日和止日。") from None
        horizons = body.get("horizons", list(HORIZONS))
        if not isinstance(horizons, list) or not horizons or any(type(h) is not int or h not in HORIZONS for h in horizons) or len(horizons) != len(set(horizons)):
            raise ApiError("LABEL_HORIZONS", "标签期限必须是不重复的 1/3/5/7/10 个交易日。")
        body["horizons"] = horizons
        from .contracts import decision_clock
        decision_clock(body.get("decision_time", "21:30"))
        return queued("labels", body)

    @app.post("/api/v1/macros")
    async def macro(request: Request):
        body = await payload(request, allowed={"name", "label_kind", "regimes", "description"})
        validated = validate_macro(body)
        return store.add_document("macro", validated, "macro-" + validated["id"][:24])

    @app.post("/api/v1/macro-research")
    async def macro_research(request: Request):
        body = await payload(request, allowed={"strategy_id", "snapshot_id", "macro_id", "parameters", "policy"})
        validate_run_request(body)
        if store.get_document(_id(body, "macro_id"))["kind"] != "macro" or not isinstance(body.get("policy"), dict):
            raise ApiError("MACRO_REQUIRED", "请选择宏观版本并指定每个标签的因子和仓位规则。")
        return queued("macro_compare", body)

    @app.post("/api/v1/credentials/tushare")
    async def credentials(request: Request):
        from .historical_access import require_legacy_network_allowed
        require_legacy_network_allowed(store)
        from starlette.concurrency import run_in_threadpool
        body = await payload(request, allowed={"token"})
        token = body.get("token")
        if not isinstance(token, str) or not 8 <= len(token.strip()) <= 512:
            raise ApiError("TOKEN_FORMAT", "请输入有效的 Token。")
        def verify_and_save():
            from .data import TushareClient
            with TushareClient(token.strip(), max_attempts=1) as client:
                result = client.request("trade_cal", {"exchange": "SSE", "start_date": "20240102", "end_date": "20240102"}, limit=10)
            if not result.get("accepted"):
                raise ApiError("CREDENTIAL_UNVERIFIED", "候选凭据本次未通过连接验证；原凭据保留。状态：" + result["status"], 409)
            return keychain.save_verified(token.strip())
        return await run_in_threadpool(verify_and_save)

    @app.post("/api/v1/connections/probe")
    async def probe(request: Request):
        await payload(request, allowed=set())
        return queued("probe", {})

    @app.post("/api/v1/data/sample")
    async def sample(request: Request):
        await payload(request, allowed=set())
        return queued("data_sample", {})

    @app.post("/api/v1/data/collect")
    async def collect(request: Request):
        body = await payload(request, allowed={"config", "job_id", "max_requests", "retry_failed", "offline_seal"})
        if "offline_seal" in body:
            if body["offline_seal"] is not True or set(body) != {"job_id", "offline_seal"}:
                raise ApiError("COLLECTION_SEAL", "离线封存只接受已有采集计划，不接受请求预算或重试。")
            _id(body, "job_id")
            return queued("data_collect", body)
        if ("config" in body) == ("job_id" in body):
            raise ApiError("COLLECTION_MODE", "首次采集填写日期配置，继续采集选择已有作业，两者只能选一个。")
        if "config" in body:
            config = body["config"]
            if not isinstance(config, dict) or set(config) - {"start_date", "end_date", "benchmark_codes", "datasets", "research_scope"}:
                raise ApiError("COLLECTION_CONFIG", "采集配置只接受起止日期、基准、资料种类及明确的冻结个案范围。")
            from .labels import _day, LabelError
            try:
                if _day(config.get("start_date")) > _day(config.get("end_date")):
                    raise LabelError()
            except LabelError:
                raise ApiError("COLLECTION_DATES", "采集起止日期必须明确且顺序正确。") from None
            codes = config.get("benchmark_codes", ["000300.SH"])
            import re
            if not isinstance(codes, list) or not 1 <= len(codes) <= 10 or any(not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}\.(SH|SZ|BJ)", code) for code in codes) or len(set(codes)) != len(codes):
                raise ApiError("COLLECTION_BENCHMARK", "基准代码需为不重复的供应商代码，最多10个。")
            body["config"] = {**config, "benchmark_codes": codes}
            from .ingestion import _config, _scope_job, IngestionError
            try:
                body["config"] = _config(body["config"])
            except IngestionError as exc:
                raise ApiError("COLLECTION_CONFIG", str(exc)) from None
            body["job_id"] = _scope_job(store, body["config"], None) or "collect-" + uuid.uuid4().hex
        else:
            job = _id(body, "job_id")
            if not job.startswith("collect-") or any(char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for char in job):
                raise ApiError("COLLECTION_JOB", "采集作业标识无效。")
        maximum = body.get("max_requests", 100)
        if type(maximum) is not int or not 1 <= maximum <= 500 or ("retry_failed" in body and type(body["retry_failed"]) is not bool):
            raise ApiError("COLLECTION_BUDGET", "每批请求预算必须在1至500之间；重试开关必须明确。")
        body["max_requests"] = maximum
        return queued("data_collect", body)

    @app.get("/api/v1/data/collections/{identity}")
    def collection(identity: str):
        item = store.get_document(identity)
        if item["kind"] != "data_collection":
            raise ApiError("COLLECTION_REQUIRED", "所选版本不是原始数据集合。")
        return item

    @app.post("/api/v1/evidence-packs/import")
    async def import_evidence(request: Request):
        body = await payload(request, allowed={"path"})
        if not isinstance(body.get("path"), str) or len(body["path"]) > 4096 or not Path(body["path"]).expanduser().is_absolute():
            raise ApiError("PATH_REQUIRED", "请选择本机证据包JSON的绝对路径。")
        return queued("evidence_import", body)

    @app.get("/api/v1/evidence-packs/{identity}")
    def evidence_pack(identity: str):
        from .evidence import checked_pack, review_status
        item = checked_pack(store, identity)
        sources = [{**source, "read_url": f"/api/v1/evidence-packs/{identity}/sources/{source['id']}"}
                   for source in item["pack"]["sources"]]
        return {**item, "local_review": review_status(store, item), "sources": sources}

    @app.get("/api/v1/evidence-packs/{identity}/sources/{source_id}")
    def evidence_source(identity: str, source_id: str):
        from .evidence import source_preview
        return source_preview(store, identity, source_id)

    @app.post("/api/v1/evidence-packs/{identity}/review")
    async def evidence_review(identity: str, request: Request):
        from .evidence import review_pack
        from starlette.concurrency import run_in_threadpool
        body = await payload(request, allowed={"contracts", "source_review_confirmed", "review_note"})
        return await run_in_threadpool(review_pack, store, identity, body)

    @app.post("/api/v1/normalizations")
    async def normalization(request: Request):
        body = await payload(request, allowed={"collection_ids", "evidence_pack_id", "max_rows"})
        identities = body.get("collection_ids")
        if not isinstance(identities, list) or not 1 <= len(identities) <= 10_000 or any(not isinstance(item, str) for item in identities) or len(set(identities)) != len(identities):
            raise ApiError("COLLECTIONS_REQUIRED", "请选择不重复的原始数据集合。")
        for identity in identities:
            if store.get_document(identity)["kind"] != "data_collection":
                raise ApiError("COLLECTION_REQUIRED", "所选版本不是原始数据集合。")
        if body.get("evidence_pack_id") is not None and store.get_document(_id(body, "evidence_pack_id"))["kind"] != "evidence_pack":
            raise ApiError("EVIDENCE_PACK_REQUIRED", "所选版本不是证据包。")
        if type(body.get("max_rows", 5_000_000)) is not int or not 1 <= body.get("max_rows", 5_000_000) <= 50_000_000:
            raise ApiError("NORMALIZATION_BUDGET", "整理行数预算必须在1至5000万之间，不会截断后冒称完整。")
        return queued("normalize", body)

    @app.get("/api/v1/normalizations/{identity}")
    def normalization_report(identity: str):
        item = store.get_document(identity)
        if item["kind"] != "normalization":
            raise ApiError("NORMALIZATION_REQUIRED", "所选版本不是资料整理报告。")
        return item

    from .workbench_exports import attach_routes as attach_workspace_exports
    attach_workspace_exports(app, store)

    @app.post("/api/v1/migrations/export")
    async def export(request: Request):
        await payload(request, allowed=set())
        return queued("export", {})

    @app.post("/api/v1/migrations/import")
    async def import_data(request: Request):
        body = await payload(request, allowed={"path"})
        if not isinstance(body.get("path"), str) or not Path(body["path"]).expanduser().is_absolute():
            raise ApiError("PATH_REQUIRED", "请选择本机数据包的绝对路径。")
        return queued("import", body)

    @app.post("/api/v1/candidates/{identity}/adopt")
    async def adopt(identity: str, request: Request):
        await payload(request, allowed=set())
        candidate = store.get_document(identity)
        if candidate["kind"] != "candidate" or not candidate.get("strategy_id"):
            raise ApiError("CANDIDATE_INVALID", "该候选尚无可采用的策略版本。")
        original = store.get_document(candidate["strategy_id"])
        if original["kind"] != "strategy":
            raise ApiError("CANDIDATE_INVALID", "候选没有引用可采用的策略版本。")
        from .research_policy import assess_adoption
        assessment = candidate.get("adoption_assessment") or assess_adoption({}, None, None, account_mode="legacy_candidate")
        criteria_passed = (assessment.get("meets_criteria") if assessment.get("status") in {"passed", "failed"}
                           and type(assessment.get("meets_criteria")) is bool else None)
        adopted = store.add_document("strategy", {"name": original.get("name", "策略") + " · 人工采用",
            "description": "来自候选 " + identity + "；人工选择不改写预登记研究门槛的判断。",
            "spec": original["spec"], "parent_id": original["id"], "candidate_id": identity,
            "adopted_at": datetime.now().astimezone().isoformat(), "manual_choice": True,
            "automatic_adoption": False, "criteria_passed": criteria_passed, "adoption_assessment": assessment})
        store.set_meta("active_strategy_id", adopted["id"])
        return adopted

    @app.post("/api/v1/settings")
    async def settings(request: Request):
        body = await payload(request, allowed={"max_candidates", "max_depth", "timeout_seconds", "ai_enabled", "schedule_enabled", "daily_plan"})
        if any(name in body and type(body[name]) is not bool for name in ("ai_enabled", "schedule_enabled")):
            raise ApiError("SETTING_TYPE", "开启与关闭必须明确为 true 或 false，不能使用数字或文字。")
        if body.get("ai_enabled") is True or body.get("schedule_enabled") is True:
            raise ApiError("ACTIVATION_UNAVAILABLE", "AI 仅通过预览后的手动提交调用；定时任务须通过单独的安装核验入口启用，不能只改开关。")
        settings = store.meta("settings")
        if "daily_plan" in body:
            from .scheduler import validate_daily_plan
            plan, problem = validate_daily_plan(store, body["daily_plan"])
            if problem:
                raise ApiError(problem["code"], problem["message"])
            body["daily_plan"] = plan
        for field, low, high in (("max_candidates", 1, 10), ("max_depth", 1, 2), ("timeout_seconds", 1, 3600)):
            if field in body and (type(body[field]) is not int or not low <= body[field] <= high):
                raise ApiError("SETTING_RANGE", "候选、组合深度或任务时限超出允许范围。")
        settings.update(body)
        store.set_meta("settings", settings)
        return settings

    @app.post("/api/v1/daily")
    async def daily(request: Request):
        body = await payload(request, allowed={"date", "snapshot_id", "development_mode"})
        if "development_mode" in body and type(body["development_mode"]) is not bool:
            raise ApiError("MODE_INVALID", "开发模式必须明确为开启或关闭。")
        body["plan"] = store.meta("settings").get("daily_plan")
        return queued("daily", body, "daily-" + digest(body))

    @app.post("/api/v1/schedules/template")
    async def schedule_template(request: Request):
        await payload(request, allowed=set())
        from .scheduler import launchd_template
        return launchd_template(store)

    @app.post("/api/v1/schedules/activate")
    async def activate_schedule(request: Request):
        body = await payload(request, allowed={"confirmed"})
        if body.get("confirmed") is not True:
            raise ApiError("SCHEDULE_CONFIRMATION", "启用前需明确确认本工作区的每日计划和北京时间 21:30 自动运行。")
        from starlette.concurrency import run_in_threadpool
        from .scheduler import activate_schedule as activate
        return await run_in_threadpool(activate, store)

    @app.post("/api/v1/schedules/deactivate")
    async def deactivate_schedule(request: Request):
        await payload(request, allowed=set())
        from starlette.concurrency import run_in_threadpool
        from .scheduler import deactivate_schedule as deactivate
        return await run_in_threadpool(deactivate, store)

    from .v04_api import attach_routes
    attach_routes(app, store)
    from .daily_backtests import attach_routes as attach_daily_backtests
    attach_daily_backtests(app, store, data=daily_data)
    from .daily_strategy_picks import attach_routes as attach_picks_routes
    attach_picks_routes(app, store)
    from .research_assets import attach_routes as attach_assets
    from .research_runs import attach_routes as attach_research
    from .tushare_pull import attach_routes as attach_tushare
    from .workbench_overview import attach_routes as attach_overview
    from .research_practice import attach_routes as attach_practice
    attach_practice(app, store)
    attach_assets(app, store)
    attach_research(app, store)
    attach_tushare(app, store)
    attach_overview(app, store, (environment or {}).get("work_directory"))

    static = Path(static_dir) if static_dir else Path(__file__).resolve().parents[1] / "web/dist"
    if (static / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=static / "assets"), name="assets")

    @app.get("/")
    def index():
        if (static / "index.html").is_file():
            return FileResponse(static / "index.html")
        return error("FRONTEND_NOT_BUILT", "前端尚未构建，请运行项目构建命令。", 503)

    return app
