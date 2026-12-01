"""Synchronize the selected official datasets using a frozen request and market roster."""
from collections import Counter
from datetime import date, datetime
from functools import lru_cache
import asyncio
import hashlib
import json
import re
import threading
import time
import uuid

from starlette.requests import Request

from . import tushare_pull as pull
from .contracts import ResearchBlocked
from .data import DataError, TushareClient
from .historical_access import require_legacy_network_allowed
from .security import CredentialError, Keychain
from .store import utcnow
from .tushare_account import endpoint_limits


@lru_cache(maxsize=1)
def catalog_entries():
    from .tushare_catalog import catalog
    from .tushare_sync import endpoint_info
    data = catalog()
    return {**data, "entries": [{**e, **endpoint_info(e)} for e in data["entries"]]}


def inputs(body, *, check_end=True):
    from .tushare_sync import MARKETS
    selected = body.get("markets")
    if not isinstance(selected, list) or len(selected) != len(set(str(x) for x in selected)) or any(not isinstance(x, str) or x not in MARKETS for x in selected):
        pull.fail("markets", "请选择目录中列出的 A 股市场。")
    try:
        first, last = (date.fromisoformat(body[k]) for k in ("start", "end"))
        if first < date(1990, 1, 1) or first > last or check_end and last > date.fromisoformat(pull.precision.default_end_date()):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        pull.fail("date", "请选择有效的历史区间，结束日期不能晚于页面列出的可采集日期。")
    return [m for m in MARKETS if m in selected], first.isoformat(), last.isoformat()


def current_profile(store):
    require_legacy_network_allowed(store)
    profile = store.meta(pull.PROFILE) or {}
    if not profile.get("credential_id") or profile.get("account") != Keychain(store).current_account():
        pull.fail("unverified", "请先校验当前 Tushare Token。")
    return profile


def normalize_selection(items, profile):
    from .tushare_sync import validate_selection
    if not isinstance(items, list) or not items:
        pull.fail("selection", "至少勾选一项数据后再开始。")
    by_id = {row["id"]: row for row in catalog_entries()["entries"]}
    result, seen = [], set()
    for chosen in items:
        if not isinstance(chosen, dict) or not isinstance(chosen.get("id"), str):
            pull.fail("selection", "数据选择格式无效。")
        entry = by_id.get(chosen["id"])
        if not entry or entry["id"] in seen or entry["mode"] == "unavailable":
            pull.fail("selection", "所选接口无法使用，请刷新官方目录后重选。")
        if entry["api"] in profile.get("denied_apis", []):
            pull.fail("permission_denied", entry["title"] + "在当前 Token 最近一次校验时被拒绝，请先重新校验权限。")
        seen.add(entry["id"])
        available = [f["name"] for f in entry["outputs"]]
        fields = chosen.get("fields")
        if fields is None:
            fields = available
        if not isinstance(fields, list) or not fields or any(not isinstance(f, str) or f not in available for f in fields):
            pull.fail("fields", entry["title"] + "需要至少一个官方输出字段。")
        parameters = chosen.get("params", {})
        try:
            parameters = validate_selection(entry, parameters)
        except ResearchBlocked as exc:
            pull.fail("selection", entry["title"]+"（"+entry["api"]+"）"+str(exc))
        result.append({"entry":entry, "fields":list(dict.fromkeys(fields)), "params":parameters})
    return result


def start_catalog(store, body):
    from .tushare_sync import MARKETS
    profile = current_profile(store)
    markets, start, end = inputs(body)
    purpose = body.get("purpose", "catalog")
    if purpose not in {"catalog", "panel"} or "groups" in body:
        pull.fail("selection", "请选择一种下载方式。")
    if purpose == "panel":
        if not markets or "bj" in markets:
            pull.fail("markets", "研究版支持沪深四个板块。北交所可在「自选数据」中按市场全量下载。")
        if not set(pull.GROUPS) <= set(profile.get("groups", [])):
            pull.fail("panel", "当前凭据尚未核实研究版本所需的完整接口权限，请先重新校验或选择自选数据。")
    selection = normalize_selection(body.get("selections"), profile) if purpose == "catalog" else []
    needs_roster = purpose == "panel" or any(x["entry"]["market_applies"] for x in selection)
    if needs_roster and not markets:
        pull.fail("markets", "所选数据涉及 A 股，请选择至少一个市场。")
    request_id = body.get("request_id") or uuid.uuid4().hex
    if not isinstance(request_id, str) or not re.fullmatch(r"[0-9a-f]{32}", request_id):
        pull.fail("request", "无效的下载请求标识。")
    identity = "pull-" + request_id
    path = pull.directory(store, identity)
    request = {"purpose":purpose,"markets":markets,"start":start,"end":end,
               "selection":[[x["entry"]["id"], x["fields"], x["params"]] for x in selection]}
    plan = {"version":2, "purpose":purpose, "needs_roster":needs_roster, "credential_id":profile["credential_id"],
            "start":start,"end":end,"markets":markets,"selections":selection,"request":request}
    with store.freeze():
        if current_profile(store)["credential_id"] != profile["credential_id"]:
            pull.fail("keychain", "凭据已切换，请重新选择数据。")
        if (path/"job.json").exists():
            existing=pull.read(path/"plan.json")
            if existing.get("request") != request or existing.get("credential_id") != profile["credential_id"]:
                pull.fail("request", "该请求已登记了另一组选择，请重新开始。")
            return pull.effective_job(store,identity)
        current=pull.effective_job(store)
        if current and current["status"] in {"queued","running","pausing"}:
            pull.fail("busy","已有下载正在进行，请先暂停或等它完成。")
        pull.precision._atomic_write_json(path/"plan.json",plan)
        groups=[x["entry"]["id"] for x in selection] if selection else list(pull.GROUPS)
        job={"id":identity,"version":2,"purpose":purpose,"groups":groups,"markets":markets,"start":start,"end":end,
             "status":"queued","created_at":utcnow(),"completed_groups":0,"batch_index":0,"batch_total":0,
             "done":0,"total":0,"group":"","group_title":"准备下载","issues":[],"securities":None,
             "saved_rows":0,"explicit_codes":sorted({str(item["params"]["ts_code"]) for item in selection if item["params"].get("ts_code")}),
             "scope":"、".join(MARKETS[m] for m in markets) if needs_roster else "按接口自身范围",
             "raw_path":str(path/"raw")}
        return pull.queue(store,job)


def catalog_client(token, entries=None):
    from .tushare_sync import roster_batches, MARKETS
    contracts = {api: set(fields.split(",")) for api, fields in pull.FIELDS.items()}
    for b in roster_batches(list(MARKETS)):
        contracts.setdefault(b["api"],set()).update(b["fields"])
    for e in (catalog_entries()["entries"] if entries is None else entries):
        if e["mode"] != "unavailable" and e.get("api"):
            contracts.setdefault(e["api"],set()).update(f["name"] for f in e["outputs"])
    fields = {api:",".join(sorted(s)) for api,s in contracts.items() if s and all(re.fullmatch(r"[A-Za-z0-9_]+",v) for v in s)}
    return TushareClient(token, field_contract=fields, max_attempts=1, min_interval=0)


def pages(store, client, batch, policy, stopped, notify, *, files=None, project=None):
    """Persist each acknowledged provider page. Resume without appending the same offset twice."""
    fields=batch["fields"]
    limit=min(batch.get("limit") or 1000, 10000, max(1, 80000 // len(fields)))
    # The response ceiling can be below the general row limit. Use the documented endpoint ceiling.
    offset, signatures = 0, set()
    while True:
        if stopped():
            pull.fail("paused","拉取已暂停，已写入的分页保留。")
        target = files / f"{offset:09d}.json" if files else None
        if target and target.is_file():
            result=pull.read(target)
        else:
            response=pull.request_page(store,client,batch["api"],batch["params"],limit,offset,policy,stopped,notify,fields=fields)
            rows=response["rows"]
            signature=hashlib.sha256(json.dumps(rows,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
            more = response["at_limit"] or bool(rows) and batch.get("require_empty", False)
            if signature in signatures or not rows and more:
                pull.fail("pagination","供应商分页没有推进，无法确认该批数据完整。")
            selected = project(rows) if project else rows
            result={"api":batch["api"],"params":batch["params"],"fields":batch.get("selected",fields),
                    "offset":offset,"received":len(rows),"more":more,"page_signature":signature,"rows":selected}
            if target:
                pull.precision._atomic_write_json(target,result)
        if result["page_signature"] in signatures:
            pull.fail("pagination","分页结果重复，已保留成功页。")
        signatures.add(result["page_signature"])
        yield result["rows"]
        if not result["more"]:
            break
        offset += result["received"]


_roster_lock=threading.Lock()


def market_roster(store,profile,markets,start,end,client,stopped,notify):
    from .tushare_sync import roster_batches, select_roster, project_rows
    stamp=datetime.now(pull.precision.SHANGHAI_TZ).date().isoformat()
    folder=store.root/"tushare-pulls"/"market-rosters"/profile["credential_id"]/stamp
    policy={**profile["limits"],"credential_id":profile["credential_id"]}
    rows,mappings=[],[]
    for batch in roster_batches(markets):
        cache=folder/(batch["api"]+"-"+hashlib.sha256(json.dumps(batch["params"],sort_keys=True).encode()).hexdigest()[:16]+".json")
        with _roster_lock:
            if cache.is_file():
                values=pull.read(cache)
            else:
                values=[r for chunk in pages(store,client,batch,policy,stopped,notify,project=lambda raw:project_rows(batch,raw,{})) for r in chunk]
                pull.precision._atomic_write_json(cache,values)
        (mappings if batch["api"]=="bse_mapping" else rows).extend(values)
    securities=select_roster(rows,markets,start,end,mappings=mappings)
    return securities


def research_calendar(store, client, path, plan, profile, policy, stopped, notify):
    selections = plan["selections"]
    daily_equity = any(item["entry"]["market_applies"] and
                       any(arg["name"]=="trade_date" for arg in item["entry"]["inputs"]) for item in selections)
    if not daily_equity or "bj" in plan["markets"] or "trade_cal" not in profile.get("apis", []):
        return None
    file = path/"trading-days.json"
    if file.is_file():
        return pull.read(file)
    exchanges = set()
    if {"sh_main", "star"}.intersection(plan["markets"]):
        exchanges.add("SSE")
    if {"sz_main", "gem"}.intersection(plan["markets"]):
        exchanges.add("SZSE")
    days = set()
    for exchange in sorted(exchanges):
        batch={"api":"trade_cal","params":{"exchange":exchange,"start_date":plan["start"].replace("-",""),
               "end_date":plan["end"].replace("-",""), "is_open":"1"},"fields":["exchange","cal_date","is_open"],"limit":1000}
        try:
            for rows in pages(store,client,batch,policy,stopped,notify):
                for row in rows:
                    day = date.fromisoformat(str(row["cal_date"])).isoformat()
                    if row["exchange"] != exchange or not plan["start"] <= day <= plan["end"]:
                        pull.fail("calendar","供应商交易日历范围与请求不一致，请重新核对。")
                    if str(row["is_open"]) == "1":
                        days.add(day)
        except ResearchBlocked as exc:
            if exc.code != "tushare_pull_permission_denied":
                raise
            # Date-partition requests remain valid on non-trading days and return the provider response.
            return None
    result = sorted(days)
    pull.precision._atomic_write_json(file,result)
    return result


def attach_catalog_routes(app,store):
    from .app import payload
    from .tushare_sync import MARKETS
    @app.get("/api/v1/tushare-pull/catalog")
    def directory():
        return {**catalog_entries(),"markets":MARKETS}

    @app.post("/api/v1/tushare-pull/roster")
    async def preview(request:Request):
        body=await payload(request,allowed={"markets","start","end"})
        def count():
            markets,start,end=inputs(body)
            if not markets:
                pull.fail("markets","请至少选择一个 A 股板块。")
            profile=current_profile(store)
            token=Keychain(store).get()
            if pull.credential_id(store,token)!=profile["credential_id"]:
                pull.fail("keychain","请重新校验当前凭据。")
            with catalog_client(token) as client:
                rows=market_roster(store,profile,markets,start,end,client,lambda:False,lambda _:None)
            grouped=Counter(row["board"] for row in rows)
            counts={m:grouped[m] for m in markets}
            result={"total":len(rows),"counts":counts,"as_of":utcnow(),"markets":markets,"start":start,"end":end}
            with store.freeze():
                if current_profile(store)["credential_id"] == profile["credential_id"]:
                    store.set_meta("tushare_roster_preview",{"owner":profile["credential_id"],"result":result})
            return result
        return await asyncio.to_thread(count)


def run_catalog(store,task,job,path,plan):
    from .tushare_sync import endpoint_info, plan_endpoint, project_rows, scope_index
    def stopped():
        return store.task(task["id"])["cancel_requested"]

    def notify(message):
        with store.freeze():
            if stopped():
                pull.fail("paused","拉取已暂停。")
            job.update(status="running",message=message)
            pull.save(store,job)
            store.update_task(task["id"],progress=job["progress"],message=message)

    def complete(status,message):
        with store.freeze():
            if stopped():
                pull.fail("paused","拉取已暂停。")
            job.update(status=status,message=message)
            pull.save(store,job)
            store.publish_result(task["id"],{"pull_id":job["id"],"status":status},message=message)

    started=time.monotonic()
    def yield_to_queue():
        if time.monotonic()-started < 55:
            return False
        with store.freeze():
            if stopped():
                pull.fail("paused","拉取已暂停。")
            pull.queue(store,job)
            store.publish_result(task["id"],{"pull_id":job["id"]},message="已保存本轮进度，后台继续下一批。")
        return True

    try:
        for selection in plan["selections"]:
            entry = selection["entry"]
            if entry["market_applies"] != endpoint_info(entry)["market_applies"]:
                pull.fail("scope", entry["title"] + "的旧任务使用了不同的市场范围。原文件已保留，请按所需市场新建下载。")
        require_legacy_network_allowed(store)
        profile=pull.checked_profile(store,plan)
        token=Keychain(store).get()
        if pull.credential_id(store,token)!=plan["credential_id"]:
            pull.fail("keychain","本次下载绑定的 Token 已更换，请重新校验原凭据。")
        def check_stop():
            if Keychain(store).current_account()!=profile["account"]:
                pull.fail("keychain","凭据已切换，请重新校验本次使用的 Token。")
            return stopped()
        policy={**profile["limits"],"credential_id":plan["credential_id"]}
        with catalog_client(token, [s["entry"] for s in plan["selections"]]) as client:
            securities=[]
            if plan["needs_roster"]:
                frozen=path/"securities.json"
                if not frozen.is_file():
                    notify("正在从 Tushare 读取所选市场的证券名录。")
                    securities=market_roster(store,profile,plan["markets"],plan["start"],plan["end"],client,check_stop,notify)
                    if not securities:
                        pull.fail("scope","官方名录中没有覆盖所选市场和区间的股票。请调整市场或日期。")
                    pull.precision._atomic_write_json(frozen,securities)
                else:
                    securities=pull.read(frozen)
                job["securities"]=len(securities)
            if plan["purpose"]=="panel":
                from .tushare_market_panel import check_panel_permissions, prepare_market_panel
                filename=path/"canonical-plan.json"
                if not filename.is_file():
                    normalized=prepare_market_panel(store,path,plan,securities,profile)
                    pull.precision._atomic_write_json(filename,normalized)
                else:
                    normalized=pull.read(filename)
                batches=normalized["batches"]
                job["total"]=len(batches)
                check_panel_permissions(normalized,profile,job["done"])
                with pull.client_for(token) as panel_client:
                    while job["done"] < len(batches):
                        batch=batches[job["done"]]
                        job.update(group=batch["group"],group_title=pull.GROUPS[batch["group"]][0])
                        notify("正在读取"+job["group_title"])
                        pull.pull_batch(store,job,panel_client,batch,policy,check_stop,notify)
                        job["done"]+=1
                        if job["done"]==len(batches) or batches[job["done"]]["group"]!=batch["group"]:
                            job["completed_groups"]+=1
                        if yield_to_queue():
                            return
                notify("本机原始文件已保存，正在生成并核验研究版本。")
                pull.finish_panel(path,normalized)
                complete("completed","行情版本已核验，可以在研究中选择。")
                return

            index=scope_index(securities)
            trade_days=research_calendar(store,client,path,plan,profile,policy,check_stop,notify)
            while job["completed_groups"] < len(plan["selections"]):
                i=job["completed_groups"]
                selection=plan["selections"][i]
                entry=selection["entry"]
                job.update(group=entry["id"],group_title=entry["title"])
                try:
                    batches=plan_endpoint(entry,plan["start"],plan["end"],plan["markets"],securities,
                                          fields=selection["fields"],params=selection["params"],
                                          trade_days=(trade_days or None) if entry["market_applies"] else None)
                    job["batch_total"]=len(batches)
                    endpoint_policy={**policy,**endpoint_limits(entry,profile)}
                    folder=path/"raw"/(entry["api"]+"-"+re.sub(r"[^a-zA-Z0-9_-]","_",entry["id"]))
                    while job["batch_index"] < len(batches):
                        pos=job["batch_index"]
                        batch=batches[pos]
                        notify("正在读取"+entry["title"])
                        batch_rows=sum(len(chunk) for chunk in pages(
                            store,client,batch,endpoint_policy,check_stop,notify,files=folder/f"{pos:06d}",
                            project=lambda rows: project_rows(batch,rows,index)))
                        job["saved_rows"]=job.get("saved_rows",0)+batch_rows
                        job["done"]+=1
                        job["batch_index"]+=1
                        if job["batch_index"]<len(batches) and yield_to_queue():
                            return
                except ResearchBlocked as exc:
                    local_reason = exc.code.removeprefix("tushare_pull_")
                    if local_reason not in {"permission_denied", "response_unrecognized", "business_unknown", "pagination", "tushare_sync"}:
                        raise
                    reason = "服务商拒绝了此接口的访问权限。" if local_reason=="permission_denied" else str(exc)
                    job["issues"].append({"api":entry["api"], "name":entry["title"], "message":reason,
                                          "reason":local_reason, "completed_batches":job["batch_index"]})
                job["completed_groups"]+=1
                job["batch_index"]=job["batch_total"]=0
                notify("已处理"+entry["title"])
                if job["completed_groups"]<len(plan["selections"]) and yield_to_queue():
                    return
        manifest={"start":plan["start"],"end":plan["end"],"markets":plan["markets"],"securities":job["securities"],
                  "datasets":[{"api":s["entry"]["api"],"name":s["entry"]["title"],"fields":s["fields"],
                               "params":s["params"],"documentation":s["entry"]["url"]} for s in plan["selections"]],
                  "skipped":job["issues"]}
        pull.precision._atomic_write_json(path/"raw"/"下载清单.json",manifest)
        if len(job["issues"]) == len(plan["selections"]):
            complete("unavailable","所选接口均未完整下载，请查看各接口的原因和已保存批次。")
        elif job["issues"]:
            complete("partial","已保存成功批次，部分接口未完整下载，请查看下方清单。")
        else:
            complete("raw","所选接口和字段已下载，原始文件按接口存放。")
    except (ResearchBlocked,CredentialError,DataError,OSError,ValueError,MemoryError) as exc:
        with store.freeze():
            message=str(exc) if isinstance(exc,(ResearchBlocked,CredentialError)) else (
                "本机内存不足，已下载的原件保留。" if isinstance(exc, MemoryError) else "下载或整理遇到问题，已保留成功页。"+str(exc)[:200])
            job.update(status="paused" if stopped() else "blocked",message=message)
            pull.save(store,job)
            store.publish_result(task["id"],{"pull_id":job["id"]},status="cancelled" if stopped() else "blocked",message=message)
