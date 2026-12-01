"""Named research definitions and recoverable edits in the local workspace."""
from __future__ import annotations

from copy import deepcopy
import json
import re
from uuid import uuid4, uuid5, NAMESPACE_URL

from fastapi import Request
from starlette.concurrency import run_in_threadpool

from .contracts import ResearchBlocked, iso_date
from .store import canonical, digest, utcnow
from .v04_inputs import timestamp
from .v04_service import save_strategy
from .v04_strategy import normalize_factor, normalize_strategy


ASSET_TYPES = {"factor", "strategy", "macro-period", "combo"}
DRAFT_TYPES = ASSET_TYPES | {"run", "macro-research"}
ASSET_KIND = "research_asset_version"
DRAFT_KIND = "research_editor_draft"


def require(condition, message):
    if not condition:
        raise ResearchBlocked("research_asset", message)


def _name(value):
    require(isinstance(value, str) and value.strip(), "请给这项研究取一个名称。")
    return value.strip()


def _identity(value):
    require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,140}", value), "研究对象标识无效，请重新选择。")
    return value


def _legacy(store, record):
    strict = record["kind"] == "v04_strategy"
    definition = record["definition"] if strict else record["spec"]
    root = record
    visited = {root["id"]}
    while not strict and root.get("parent_id") and root["parent_id"] not in visited:
        try:
            parent = store.get_document(root["parent_id"])
        except KeyError:
            break
        if parent["kind"] != "strategy":
            break
        root = parent
        visited.add(root["id"])
    return {
        "id": record["id"], "engine_id": record["id"], "asset_type": "strategy",
        "source": "v04" if strict else "legacy", "name": record["name"],
        "family_id": "original-" + digest(definition.get("family_id") or root["id"]),
        "version": record.get("version") or record["id"], "created_at": record["created_at"],
        "definition": definition, "factor_refs": [], "parent_id": record.get("parent_id"),
    }


def resolve_asset(store, version_id):
    row = store.get_document(_identity(version_id))
    if row["kind"] == ASSET_KIND:
        return row
    if row["kind"] in {"v04_strategy", "strategy"}:
        return _legacy(store, row)
    raise ResearchBlocked("research_asset", "所选记录不是可运行的研究版本。")


def _typed(store, identity, kind):
    value = resolve_asset(store, identity)
    require(value["asset_type"] == kind, "所选版本的类别与研究用途不一致。")
    return value


def _macro_definition(value):
    require(set(value) <= {"name", "start", "end", "rationale", "source", "published_at", "evidence_basis", "securities"},
            "宏观观察时段存在无法识别的字段。")
    start = iso_date(value.get("start"), "观察开始日")
    end = iso_date(value.get("end"), "观察结束日")
    require(start <= end, "观察开始日不能晚于结束日。")
    require(isinstance(value.get("rationale", ""), str) and isinstance(value.get("source", ""), str),
            "时段依据和资料来源应为文字。")
    if value.get("published_at"):
        timestamp(value["published_at"], "原件发布时间")
    if "securities" in value:
        require(isinstance(value["securities"], list) and all(isinstance(i, str) for i in value["securities"]), "观察股票清单无效。")
    return {**value, "evidence_basis": "retrospective"}


def _combo_definition(store, value):
    require(set(value) <= {"name", "macro_id", "strategy_id", "factor_id", "layer"}, "组合定义含未支持的字段。")
    _typed(store, value.get("macro_id"), "macro-period")
    factor = _typed(store, value.get("factor_id"), "factor")
    strategy = _typed(store, value.get("strategy_id"), "strategy")
    require(strategy["source"] != "legacy", "旧快照策略只能按原契约运行。请为组合选择日线策略。")
    layer = value.get("layer")
    require(isinstance(layer, dict) and "factor" not in layer and layer.get("uses") in (["rank"], ["filter"]),
            "组合须选择因子排序或筛选用途。")
    strategy_copy = deepcopy(strategy["definition"])
    strategy_copy["factor_layers"].append({**layer, "factor": factor["definition"]})
    normalize_strategy(strategy_copy)
    return value


def _strategy_refs(store, spec, refs):
    require(isinstance(refs, list), "因子引用须为列表。")
    used = {}
    for item in refs:
        require(isinstance(item, dict), "因子引用格式无效。")
        position = item.get("index")
        require(type(position) is int and 0 <= position < len(spec["factor_layers"]) and position not in used,
                "因子引用与策略作用层的位置不一致。")
        factor = _typed(store, item.get("factor_id"), "factor")
        require(spec["factor_layers"][position]["factor"] == factor["definition"],
                "策略中的因子与选定版本不同。请重新选择版本，或另存为新因子。")
        used[position] = factor["id"]
    return [{"index": index, "factor_id": used[index]} for index in sorted(used)]


def save_version(store, body):
    kind = body.get("asset_type")
    require(kind in ASSET_TYPES, "请选择研究资产类型。")
    definition = deepcopy(body.get("definition"))
    require(isinstance(definition, dict), "定义须为完整 JSON 对象，未补全的原文可保留为草稿。")
    name = _name(definition.get("name"))
    definition["name"] = name
    parent = resolve_asset(store, body["parent_id"]) if body.get("parent_id") else None
    family = _identity(body.get("family_id") or (parent or {}).get("family_id") or uuid4().hex)
    if parent:
        require(parent["asset_type"] == kind and parent["family_id"] == family and parent["source"] != "legacy",
                "所选基础版本与当前对象不匹配。")
    refs = []
    engine_id = None
    if kind == "factor":
        definition = normalize_factor(definition)
    elif kind == "strategy":
        definition = normalize_strategy(definition)
        refs = _strategy_refs(store, definition, body.get("factor_refs", []))
        engine_id = "v04-strategy-" + definition["version"]
    elif kind == "combo":
        definition = _combo_definition(store, definition)
    else:
        definition = _macro_definition(definition)
    version = definition["version"] if kind in {"factor", "strategy"} else digest(definition)
    identity = "asset-" + digest([kind, family, version, refs])
    with store.document_transaction():
        if kind == "strategy":
            save_strategy(store, definition)
        try:
            return resolve_asset(store, identity)
        except KeyError:
            pass
        return store.add_document(ASSET_KIND, {
            "asset_type": kind, "name": name, "source": "library", "family_id": family,
            "version": version, "engine_id": engine_id, "definition": definition, "factor_refs": refs,
            "parent_id": parent["id"] if parent else None,
        }, identity)


def read_draft(store, identity):
    doc = store.get_document(_identity(identity))
    if doc["kind"] == "v04_strategy_draft":
        return {**doc, "asset_type": "strategy", "source": "v04", "name": doc["definition"].get("name") or "未命名策略草稿",
                "updated_at": doc["created_at"], "revision": 0, "editor": {"text": canonical(doc["definition"]), "mode": "json"}}
    require(doc["kind"] == DRAFT_KIND, "这条记录不是编辑草稿。")
    return doc


def _draft_summary(doc):
    summary = {k: v for k, v in doc.items() if k not in {"editor", "definition", "kind"}}
    if doc["asset_type"] == "run":
        summary["run_type"] = doc["editor"].get("type")
    return summary


def list_assets(store):
    versions = store.documents(ASSET_KIND)
    linked_strategies = {row["engine_id"] for row in versions if row["asset_type"] == "strategy"}
    versions.extend(_legacy(store, row) for kind in ("v04_strategy", "strategy") for row in store.iter_documents(kind)
                    if row["id"] not in linked_strategies)
    drafts = [_draft_summary(doc) for doc in store.iter_documents(DRAFT_KIND) if not doc.get("saved_version_id")]
    drafts.extend(_draft_summary(read_draft(store, row["id"])) for row in store.iter_documents("v04_strategy_draft"))
    return {"versions": sorted(versions, key=lambda v: v["created_at"], reverse=True),
            "drafts": sorted(drafts, key=lambda d: d["updated_at"], reverse=True)}


def save_draft(store, body):
    identity = _identity(body.get("draft_id"))
    revision = body.get("revision")
    require(type(revision) is int and revision >= 0, "草稿修订号无效。")
    require(body.get("asset_type") in DRAFT_TYPES and isinstance(body.get("editor"), dict), "草稿类型或编辑内容无效。")
    name = body.get("name", "")
    require(isinstance(name, str), "草稿名称应为文字。")
    content = {key: body.get(key) for key in ("asset_type", "family_id", "base_id", "editor")}
    content["name"] = name.strip() or "未命名草稿"
    saved = body.get("saved_version_id")
    if saved:
        value = resolve_asset(store, saved)
        require(value["asset_type"] == content["asset_type"] and value["family_id"] == content["family_id"],
                "草稿与保存的版本不匹配。")
        content["saved_version_id"] = saved
    with store.freeze(), store.connect() as db:
        old = db.execute("SELECT kind,payload FROM documents WHERE id=?", (identity,)).fetchone()
        if old:
            require(old["kind"] == DRAFT_KIND, "此标识已用于其他记录。")
            old = store.get_document(identity)
        if old and all(old.get(k) == v for k, v in content.items()) and old.get("saved_version_id") == saved:
            return old
        conflict = bool(old and (revision != old["revision"] or old["asset_type"] != content["asset_type"]))
        if conflict:
            identity = "draft-" + uuid5(NAMESPACE_URL, canonical([identity, revision, content])).hex
            try:
                copy = read_draft(store, identity)
                if all(copy.get(k) == v for k, v in content.items()):
                    return {**copy, "conflict": True}
                identity = "draft-" + uuid4().hex
            except KeyError:
                pass
            old = None
        elif not old and revision:
            raise ResearchBlocked("draft_missing", "原草稿不存在，请另存副本。")
        date = utcnow()
        value = {**content, "revision": (old["revision"] if old else 0) + 1, "updated_at": date}
        raw = canonical(value)
        if old:
            db.execute("UPDATE documents SET payload=?,payload_sha256=? WHERE id=? AND kind=?",
                       (raw, digest(value), identity, DRAFT_KIND))
        else:
            db.execute("INSERT INTO documents (id,kind,created_at,payload,payload_sha256) VALUES(?,?,?,?,?)",
                       (identity, DRAFT_KIND, date, raw, digest(value)))
        return {**value, "id": identity, "created_at": old["created_at"] if old else date, "conflict": conflict}


def attach_routes(app, store):
    from .app import payload

    @app.get("/api/v1/research-assets")
    def listing():
        return list_assets(store)

    @app.get("/api/v1/research-assets/templates")
    def templates():
        from .daily_backtests import TEMPLATES
        from .v04_service import templates as existing_templates
        existing = existing_templates()
        return {"strategies": {key: json.loads(path.read_text()) for key, (_, path) in TEMPLATES.items()},
                "factor": existing["factor"], "python_factor": existing["python_factor"]}

    @app.get("/api/v1/research-assets/versions/{identity}")
    def detail(identity: str):
        return resolve_asset(store, identity)

    @app.post("/api/v1/research-assets/versions")
    async def save(request: Request):
        body = await payload(request, allowed={"asset_type", "family_id", "parent_id", "definition", "factor_refs"})
        return await run_in_threadpool(save_version, store, body)

    @app.get("/api/v1/research-assets/drafts/{identity}")
    def draft(identity: str):
        return read_draft(store, identity)

    @app.post("/api/v1/research-assets/drafts")
    async def store_draft(request: Request):
        body = await payload(request, allowed={"draft_id", "revision", "asset_type", "name", "editor",
                                               "base_id", "family_id", "saved_version_id"})
        return await run_in_threadpool(save_draft, store, body)
