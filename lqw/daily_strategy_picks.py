"""Read-only stock screening on a registered daily panel or an original published daily record."""
from __future__ import annotations

from functools import lru_cache
import json
import math
from pathlib import Path
import subprocess
import sys
import threading

from .contracts import ResearchBlocked
from .daily_backtests import SOURCE, TEMPLATES
from .daily_chart import market_rows, metadata, security_rows, stamp
from .research_assets import list_assets, resolve_asset
from .research_runs import panel_list, source_for
from .research_runs_market import panel_inputs
from .store import canonical, digest
from .v04_strategy import normalize_strategy


ACCOUNT = {"cash": "10000000", "lots": [], "pending_sells": []}
_ENGINE = threading.Lock()


def require(ok, message):
    if not ok:
        raise ResearchBlocked("daily_picks", message)


def strategy(store, identity):
    if identity.startswith("template:"):
        item = TEMPLATES.get(identity.removeprefix("template:"))
        require(item, "找不到此策略模板。")
        spec = normalize_strategy(json.loads(item[1].read_text()))
        return {"id": identity, "name": item[0], "source": "template", "version": spec["version"], "definition": spec}
    asset = resolve_asset(store, identity)
    require(asset["asset_type"] == "strategy" and asset.get("source") != "legacy",
            "此版本属于原快照引擎，请在其研究记录中查看已保存的选股依据。")
    return asset


def brief(item):
    return {key: item.get(key) for key in ("id", "name", "version", "source")}


def options(store, manager, selected):
    saved = [brief(row) for row in list_assets(store)["versions"] if row["asset_type"] == "strategy"]
    templates = [brief(strategy(store, "template:" + key)) for key in ("ma", "momentum", "bbi", "python")]
    datasets = panel_list(store, manager)
    source = next((s for s in datasets if s["id"] == selected), None) if selected else next(iter(datasets), None)
    records = [{k: row.get(k) for k in ("id", "date", "account_id", "strategy_id", "dataset_id")}
               for row in store.iter_documents("v04_daily")]
    return {"workspace_key": digest(str(store.root.resolve()))[:24], "strategies": saved + templates, "records": records,
            "datasets": [{k:v for k,v in s.items() if k != "data_path"} for s in datasets],
            "dataset_id": source["id"] if source else None,
            "calendar": metadata(stamp(Path(source["data_path"]) / "meta.json"))["calendar"] if source else []}


def compact_source(store, manager, identity, day, fingerprint=None):
    require(identity and day, "请选择数据版本与交易日。")
    item = source_for(store, manager, identity)
    root = Path(item["data_path"])
    token = digest(panel_inputs(root))
    require(not fingerprint or fingerprint == token, "行情文件已改变。请重新加载该日名单后再查看图表。")
    meta = metadata(stamp(root / "meta.json"))
    require(meta["dataset_identity"] == item["dataset_identity"], "行情目录的版本身份已改变，请重新选择数据。")
    require(day in meta["calendar"], "所选日期不在此版本的交易日历内。")
    return item, root, meta, token


def result_rows(evaluation, securities, spec):
    names = {s["security_id"]: s for s in securities}
    candidates = evaluation.get("candidates", [])
    layers = {}
    frozen_factors = {layer["factor"]["version"]: layer["factor"].get("name")
                      for layer in spec.get("factor_layers", []) if layer.get("factor", {}).get("version")}
    for layer in evaluation.get("layer_results", []):
        for row in layer.get("rows", []):
            layers.setdefault(row["security_id"], []).append({"version": layer.get("factor_version"),
                "name": frozen_factors.get(layer.get("factor_version")), "uses": layer.get("uses", []), **row})
    def item(row):
        sid = row["security_id"]
        info = names.get(sid, {})
        code = info.get("code") or row.get("code") or sid
        return {**row, "security_id": sid, "code": code,
                "name": info.get("name") or row.get("name") or code, "layers": layers.get(sid, [])}
    picks = [dict(item(row), rank=i) for i, row in enumerate(candidates, 1)]
    picked = {row["security_id"] for row in picks}
    base = {row["security_id"]: row for row in evaluation.get("base_hits", [])}
    planned = {row["security_id"]: row for row in evaluation.get("candidate_trace", [])}
    excluded = []
    # Python strategies may provide no reasons for a security they omitted.
    decisions = {row["security_id"]: row for row in evaluation.get("universe_results", [])}
    for sid in dict.fromkeys([*names, *decisions, *base]):
        if sid in picked:
            continue
        row = decisions.get(sid, {"security_id": sid})
        reason = planned.get(sid, {}).get("plan_exclusion")
        if not reason and sid in base:
            reason = next((r["reason"] for r in reversed(layers.get(sid, [])) if r.get("reason")), None)
        excluded.append(dict(item(row), reason=reason or row.get("reason") or "该次评估没有给出此证券的入选提议。"))
    missing = evaluation.get("missing", [])
    return {"picks": picks, "excluded": excluded, "status": evaluation.get("status"),
            "missing": missing, "missing_count": len({r["security_id"] for r in missing if r.get("security_id")}),
            "warmup_count": sum((r.get("indicators") or {}).get("status") == "warmup" for r in excluded),
            "macro": evaluation.get("macro"),
            "strategy_version": evaluation.get("strategy_version")}


def add_quotes(picks, quotes, previous):
    for row in picks:
        sid = row["security_id"]
        close, prior = quotes.get(sid), previous.get(sid)
        row["close"] = close
        row["change"] = close / prior - 1 if close is not None and prior else None


def child_evaluation(root, day, spec):
    # The command-line adapter imports siblings in audit/rebuild. Keep that import
    # path and the heavy per-run arrays in an isolated worker, as in the daily runner.
    sys.path.insert(0, str(SOURCE / "audit/rebuild"))
    import indicators
    from strategy_adapter import StrategyAdapter
    from .data_integrity import infer_requirement
    panel = indicators.load(root)
    index = panel.calendar.index(day)
    table = indicators.compute(panel, "full", cache=False) if spec["kind"] == "bbi_pullback" else None
    adapter = StrategyAdapter(panel, spec, table=table, data_requirement=infer_requirement(spec, day, day))
    adapter.evaluate(index, ACCOUNT)
    universe = set(adapter.entry_ids)
    result = result_rows(adapter.last_evaluation, [s for s in panel.securities if s["security_id"] in universe], spec)
    def quotes(t):
        if t < 0:
            return {}
        a = panel.arrays
        return {panel.securities[int(a["sid"][i])]["security_id"]: int(a["close"][i])/10000
                for i in panel.day_slice(t) if a["close"][i] > 0 and a["suspended"][i] != 1}
    add_quotes(result["picks"], quotes(index), quotes(index-1))
    return result


@lru_cache(maxsize=6)
def _compute(root, token, day, definition):
    try:
        child = subprocess.run([sys.executable, "-B", "-m", "lqw.daily_strategy_picks"],
            cwd=SOURCE, input=canonical([root, day, json.loads(definition)]), capture_output=True,
            text=True, timeout=180, check=False)
    except subprocess.TimeoutExpired as exc:
        raise ResearchBlocked("picks_timeout", "该范围的策略计算超时。可改用已保存的每日记录，或检查策略的历史窗口。") from exc
    if child.returncode:
        raise ResearchBlocked("picks_engine", "选股计算进程未完成，请检查数据文件与可用内存。")
    response = json.loads(child.stdout)
    if "error" in response:
        raise ResearchBlocked(response.get("code") or "picks_engine", response["error"])
    return response


def scan(store, manager, identity, dataset_id, day):
    asset = strategy(store, identity)
    source, root, _, token = compact_source(store, manager, dataset_id, day)
    with _ENGINE:
        rows = _compute(str(root), token, day, canonical(asset["definition"]))
    require(token == digest(panel_inputs(root)), "计算过程中行情文件发生变化，请重新选择。")
    return {**rows, "mode": "scan", "date": day, "asset": brief(asset), "definition": public_definition(asset["definition"]),
            "dataset_id": dataset_id, "dataset_identity": source["dataset_identity"], "fingerprint": token,
            "dataset_name": source["name"], "cash": ACCOUNT["cash"]}


def public_definition(spec):
    return {k: spec.get(k) for k in ("kind", "price_basis", "entry", "universe", "portfolio")}


def saved(store, identity):
    from .v04_service import document, load_dataset, pending_review
    row = document(store, identity, "v04_daily")
    evaluation = row.get("evaluation") or {}
    warnings = []
    try:
        asset = strategy(store, row["strategy_id"])
    except (KeyError, ResearchBlocked):
        warnings.append("原记录关联的策略定义不可用。")
        asset = {"id": row.get("strategy_id"), "version": evaluation.get("strategy_version"),
                 "source": "v04", "name": "冻结策略", "definition": {}}
    try:
        dataset = load_dataset(store, row["dataset_id"])
    except (KeyError, OSError, ResearchBlocked):
        dataset = None
        warnings.append("原记录关联的行情不可用。")
    try:
        recorded_ids = {r["security_id"] for key in ("universe_results", "base_hits", "candidate_trace", "candidates", "missing")
                        for r in evaluation.get(key, []) if isinstance(r, dict) and r.get("security_id")}
        recorded_securities = [dataset.securities.get(sid, {"security_id": sid}) if dataset else {"security_id": sid}
                               for sid in sorted(recorded_ids)]
        result = result_rows(evaluation, recorded_securities, asset["definition"])
        index = dataset.calendar.index(row["date"]) if dataset and row["date"] in dataset.calendar else -1

        def quotes(t):
            selected = {}
            if t >= 0:
                for candidate in result["picks"]:
                    sid = candidate["security_id"]
                    bar = dataset.at(sid, dataset.calendar[t])
                    if bar and bar.get("close") is not None and bar.get("suspended") is not True:
                        selected[sid] = float(bar["close"])
            return selected
        add_quotes(result["picks"], quotes(index), quotes(index-1))
    finally:
        if dataset is not None and hasattr(dataset, "close"):
            dataset.close()
    return {**result, "mode": "saved", "date": row["date"], "asset": brief(asset),
            "definition": public_definition(asset["definition"]), "record_id": identity, "account_id": row["account_id"],
            "dataset_id": row.get("dataset_id"), "dataset_identity": row.get("dataset_id"),
            "review_required": bool(pending_review(store, identity)), "source_warning": "".join(warnings),
            "publication_status": (row.get("publication") or {}).get("status")}


def compact_chart(store, manager, dataset_id, day, sid, fingerprint, basis):
    require(basis in ("raw", "forward", "backward"), "请选择已支持的复权口径。")
    require(fingerprint, "请先选择当日名单，再查看它绑定的行情。")
    source, root, meta, token = compact_source(store, manager, dataset_id, day, fingerprint)
    ordinal = next((i for i,s in enumerate(meta["securities"]) if s["security_id"] == sid), None)
    require(ordinal is not None, "此证券不在选择的行情版本内。")
    security = meta["securities"][ordinal]
    arrays = security_rows(stamp(root / "bars.npz"), ordinal)
    rows, anchor = market_rows(meta, security, arrays, day, basis)
    facts = {}
    today = (arrays["date"] == meta["calendar"].index(day)).nonzero()[0]
    if len(today) and "daily_basic_observed" in arrays and int(arrays["daily_basic_observed"][today[0]]) == 1:
        for field in ("turnover_rate", "pe_ttm_provider", "pb_ratio", "total_mv"):
            if field in arrays:
                value = float(arrays[field][today[0]])
                if math.isfinite(value):
                    facts[field] = value
    require(token == digest(panel_inputs(root)), "查看期间行情已更新，请重新加载当日名单。")
    return {"security_id": sid, "date": day, "dataset_id": dataset_id, "dataset_identity": source["dataset_identity"],
            "basis": basis, "anchor": anchor, "rows": rows, "facts": facts}


def attach_routes(app, store):
    manager = app.state.daily_backtests

    @app.get("/api/v1/daily-strategy-picks/options")
    def pick_options(dataset_id: str = ""):
        return options(store, manager, dataset_id)

    @app.get("/api/v1/daily-strategy-picks/scan")
    def pick_scan(strategy_id: str, dataset_id: str, date: str):
        return scan(store, manager, strategy_id, dataset_id, date)

    @app.get("/api/v1/daily-strategy-picks/chart")
    def pick_chart(dataset_id: str, date: str, security_id: str, fingerprint: str, basis: str = "raw"):
        return compact_chart(store, manager, dataset_id, date, security_id, fingerprint, basis)

    @app.get("/api/v1/daily-strategy-picks/records/{identity}")
    def pick_record(identity: str):
        return saved(store, identity)

    @app.get("/api/v1/daily-strategy-picks/records/{identity}/chart")
    def record_chart(identity: str, security_id: str, basis: str = "raw"):
        from .v04_service import chart_data, document
        record = document(store, identity, "v04_daily")
        result = chart_data(store, identity, security_id, basis, through=record["date"])
        return {"rows": result["rows"], "security_id": security_id, "date": record["date"],
                "dataset_id": result["dataset_id"], "basis": basis, "anchor": result["anchor"], "facts": {}}


if __name__ == "__main__":
    try:
        root, date, definition = json.load(sys.stdin)
        print(canonical(child_evaluation(root, date, definition)))
    except (KeyError, OSError, ValueError, RuntimeError) as exc:
        print(json.dumps({"error": str(exc), "code": getattr(exc, "code", "picks_engine")}, ensure_ascii=False))
