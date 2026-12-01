"""Authenticated v0.4 routes; manual UI and Agent requests share these contracts."""
from __future__ import annotations

import csv
import io
import uuid
from fastapi import Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool
from .contracts import ResearchBlocked, iso_date
from .store import digest, canonical, utcnow
from . import v04_service as service
from . import v04_execution as execution
from .v04_research import validate_study
from .v04_strategy import normalize_factor


def attach_routes(app, store):
    from .app import payload, ApiError

    @app.get("/api/v1/v04/state")
    def state():
        return service.state(store)

    @app.get("/api/v1/v04/templates")
    def templates():
        return service.templates()

    @app.get("/api/v1/v04/data-updates")
    def data_updates():
        from .v04_ingestion import state
        return state(store)

    @app.get("/api/v1/v04/data-updates/seed")
    def update_seed(dataset_id: str):
        import re
        data=service.load_dataset(store,dataset_id)
        rows=[]
        for item in data.securities.values():
            code=next((item[k] for k in ("provider_code","code","ts_code") if isinstance(item.get(k),str)
                and re.fullmatch(r"\d{6}\.(?:SZ|SH)",item[k])),None)
            rows.append({"security_id":item["security_id"],"name":item.get("name"),"provider_code":code,
                "source_refs":item.get("source_refs",[]),"membership_status":item["membership_status"]})
        return {"dataset_id":dataset_id,"evidence_kind":data.evidence,"securities":rows,
            "notes":["只展示原版本明确保存的供应商代码，未按名称或字符串推断。","保存采集配置不会自动授予历史资格、启用账户或安装后台。"]}

    @app.post("/api/v1/v04/data-updates/configs")
    async def update_config(request: Request):
        from .v04_ingestion import save_update_config
        body=await payload(request,allowed={"name","source_family","seed_dataset_id","security_map","history_sessions","max_requests","refresh_time","provider_budget_programme"})
        return await run_in_threadpool(save_update_config,store,body)

    @app.post("/api/v1/v04/data-updates/run")
    async def update_data(request: Request):
        body=await payload(request,allowed={"config_id","date","purpose"})
        service.document(store,body["config_id"],"v04_update_config")
        body={"config_id":body["config_id"],"date":iso_date(body["date"]),"purpose":body.get("purpose","signal")}
        if body["purpose"] not in {"signal","opening"}:
            raise ApiError("V04_UPDATE_PURPOSE","请选择信号资料更新或旧计划成交补资料。")
        return store.enqueue("v04_update",body,"v04-update-task-"+digest(body))

    @app.get("/api/v1/v04/schedule")
    def schedule_state():
        from .v04_scheduler import schedule_state as read_state
        return read_state(store)

    @app.post("/api/v1/v04/accounts/{identity}/schedule")
    async def schedule_account(identity: str, request: Request):
        from .v04_scheduler import configure_schedule
        body = await payload(request, allowed={"enabled", "source_family", "reason", "start_date", "signal_end_date", "end_date", "update_config_id"})
        return await run_in_threadpool(configure_schedule, store, identity, body)

    @app.post("/api/v1/v04/schedule/tick")
    async def schedule_tick(request: Request):
        from .v04_scheduler import tick
        await payload(request, allowed=set())
        return await run_in_threadpool(tick, store)

    @app.post("/api/v1/v04/schedule/template")
    async def schedule_template(request: Request):
        from .v04_scheduler import launchd_template
        await payload(request, allowed=set())
        return await run_in_threadpool(launchd_template, store)

    @app.post("/api/v1/v04/schedule/activate")
    async def schedule_activate(request: Request):
        from .v04_scheduler import activate_schedule
        await payload(request, allowed=set())
        return await run_in_threadpool(activate_schedule, store)

    @app.post("/api/v1/v04/schedule/deactivate")
    async def schedule_deactivate(request: Request):
        from .v04_scheduler import deactivate_schedule
        await payload(request, allowed=set())
        return await run_in_threadpool(deactivate_schedule, store)

    @app.post("/api/v1/v04/strategies")
    async def strategies(request: Request):
        body = await payload(request, allowed={"definition"})
        return service.save_strategy(store, body.get("definition"))

    @app.post("/api/v1/v04/strategies/drafts")
    async def strategy_drafts(request: Request):
        body = await payload(request, allowed={"definition", "reason"})
        return service.save_strategy_draft(store, body.get("definition"), body.get("reason"))

    @app.post("/api/v1/v04/datasets")
    async def datasets(request: Request):
        body = await payload(request, allowed={"dataset"})
        return await run_in_threadpool(service.save_dataset, store, body.get("dataset"))

    @app.post("/api/v1/v04/macro/rules")
    async def macro_rules(request: Request):
        from .v04_macro_gate import save_rule
        body = await payload(request, allowed={"definition"})
        return save_rule(store, body.get("definition"))

    @app.post("/api/v1/v04/macro/sources")
    async def macro_sources(request: Request):
        from .v04_macro_gate import save_source
        body = await payload(request, allowed={"name", "observations"})
        return save_source(store, body)

    @app.post("/api/v1/v04/sample")
    async def sample(request: Request):
        body = await payload(request, allowed={"strategy_id", "dataset_id", "date"})
        strategy = service.document(store, body["strategy_id"], "v04_strategy")["definition"]
        data = service.load_dataset(store, body["dataset_id"])
        from .v04_strategy import evaluate_strategy
        from .v04_strategy import history_window_for_strategy
        context = data.context(body["date"], history_window=history_window_for_strategy(strategy))
        result = await run_in_threadpool(evaluate_strategy, strategy, context)
        return store.add_document("v04_sample_validation", {"strategy_id": body["strategy_id"], "dataset_id": body["dataset_id"], "date": body["date"], "result": result})

    @app.post("/api/v1/v04/research")
    async def research(request: Request):
        body = await payload(request, allowed={"type", "dataset_id", "strategy_id", "factor", "study", "initial_cash", "variant_strategy_ids", "observations", "macro_by_date", "corporate_policy"})
        kind = body.get("type")
        if kind not in {"factor", "backtest", "compare", "macro"}:
            raise ApiError("V04_RESEARCH_TYPE", "请选择因子、策略回测、变体比较或独立宏观研究。")
        validate_study(body.get("study"), "macro" if kind == "macro" else kind)
        if kind != "macro":
            service.document(store, body["dataset_id"], "v04_dataset")
        if kind in {"backtest", "compare"}:
            service.document(store, body["strategy_id"], "v04_strategy")
        if kind == "factor":
            normalize_factor(body.get("factor"))
        return store.enqueue("v04_research", body)

    @app.get("/api/v1/v04/runs/{identity}")
    def run(identity: str):
        record = service.read_run(store, identity)
        store.add_document("v04_result_view", {"run_id": identity, "viewed_at": utcnow()}, "v04-view-"+uuid.uuid4().hex)
        return record

    @app.get("/api/v1/v04/run-export")
    def export_runs(ids: str):
        from fastapi.responses import StreamingResponse
        from .v04_result_rows import bounded_utf8_chunks, export_json
        from .store import canonical
        selected = ids.split(",")
        if not selected or any(not identity for identity in selected) or len(set(selected)) != len(selected):
            raise ApiError("V04_EXPORT_SELECTION", "导出须选择不重复的已保存研究。")
        # Validate selection before starting the download; retain at most one
        # report at a time even when complete detail files are very large.
        for identity in selected:
            service.document(store, identity, "v04_run")
        def chunks():
            yield '{"run_ids":' + canonical(selected) + ',"reports":['
            for index, identity in enumerate(selected):
                if index:
                    yield ","
                yield from export_json(store, service.read_run(store, identity))
            yield "]}"
        return StreamingResponse(bounded_utf8_chunks(chunks()), media_type="application/json",
            headers={"Content-Disposition": 'attachment; filename="v04-selected-reports.json"'})

    @app.post("/api/v1/v04/runs/{identity}/replay")
    async def replay(identity: str, request: Request):
        await payload(request, allowed=set())
        return await run_in_threadpool(service.replay_run, store, identity)

    @app.post("/api/v1/v04/runs/{identity}/conclusion")
    async def conclusion(identity: str, request: Request):
        body = await payload(request, allowed={"conclusion", "supporting_evidence", "opposing_evidence", "limitations", "decision"})
        return service.save_conclusion(store, identity, body)

    @app.get("/api/v1/v04/runs/{identity}/rows")
    def run_rows(identity: str, table: str = "rows", offset: int = 0, limit: int = 100,
                 status: str | None = None, security_id: str | None = None, date: str | None = None,
                 strategy_version: str | None = None, layer_index: int | None = None):
        from .v04_result_rows import table_page
        if date is not None:
            iso_date(date)
        record = service.read_run(store, identity)
        return table_page(store, record, table, offset=offset, limit=limit, status=status or None,
                          security_id=security_id or None, day=date, strategy_version=strategy_version, layer_index=layer_index)

    @app.get("/api/v1/v04/runs/{identity}/export")
    def export(identity: str, table: str = "all", status: str | None = None, security_id: str | None = None,
               date: str | None = None, strategy_version: str | None = None, layer_index: int | None = None):
        from fastapi.responses import StreamingResponse
        from .v04_result_rows import bounded_utf8_chunks, csv_rows, export_json
        record = service.read_run(store, identity)
        if table == "all":
            return StreamingResponse(bounded_utf8_chunks(export_json(store, record)), media_type="application/json",
                headers={"Content-Disposition": f'attachment; filename="{identity}.json"'})
        if date is not None:
            iso_date(date)
        content, count = csv_rows(store, record, table, status=status or None, security_id=security_id or None,
                                  day=date, strategy_version=strategy_version, layer_index=layer_index)
        return StreamingResponse(bounded_utf8_chunks(content), media_type="text/csv", headers={
            "Content-Disposition": f'attachment; filename="{identity}-{table}.csv"', "X-Export-Row-Count": str(count)})

    @app.get("/api/v1/v04/runs/{identity}/chart")
    def chart(identity: str, security_id: str, basis: str = "raw", strategy_version: str | None = None):
        return service.chart_data(store, identity, security_id, basis, strategy_version=strategy_version)

    @app.get("/api/v1/v04/daily/{identity}")
    def daily_record(identity: str):
        from .v04_daily_view import read_daily
        return read_daily(store, identity)

    @app.get("/api/v1/v04/daily/{identity}/chart")
    def daily_chart(identity: str, security_id: str, basis: str = "raw"):
        service.document(store, identity, "v04_daily")
        return service.chart_data(store, identity, security_id, basis)

    @app.get("/api/v1/v04/daily/{identity}/export")
    def daily_export(identity: str, table: str = "all", status: str | None = None, security_id: str | None = None):
        from .v04_daily_view import read_daily, csv_export
        record = read_daily(store, identity)
        if table == "all":
            return Response(canonical(record), media_type="application/json",
                headers={"Content-Disposition": f'attachment; filename="{identity}.json"'})
        text, count = csv_export(record, table, status=status, security_id=security_id)
        return Response(text, media_type="text/csv", headers={
            "Content-Disposition": f'attachment; filename="{identity}-{table}.csv"',
            "X-Export-Row-Count": str(count)})

    @app.post("/api/v1/v04/accounts")
    async def accounts(request: Request):
        body = await payload(request, allowed={"strategy_id", "account_id", "initial_cash", "mode", "micro_mode", "macro_rule_id", "corporate_policy"})
        return service.create_strategy_account(store, body["strategy_id"], body["account_id"], body["initial_cash"], body.get("mode", "historical_replay"),
            micro_mode=body.get("micro_mode", "independent"), macro_rule_id=body.get("macro_rule_id"), corporate_policy=body.get("corporate_policy"))

    @app.get("/api/v1/v04/accounts/{identity}")
    def account(identity: str):
        from .v04_daily_view import daily_summary
        return {**execution.get_account(store, identity), "replay": execution.replay_account(store, identity),
                "reconciliation_baseline":execution.reconciliation_baseline(execution.get_account(store,identity)),
                "daily": [daily_summary(r) for r in store.iter_documents("v04_daily") if r["account_id"] == identity],
                "openings": [r for r in store.iter_documents("v04_opening") if r["account_id"] == identity],
                "activations": [r for r in store.iter_documents("v04_activation") if r["account_id"] == identity]}

    @app.get("/api/v1/v04/accounts/{identity}/effective-version")
    def effective_version(identity: str, date: str):
        return service.active_version(store, identity, iso_date(date))

    @app.post("/api/v1/v04/accounts/{identity}/activation")
    async def activation(identity: str, request: Request):
        body = await payload(request, allowed={"action", "strategy_id", "effective_date", "reason"})
        return service.activate_version(store, identity, body)

    @app.post("/api/v1/v04/daily")
    async def daily(request: Request):
        body = await payload(request, allowed={"account_id", "strategy_id", "dataset_id", "date", "macro", "macro_source_id"})
        return store.enqueue("v04_daily", body, "v04-daily-task-"+digest(body))

    @app.post("/api/v1/v04/execute")
    async def execute(request: Request):
        body = await payload(request, allowed={"account_id", "dataset_id", "date"})
        return store.enqueue("v04_execute", body, "v04-execute-task-"+digest(body))

    @app.post("/api/v1/v04/corrections")
    async def corrections(request: Request):
        body = await payload(request, allowed={"account_id", "order_ids", "reason", "evidence", "affected_ids", "replacement_id", "differences", "scope"})
        return service.record_correction(store, body)

    @app.get("/api/v1/v04/impact")
    def impact(changed_id: str):
        return service.impact_analysis(store, [changed_id])

    @app.post("/api/v1/v04/accounts/{identity}/events")
    async def account_event(identity: str, request: Request):
        body = await payload(request, allowed={"event", "business_event_id"})
        return execution.record_account_event(store, identity, body["event"], business_event_id=body["business_event_id"])

    @app.post("/api/v1/v04/corporate/sources")
    async def corporate_source(request: Request):
        from .v04_corporate_ui import save_source
        body = await payload(request, allowed={"name", "content_base64", "description", "source_url", "published_at"})
        return await run_in_threadpool(save_source, store, body)

    @app.get("/api/v1/v04/accounts/{identity}/corporate")
    def corporate_overview(identity: str, dataset_id: str | None = None):
        from .v04_corporate_ui import overview
        return overview(store, identity, dataset_id)

    @app.post("/api/v1/v04/accounts/{identity}/corporate/preview")
    async def corporate_preview(identity: str, request: Request):
        from .v04_corporate_ui import preview
        body = await payload(request, allowed={"dataset_id", "event_id", "revision_id", "source_id", "amendments", "review_ids",
                                               "reason", "effective_date", "business_event_id", "allocation", "source_issue_id", "security_id", "terms"})
        return await run_in_threadpool(preview, store, identity, body)

    @app.post("/api/v1/v04/accounts/{identity}/corporate/apply")
    async def corporate_apply(identity: str, request: Request):
        from .v04_corporate_ui import apply_preview
        body = await payload(request, allowed={"preview_id"})
        return await run_in_threadpool(apply_preview, store, identity, body["preview_id"])

    @app.post("/api/v1/v04/accounts/{identity}/reconcile")
    async def reconcile(identity: str, request: Request):
        body = await payload(request, allowed={"expected","adjustments","effective_date","affected_event_ids","reason","evidence"})
        return await run_in_threadpool(service.reconcile_account,store,identity,body)

    @app.post("/api/v1/v04/accounts/{identity}/migrate-lots")
    async def migrate_lots(identity: str, request: Request):
        body = await payload(request, allowed={"lot_ids", "strategy_id", "effective_date", "reason", "evidence"})
        spec = service.document(store, body["strategy_id"], "v04_strategy")["definition"]
        return execution.migrate_lots(store, identity, body["lot_ids"], spec["version"], spec["version"],
            business_event_id="v04-lot-migration:"+digest(body), effective_date=body["effective_date"], reason=body["reason"], evidence=body["evidence"])
