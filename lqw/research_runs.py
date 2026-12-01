"""Version-bound research entry points. Economic results come from existing engines."""
from __future__ import annotations

from copy import copy, deepcopy
from decimal import Decimal, InvalidOperation
from pathlib import Path
import json
import threading
import uuid

from fastapi import Request
from starlette.concurrency import run_in_threadpool

from .contracts import ResearchBlocked
from .daily_backtests import ACTIVE
from .daily_comparison import compare
from .research_runs_market import factor_coverage, observe, panel_inputs, panel_options
from .store import digest, utcnow
from .v04_strategy import normalize_strategy

TYPES = {"factor": "factor", "strategy": "strategy", "macro": "macro-period", "combo": "combo"}
ROLES = {"factor": ["factor"], "strategy": ["base"], "macro": [], "combo": ["base", "factor_strategy", "with_macro"]}


def version(store, identity, expected):
    from .research_assets import resolve_asset
    item = resolve_asset(store, identity)
    if item["asset_type"] != expected or (expected == "strategy" and item.get("source") == "legacy"):
        raise ResearchBlocked("research_version", "所选版本与此研究方式不兼容。")
    return item


def versions_for(store, kind, identity):
    primary = version(store, identity, TYPES[kind])
    selected = {kind: primary}
    if kind == "combo":
        spec = primary["definition"]
        for key in ("strategy", "macro", "factor"):
            selected[key] = version(store, spec[key + "_id"], TYPES[key])
    return selected


def panel_list(store, manager):
    root = manager.data.resolve()
    values = []
    if (root / "meta.json").is_file():
        info = panel_options(root)
        if info["calendar"]:
            values.append({"id": info["dataset_identity"], "dataset_identity": info["dataset_identity"],
                           "name": "当前日线行情", "start": info["calendar"][0], "end": info["calendar"][-1],
                           "securities": len(info["securities"]), "data_path": str(root)})
    from .tushare_pull import ready_panels
    for row in ready_panels(store):
        if row["id"] not in {p["id"] for p in values}:
            values.append(dict(row, name="已核验拉取版本"))
    from .research_practice import practice_panel
    practice = practice_panel(store)
    if practice:
        values.append(practice)
    return values


def source_for(store, manager, identity):
    items = panel_list(store, manager)
    selected = next((p for p in items if p["id"] == identity), None) if identity else next(iter(items), None)
    if selected is None:
        raise ResearchBlocked("research_dataset", "没有此数据版本。请到数据与任务核对股票与日期覆盖。")
    return selected


def basic_record(row, status=None):
    return {k: row.get(k) for k in ("id", "name", "type", "start", "end", "created_at", "asset_id", "dataset_id")} | {"status": status}


def latest_by_run(store, kind):
    entries = {}
    for row in store.iter_documents(kind):
        entries.setdefault(row["run_id"], row)
    return entries


def list_runs(store):
    notes = latest_by_run(store, "research_conclusion")
    finishes = latest_by_run(store, "research_run_outcome")
    rows = []
    for row in store.iter_documents("research_run"):
        identity = row["id"]
        status = store.meta("research-run-status/" + identity, finishes.get(identity, {}).get("status", "interrupted"))
        rows.append({**basic_record(row, status), "question": row["config"].get("question"),
                     "note": store.meta(identity + "/conclusion", notes.get(identity, {}).get("text", ""))})
    return rows


class Runs:
    def __init__(self, store, manager):
        self.store = store
        self.manager = manager
        self.active = set()
        self.guard = threading.RLock()
        with store.connect() as db:
            remembered = db.execute("SELECT key, value FROM meta WHERE key LIKE 'research-run-status/%'").fetchall()
        for key, raw in remembered:
            if json.loads(raw) in ACTIVE:
                self.detail(key.split("/", 1)[1])

    def read(self, identity):
        record = self.store.get_document(identity)
        if record["kind"] != "research_run":
            raise KeyError(identity)
        return record

    def update(self, identity, status):
        if status not in ACTIVE:
            self.store.add_document("research_run_outcome", {"run_id": identity, "status": status, "recorded_at": utcnow()})
        self.store.set_meta("research-run-status/" + identity, status)

    def options(self, selected):
        items = panel_list(self.store, self.manager)
        if not items:
            return {"datasets": [], "calendar": [], "securities": [], "indices": []}
        catalogue = [{k: v for k, v in p.items() if k != "data_path"} for p in items]
        if selected and not any(p["id"] == selected for p in items):
            return {"datasets": catalogue, "unavailable": selected, "dataset_id": None,
                    "calendar": [], "securities": [], "indices": []}
        panel = next((p for p in items if p["id"] == selected), items[0])
        return {"datasets": catalogue,
                "dataset_id": panel["id"], **panel_options(panel["data_path"])}

    def create(self, body, *, previous=None):
        kind = body.get("type")
        if kind not in TYPES:
            raise ResearchBlocked("research_type", "请选择研究方式。")
        submission_key = body.get("submission_key")
        identity = "research-run-" + uuid.uuid4().hex
        if submission_key is not None:
            if not isinstance(submission_key, str) or not 1 <= len(submission_key) <= 140:
                raise ResearchBlocked("research_submission", "无法识别本次提交，请重新打开发起页。")
            fingerprint = digest([submission_key, {k:v for k,v in body.items() if k != "submission_key"},
                                  previous["id"] if previous else None])
            identity = "research-run-" + fingerprint[:32]
            with self.guard:
                accepted = self.accepted(identity)
                if accepted:
                    return accepted
        asset_id = body.get("asset_id")
        assets = versions_for(self.store, kind, asset_id)
        if previous:
            panel = previous["panel"]
        else:
            panel = source_for(self.store, self.manager, body.get("dataset_id"))
        root = Path(panel["data_path"]).resolve()
        if not (root / "meta.json").is_file():
            raise ResearchBlocked("research_dataset", "原数据文件已移动。请先恢复本次研究绑定的版本。")
        inputs = panel_inputs(root)
        if previous and inputs != previous["input_files"]:
            raise ResearchBlocked("research_dataset", "原数据文件发生变化，无法按原输入重跑。")
        opt = panel_options(root)
        if opt["dataset_identity"] != panel["dataset_identity"]:
            raise ResearchBlocked("research_dataset", "保存的数据版本与当前文件不一致。")
        calendar = opt["calendar"]
        start, end = body.get("start"), body.get("end")
        if kind == "macro":
            start, end = (assets[kind]["definition"][key] for key in ("start", "end"))
        if start not in calendar or end not in calendar or start > end:
            raise ResearchBlocked("research_dates", "请选择该数据版本中两个顺序正确的交易日。")
        codes = body.get("codes", [])
        indices = body.get("indices", [])
        if not isinstance(codes, list) or any(not isinstance(c, str) for c in codes):
            raise ResearchBlocked("research_codes", "请选择明确的股票范围。")
        if set(codes) - {s["code"] for s in opt["securities"]}:
            raise ResearchBlocked("research_codes", "所选股票不在此版本覆盖范围。")
        scope = body.get("scope", "subset")
        if scope not in {"subset", "dataset", "declared_full_shsz"} or (scope == "declared_full_shsz" and kind != "factor"):
            raise ResearchBlocked("research_scope", "请选择此研究支持的股票范围。")
        if kind != "macro" and scope == "subset" and not codes:
            raise ResearchBlocked("research_codes", "指定股票范围不能为空，也可主动选择本版本全部股票。")
        if kind != "macro" and scope != "subset" and codes:
            raise ResearchBlocked("research_codes", "选择全部范围时，请清空指定股票。")
        config = {"start": start, "end": end, "scope": scope, "codes": list(dict.fromkeys(codes)), "indices": indices,
                  "question": str(body.get("question") or "").strip(), "hypothesis": str(body.get("hypothesis") or "").strip()}
        if kind != "macro" and not config["question"]:
            raise ResearchBlocked("research_question", "请填写本次研究问题。")
        if kind in {"strategy", "combo"}:
            cash = str(body.get("cash", "10000000"))
            try:
                if not Decimal(cash).is_finite() or Decimal(cash) <= 0:
                    raise InvalidOperation()
            except (InvalidOperation, ValueError):
                raise ResearchBlocked("research_cash", "请输入大于零的初始资金（元）。") from None
            profile = body.get("profile", "historical")
            if profile not in {"historical", "jq"}:
                raise ResearchBlocked("research_profile", "请选择已支持的执行与费用口径。")
            config.update(cash=cash, profile=profile)
            normalize_strategy(assets["strategy"]["definition"])
            if kind == "combo":
                self.variant(assets)
        if kind == "factor":
            horizon, groups = body.get("horizon", 5), body.get("groups", 5)
            if type(horizon) != int or not 1 <= horizon <= 252 or type(groups) != int or not 2 <= groups <= 20:
                raise ResearchBlocked("research_factor", "持有期应为 1–252 个交易日，分组数为 2–20。")
            config.update(horizon=horizon, groups=groups)
            split = body.get("split")
            if split:
                if not isinstance(split, dict):
                    raise ResearchBlocked("research_split", "请完整选择探索结束日和比较开始日。")
                a, b = split.get("train_end"), split.get("validation_start")
                if a not in calendar or b not in calendar or not start <= a < b <= end:
                    raise ResearchBlocked("research_split", "分段须位于本次研究区间内，探索结束日须早于比较开始日。")
                config["split"] = {"train_end": a, "validation_start": b}
        observation = observe(root, assets["macro"]["definition"], codes, indices) if kind == "macro" else None
        arms = [{"role": role, "id": uuid.uuid4().hex} for role in ROLES[kind]]
        name = str(body.get("name") or config["question"] or assets[kind]["name"]).strip()
        payload = {"name": name, "type": kind, "asset_id": asset_id, "dataset_id": panel["id"], "panel": panel,
                   "start": start, "end": end, "calendar": [d for d in calendar if start <= d <= end], "assets": {k: {f: a.get(f) for f in ("id","name","version","asset_type","engine_id","created_at")} for k,a in assets.items()},
                   "period": assets["macro"]["definition"] if "macro" in assets else None,
                   "config": config, "input_files": inputs, "arms": arms, "retry_of": previous["id"] if previous else None}
        with self.guard:
            if submission_key:
                accepted = self.accepted(identity)
                if accepted:
                    return accepted
            if self.active and arms:
                raise ResearchBlocked("daily_busy", "已有研究正在运行，完成或停止后可再提交。")
            if arms and any(r["status"] in ACTIVE for r in self.manager.list()):
                raise ResearchBlocked("daily_busy", "已有日线任务执行中，请等待完成或停止。")
            row = self.store.add_document("research_run", payload, identity)
            if observation is not None:
                self.store.add_document("research_observation", {"run_id": identity, "result": observation}, identity + "-observation")
                self.update(identity, "completed")
            else:
                self.active.add(identity)
                self.update(identity, "queued")
                threading.Thread(target=self.execute, args=(row, assets, calendar), daemon=True,
                                 name="local-research-" + identity[-8:]).start()
        return basic_record(row, "queued" if arms else "completed")

    def accepted(self, identity):
        try:
            row = self.read(identity)
        except KeyError:
            return None
        status = self.store.meta("research-run-status/" + identity, "interrupted")
        return basic_record(row, status)

    @staticmethod
    def variant(assets):
        strategy = deepcopy(assets["strategy"]["definition"])
        layer = deepcopy(assets["combo"]["definition"]["layer"])
        layer["factor"] = assets["factor"]["definition"]
        strategy["factor_layers"] = [*strategy.get("factor_layers", []), layer]
        return normalize_strategy(strategy)

    def resume(self, identity):
        with self.guard:
            row = self.detail(identity)
            if not row["can_resume"] or self.active:
                raise ResearchBlocked("research_resume", "没有可接续的检查点，或有其他研究运行中。")
            root = Path(row["panel"]["data_path"])
            if panel_inputs(root) != row["input_files"]:
                raise ResearchBlocked("research_resume", "原始数据版本已变化，无法从检查点接续。")
            assets = versions_for(self.store, row["type"], row["asset_id"])
            calendar = panel_options(root)["calendar"]
            if any(r["status"] in ACTIVE for r in self.manager.list()):
                raise ResearchBlocked("daily_busy", "另一项日线任务仍在运行。")
            self.store.set_meta(identity + "/cancelled", False)
            self.active.add(identity)
            self.update(identity, "queued")
            threading.Thread(target=self.execute, args=(row, assets, calendar), kwargs={"resume": True},
                             daemon=True, name="resume-research-" + identity[-8:]).start()
        return basic_record(row, "queued")

    def execute(self, row, assets, calendar, *, resume=False):
        identity, cfg, kind = row["id"], row["config"], row["type"]
        runner = copy(self.manager)
        runner.data = Path(row["panel"]["data_path"])
        runner.metadata = None
        try:
            for arm in row["arms"]:
                if self.manager.closing.is_set() or self.store.meta(identity + "/cancelled", False):
                    self.update(identity, "cancelled" if self.store.meta(identity + "/cancelled", False) else "interrupted")
                    return
                if panel_inputs(runner.data) != row["input_files"]:
                    raise ResearchBlocked("research_dataset", "组间核对发现行情版本变化，后续计算已停止。")
                codes = cfg["codes"]
                if resume and (runner.root / arm["id"] / "job.json").is_file():
                    job = runner.status(arm["id"])
                    if job["status"] == "completed":
                        continue
                    job = runner.resume(arm["id"])
                elif kind == "factor":
                    if cfg["scope"] == "dataset":
                        codes = [s["code"] for s in panel_options(runner.data)["securities"]]
                    study = {"question": cfg["question"], "hypothesis": cfg["hypothesis"] or cfg["question"],
                             "seen_history": "本次属于探索，历史可能已被查看", "selection_process": "手动登记参数，不自动选择赢家",
                             "conclusion_policy": "保留负面结果；覆盖与不确定性分别判断", "control": "同日股票间的排名与分组比较",
                             "start_date": cfg["start"], "end_date": cfg["end"], "groups": cfg["groups"],
                             "scope": "declared_full_shsz" if cfg["scope"] == "declared_full_shsz" else "declared_subset",
                             "label": {"horizon": cfg["horizon"], "as_of": calendar[-1], "definition": "next_open_adjusted_close"}}
                    if "split" in cfg:
                        study["split"] = cfg["split"]
                    job = runner.start_factor({"study": study, "factor": assets["factor"]["definition"],
                                               "codes": " ".join(codes)}, identity=arm["id"])
                else:
                    strategy = self.variant(assets) if arm["role"] != "base" else assets["strategy"]["definition"]
                    window = None
                    if arm["role"] == "with_macro":
                        period = assets["macro"]
                        window = [period["definition"]["start"], period["definition"]["end"], period["id"]]
                    job = runner.start({"template": "custom", "strategy": strategy, "start": cfg["start"], "end": cfg["end"],
                                        "cash": cfg["cash"], "profile": cfg["profile"], "universe": "custom" if codes else "all",
                                        "codes": " ".join(codes), "research": {"question": cfg["question"], "hypothesis": cfg["hypothesis"],
                                        "seen_history": "历史探索，可能已看过本区间", "selection_process": "用户手动配置；每次尝试单独保留"}},
                                       identity=arm["id"], historical_window=window)
                self.update(identity, "running")
                cancel_requested = False
                while job["status"] in ACTIVE:
                    if self.manager.closing.wait(0.4):
                        self.update(identity, "interrupted")
                        return
                    if not cancel_requested and self.store.meta(identity + "/cancelled", False):
                        runner.cancel(arm["id"])
                        cancel_requested = True
                    with runner.lock:
                        finished = arm["id"] not in runner.children
                    if finished:
                        job = runner.status(arm["id"])
                if job["status"] != "completed":
                    self.update(identity, job["status"])
                    return
            self.update(identity, "completed")
        except Exception as exc:
            err = self.store.add_document("research_run_error", {"run_id": identity, "message": str(exc)})
            self.store.set_meta(identity + "/last-error", err["id"])
            self.update(identity, "failed")
        finally:
            with self.guard:
                self.active.discard(identity)

    def detail(self, identity):
        row = self.read(identity)
        status = self.store.meta("research-run-status/" + identity)
        if status is None:
            status = latest_by_run(self.store, "research_run_outcome").get(identity, {}).get("status", "interrupted")
        note = self.store.meta(identity + "/conclusion")
        if note is None:
            note = latest_by_run(self.store, "research_conclusion").get(identity, {}).get("text", "")
        result = dict(row, status=status, children=[], conclusion=note)
        for arm in row["arms"]:
            try:
                job = self.manager.status(arm["id"])
                result["children"].append(dict(job, role=arm["role"]))
            except KeyError:
                result["children"].append(dict(arm, status="not_started"))
        unfinished = next((c for c in result["children"] if c["status"] != "completed"), None)
        if status in ACTIVE and identity not in self.active:
            if unfinished is None and row["arms"]:
                status = "completed"
            elif unfinished and unfinished["status"] in {"blocked", "failed"}:
                status = unfinished["status"]
            else:
                status = "interrupted"
            self.update(identity, status)
            result["status"] = status
        result["can_resume"] = bool(status not in ACTIVE and status != "completed" and unfinished and
                                    (unfinished.get("can_resume") or (unfinished["status"] == "not_started" and status in {"interrupted","cancelled"})))
        if status == "completed" and row["type"] == "macro":
            result["observation"] = self.store.get_document(identity + "-observation")["result"]
        if status == "failed":
            try:
                result["error"] = self.store.get_document(self.store.meta(identity + "/last-error", identity + "-error"))["message"]
            except KeyError:
                pass
        return result


def attach_routes(app, store):
    from .app import payload
    # The daily manager is the existing worker owner, including on shutdown.
    service = Runs(store, app.state.daily_backtests)
    app.state.research_runs = service

    @app.get("/api/v1/research-runs/options")
    def options(dataset: str | None = None):
        return service.options(dataset)

    @app.get("/api/v1/research-runs")
    def listing():
        return {"runs": list_runs(store)}

    @app.post("/api/v1/research-runs")
    async def create(request: Request):
        body = await payload(request, allowed={"type","asset_id","dataset_id","name","start","end","codes","indices",
                                              "scope","question","hypothesis","cash","profile","horizon","groups","split","submission_key"})
        return await run_in_threadpool(service.create, body)

    @app.get("/api/v1/research-runs/{identity}")
    def detail(identity: str):
        return service.detail(identity)

    @app.post("/api/v1/research-runs/{identity}/retry")
    async def retry(identity: str, request: Request):
        body = await payload(request, allowed={"submission_key"})
        row = service.read(identity)
        return await run_in_threadpool(service.create, {**row["config"], **body, "name": row["name"],
                                                       "asset_id": row["asset_id"], "type": row["type"]}, previous=row)

    @app.post("/api/v1/research-runs/{identity}/resume")
    async def resume(identity: str, request: Request):
        await payload(request, allowed=set())
        return await run_in_threadpool(service.resume, identity)

    @app.post("/api/v1/research-runs/{identity}/cancel")
    async def cancel(identity: str, request: Request):
        await payload(request, allowed=set())
        row = service.read(identity)
        if identity in service.active:
            store.set_meta(identity + "/cancelled", True)
            for arm in row["arms"]:
                if arm["id"] in service.manager.children:
                    service.manager.cancel(arm["id"])
        return basic_record(row, store.meta("research-run-status/" + identity))

    @app.post("/api/v1/research-runs/{identity}/conclusion")
    async def conclude(identity: str, request: Request):
        body = await payload(request, allowed={"text"})
        service.read(identity)
        if not isinstance(body.get("text"), str) or not body["text"].strip():
            raise ResearchBlocked("research_conclusion", "请填写研究结论或不确定之处。")
        with store.freeze():
            saved = store.add_document("research_conclusion", {"run_id": identity, "text": body["text"].strip(),
                                                               "recorded_at": utcnow()})
            store.set_meta(identity + "/conclusion", saved["text"])
        return saved

    @app.get("/api/v1/research-runs/{identity}/arms-comparison")
    def comparison(identity: str):
        row = service.detail(identity)
        if row["status"] != "completed" or row["type"] != "combo":
            raise ResearchBlocked("research_compare", "完整三组账户结果就绪后可比较。")
        children = [service.manager.directory(a["id"]) / "result" for a in row["arms"]]
        return {"factor": compare(children[0], children[1]), "macro": compare(children[1], children[2])}

    @app.get("/api/v1/research-runs/{identity}/factor-day")
    def factor_day(identity: str, day: str, offset: int = 0, limit: int = 50, security: str = ""):
        row = service.read(identity)
        if row["type"] != "factor" or not row["start"] <= day <= row["end"] or offset < 0 or not 1 <= limit <= 100:
            raise ResearchBlocked("research_factor_day", "请选择本次因子研究内的交易日与有效页。")
        directory = service.manager.directory(row["arms"][0]["id"]) / "result"
        from .daily_chart import saved_file
        manifest = json.loads((directory / "run_manifest.json").read_text())
        from .daily_chart import catalog, checked_hash, metadata, stamp
        from .detail_store import DetailReader
        original = json.loads(saved_file(directory, manifest, "factor-report.json").read_text())
        split_day = next((d for d in original.get("daily_details", []) if d.get("date") == day), None)
        members = {}
        if split_day:
            reader = DetailReader(directory / "research-workspace" / "research-details", split_day["detail_refs"]["detail_id"])
            members = {r["security_id"]: r["group"] for r in reader.iter_rows("group_members") if r["diagnostic"] == "main"}
            source = reader.iter_rows("rows")
        else:
            with saved_file(directory, manifest, "factor-rows.jsonl").open(encoding="utf-8") as stream:
                source = [r for line in stream if (r := json.loads(line))["date"] == day]
        names = {}
        meta_path = Path(row["panel"]["data_path"]) / "meta.json"
        if meta_path.is_file() and checked_hash(stamp(meta_path)) == row["input_files"]["meta.json"]:
            names = {s["security_id"]: s for s in catalog(metadata(stamp(meta_path)))}
        rows, count = [], 0
        for item in source:
            sid = item["security_id"]
            security_name = names.get(sid, {})
            label = " ".join(str(security_name.get(k) or "") for k in ("name", "code"))
            if security.casefold() not in (sid + " " + label).casefold():
                continue
            if offset <= count < offset + limit:
                rows.append({**item, "security_label": label.strip() or sid, "group": members.get(sid)})
            count += 1
        return {"date": day, "total": count, "rows": rows}

    @app.get("/api/v1/research-runs/{identity}/compare")
    def past_comparison(identity: str, other: str):
        left, right = service.detail(identity), service.detail(other)
        if left["type"] != right["type"] or left["status"] != "completed" or right["status"] != "completed":
            raise ResearchBlocked("research_compare", "请选择两份同类型的已完成研究。")
        keys = {"start":"开始日","end":"结束日","scope":"股票范围","codes":"指定股票","indices":"观察指数",
                "cash":"初始资金","profile":"执行费用","horizon":"标签持有期","groups":"分组数","split":"时间切分"}
        differences = [name for k,name in keys.items() if left["config"].get(k) != right["config"].get(k)]
        if left["input_files"] != right["input_files"]:
            differences.append("数据原件")
        if left["dataset_id"] != right["dataset_id"]:
            differences.append("数据版本")
        result = {"differences": differences, "left": basic_record(left), "right": basic_record(right),
                  "assets": [left["assets"],right["assets"]], "conclusions": [left["conclusion"], right["conclusion"]]}
        if left["type"] == "macro":
            result["observations"] = [[{k: c[k] for k in ("code","name","unit","change")} for c in r["observation"]["series"]]
                                      for r in (left,right)]
        elif left["type"] == "factor":
            result["factor_diagnostics"] = [
                {k: r["children"][0]["factor_result"]["diagnostics"].get(k) for k in ("mean_rank_ic", "valid_ic_dates")}
                for r in (left,right)]
        else:
            result["arms"] = [{"role": a["role"], **compare(service.manager.directory(a["id"])/"result",
                                                            service.manager.directory(b["id"])/"result")}
                              for a,b in zip(left["arms"],right["arms"])]
        return result

    @app.post("/api/v1/research-runs/factor-coverage")
    async def preview_factor(request: Request):
        body = await payload(request, allowed={"asset_id", "dataset_id", "start", "end", "codes", "scope", "horizon"})
        def preview():
            factor = version(store, body.get("asset_id"), "factor")
            panel = source_for(store, service.manager, body.get("dataset_id"))
            return factor_coverage(panel["data_path"], factor["definition"], body.get("start"), body.get("end"),
                                   body.get("codes", []), body.get("scope"), body.get("horizon"))
        return await run_in_threadpool(preview)

    @app.post("/api/v1/research-runs/observation-preview")
    async def observation_preview(request: Request):
        body = await payload(request, allowed={"asset_id", "dataset_id", "codes", "indices"})
        def preview():
            period = version(store, body.get("asset_id"), "macro-period")
            panel = source_for(store, service.manager, body.get("dataset_id"))
            return observe(panel["data_path"], period["definition"], body.get("codes", []), body.get("indices", []))
        return await run_in_threadpool(preview)
