"""One integration boundary for saved inputs, research and strict-B daily accounts.

This module owns no alternative fill algorithm. Historical and daily paths both
call v04_execution. A future opening row is accessed only by execute_day.
"""
from __future__ import annotations

from collections import Counter
from copy import deepcopy, copy
from datetime import date, timedelta
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import platform
import tempfile
import time

from .build_info import build_identity
from .contracts import ResearchBlocked, decimal, iso_date, money
from .store import canonical, digest, utcnow
from .v04_inputs import Dataset, input_manifest, timestamp, cutoff, availability_time, dataset_json_chunks, MAX_DATASET_BYTES
from .v04_strategy import normalize_strategy, test_strategy, execution_configuration, evaluate_strategy, history_window_for_strategy
from .v04_research import validate_study, factor_study, macro_study
from . import v04_execution as execution

EVIDENCE = {"synthetic": "synthetic", "recorded": "recorded", "reconstructed": "historical_reconstruction", "latest_series": "latest_exploration"}


def document(store, identity, kind):
    result = store.get_document(identity)
    if result["kind"] != kind:
        raise ResearchBlocked("v04_reference_kind", "所引用的资料或版本类型不匹配。")
    return result


def impact_analysis(store, changed_ids):
    if not isinstance(changed_ids,list) or not changed_ids:
        raise ResearchBlocked("v04_impact_input", "须选择已保存的输入或版本作为影响追踪起点。")
    kinds = ("v04_strategy","v04_dataset","v04_macro_rule","v04_macro_source","v04_macro_decision","v04_run",
             "v04_daily","v04_plan","v04_sample_validation","v04_activation","v04_account_binding","v04_conclusion",
             "v04_account_event","v04_execution_operation","v04_preparation","v04_backtest_step","v04_corporate_event",
             "v04_factor_step","v04_layer_step","v04_backtest_report_step","v04_corporate_preview","v04_corporate_applied")
    def matches(value, terms):
        if isinstance(value,dict):
            return any(matches(v, terms) for v in value.values())
        if isinstance(value,list):
            return any(matches(v, terms) for v in value)
        return isinstance(value,str) and value in terms
    terms = set(changed_ids)
    for identity in changed_ids:
        root = store.get_document(identity)
        terms.update(root.get(k) for k in ("version","dataset_sha256","source_sha256","body_sha256","sha256") if root.get(k))
        del root
    # Retain identities and affected summaries only. Each pass reads one full
    # document and matches immediately, including nested input manifests.
    summaries = {}
    affected, changed = set(changed_ids), True
    while changed:
        changed=False
        for kind in kinds:
            for record in store.iter_documents(kind):
                identity = record["id"]
                if identity not in affected and matches(record, terms):
                    affected.add(identity);terms.add(identity)
                    terms.update(record.get(k) for k in ("version","dataset_sha256","source_sha256") if record.get(k))
                    changed=True
                if identity in affected and identity not in summaries:
                    summaries[identity] = {"id":identity,"kind":record["kind"],"account_id":record.get("account_id"),
                        "date":record.get("date"),"status":record.get("status"),"requires_review":True}
    return {"changed_ids":changed_ids,"affected_ids":sorted(affected),
        "records":[summaries[i] for i in sorted(affected) if i in summaries],
        "policy":"按已保存的精确输入和版本引用追踪；受影响不等于原记录必然错误，撤销范围仍由确定错误证据指定。"}


def _correction_targets(store, body, impact):
    affected = set(impact["affected_ids"])
    versions = {r["version"] for r in store.iter_documents("v04_strategy") if r["id"] in affected}
    data_hashes = {r["dataset_sha256"] for r in store.iter_documents("v04_dataset") if r["id"] in affected}
    direct_plans = {r["id"] for r in impact["records"] if r["kind"] == "v04_plan" and r["id"] in body["affected_ids"]}
    macro_ids = {r["id"] for r in impact["records"] if r["kind"] in {"v04_macro_rule","v04_macro_source","v04_macro_decision"}}
    macro_plans = {r.get("publication",{}).get("plan_id") for r in store.iter_documents("v04_daily")
                   if r.get("macro_decision_id") in macro_ids and r.get("publication")}
    accounts = {r["account_id"] for r in store.iter_documents("v04_account_event")}
    targets = []
    for account_id in sorted(accounts):
        account = execution.get_account(store, account_id)
        orders = dict(account["pending_sells"])
        orders.update({o["order_id"]:o for p in account["active_plans"].values() for o in p["orders"]
                       if o["status"] in {"pending", "unknown", "pending_sell_transferred"}})
        selected = set(body.get("order_ids", [])) if account_id == body.get("account_id") else set()
        if not selected <= orders.keys():
            raise ResearchBlocked("v04_correction_orders", "指定指令不存在、已经执行或失效；不能改写已发生交易。")
        for identity, order in orders.items():
            try:
                plan = document(store, order["plan_id"], "v04_plan") if order.get("plan_id") else {}
            except KeyError:
                plan = {}
            if (order.get("plan_id") in direct_plans
                or (plan.get("input_manifest", {}).get("dataset_id") in data_hashes and _order_uses_data_scope(order,plan,body.get("scope")))
                or (order["side"] == "buy" and (order.get("plan_id") in macro_plans or plan.get("input_manifest",{}).get("macro_decision_id") in macro_ids))
                or order.get("exit_version" if order["side"] == "sell" else "strategy_version") in versions):
                selected.add(identity)
        if selected:
            targets.append({"account_id":account_id,"order_ids":sorted(selected)})
    return targets


def _order_uses_data_scope(order, plan, scope):
    if not scope:
        return True
    if min(scope["dates"]) > plan.get("signal_date", order.get("signal_date", "9999-12-31")):
        return False
    # Entry ordering and account NAV can depend on other securities. A sell
    # for a different lot does not inherit that entry-side dependency.
    return order["side"] == "buy" or order["security_id"] in scope["security_ids"]


def _data_reviews(store, dataset_id):
    return [r for r in store.iter_documents("v04_correction") if dataset_id in r.get("impact",{}).get("affected_ids",r.get("affected_ids",[]))]


def _reviewed_dataset(store, dataset):
    reviews = _data_reviews(store,"v04-dataset-"+dataset.identity)
    if any(not r.get("scope") for r in reviews):
        raise ResearchBlocked("v04_input_under_review", "整份资料存在确定错误且未明确局部范围，须使用修正资料。")
    if not reviews:
        return dataset
    if hasattr(dataset, "with_reviews"):
        return dataset.with_reviews(reviews)
    from collections import defaultdict
    result = copy(dataset)
    result.rows, result.by_day = defaultdict(list), defaultdict(dict)
    for sid, rows in dataset.rows.items():
        for raw in rows:
            row = raw
            for review in reviews:
                scope = review["scope"]
                if sid in scope["security_ids"] and raw["date"] in scope["dates"]:
                    row = deepcopy(row)
                    for field in scope["fields"]:
                        row[field] = None
                    if set(scope["fields"]) & {"open","high","low","close","adj_factor"}:
                        row.pop("next_session",None)
            result.rows[sid].append(row)
            result.by_day[row["date"]].setdefault(sid,[]).append(row)
    return result


def apply_correction(store, correction):
    """A saved correction remains a guard even if cancellation is interrupted."""
    identity = correction["id"] + "-applied"
    try:
        return document(store, identity, "v04_correction_applied")
    except KeyError:
        pass
    results = []
    for target in correction.get("cancellation_targets", []):
        results.append(execution.invalidate_orders(store, target["account_id"], target["order_ids"],
            business_event_id=correction["id"], reason=correction["reason"], evidence=correction["evidence"]))
    return store.add_document("v04_correction_applied", {"correction_id":correction["id"],
        "cancellations":results,"status":"applied","recorded_at":utcnow()}, identity)


def record_correction(store, body):
    if not isinstance(body.get("differences"),list) or not body["differences"] or not isinstance(body.get("affected_ids"),list) or not body["affected_ids"]:
        raise ResearchBlocked("v04_correction_evidence", "纠错须明确原始受影响记录及原值/修正值差异。")
    if not isinstance(body.get("reason"),str) or not body["reason"].strip() or not isinstance(body.get("evidence"),dict) or not body["evidence"]:
        raise ResearchBlocked("v04_correction_evidence", "纠错须说明确定错误原因及原始依据。")
    if not isinstance(body.get("order_ids",[]),list) or len(set(body.get("order_ids",[]))) != len(body.get("order_ids",[])):
        raise ResearchBlocked("v04_correction_orders", "指令列表须明确且不得重复；无订单的研究错误可留空。")
    if body.get("order_ids") and not body.get("account_id"):
        raise ResearchBlocked("v04_correction_orders", "明确指定待取消指令时，须给出其账户。")
    if body.get("replacement_id"):
        store.get_document(body["replacement_id"])
    identity="v04-correction-"+digest(body)
    with store.freeze():
        try:
            correction = document(store,identity,"v04_correction")
        except KeyError:
            impact=impact_analysis(store,body["affected_ids"])
            if body.get("scope") is not None:
                scope=body["scope"]
                if not isinstance(scope,dict) or set(scope)!={"security_ids","dates","fields"} or any(not isinstance(scope[k],list) or not scope[k] for k in scope):
                    raise ResearchBlocked("v04_correction_scope", "局部纠错须明确非空证券、日期、字段列表。")
                supported={"open","high","low","close","volume","amount","adj_factor","circ_mv","circ_mv_unit","suspended","st","delisting","rule","limit_up","limit_down","next_session"}
                if set(scope["fields"])-supported or any(not isinstance(v,str) for k in scope for v in scope[k]):
                    raise ResearchBlocked("v04_correction_scope", "局部纠错包含不支持的行情字段或无效身份。")
                data_records=[r for r in impact["records"] if r["kind"]=="v04_dataset"]
                datasets=[load_dataset(store,r["id"]) for r in data_records]
                if not datasets or set(scope["security_ids"])-set().union(*(d.securities.keys() for d in datasets)) or set(scope["dates"])-set().union(*(set(d.calendar) for d in datasets)):
                    raise ResearchBlocked("v04_correction_scope", "局部纠错证券或日期不属于已选择的受影响数据。")
            targets=_correction_targets(store,body,impact)
            correction=store.add_document("v04_correction",{**body,"impact":impact,"cancellation_targets":targets,
                "new_publication_authorized":False,"recorded_at":utcnow()},identity)
        applied = apply_correction(store, correction)
        return {**correction,"application":applied}


def pending_review(store, identity):
    return [r["id"] for r in store.iter_documents("v04_correction") if identity in r.get("impact",{}).get("affected_ids",r.get("affected_ids",[]))]


def read_run(store, identity):
    record = document(store,identity,"v04_run")
    corrections = pending_review(store,identity)
    return {**record,"review_required":bool(corrections),"correction_ids":corrections}


def replay_run(store, identity):
    record = document(store,identity,"v04_run")
    request = deepcopy(record["request"])
    for key in ("root_task_id","technical_retry_of"):
        request.pop(key,None)
    if request.get("dataset_id"):
        load_dataset(store,request["dataset_id"])  # verifies saved bytes before queueing
    request.update(replay_of=identity,offline_only=True,original_provenance=record["provenance"],
        replay_provenance=build_identity())
    return store.enqueue("v04_research",request)


def save_strategy(store, definition):
    spec = normalize_strategy(definition)
    return store.add_document("v04_strategy", {"name": spec["name"], "definition": spec, "version": spec["version"],
        "validation_status": "definition_valid", "enabled": False}, "v04-strategy-" + spec["version"])


def save_strategy_draft(store, definition, reason):
    if not isinstance(definition, dict) or not isinstance(reason, str) or not reason.strip():
        raise ResearchBlocked("v04_draft", "草稿须为对象，并说明尚需补充的内容。")
    # An incomplete draft has no executable version and cannot be account-bound.
    return store.add_document("v04_strategy_draft", {"definition":deepcopy(definition),"reason":reason,
        "validation_status":"incomplete_draft","enabled":False}, "v04-draft-"+digest([definition,reason]))


def save_conclusion(store, run_id, value):
    run = document(store, run_id, "v04_run")
    if value.get("decision") not in {"continue", "reject", "candidate"} or not isinstance(value.get("conclusion"),str) or not value["conclusion"].strip():
        raise ResearchBlocked("v04_conclusion", "结论须说明判断，并选择继续研究、否定或待验证候选。")
    for key in ("supporting_evidence","opposing_evidence","limitations"):
        if not isinstance(value.get(key),list) or not value[key] or any(not isinstance(v,str) or not v.strip() for v in value[key]):
            raise ResearchBlocked("v04_conclusion_evidence", "结论须分别说明支持、反证和限制，不能省略负面信息。")
    previous = [r for r in store.iter_documents("v04_conclusion") if r["run_id"] == run_id]
    seen = [r["id"] for r in store.iter_documents("v04_result_view") if r["run_id"] == run_id]
    return store.add_document("v04_conclusion", {"run_id":run_id,**deepcopy(value),"recorded_at":utcnow(),
        "previous_conclusions":[r["id"] for r in previous],"result_access_records":seen,
        "research_status":run["status"],"validation_claim":"result_already_seen","claim_basis":"conclusion_submitted_for_result","automatic_adoption":False})


def save_dataset(store, value):
    data = Dataset(value)
    if data.data.get("source_evidence_id"):
        document(store, data.data["source_evidence_id"], "v04_independent_evidence")
    from .v04_corporate import validate_distributions, validate_actions
    validate_distributions(data.data.get("cash_distributions", []), data.securities)
    validate_actions(data.data.get("corporate_actions", []), data.securities)
    identity = "v04-dataset-" + data.identity
    try:
        existing = document(store, identity, "v04_dataset")
    except KeyError:
        existing = None
    if existing and existing.get("storage_format"):
        loaded = load_dataset(store, identity)
        loaded.close()
        return existing
    folder = store.root / "v04-inputs" / identity
    # Encode outside the Store lock without allocating a second full-size JSON
    # string/bytes pair. Publish only the completely flushed, bounded file.
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(prefix=".v04-dataset-", suffix=".tmp", dir=store.root, delete=False) as out:
            temporary = Path(out.name)
            hasher, size = hashlib.sha256(), 0
            for block in dataset_json_chunks(data.data):
                size += len(block)
                if size > MAX_DATASET_BYTES:
                    raise ResearchBlocked("v04_input_size", "单份新版资料超过1GiB容量上限，请明确拆分研究范围后重新登记。")
                hasher.update(block)
                out.write(block)
            out.flush()
            os.fsync(out.fileno())
        sha = hasher.hexdigest()
        with store.freeze():
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / "dataset.json"
            if (path.is_symlink() or not folder.resolve().is_relative_to(store.root.resolve())
                    or (path.exists() and _dataset_file_hash(path) != sha)):
                raise ResearchBlocked("v04_input_collision", "资料文件与内容身份不一致，未覆盖。")
            if not path.exists():
                os.replace(temporary, path)
            try:
                existing = document(store, identity, "v04_dataset")
            except KeyError:
                existing = None
            if existing:
                if existing["file_sha256"] != sha:
                    raise ResearchBlocked("v04_input_collision", "资料登记与原文件不一致，未覆盖。")
                store.register_files(identity, folder)
                return existing
            record = store.add_document("v04_dataset", {"name": data.data.get("name", identity), "dataset_sha256": data.identity,
                "data_file": path.relative_to(store.root).as_posix(), "file_sha256": sha, "evidence_kind": data.evidence,
                "security_count": len(data.securities), "row_count": len(data.data["bars"]), "start_date": data.calendar[0],
                "end_date": data.calendar[-1], "trading_calendar": data.calendar, "source_manifest": data.data.get("source_manifest", []),
                "source_family": data.data.get("source_family"), "calendar_coverage": data.data.get("calendar_coverage"),
                **({"source_evidence_id": data.data["source_evidence_id"]} if data.data.get("source_evidence_id") else {})}, identity)
            store.register_files(identity, folder)
            return record
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _dataset_file_hash(path):
    if path.stat().st_size > MAX_DATASET_BYTES:
        raise ResearchBlocked("v04_input_size", "单份新版资料超过1GiB容量上限，请明确拆分研究范围后重新登记。")
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def save_partitioned_dataset(store, metadata, rows, *, cancelled=None, progress=None, max_file_bytes=None):
    """Register a bounded row stream with the same logical identity as JSON."""
    from .v04_partitioned import write_partitioned, file_sha256, FORMAT
    import uuid
    temporary = store.root / (".v04-partition-" + uuid.uuid4().hex + ".sqlite")
    try:
        manifest = write_partitioned(temporary, metadata, rows, cancelled=cancelled, progress=progress,
                                     max_file_bytes=max_file_bytes)
        meta = manifest["metadata"]
        if meta.get("source_evidence_id"):
            document(store, meta["source_evidence_id"], "v04_independent_evidence")
        from .v04_corporate import validate_distributions, validate_actions
        validate_distributions(meta.get("cash_distributions", []), {s["security_id"]: s for s in meta["securities"]})
        validate_actions(meta.get("corporate_actions", []), {s["security_id"]: s for s in meta["securities"]})
        identity = "v04-dataset-" + manifest["identity"]
        with store.freeze():
            try:
                existing = document(store, identity, "v04_dataset")
            except KeyError:
                existing = None
            if existing:
                # Equivalent JSON and partitioned encodings retain one dataset
                # identity; verify the existing immutable original before reuse.
                loaded = load_dataset(store, identity)
                if hasattr(loaded, "close"):
                    loaded.close()
                return existing
            folder = store.root / "v04-inputs" / identity
            if folder.is_symlink() or not folder.resolve().is_relative_to(store.root.resolve()):
                raise ResearchBlocked("v04_input_path", "分区资料保存路径无效。")
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / "dataset.sqlite"
            if path.is_symlink() or (path.exists() and file_sha256(path) != manifest["file_sha256"]):
                raise ResearchBlocked("v04_input_collision", "已有分区资料与内容身份不一致，未覆盖。")
            if not path.exists():
                os.link(temporary, path)
            record = store.add_document("v04_dataset", {"name": meta.get("name", identity),
                "dataset_sha256": manifest["identity"], "storage_format": FORMAT,
                "data_file": path.relative_to(store.root).as_posix(), "file_sha256": manifest["file_sha256"],
                "write_validation_proof": manifest["validation_proof"],
                "evidence_kind": meta["evidence_kind"], "security_count": len(meta["securities"]),
                "row_count": manifest["row_count"], "start_date": meta["calendar"][0], "end_date": meta["calendar"][-1],
                "trading_calendar": meta["calendar"], "source_manifest": meta.get("source_manifest", []),
                "source_family": meta.get("source_family"), "calendar_coverage": meta.get("calendar_coverage"),
                **({"source_evidence_id": meta["source_evidence_id"]} if meta.get("source_evidence_id") else {})}, identity)
            store.register_files(identity, folder)
            return record
    finally:
        temporary.unlink(missing_ok=True)


def load_dataset(store, identity):
    record = document(store, identity, "v04_dataset")
    relative = Path(record["data_file"])
    path = store.root / relative
    if relative.is_absolute() or ".." in relative.parts or path.is_symlink() or not path.resolve().is_relative_to(store.root.resolve()):
        raise ResearchBlocked("v04_input_path", "资料文件路径无效。")
    if record.get("storage_format"):
        from .v04_partitioned import open_partitioned, open_registered_partitioned, SUPPORTED_FORMATS
        if record["storage_format"] not in SUPPORTED_FORMATS or path.name != "dataset.sqlite":
            raise ResearchBlocked("v04_input_format", "资料存储格式与路径不一致。")
        if record.get("write_validation_proof"):
            data = open_registered_partitioned(path, expected_sha256=record["file_sha256"], expected_identity=record["dataset_sha256"],
                                              validation_proof=record["write_validation_proof"])
        else:
            data = open_partitioned(path, expected_sha256=record["file_sha256"], expected_identity=record["dataset_sha256"])
        if data.manifest["format"] != record["storage_format"]:
            data.close()
            raise ResearchBlocked("v04_input_format", "资料实际存储版本与登记记录不一致。")
        _bind_dataset_membership(store, data)
        return data
    if _dataset_file_hash(path) != record["file_sha256"]:
        raise ResearchBlocked("v04_input_hash", "资料内容标识不一致，停止复算。")
    with path.open(encoding="utf-8") as stream:
        data = Dataset(json.load(stream))
    if data.identity != record["dataset_sha256"]:
        raise ResearchBlocked("v04_input_identity", "资料语义身份不一致。")
    _bind_dataset_membership(store, data)
    return data


def _bind_dataset_membership(store, data):
    if not data.data.get("source_evidence_id"):
        return
    from .v04_scope import bind_archived_membership
    owner = data.data.get("source_evidence_id")
    with store.connect() as db:
        kind = db.execute("SELECT kind FROM documents WHERE id=?", (owner,)).fetchone()
        registered = {row["path"]:dict(row) for row in db.execute("SELECT * FROM files WHERE owner_id=?", (owner,))} if kind and kind[0] == "v04_independent_evidence" else {}
    bind_archived_membership(data, store.root, registered)


def definitions(store):
    return {r["version"]: r["definition"] for r in store.iter_documents("v04_strategy")}


def _next_day(dataset, day):
    iso_date(day)
    if day not in dataset.calendar:
        raise ResearchBlocked("v04_signal_date", "信号日不在所提供交易日历中。")
    index = dataset.calendar.index(day) + 1
    if index >= len(dataset.calendar):
        raise ResearchBlocked("v04_next_calendar", "缺少下一交易日的日历依据。")
    return dataset.calendar[index]


def signal_market(dataset, context, spec, execute_date, *, securities=None):
    """Use only T-visible execution terms, never derive Ref from E limits."""
    from .v04_immutable import thaw_json
    result = {}
    for sid, bar in context["current"].items():
        if securities is not None and sid not in securities:
            continue
        if not bar:
            continue
        # Only today's small plan inputs become mutable. Historical rows stay
        # immutable so no strategy can corrupt a later day's shared window.
        bar = thaw_json(bar)
        row = {"close": bar.get("close"), "eligible": context["membership"][sid]["status"] == "included"}
        for original, target in (("published_at", "known_at"), ("acquired_at", "acquired_at"), ("validated_at", "validated_at")):
            if bar.get(original):
                row[target] = bar[original]
        if not row.get("known_at") and availability_time(bar,source_ref=bar.get("source_ref")):
            row["known_at"] = availability_time(bar,source_ref=bar.get("source_ref")).isoformat()
            row["availability_evidence"] = deepcopy(bar["availability_evidence"])
            row["source_ref"] = bar.get("source_ref")
        if dataset.evidence in {"synthetic", "latest_series"}:
            row["known_at_assumption"] = "business_date_exploration"
        terms = deepcopy(bar.get("next_session", {}))
        if terms.get("execute_date") == execute_date:
            if any(terms.get(k) and timestamp(terms[k]) > cutoff(context["date"]) for k in ("known_at", "published_at")):
                terms = {}
            if dataset.evidence == "recorded" and any(not terms.get(k) or timestamp(terms[k]) > cutoff(context["date"]) for k in ("known_at", "acquired_at", "validated_at")):
                terms = {}
            for key in ("rule", "reference_price", "upper_price", "lower_price", "buy_open_min", "buy_open_max", "source_refs", "corporate_action_policy", "corporate_action_revisions", "corporate_quantity_factor", "corporate_price_basis"):
                if key in terms:
                    row[key] = terms[key]
        # A current verified rule also supports required reductions. Future
        # rules/price conditions cannot be borrowed from an execution row.
        if "rule" not in row and bar.get("rule"):
            row["rule"] = deepcopy(bar["rule"])
        if spec["kind"] == "bbi_pullback" and row.get("upper_price") and row.get("reference_price") and bar.get("low") and bar.get("close"):
            ref = decimal(row["reference_price"])
            row["buy_open_min"] = str(decimal(bar["low"]) * decimal(spec["buy_conditions"]["gap_guard"]) * ref / decimal(bar["close"]))
            row["buy_open_max"] = str(ref + (decimal(row["upper_price"]) - ref) * decimal(spec["buy_conditions"]["open_gain_fraction"]))
        result[sid] = row
    return result


def opening_market(dataset, day, *, formal=False):
    rows = {}
    index = dataset.calendar.index(day)
    versions = dataset.day_versions(day) if hasattr(dataset, "day_versions") else dataset.by_day[day]
    for sid in dataset.securities:
        # Do not require 21:30 acquisition for opening processing: actual
        # availability is checked against server time by the ledger for live.
        values = versions.get(sid, [])
        if formal:
            from datetime import datetime, timezone
            instant = datetime.now(timezone.utc)
            values = [r for r in values if availability_time(r,source_ref=r.get("source_ref"))
                      and availability_time(r,source_ref=r.get("source_ref")) <= instant
                      and all(r.get(k) and timestamp(r[k]) <= instant for k in ("acquired_at", "validated_at"))]
        else:
            # Opening evidence can arrive later. Keep the E publication
            # version and disclose computation time; acquisition is not a
            # second signal-day cutoff for settling an already frozen order.
            values = [r for r in values if not r.get("published_at") or timestamp(r["published_at"]) <= cutoff(day)]
        if not values:
            continue
        bar = max(values, key=lambda r: availability_time(r,source_ref=r.get("source_ref")) or cutoff(day))
        row = dataset._visible_fields(bar, day, publication_only=True)
        row.pop("next_session", None)
        row["known_at"] = availability_time(bar,source_ref=bar.get("source_ref"))
        row["known_at"] = row["known_at"].isoformat() if row["known_at"] else None
        row["adj_factor_known_at"] = row.get("adj_known_at")
        rule = bar.get("rule")
        if rule:
            offset = rule.get("t_plus", 1)
            if index + offset < len(dataset.calendar):
                row["sellable_date"] = dataset.calendar[index + offset]
        rows[sid] = row
    return rows


def valuation(account, context):
    receivables = sum((money(r["remaining_amount"]) for r in account.get("receivables", {}).values()), Decimal(0))
    tax_payables = sum((money(value) for value in account.get("tax_payables", {}).values()), Decimal(0))
    total, positions = money(account["cash"]) + receivables - tax_payables, {}
    missing = [block["security_id"] for block in account.get("corporate_blocks", {}).values() if "valuation" in block.get("operations", [])]
    for lot in account["lots"]:
        sid = lot["security_id"]
        row = context["current"].get(sid)
        if row is None or row.get("close") is None:
            missing.append(sid); continue
        value = money(decimal(row["close"]) * lot["quantity"])
        positions[sid] = positions.get(sid, Decimal(0)) + value
        total += value
    valid = not missing
    equity = total if valid else None
    return {"date": context["date"], "cash": account["cash"], "equity": None if equity is None else str(equity),
            "receivables": str(receivables),
            "tax_payables": str(tax_payables),
            "status": "known" if valid else "unknown", "missing": sorted(set(missing)),
            "holdings_value": str(sum(positions.values(), Decimal(0))) if valid else None,
            "position_weights": {sid: str(value / equity) for sid, value in positions.items()} if equity else {},
            "lots": deepcopy(account["lots"])}


def _safe_sells(proposals, account, market):
    """Round an explicitly named lot reduction by that lot's verified rule."""
    result, traces = [], []
    lots = {r["lot_id"]: r for r in account["lots"]}
    for proposal in proposals:
        lot = lots[proposal["lot_id"]]
        rule = market.get(lot["security_id"], {}).get("rule")
        if not rule:
            result.append(proposal); continue  # ledger records missing dependency
        legal = execution._rule(rule).sell_quantity(proposal["quantity"], lot["quantity"])
        traces.append({"lot_id": lot["lot_id"], "proposed": proposal["quantity"], "legal": legal})
        if legal:
            result.append({**proposal, "quantity": legal})
    return result, traces


def _position_management(spec, context, account, macro, bound_defs, blocked_versions=()):
    """Daily factor reductions manage held shares even outside entry candidates.

    Multiple lots require a per-lot allocation choice; unsupported allocation
    stays explicit. Single-lot reductions preserve its bound version.
    """
    from .v04_strategy import compute_factor
    groups, rows, sells, additions = {}, [], [], []
    mark = valuation(account, context)
    if mark["equity"] is None:
        return rows, sells, additions
    equity = decimal(mark["equity"])
    for lot in account["lots"]:
        groups.setdefault(lot["security_id"], []).append(lot)
    for sid, lots in groups.items():
        for lot in lots:
            if lot["exit_version"] in blocked_versions:
                continue
            bound = bound_defs.get(lot["exit_version"])
            if not bound:
                continue
            for layer in bound["factor_layers"]:
                if "position" not in layer["uses"] or not layer["position"]["rebalance_existing"]:
                    continue
                row = {"security_id": sid, "lot_id": lot["lot_id"], "bound_version": lot["exit_version"], "factor_version": layer["factor"]["version"], "status": "unknown"}
                value = compute_factor(layer["factor"], context, [sid])[sid]
                row["factor"] = value
                if value["status"] != "known":
                    row["reason"] = "持仓仓位因子未知"
                elif len(lots) > 1:
                    row["reason"] = "同股多批次未登记目标分配政策，阻断该调仓"
                elif not context["current"].get(sid) or context["current"][sid].get("close") is None:
                    row["reason"] = "持仓价格缺失"
                else:
                    rule = layer["position"]
                    weight = max(decimal(rule["min"]), min(decimal(rule["max"]), decimal(rule["intercept"]) + decimal(rule["slope"]) * decimal(value["value"])))
                    qty = int(equity * weight / decimal(context["current"][sid]["close"]))
                    row.update(target_weight=str(weight), target_quantity=qty, current_quantity=lot["quantity"], status="unchanged")
                    if qty < lot["quantity"]:
                        sells.append({"lot_id": lot["lot_id"], "quantity": lot["quantity"]-qty, "reason": "position_factor_reduction:" + layer["factor"]["version"]})
                        row["status"] = "reduction_proposed"
                    elif qty > lot["quantity"]:
                        # Increasing exposure uses the currently active entry
                        # version, never a retired lot's implicit authority.
                        allowed = _macro_allowed(macro, context["date"])
                        if allowed and lot["exit_version"] == spec["version"] and spec["portfolio"]["add_to_existing"]:
                            additions.append({"security_id": sid, "target_weight": str(weight), "reason": "position_factor_addition", "anchors": {"signal_date": context["date"], "signal_low": context["current"][sid].get("low"), "signal_adj_factor": context["current"][sid].get("adj_factor")}})
                            row["status"] = "addition_proposed"
                        else:
                            row.update(status="blocked_addition", reason="宏观、加仓配置或当前版本不允许新增")
                rows.append(row)
    return rows, sells, additions


def _macro_allowed(macro, day):
    return macro.get("mode", "independent") == "independent" or (macro.get("mode") == "linked" and macro.get("status") == "allow" and macro.get("date") == day and bool(macro.get("rule_version")))


def _plan_market_ids(account, execute_date, buys, sells):
    """Keep every potential ledger dependency after full-market evaluation."""
    lots = {row["lot_id"]:row for row in account["lots"]}
    identities = {row["security_id"] for row in lots.values()}
    identities.update(row["security_id"] for row in account.get("frozen_days", {}).get(execute_date, {}).get("lots", []))
    identities.update(row["security_id"] for row in buys)
    identities.update(lots[row["lot_id"]]["security_id"] for row in sells if row.get("lot_id") in lots)
    identities.update(row["security_id"] for row in account.get("pending_sells", {}).values())
    identities.update(row["security_id"] for plan in account.get("active_plans", {}).values() for row in plan["orders"])
    return identities


def prepare_day(store, dataset, strategy, account_id, day, *, macro=None, state=None):
    spec = normalize_strategy(strategy)
    account = execution.get_account(store, account_id)
    execute_date = _next_day(dataset, day)
    macro = deepcopy(macro or {"mode": "independent"})
    window = history_window_for_strategy(spec)
    bound = definitions(store)
    blocked_versions = {r["version"] for r in store.iter_documents("v04_strategy") if pending_review(store,r["id"])}
    data_review = pending_review(store,"v04-dataset-"+dataset.identity)
    entry_review = pending_review(store,"v04-strategy-"+spec["version"])
    dataset = _reviewed_dataset(store,dataset)
    if data_review:
        macro = {"mode":"linked","status":"unknown","date":day,"rule_version":None,"reason":"局部数据错误待复核，必要持仓管理只使用未受影响依据"}
    if entry_review:
        macro = {"mode":"linked","status":"unknown","date":day,"rule_version":None,"reason":"当前策略存在确定错误，停止新增"}
    managed_lots = [lot for lot in account["lots"] if lot["exit_version"] not in blocked_versions]
    for lot in managed_lots:
        old = bound.get(lot["exit_version"])
        if old:
            window = max(window, history_window_for_strategy(old))
    # A denied/unknown macro state restricts the supplied business view too.
    allowed = _macro_allowed(macro, day)
    ids = None if allowed else sorted({lot["security_id"] for lot in account["lots"]})
    # Continuous KDJ requires the history preceding the finite BBI/MA windows.
    if spec["kind"] == "bbi_pullback":
        window = None
    context = dataset.context(day, securities=ids, history_window=window, formal=account["mode"] == "live", account=account, readonly_history=True)
    evaluated = evaluate_strategy(spec, context, lots=managed_lots, exit_definitions=bound, macro=macro, state=state)
    evaluated["exit_checks"].extend({"lot_id":lot["lot_id"],"status":"pending_review","reason":"绑定退出版本存在确定错误，未重新生成指令"}
        for lot in account["lots"] if lot["exit_version"] in blocked_versions)
    management, reductions, additions = _position_management(spec, context, account, macro, bound, blocked_versions)
    evaluated["position_management"] = management
    combined = {p["lot_id"]: deepcopy(p) for p in evaluated["exits"]}
    for proposal in reductions:
        old = combined.get(proposal["lot_id"])
        if old is None or proposal["quantity"] > old["quantity"]:
            combined[proposal["lot_id"]] = proposal
    buys = [{k: r[k] for k in ("security_id", "target_weight", "anchors") if k in r} | {"reason": r.get("reason", "完整策略入场")} for r in evaluated["candidates"]]
    bought = {r["security_id"] for r in buys}
    buys.extend(r for r in additions if r["security_id"] not in bought)
    market = signal_market(dataset, context, spec, execute_date,
        securities=_plan_market_ids(account, execute_date, buys, list(combined.values())))
    sells, rounding = _safe_sells(list(combined.values()), account, market)
    evaluated["sell_quantity_constraints"] = rounding
    manifest = input_manifest(context)
    manifest["correction_ids"] = data_review
    if macro.get("id"):
        manifest["macro_decision_id"] = macro["id"]
    draft = execution.freeze_plan(account, signal_date=day, execute_date=execute_date, buys=buys, sells=sells,
        market_by_sid=market, strategy_version=spec["version"], exit_version=spec["version"], input_manifest=manifest,
        mode=account["mode"], strategy_family_id=spec["family_id"])
    return {"evaluation": evaluated, "draft": draft, "valuation": valuation(account, context), "input_manifest": manifest,
            "access_scope": list(context["securities"]), "execution_date": execute_date}


def _publish_checked(store, draft, event_id):
    # Correction and the final publication share the workspace lock. A cached
    # preparation cannot slip through if an error was confirmed meanwhile.
    with store.freeze():
        manifest = draft["input_manifest"]
        reviews = _data_reviews(store,"v04-dataset-"+manifest["dataset_id"])
        if any(not r.get("scope") for r in reviews):
            raise ResearchBlocked("v04_plan_under_review", "计划输入已确认错误，不能发布缓存的旧计算。")
        for order in draft["orders"]:
            if any(_order_uses_data_scope(order,draft,r["scope"]) for r in reviews):
                raise ResearchBlocked("v04_plan_under_review", "指令依赖已确认错误的局部资料，须使用修正输入。")
            version = order.get("exit_version" if order["side"] == "sell" else "strategy_version")
            if version and pending_review(store,"v04-strategy-"+version):
                raise ResearchBlocked("v04_plan_under_review", "计划所用版本已确认错误，须重新计算受影响部分。")
            if order["side"] == "buy" and manifest.get("macro_decision_id") and pending_review(store,manifest["macro_decision_id"]):
                raise ResearchBlocked("v04_plan_under_review", "宏观放行依据已确认错误，不能发布新增买入。")
        return execution.publish_plan(store,draft,business_event_id=event_id)


def execute_day(store, dataset, account_id, day, *, event_id):
    with store.freeze():
        dataset = _reviewed_dataset(store,dataset)
        for correction in store.iter_documents("v04_correction"):
            if any(t["account_id"] == account_id for t in correction.get("cancellation_targets", [])):
                apply_correction(store, correction)
        return _execute_day_checked(store,dataset,account_id,day,event_id=event_id)


def _execute_day_checked(store, dataset, account_id, day, *, event_id):
    from .v04_corporate import process, opening_after_actions
    process(store, dataset, account_id, day, phase="before_open")
    account = execution.get_account(store, account_id)
    market = opening_market(dataset, day, formal=account["mode"] == "live")
    market = opening_after_actions(dataset, account, day, market)
    return execution.execute_open(store, account_id, day, market, business_event_id=event_id)


def _economic_account(account):
    return {"cash": account["cash"], "lots": [{k: v for k,v in lot.items() if k not in {"lot_id", "entry_order_id"}} for lot in account["lots"]],
            "receivables": deepcopy(account.get("receivables", {})),
            "pending_sells": [{k:v for k,v in p.items() if k not in {"order_id", "lot_id", "plan_id"}} for p in account["pending_sells"].values()]}


def _execution_report_input(result):
    """Keep report observations, not an ever-growing list of past accounts."""
    if not result.get("event_id"):
        # Preserve the report's legacy content-digest fallback for malformed or
        # imported results without an event identity. Normal execution always
        # supplies the immutable account event id.
        return deepcopy(result)
    return {key: deepcopy(result[key]) for key in ("event_id", "execute_date", "outcomes") if key in result}


def backtest(store, dataset, strategy, study, *, account_id, initial_cash="1000000", macro_by_date=None, cancelled=None, progress=None, corporate_policy=None, stream_details=None):
    dataset = _reviewed_dataset(store,dataset)
    spec = normalize_strategy(strategy)
    registration = validate_study(study, "backtest")
    from .v04_research import backtest_dates
    days, decision_days = backtest_dates(dataset.calendar, study)
    observation_end = study.get("execution_observation_end")
    timeline = {"decision_start_date":decision_days[0] if decision_days else None,
        "decision_end_date":decision_days[-1] if decision_days else None,
        "planned_signal_dates":len(decision_days), "execution_observation_end":observation_end,
        "valuation_start_date":days[0], "valuation_end_date":days[-1],
        "terminal_policy":"next_session_execution_only" if observation_end else "legacy_final_valuation_only"}
    session_id = "v04-backtest-session-" + digest(account_id)
    implementation = build_identity()
    session = {"account_id": account_id, "dataset_id": dataset.identity, "strategy_version": spec["version"],
               "study": study, "initial_cash": str(money(initial_cash)), "macro_by_date": macro_by_date,
               "implementation": {key: implementation[key] for key in ("source_sha256", "python", "sqlite", "architecture")}}
    if corporate_policy is not None:
        session["corporate_policy"] = corporate_policy
    store.add_document("v04_backtest_session", session, session_id)
    execution.create_account(store, account_id=account_id, initial_cash=initial_cash, execution_config=execution_configuration(spec),
        strategy_family_id=spec["family_id"], evidence=EVIDENCE[dataset.evidence], mode="historical_replay", corporate_policy=corporate_policy)
    from .v04_objects import DailyRecords, write_object, read_object, prepared_summary, resolve_summary
    if stream_details not in (None, True, False):
        raise ResearchBlocked("v04_detail_mode", "研究明细保存方式无效。")
    large = len(dataset.data["bars"]) > 10000 if stream_details is None else stream_details
    records = DailyRecords(store) if large else []
    curves, state, fills, execution_results = [], {}, [], []
    observed_signal_dates, last_signal_date = 0, None
    start = time.monotonic()
    for index, day in enumerate(days):
        if cancelled and cancelled():
            raise ResearchBlocked("cancelled", "研究已取消，部分历史账本保留为未完成，不发布完整结果。")
        step_id = "v04-step-" + digest([account_id, day])
        try:
            step = document(store, step_id, "v04_backtest_step")
        except KeyError:
            step = None
        if step is not None:
            if step["valuation"] is not None:
                curves.append(step["valuation"])
            if step.get("execution"):
                fills.extend(step["execution"]["fills"])
                execution_results.append(_execution_report_input(step["execution"]))
            if step.get("record"):
                if large:
                    record = records.restore(step["record"], step.get("record_ref"))
                else:
                    record = resolve_summary(store.root, step["record"], step.get("record_ref"))
                    records.append(record)
                state = record.get("evaluation", {}).get("state", state)
                if record.get("evaluation") is not None:
                    observed_signal_dates += 1
                    last_signal_date = day
            if step.get("status") == "blocked_execution_unknown":
                break
            continue
        account = execution.get_account(store, account_id)
        executed = None
        if index or account["pending_sells"]:
            executed = execute_day(store, dataset, account_id, day, event_id="backtest-open:" + day)
            fills.extend(executed["fills"])
            execution_results.append(_execution_report_input(executed))
            if executed["status"] == "partial_unknown":
                record = {"date": day, "execution": executed, "status": "blocked_execution_unknown"}
                ref = records.append(record)
                store.add_document("v04_backtest_step", {"session_id": session_id, "date": day, "execution": executed,
                    "valuation": None, "record": prepared_summary(record) if large else record,
                    **({"record_ref": ref} if large else {}), "status": "blocked_execution_unknown"}, step_id)
                break
        from .v04_corporate import process
        process(store, dataset, account_id, day, phase="after_close")
        account = execution.get_account(store, account_id)
        context = dataset.context(day, securities=sorted({l["security_id"] for l in account["lots"]}), account=account)
        mark = valuation(account, context)
        curves.append(mark)
        if day == days[-1]:
            store.add_document("v04_backtest_step", {"session_id": session_id, "date": day, "execution": executed,
                "valuation": mark, "record": None, "status": "completed"}, step_id)
            break  # registered final observation: never generate a new signal here
        preparation_id = step_id + "-prepared"
        try:
            saved_preparation = document(store, preparation_id, "v04_preparation")
            prepared = resolve_summary(store.root, saved_preparation["prepared"], saved_preparation.get("prepared_ref"))
        except KeyError:
            prepared = prepare_day(store, dataset, spec, account_id, day, macro=(macro_by_date or {}).get(day), state=state)
            prepared_ref = write_object(store, prepared) if large else None
            store.add_document("v04_preparation", {"session_id": session_id, "account_id": account_id, "date": day,
                "prepared": prepared_summary(prepared) if large else prepared,
                **({"prepared_ref": prepared_ref} if large else {})}, preparation_id)
        publication = _publish_checked(store, prepared["draft"], "backtest-plan:" + day)
        state = prepared["evaluation"]["state"]
        record = {"date": day, **prepared, "publication": publication}
        observed_signal_dates += 1
        last_signal_date = day
        record_ref = records.append(record)
        store.add_document("v04_backtest_step", {"session_id": session_id, "date": day, "execution": executed,
            "valuation": mark, "record": prepared_summary(record) if large else record,
            **({"record_ref": record_ref} if large else {}), "status": "completed"}, step_id)
        if progress:
            progress((index+1)/len(days))
    account = execution.get_account(store, account_id)
    replay = execution.replay_account(store, account_id)
    if large:
        from .v04_postprocess import backtest_summary_streaming
        summary = backtest_summary_streaming(store, dataset, days, records, session_id, cancelled=cancelled)
        coverage, incomplete, constraints, constraint_count = (summary[key] for key in ("coverage", "incomplete", "constraints", "constraint_count"))
    else:
        coverage = dataset.coverage(days, fields=("open", "high", "low", "close", "suspended", "st", "delisting"))
        incomplete, constraints, constraint_count = False, [], 0
        for record in records:
            incomplete |= record.get("status") == "blocked_execution_unknown" or record.get("evaluation", {}).get("status") == "partial"
            for row in record.get("draft", {}).get("excluded", []):
                incomplete |= row.get("status") == "unknown"
                constraint_count += 1
                constraints.append(row)
    known_equity = [decimal(r["equity"]) for r in curves if r["equity"] is not None]
    valid_curve = len(known_equity) == len(days)
    timeline.update(observed_signal_dates=observed_signal_dates, last_signal_date=last_signal_date,
        last_valuation_date=curves[-1]["date"] if curves else None, valuation_complete=valid_curve,
        last_execution_attempt_date=execution_results[-1]["execute_date"] if execution_results else None)
    peak = decimal(initial_cash); max_drawdown = Decimal(0)
    for value in known_equity:
        peak = max(peak, value)
        if peak:
            max_drawdown = max(max_drawdown, 1-value/peak)
    fees = sum((sum((decimal(v) for v in f["fees"].values()), Decimal(0)) for f in fills), Decimal(0))
    from .v04_reports import metrics as report_metrics, execution_delay_report
    calculated_metrics = report_metrics(curves, fills, initial_cash, {"initial_cash": str(money(initial_cash)), "ending_equity": str(known_equity[-1]) if valid_curve else None,
                    "net_return": str(known_equity[-1]/decimal(initial_cash)-1) if valid_curve and decimal(initial_cash)>0 else None,
                    "max_drawdown": str(max_drawdown) if valid_curve else None, "total_fees": str(fees), "fill_count": len(fills),
                    "cost_model": execution_configuration(spec), "terminal_liquidation": False},
                    benchmarks=dataset.data.get("benchmarks"),
                    benchmark_base_date=dataset.calendar[dataset.calendar.index(days[0])-1] if dataset.calendar.index(days[0]) else None)
    pending = {order["order_id"]: order for plan in account.get("active_plans", {}).values()
               for order in plan["orders"] if order["status"] in {"pending", "unknown"}}
    pending.update(account.get("pending_sells", {}))
    observed_dates = [row["date"] for row in curves] + [row["execute_date"] for row in execution_results]
    calculated_metrics["execution_delays"] = execution_delay_report(
        (record["publication"] for record in records if record.get("publication")), fills, dataset.calendar,
        execution_results=execution_results, pending_orders=list(pending.values()),
        as_of=max(observed_dates) if observed_dates else None)
    from .v04_research import strategy_factor_diagnostics
    factor_reports = strategy_factor_diagnostics(dataset, records, study, detail_store=store if large else None, cancelled=cancelled, checkpoint_id=session_id) if spec["factor_layers"] else []
    split_metrics = []
    if study.get("split"):
        for name, first, last in (("training",days[0],study["split"]["train_end"]),("validation",study["split"]["validation_start"],days[-1])):
            segment = [r for r in curves if first <= r["date"] <= last]
            if not segment:
                split_metrics.append({"segment":name,"status":"no_dates"}); continue
            index = curves.index(segment[0])
            beginning = curves[index-1]["equity"] if index else str(money(initial_cash))
            complete = beginning is not None and all(r["equity"] is not None for r in segment)
            split_metrics.append({"segment":name,"status":"calculated" if complete else "missing_valuation",
                "start_date":segment[0]["date"],"end_date":segment[-1]["date"],"beginning_equity":beginning,
                "ending_equity":segment[-1]["equity"],"net_return":str(decimal(segment[-1]["equity"])/decimal(beginning)-1) if complete and decimal(beginning)>0 else None,
                "continuous_account":True,"parameters_refit":False,"claim":"固定规则的连续账户分段；不代表未见样本验证"})
    from .v04_research import scope_membership_proven
    scope_proven = scope_membership_proven(dataset, study, days)
    complete = not incomplete and coverage["complete"] and valid_curve and scope_proven
    return {"schema_version": "v04-backtest-1", "status": "completed" if complete else "partial",
        "full_declared_scope_complete":bool(complete), "scope_evidence_missing":not scope_proven,
        "timeline":timeline,
        "time_validation":split_metrics,
        "registration": registration, "strategy_version": spec["version"], "dataset_id": dataset.identity, "evidence_kind": dataset.evidence,
        "account_id": account_id, "account": account, "economic_account": _economic_account(account), "account_replay": replay,
        "daily": records.summaries() if large else records, "equity_curve": curves, "fills": fills, "coverage": coverage, "execution_constraints": constraints,
        **({"daily_details_external": True, "table_details": summary["table_details"], "execution_constraints_are_preview": True,
            "execution_constraint_count": constraint_count} if large else {}),
        "strategy_factor_diagnostics":factor_reports, "security_ids": sorted(dataset.securities),
        "metrics": calculated_metrics,
        "performance": {"elapsed_seconds": time.monotonic()-start, "dates": len(days), "securities": len(dataset.securities), "input_rows": len(dataset.data["bars"]), "platform": platform.platform()},
        "automatic_adoption": False, "interpretation": "固定股数严格B模拟账户；区间末持仓按原价估值，不假定全部可卖出。"}


def compare(store, dataset, specs, study, *, prefix, initial_cash, cancelled=None, corporate_policy=None):
    from .v04_objects import iter_daily_records as _complete_daily
    if not 2 <= len(specs) <= 10:
        raise ResearchBlocked("v04_compare_count", "比较须为基线加1至9个明确变体。")
    results = [backtest(store, dataset, spec, study, account_id=f"{prefix}-{i}", initial_cash=initial_cash, cancelled=cancelled, corporate_policy=corporate_policy) for i,spec in enumerate(specs)]
    base = specs[0]
    attribution = []
    for spec, run in zip(specs[1:], results[1:]):
        changed_keys = sorted(key for key in set(base) | set(spec) if key != "version" and base.get(key) != spec.get(key))
        cosmetic = {"name", "purpose", "description"}
        changes = [key for key in changed_keys if key not in cosmetic]
        def discrete_path(value):
            return [(f["date"],f["security_id"],f["side"],f["quantity"]) for f in value["fills"]]
        path_changed = discrete_path(results[0]) != discrete_path(run)
        attribution.append({"strategy_version": spec["version"], "changed_dimensions": changes, "factor_only_comparison": changes == ["factor_layers"],
            "all_definition_changes": changed_keys, "metadata_changes": [key for key in changed_keys if key in cosmetic],
            "net_return_difference": None if run["metrics"]["net_return"] is None or results[0]["metrics"]["net_return"] is None else str(decimal(run["metrics"]["net_return"])-decimal(results[0]["metrics"]["net_return"])),
            "trade_changes": {"baseline_fill_count": len(results[0]["fills"]), "variant_fill_count": len(run["fills"]),"dates_securities_sides_or_quantities_changed":path_changed},
            "metric_differences": {key: (None if run["metrics"].get(key) is None or results[0]["metrics"].get(key) is None else float(decimal(run["metrics"][key])-decimal(results[0]["metrics"][key])))
                                   for key in ("max_drawdown", "total_fees", "turnover", "average_holding_sessions", "realized_win_rate")},
            "exit_reason_counts": dict(Counter(p["reason"] for d in _complete_daily(store, run) for p in d.get("evaluation", {}).get("exits", []))),
            "execution_delay_comparison": {"baseline": results[0]["metrics"]["execution_delays"]["by_side"],
                "variant": run["metrics"]["execution_delays"]["by_side"],
                "baseline_failed_attempt_reasons": results[0]["metrics"]["execution_delays"]["observed_failed_attempt_reason_counts"],
                "variant_failed_attempt_reasons": run["metrics"]["execution_delays"]["observed_failed_attempt_reason_counts"],
                "interpretation": "等待交易日和实际未成交原因的描述比较；不推定等待造成的反事实收益。"},
            "interpretation": ("费用或滑点变化按引擎重新运行，包含固定股数、现金约束和成交路径；并非固定成交序列的单独费用扣减。" if "execution" in changes else "路径差异同时受所有列明变化影响；不自动归因给因子。")})
    return {"schema_version": "v04-compare-1", "status": "completed" if all(r["status"] == "completed" for r in results) else "partial",
            "results": results, "attribution": attribution, "selection_process": study["selection_process"], "automatic_adoption": False}


def demo_dataset():
    calendar, current = [], date(2026, 1, 5)
    while len(calendar) < 90:
        if current.weekday() < 5:
            calendar.append(current.isoformat())
        current += timedelta(days=1)
    rule = {"identity": "synthetic-explicit-mainboard", "buy_min": 100, "buy_step": 100, "sell_step": 100,
            "stamp_tax_sell": "0.0005", "transfer_fee": "0.00001", "t_plus": 1, "price_tick": "0.01", "sell_odd_lot": True}
    securities = [{"security_id": f"DEMO_{i:02}", "market": "SSE" if i%2 else "SZSE", "board": "main",
                   "list_date": "2020-01-01", "membership_status": "known"} for i in range(1, 9)]
    bars = []
    for index, day in enumerate(calendar):
        for number, meta in enumerate(securities):
            close = Decimal(10+number) + Decimal(index) * Decimal("0.03") * (number+1) + Decimal((index % 7)-3)*Decimal("0.01")
            row = {"security_id": meta["security_id"], "date": day, "open": str(close-Decimal("0.01")), "high": str(close+Decimal("0.15")),
                   "low": str(close-Decimal("0.15")), "close": str(close), "volume": "1000000", "adj_factor": "1",
                   "circ_mv": str(60+number), "circ_mv_unit": "yi_yuan", "suspended": False, "st": False, "delisting": False,
                   "rule": rule, "limit_up": str((close*Decimal("1.10")).quantize(Decimal("0.01"))),
                   "limit_down": str((close*Decimal("0.90")).quantize(Decimal("0.01")))}
            if index+1 < len(calendar):
                row["next_session"] = {"execute_date": calendar[index+1], "rule": rule, "reference_price": str(close),
                    "upper_price": str((close*Decimal("1.10")).quantize(Decimal("0.01"))), "lower_price": str((close*Decimal("0.90")).quantize(Decimal("0.01"))),
                    "corporate_action_policy": "synthetic_no_events"}
            bars.append(row)
    return {"name": "合成夹具 · 8只股票90日", "evidence_kind": "synthetic", "calendar": calendar, "securities": securities, "bars": bars,
            "source_manifest": [{"kind": "synthetic", "purpose": "验证业务流程，不构成市场效果证据"}]}


def templates():
    sample = demo_dataset()
    python_strategy = test_strategy("momentum")
    python_strategy.update(name="手动Python · 20日动量", family_id="python-momentum-test", kind="python", source='''def evaluate(context, parameters, state):
    if context["phase"] == "position_management":
        return {"exits": [], "state": state}
    from decimal import Decimal
    candidates = []
    for sid in context["securities"]:
        rows = context["history"].get(sid) or []
        if len(rows) < 21 or context["membership"][sid]["status"] != "included":
            continue
        if rows[-1].get("close") is None or rows[-21].get("close") is None:
            continue
        score = Decimal(rows[-1]["close"]) / Decimal(rows[-21]["close"]) - 1
        if score > 0:
            candidates.append({"security_id": sid, "target_weight": "0.2", "score": str(score), "reason": "20日动量为正"})
    return {"candidates": candidates, "state": state}
''')
    python_factor = {"name": "手动Python · 收盘价", "kind": "python", "window": 1, "price_basis": "raw", "source": '''def evaluate(context, parameters, state):
    values = {}
    for sid in context["securities"]:
        row = context["current"].get(sid)
        if row and row.get("close") is not None:
            values[sid] = {"status": "known", "value": row["close"]}
        else:
            values[sid] = {"status": "missing", "reason": "当日收盘价未知"}
    return {"factors": values, "state": state}
'''}
    study = {"question": "指定规则在登记区间的行为和结果如何", "hypothesis": "变体相对基线可能改善，也可能无效或恶化",
             "control": "相同范围与费用的基础策略", "seen_history": "该合成区间已用于工程验证，不称未见样本",
             "selection_process": "预先指定单一版本，不搜索最佳参数", "conclusion_policy": "保留失败、无改善和证据不足，不自动启用",
             "start_date": sample["calendar"][21], "end_date": sample["calendar"][-2], "scope": "declared_subset", "groups": 4,
             "label": {"definition": "next_open_raw_close", "horizon": 1, "as_of": sample["calendar"][-1]}}
    return {"momentum": test_strategy("momentum"), "bbi": test_strategy("bbi_pullback"), "python_strategy": python_strategy,
            "python_factor": python_factor, "demo_dataset": sample, "study_template": study,
            "factor": {"name": "20日动量", "kind": "momentum", "window": 20, "price_basis": "raw"},
            "macro_template": {"observations": [], "study": {k:v for k,v in study.items() if k not in {"label", "start_date", "end_date", "scope", "groups"}} | {
                "as_of": utcnow(), "supporting_evidence": ["填写与原始资料对应的支持证据"], "opposing_evidence": ["填写反证或替代解释"],
                "limitations": ["填写观察期、口径及样本限制"], "conclusion": "证据待补", "not_applicable": ["描述研究无交易标签、无交易成本和收益绩效"]}}}


def create_strategy_account(store, strategy_id, account_id, initial_cash, mode="historical_replay", *, micro_mode="independent", macro_rule_id=None, corporate_policy=None):
    record = document(store, strategy_id, "v04_strategy")
    spec = record["definition"]
    if micro_mode not in {"independent", "linked"}:
        raise ResearchBlocked("v04_micro_mode", "账户须明确独立微观或宏观联动模式。")
    if micro_mode == "linked":
        document(store, macro_rule_id, "v04_macro_rule")
    elif macro_rule_id is not None:
        raise ResearchBlocked("v04_micro_mode", "独立微观账户不能同时绑定宏观规则。")
    if mode == "live":
        _require_validation(store, strategy_id)
        checked = [r for r in store.iter_documents("v04_run") if r.get("strategy_id") == strategy_id and r.get("result", {}).get("status") == "completed" and r.get("type") == "backtest"]
        if not checked:
            raise ResearchBlocked("v04_activation_validation", "启用正式账户前须完成该版本的样例验证与回测；保存代码不等于启用。")
    account = execution.create_account(store, account_id=account_id, initial_cash=initial_cash, execution_config=execution_configuration(spec),
        strategy_family_id=spec["family_id"], mode=mode, evidence="recorded" if mode == "live" else "synthetic", corporate_policy=corporate_policy)
    store.add_document("v04_account_binding", {"account_id": account_id, "strategy_id": strategy_id, "mode": mode,
        "micro_mode":micro_mode,"macro_rule_id":macro_rule_id,"initial_cash": str(money(initial_cash)),
        **({"corporate_policy": corporate_policy} if corporate_policy is not None else {})}, "v04-binding-" + digest(account_id))
    return account


def _require_validation(store, strategy_id):
    samples = [r for r in store.iter_documents("v04_sample_validation") if r.get("strategy_id") == strategy_id
               and r.get("result", {}).get("status") not in {"partial", "blocked", "failed"}]
    runs = [r for r in store.iter_documents("v04_run") if r.get("strategy_id") == strategy_id
            and r.get("type") == "backtest" and r.get("result", {}).get("status") == "completed"]
    if not samples or not runs:
        raise ResearchBlocked("v04_activation_validation", "该版本须先完成样例校验和回测，才能启用正式新增计划。")


def _bound_strategy(store, account_id):
    binding = document(store, "v04-binding-" + digest(account_id), "v04_account_binding")
    return binding["strategy_id"]


def active_version(store, account_id, day):
    strategy_id = _bound_strategy(store, account_id)
    events = sorted((r for r in store.iter_documents("v04_activation") if r["account_id"] == account_id and r["effective_date"] <= day),
                    key=lambda r:(r["effective_date"], r["registered_at"], r["id"]))
    reconciliations = [r for r in store.iter_documents("v04_account_event") if r["account_id"]==account_id
        and r["event_type"]=="ledger_reconciled" and r["details"]["effective_date"]<=day]
    reconciliation = max(reconciliations,key=lambda r:r["sequence"]) if reconciliations else None
    if reconciliation:
        events = [r for r in events if r["effective_date"]<reconciliation["details"]["effective_date"]
                  or timestamp(r["registered_at"])>timestamp(reconciliation["recorded_at"])]
    paused = False
    for item in events:
        strategy_id, paused = item["strategy_id"], item["action"] == "pause"
    if reconciliation and not any(timestamp(r["registered_at"])>timestamp(reconciliation["recorded_at"]) for r in events):
        paused=True
    return {"strategy_id": strategy_id, "paused": paused, "event_id": events[-1]["id"] if events else None}


def reconcile_account(store, account_id, value):
    day=iso_date(value.get("effective_date"))
    business_id="v04-reconcile:"+digest(value)
    with store.freeze():
        with store.connect() as db:
            previous=execution._operation(db,account_id,business_id,"reconcile_account",value)
        if previous:
            return previous["result"]
        if not active_version(store,account_id,day)["paused"]:
            raise ResearchBlocked("v04_reconciliation_pause", "须先明确暂停账户，并完成或取消有效挂单，才能更正已发生的错账。")
        return execution.reconcile_account(store,account_id,business_event_id=business_id,**value)


def activate_version(store, account_id, value):
    from datetime import datetime
    from .v04_inputs import ZONE
    action, day = value.get("action"), iso_date(value.get("effective_date"))
    if action not in {"activate", "pause", "rollback"} or not isinstance(value.get("reason"), str) or not value["reason"].strip():
        raise ResearchBlocked("v04_activation", "版本操作须明确启用、暂停或回滚、生效日和原因。")
    identity = "v04-activation-"+digest({"account_id": account_id, **value})
    with store.freeze():
        try:
            return document(store, identity, "v04_activation")
        except KeyError:
            pass
        account = execution.get_account(store, account_id)
        if action != "pause" and account.get("last_reconciliation_date") and day <= account["last_reconciliation_date"]:
            raise ResearchBlocked("v04_reconciliation_reactivate", "账本更正后保持暂停；明确恢复的日期须晚于更正业务日。")
        if account["mode"] == "live" and day < datetime.now(ZONE).date().isoformat():
            raise ResearchBlocked("v04_activation_past", "正式账户生效事件不能倒填到过去。")
        if account.get("last_execute_date") and day < account["last_execute_date"]:
            raise ResearchBlocked("v04_activation_past", "该账户已经处理更晚日期，历史生效记录不能覆盖。")
        if any(r["account_id"] == account_id and r["date"] >= day for r in store.iter_documents("v04_daily")):
            raise ResearchBlocked("v04_activation_existing_plan", "生效范围已有计划，须另选后续信号日；确定错误请走纠错流程。")
        current = active_version(store, account_id, day)
        strategy_id = current["strategy_id"] if action == "pause" else value.get("strategy_id")
        spec = document(store, strategy_id, "v04_strategy")["definition"]
        if spec["family_id"] != account["strategy_family_id"]:
            raise ResearchBlocked("v04_activation_family", "不同独立策略家族须建立独立账户。")
        if account["mode"] == "live" and action != "pause":
            _require_validation(store, strategy_id)
            if not any(r.get("strategy_id") == strategy_id and r.get("type") == "backtest" and r.get("status") == "completed" for r in store.iter_documents("v04_run")):
                raise ResearchBlocked("v04_activation_validation", "该版本尚无完成的回测记录，不能直接启用正式新信号。")
        return store.add_document("v04_activation", {"account_id": account_id, "action": action, "strategy_id": strategy_id,
            "effective_date": day, "reason": value["reason"], "registered_at": utcnow(), "previous_strategy_id": current["strategy_id"],
            "existing_lots_rebound": False}, identity)


def daily(store, payload):
    account_id, dataset_id, day = payload["account_id"], payload["dataset_id"], iso_date(payload["date"])
    selection = active_version(store, account_id, day)
    strategy_id = payload.get("strategy_id") or selection["strategy_id"]
    if strategy_id != selection["strategy_id"]:
        raise ResearchBlocked("v04_strategy_not_active", "版本尚未在该账户明确生效，不能靠单次请求切换。")
    spec = document(store, strategy_id, "v04_strategy")["definition"]
    dataset = load_dataset(store, dataset_id)
    binding = document(store, "v04-binding-" + digest(account_id), "v04_account_binding")
    if binding.get("micro_mode", "independent") == "linked":
        from .v04_macro_gate import decide
        macro = decide(store, binding["macro_rule_id"], payload.get("macro_source_id"), day, mode=binding["mode"])
        macro_review = pending_review(store,binding["macro_rule_id"])+pending_review(store,payload.get("macro_source_id"))+pending_review(store,macro["id"])
        if macro_review:
            macro = {**macro,"status":"unknown","reason":"宏观放行依据已有确定错误，停止新机会扫描与买入","correction_ids":sorted(set(macro_review))}
    else:
        # Exploratory callers retain explicit hypothetical gate experiments.
        # A live account's mode is fixed by its saved binding, not this request.
        macro = deepcopy(payload.get("macro") or {"mode":"independent"}) if binding["mode"] == "historical_replay" else {"mode":"independent"}
    if selection["paused"]:
        macro = {"mode": "linked", "status": "deny", "date": day, "rule_version": selection["event_id"], "reason": "账户已暂停新增，继续绑定批次的必要持仓管理"}
    review = pending_review(store,strategy_id)+pending_review(store,dataset_id)
    if review:
        macro={"mode":"linked","status":"unknown","date":day,"rule_version":None,
            "reason":"输入或规则已有确定错误记录，停止新增；必要持仓管理按可用独立依据继续", "correction_ids":sorted(set(review))}
    previous = [r for r in store.iter_documents("v04_daily") if r["account_id"] == account_id and r["date"] < day]
    state = max(previous, key=lambda r:r["date"])["evaluation"]["state"] if previous else {}
    correction_state = sorted(r["id"] for r in store.iter_documents("v04_correction"))
    identity = "v04-daily-" + digest({"account": account_id, "date": day, "strategy": strategy_id, "dataset": dataset_id, "macro": macro,"correction_state":correction_state})
    try:
        return document(store, identity, "v04_daily")
    except KeyError:
        pass
    account = execution.get_account(store, account_id)
    from .v04_corporate import process
    dataset = _reviewed_dataset(store,dataset)
    process(store, dataset, account_id, day, phase="after_close")
    account = execution.get_account(store, account_id)
    config = execution._config(execution_configuration(spec))
    if account["execution_config"] != config:
        execution.configure_account(store, account_id, config, business_event_id="v04-config:"+digest([selection["event_id"], day]), effective_date=day)
    preparation_id = identity + "-prepared"
    try:
        saved = document(store, preparation_id, "v04_preparation")
        prepared, computed = saved["prepared"], saved["computed_at"]
    except KeyError:
        prepared = prepare_day(store, dataset, spec, account_id, day, macro=macro, state=state)
        computed = utcnow()
        store.add_document("v04_preparation", {"account_id": account_id, "date": day, "prepared": prepared, "computed_at": computed}, preparation_id)
    from datetime import datetime, time as clock_time
    from .v04_inputs import ZONE
    deadline = datetime.combine(date.fromisoformat(day), clock_time(23), ZONE)
    late = account["mode"] == "live" and (payload.get("late_computation_only") is True or datetime.now(ZONE) > deadline)
    publication = None if late else _publish_checked(store, prepared["draft"], identity)
    return store.add_document("v04_daily", {"account_id": account_id, "date": day, "strategy_id": strategy_id, "dataset_id": dataset_id,
        **prepared, "computed_at": computed, "publication": publication, "macro_decision_id":macro.get("id"), "notification_delivered_at": None,
        "status": "late_computed_not_published" if late else publication["status"]}, identity)


def research_attempts(store, *, current_task_id=None):
    """Full ledger snapshot; technical retries are not new search experiments."""
    with store.connect() as db:
        records = [dict(row) for row in db.execute("SELECT id,payload,status,created_at FROM tasks WHERE kind='v04_research' ORDER BY created_at,id")]
    by_id = {row["id"]: {**row, "payload": json.loads(row["payload"])} for row in records}
    technical_keys = {"technical_retry_of", "root_task_id"}
    def signature(payload):
        return digest({key: value for key, value in payload.items() if key not in technical_keys})
    signatures = {identity: signature(row["payload"]) for identity, row in by_id.items()}
    groups, invalid = {}, []
    for identity, row in by_id.items():
        cursor, visited = row, set()
        while cursor["payload"].get("technical_retry_of"):
            parent_id = cursor["payload"]["technical_retry_of"]
            parent = by_id.get(parent_id)
            if parent is None or parent_id in visited or signatures[parent_id] != signatures[identity]:
                invalid.append(identity); cursor = row; break
            visited.add(cursor["id"]); cursor = parent
        claimed = row["payload"].get("root_task_id")
        if claimed is not None and claimed != cursor["id"]:
            invalid.append(identity); cursor = row
        group = groups.setdefault(cursor["id"], {"root_task_id": cursor["id"], "payload": cursor["payload"], "tasks": []})
        group["tasks"].append({"task_id": identity, "status": row["status"], "created_at": row["created_at"]})
    entries = []
    for group in groups.values():
        payload, study = group["payload"], group["payload"].get("study", {})
        variants = [value for value in [payload.get("strategy_id"), *payload.get("variant_strategy_ids", [])] if value]
        configuration = {key: payload.get(key) for key in ("type", "dataset_id", "strategy_id", "variant_strategy_ids", "factor", "study", "initial_cash", "macro_by_date", "corporate_policy")}
        entries.append({"root_task_id": group["root_task_id"], "technical_runs": group["tasks"],
            "technical_retry_count": len(group["tasks"]) - 1, "type": payload.get("type"),
            "purpose": "offline_reproduction" if payload.get("replay_of") else "research_search",
            "replay_of": payload.get("replay_of"), "question": study.get("question"),
            "dataset_id": payload.get("dataset_id"), "start_date": study.get("start_date"), "end_date": study.get("end_date"),
            "scope": study.get("scope"), "label": study.get("label"), "strategy_versions": variants,
            "factor_definition_sha256": digest(payload["factor"]) if payload.get("factor") else None,
            "configuration_sha256": digest(configuration), "compared_strategy_count": len(variants)})
    search = [entry for entry in entries if entry["purpose"] == "research_search"]
    current = by_id.get(current_task_id, {}).get("payload", {})
    question = current.get("study", {}).get("question")
    related = [entry for entry in search if question is not None and entry["question"] == question]
    return {"recorded_at": utcnow(), "scope": "all_saved_v04_research_tasks_in_this_workspace",
        "snapshot_before_current_result_commit": True, "current_task_id": current_task_id,
        "technical_task_count": len(records), "logical_run_count": len(entries), "search_attempt_count": len(search),
        "technical_retry_count": sum(entry["technical_retry_count"] for entry in entries),
        "offline_reproduction_count": len(entries) - len(search),
        "unique_request_configuration_count": len({entry["configuration_sha256"] for entry in search}),
        "same_question_attempt_count": len(related), "same_question_root_task_ids": [entry["root_task_id"] for entry in related],
        "invalid_retry_links": sorted(set(invalid)), "attempts": entries,
        "interpretation": "失败、取消及运行中研究均保留；只合并请求完全相同且父链可核验的技术重试。离线复算另列。工作区外及未保存的人工尝试不可知，不据此声称已消除多重比较偏差。"}


def research_task(store, task):
    payload = task["payload"]
    kind = payload["type"]
    cancelled = lambda: bool(store.task(task["id"])["cancel_requested"])
    root_task = payload.get("root_task_id", task["id"])
    if kind == "macro":
        output = macro_study(payload["observations"], payload["study"])
    else:
        data = _reviewed_dataset(store,load_dataset(store, payload["dataset_id"]))
        if kind == "factor":
            large = len(data.data["bars"]) > 10000 or hasattr(data, "iter_bars")
            output = factor_study(data, payload["factor"], payload["study"], cancelled=cancelled,
                detail_store=store if large else None, checkpoint_id=root_task,
                progress=lambda p: store.update_task(task["id"], progress=p, message="逐日计算完整横截面并保存检查点"))
        else:
            spec = document(store, payload["strategy_id"], "v04_strategy")["definition"]
            if kind == "backtest":
                output = backtest(store, data, spec, payload["study"], account_id="v04-research-"+root_task,
                    initial_cash=payload.get("initial_cash", "1000000"), macro_by_date=payload.get("macro_by_date"), cancelled=cancelled,
                    corporate_policy=payload.get("corporate_policy"),
                    progress=lambda p:store.update_task(task["id"], progress=p, message="按历史业务日复算严格B账户"))
            elif kind == "compare":
                specs = [spec] + [document(store, value, "v04_strategy")["definition"] for value in payload.get("variant_strategy_ids", [])]
                output = compare(store, data, specs, payload["study"], prefix="v04-compare-"+root_task, initial_cash=payload.get("initial_cash", "1000000"), cancelled=cancelled, corporate_policy=payload.get("corporate_policy"))
            else:
                raise ResearchBlocked("v04_research_type", "研究类型不受支持。")
    output["research_attempts"] = research_attempts(store, current_task_id=task["id"])
    identity = "v04-run-" + task["id"]
    replay_comparison = None
    if payload.get("replay_of"):
        original = document(store,payload["replay_of"],"v04_run")
        from .v04_replay import new_python_execution_evidence, compare_python_runs, finish_python_execution_evidence
        python_execution_evidence = new_python_execution_evidence()
        def comparable(value):
            if isinstance(value,dict):
                return {k:comparable(v) for k,v in value.items() if k not in {"order_id","lot_id","plan_id","entry_order_id","event_id","account_id","account_revision","last_event_id","revision","source_documents","runtime_seconds"}}
            if isinstance(value,list):
                return [comparable(v) for v in value]
            return value
        keys = ("rows","fills","equity_curve","metrics","diagnostics","observations","as_of_observations","conclusion","supporting_evidence","opposing_evidence","limitations")
        sections = {key:comparable(original["result"].get(key))==comparable(output.get(key)) for key in keys if key in original["result"] or key in output}
        if kind == "factor":
            from itertools import zip_longest
            from .v04_result_rows import iter_table, validate_result_manifest
            for result in (original["result"], output):
                validate_result_manifest(store, result)
            missing = object()
            for table in ("rows", "conditional_rows", "coverage", "group_members", "split_training", "split_purged_overlap", "split_validation"):
                sections[table] = all(before is not missing and after is not missing and comparable(before) == comparable(after)
                    for before, after in zip_longest(iter_table(store, original["result"], table),
                        iter_table(store, output, table), fillvalue=missing))
            python_equal = compare_python_runs(original["result"].get("python_runs", []), output.get("python_runs", []),
                python_execution_evidence, location={"variant_index": None, "path": "result.python_runs"},
                expected_original=[("factor", original["result"].get("factor", {}).get("version"), day)
                    for day in data.calendar if original["request"]["study"]["start_date"] <= day <= original["request"]["study"]["end_date"]]
                    if original["request"].get("factor", {}).get("kind") == "python" else [],
                expected_replayed=[("factor", output.get("factor", {}).get("version"), day)
                    for day in data.calendar if payload["study"]["start_date"] <= day <= payload["study"]["end_date"]]
                    if payload.get("factor", {}).get("kind") == "python" else [])
            if python_execution_evidence["available"] or python_execution_evidence["validation_errors"]:
                sections["python_execution_contract"] = python_equal
        if kind == "compare":
            from itertools import zip_longest
            from .v04_replay import compare_full_backtest
            before,after=original["result"].get("results",[]),output.get("results",[])
            sections["variant_count"]=len(before)==len(after)
            for index,(old,new) in enumerate(zip_longest(before,after,fillvalue=None)):
                if old is None or new is None:
                    python_execution_evidence["invocation_counts_complete"] = False
                    python_execution_evidence["validation_errors"].append({"variant_index": index, "error": "unpaired strategy variant"})
                old, new = old or {}, new or {}
                for key, equal in compare_full_backtest(store, old, new,
                        execution_evidence=python_execution_evidence, variant_index=index).items():
                    sections[f"variant_{index}.{key}"] = equal
            sections["attribution"]=comparable(original["result"].get("attribution"))==comparable(output.get("attribution"))
        elif kind == "backtest":
            from .v04_replay import compare_full_backtest
            sections.update(compare_full_backtest(store, original["result"], output,
                execution_evidence=python_execution_evidence))
        replay_comparison = {"original_run_id":original["id"],"same_source_code":original["provenance"].get("source_sha256")==build_identity().get("source_sha256"),
            "same_environment":all(original["provenance"].get(k)==build_identity().get(k) for k in ("python","sqlite","architecture")),
            "sections_equal":sections,
            "python_execution_evidence": finish_python_execution_evidence(python_execution_evidence, all(sections.values())),
            "comparison_scope": "完整逐日业务决定、成交、估值、费用和全部因子样本；Python稳定执行合同严格比较，原始输入/输出/传输摘要及本次运行观察另列，业务相等不代表原始字节相等",
            "network_used":False,"interpretation":"原输入完整保留，本次用当前代码与环境复算；差异不覆盖原结果。"}
    record = {"type": kind, "task_id": task["id"], "strategy_id": payload.get("strategy_id"), "dataset_id": payload.get("dataset_id"),
              "request": payload, "result": output, "status": output["status"], "provenance": build_identity(),
              "technical_retry_of": payload.get("technical_retry_of"), "replay_of":payload.get("replay_of"),"replay_comparison":replay_comparison,"automatic_adoption": False}
    store.publish_result(task["id"], {"id": identity, "status": output["status"]}, kind="v04_run", payload=record,
                         document_id=identity, message="研究完成；覆盖与限制已保存" if output["status"] == "completed" else "研究有未完成项；具体范围和结果已保存")
    return record


def chart_data(store, run_id, security_id, basis="raw", *, strategy_version=None, through=None):
    if basis not in {"raw", "forward", "backward"}:
        raise ResearchBlocked("v04_chart_basis", "图表只支持原价、前复权和后复权。")
    run = store.get_document(run_id)
    if run["kind"] not in {"v04_run", "v04_daily"}:
        raise ResearchBlocked("v04_reference_kind", "图表必须引用已保存研究或每日记录。")
    if not run.get("dataset_id"):
        raise ResearchBlocked("v04_chart_dataset", "该研究没有证券行情输入。")
    dataset = load_dataset(store, run["dataset_id"])
    daily_view = None
    if run["kind"] == "v04_daily":
        from .v04_daily_view import read_daily
        daily_view = read_daily(store, run_id)
        result = {"strategy_version": run.get("evaluation", {}).get("strategy_version"),
                  "daily": [{"date": run["date"], "evaluation": run.get("evaluation", {})}],
                  "fills": daily_view["trace"]["tables"]["fills"]}
        if strategy_version and strategy_version != result["strategy_version"]:
            raise ResearchBlocked("v04_chart_version", "每日图表只能使用该记录绑定的策略版本。")
    else:
        result = run["result"]
    if run.get("type") == "compare":
        candidates = result["results"]
        result = next((r for r in candidates if r["strategy_version"] == strategy_version), None) if strategy_version else candidates[0]
        if result is None:
            raise ResearchBlocked("v04_chart_version", "该比较不包含所选策略版本。")
    if security_id not in dataset.securities:
        raise ResearchBlocked("v04_chart_security", "所选证券不在该研究输入内。")
    dates = [day for day in dataset.calendar if through is None or day <= through]
    raw_rows = [dataset.at(security_id, d) for d in dates]
    available = [r for r in raw_rows if r and r.get("adj_factor")]
    anchor_row = available[-1] if basis == "forward" and available else available[0] if available else None
    anchor = None if basis == "raw" or anchor_row is None else {"date":anchor_row["date"],"adj_factor":anchor_row["adj_factor"]}
    rows = []
    for day, raw in zip(dates, raw_rows):
        row = {"date":day, "status":"missing"}
        if raw:
            for key in ("volume", "amount", "adj_factor"):
                row[key] = raw.get(key)
            valid = basis == "raw" or (anchor is not None and raw.get("adj_factor") is not None)
            ratio = Decimal(1) if basis == "raw" else decimal(raw["adj_factor"])/decimal(anchor["adj_factor"]) if valid else None
            for key in ("open", "high", "low", "close"):
                row["raw_"+key] = raw.get(key)
                row[key] = str(decimal(raw[key])*ratio) if raw.get(key) is not None and ratio is not None else None
            row["status"] = "known" if valid and all(row.get(k) is not None for k in ("open","high","low","close")) else "missing_adjustment_or_price"
        rows.append(row)
    signals = []
    from .v04_objects import iter_daily_records
    for record in iter_daily_records(store, result):
        for kind, key in (("base_hit","base_hits"),("candidate","candidates"),("exit","exits")):
            for item in record.get("evaluation", {}).get(key, []):
                if item.get("security_id") == security_id:
                    signals.append({"date":record["date"],"kind":kind,"security_id":security_id,"reason":item.get("reason")})
    interpretation = "锚点固定为该输入完整范围的首/末已知复权因子；缩放不重新计算。原始报价保留在raw字段；成交和账本始终用原价。图表不是当时策略可访问输入。"
    if daily_view:
        interpretation += "本图固定为该T日记录绑定的数据版本；后续E日成交仅按原指令编号关联，成交原件和底图来源分开保留，不替换为最新资料。"
    return {"run_id":run_id,"record_kind":run["kind"],"dataset_id":run["dataset_id"],"strategy_version":result.get("strategy_version"),
        "evidence_kind":dataset.evidence,"basis":basis,"anchor":anchor,"rows":rows,"signals":signals,
        "fills":[f for f in result.get("fills",[]) if f["security_id"]==security_id],
        "securities":list(dataset.securities.values()),"security":dataset.securities[security_id],
        "opening_records":daily_view["trace"]["opening_records"] if daily_view else [],
        "interpretation":interpretation}


def state(store):
    from .v04_daily_view import daily_summary
    runs = [{k:v for k,v in r.items() if k not in {"result", "request"}} | {"name": r.get("request", {}).get("study", {}).get("question") or r.get("name") or r["id"],"metrics": r.get("result", {}).get("metrics", {}),"correction_ids":pending_review(store,r["id"]),"review_required":bool(pending_review(store,r["id"]))} for r in store.iter_documents("v04_run")]
    accounts = []
    for binding in store.iter_documents("v04_account_binding"):
        account = execution.get_account(store, binding["account_id"])
        accounts.append({**binding, **account})
    return {"datasets": store.documents("v04_dataset"), "strategies": store.documents("v04_strategy"), "strategy_drafts":store.documents("v04_strategy_draft"),
            "conclusions":store.documents("v04_conclusion"), "runs": runs,
            "accounts": accounts, "macro_sources": store.documents("v04_macro_source"), "macro_rules":store.documents("v04_macro_rule"),
            "daily": [daily_summary(row) for row in store.iter_documents("v04_daily")], "tasks": [t for t in store.tasks() if t["kind"].startswith("v04_")]}
