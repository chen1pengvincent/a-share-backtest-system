"""Serve complete persisted research tables with bounded response memory."""
from __future__ import annotations
import csv
import io
from .contracts import ResearchBlocked
from .detail_store import DetailReader
from .store import canonical
from .v04_objects import OBJECT_FORMATS, iter_daily_records, read_object, resolve_summary
from .v04_streaming import iter_detail_rows

EVALUATION_TABLES = {"base_hits", "candidates", "candidate_trace", "exit_checks", "position_management", "universe_results"}
TABLES = EVALUATION_TABLES | {"rows", "fills", "equity_curve", "coverage", "execution_constraints", "conditional_rows", "group_members",
                             "split_training", "split_purged_overlap", "split_validation", "candidate_differences"}


def validate_result_manifest(store, result, *, expected_dates=None):
    """A complete table cannot silently lose one of its saved date shards."""
    def refs(entries, checkpoint_kind):
        if not entries:
            raise ResearchBlocked("v04_result_details", "完整研究报告缺少已完成日期的明细检查点。")
        dates = [entry["date"] for entry in entries]
        if dates != sorted(set(dates)) or (expected_dates is not None and dates != expected_dates):
            raise ResearchBlocked("v04_result_details", "完整研究明细的日期重复或有遗漏。")
        tables, checkpoints = {}, []
        for entry in entries:
            try:
                saved = store.get_document(entry["checkpoint_id"])
            except KeyError:
                raise ResearchBlocked("v04_result_details", "完整研究明细缺少对应的持久检查点。") from None
            if saved["kind"] != checkpoint_kind or saved["date"] != entry["date"] or saved["detail_refs"] != entry["detail_refs"]:
                raise ResearchBlocked("v04_result_details", "逐日明细没有绑定所声明日期的原始检查点。")
            checkpoints.append(saved)
            reader = DetailReader(store.root / "research-details", entry["detail_refs"]["detail_id"])
            if reader.refs != entry["detail_refs"]:
                raise ResearchBlocked("v04_result_details", "完整研究明细引用与保存清单不一致。")
            for table, value in reader.tables.items():
                tables[table] = tables.get(table, 0) + value["rows"]
        if checkpoints:
            if checkpoint_kind == "v04_backtest_report_step":
                session = store.get_document(checkpoints[0]["session_id"])
                study, dataset_id = session["study"], session["dataset_id"]
                if any(item["session_id"] != session["id"] for item in checkpoints):
                    raise ResearchBlocked("v04_result_details", "报告明细混合了不同账户研究。")
            else:
                signature = checkpoints[0]["signature"]
                study, dataset_id = signature["study"], signature["dataset_id"]
                if any(item["signature"] != signature for item in checkpoints):
                    raise ResearchBlocked("v04_result_details", "因子明细混合了不同输入或研究。")
            if result.get("dataset_id") and result["dataset_id"] != dataset_id:
                raise ResearchBlocked("v04_result_details", "报告与明细绑定了不同资料版本。")
            if checkpoint_kind != "v04_layer_step":
                calendar = store.get_document("v04-dataset-" + dataset_id).get("trading_calendar")
                from .v04_research import backtest_dates
                expected = (backtest_dates(calendar, study)[0] if checkpoint_kind == "v04_backtest_report_step"
                    else [day for day in calendar if study["start_date"] <= day <= study["end_date"]]) if calendar else None
                if calendar and dates != expected:
                    raise ResearchBlocked("v04_result_details", "完整明细遗漏了检查点登记研究区间内的日期。")
            elif any(item["layer_index"] != result["layer_index"] or item["factor_version"] != result["factor_version"] for item in checkpoints):
                raise ResearchBlocked("v04_result_details", "完整策略因子明细混入其他因子层。")
        return tables
    if result.get("detail_mode") == "daily_artifacts":
        counts = refs(result["daily_details"], "v04_layer_step" if "layer_index" in result else "v04_factor_step")
        if result.get("row_count") != counts.get("rows", 0):
            raise ResearchBlocked("v04_result_details", "完整样本数量与逐日明细不一致。")
        if result.get("coverage") and result["coverage"]["expected"] != counts.get("coverage", 0):
            raise ResearchBlocked("v04_result_details", "完整覆盖数量与逐日明细不一致。")
        split = result.get("label_split") or result.get("time_split")
        if split and any(count != counts.get("split_" + name, 0) for name,count in split.get("row_counts", {}).items()):
            raise ResearchBlocked("v04_result_details", "时间分段样本数量与完整明细不一致。")
    for table, entries in result.get("table_details", {}).items():
        counts = refs(entries, "v04_backtest_report_step")
        expected = result["coverage"]["expected"] if table == "coverage" else result["execution_constraint_count"] if table == "execution_constraints" else None
        if expected is not None and expected != counts.get(table, 0):
            raise ResearchBlocked("v04_result_details", "报告汇总数量与完整明细不一致。")
    if result.get("daily_details_external") and any(not row.get("record_ref") or not row.get("details_external") for row in result.get("daily", [])):
        raise ResearchBlocked("v04_result_details", "报告声明保存完整逐日决定，但缺少对应明细引用。")


def _validate_selection(store, record, result, layer_index):
    expected = None
    if layer_index is None and (result.get("detail_mode") == "daily_artifacts" or result.get("table_details")):
        dataset_id = record.get("dataset_id") or result.get("dataset_id")
        study = record.get("request", {}).get("study")
        if dataset_id and study:
            identity = dataset_id if dataset_id.startswith("v04-dataset-") else "v04-dataset-" + dataset_id
            calendar = store.get_document(identity).get("trading_calendar")
            if calendar:
                from .v04_research import backtest_dates
                expected = (backtest_dates(calendar, study)[0] if result.get("table_details")
                    else [day for day in calendar if study["start_date"] <= day <= study["end_date"]])
    validate_result_manifest(store, result, expected_dates=expected)


def selected_result(record, strategy_version=None, layer_index=None):
    result = record["result"]
    if record.get("type") == "compare":
        values = result["results"]
        chosen = values[0] if strategy_version is None else next((value for value in values if value["strategy_version"] == strategy_version), None)
        if chosen is None:
            raise ResearchBlocked("v04_result_version", "比较中没有所选策略版本。")
        result = {**chosen, "_comparison_baseline": values[0]}
    if strategy_version is not None and strategy_version != result.get("strategy_version"):
        raise ResearchBlocked("v04_result_version", "所选策略版本与该研究不一致。")
    if layer_index is not None:
        if type(layer_index) is not int or layer_index < 0:
            raise ResearchBlocked("v04_result_layer", "须选择报告中保存的因子层。")
        layer = next((item for item in result.get("strategy_factor_diagnostics", []) if item["layer_index"] == layer_index), None)
        if layer is None:
            raise ResearchBlocked("v04_result_layer", "当前策略没有所选因子层的完整诊断。")
        result = {**layer, "strategy_version": result.get("strategy_version"), "evidence_kind": result.get("evidence_kind"),
                  "account": result.get("account", {})}
    return result


def iter_table(store, result, table, *, status=None, security_id=None, day=None):
    if table not in TABLES:
        raise ResearchBlocked("v04_result_table", "所选研究明细表不存在。")
    if "layer_index" in result and table not in {"rows", "group_members", "split_training", "split_purged_overlap", "split_validation"}:
        raise ResearchBlocked("v04_result_table", "策略内因子层可查看样本、分组成员和时间分段。")
    def source():
        if table == "candidate_differences":
            baseline = result.get("_comparison_baseline")
            if baseline is None:
                raise ResearchBlocked("v04_result_table", "候选差异表须选择比较研究。")
            left = {r["date"]:r for r in baseline.get("daily", [])}
            right = {r["date"]:r for r in result.get("daily", [])}
            for date in sorted(set(left) | set(right)):
                if day is not None and date != day:
                    continue
                if date not in left or date not in right:
                    yield {"date": date, "security_id": None, "status": "unknown", "change": "一侧未保存当日候选，不能推断差异"}
                    continue
                def ids(row):
                    full = resolve_summary(store.root, row, row.get("record_ref"), embedded=True,
                                           external=result.get("daily_details_external", False))
                    return {value["security_id"] for value in full.get("evaluation", {}).get("candidates", [])}
                before, after = ids(left[date]), ids(right[date])
                for sid in sorted(before-after):
                    yield {"date": date, "security_id": sid, "status": "baseline_only", "change": "仅基线候选"}
                for sid in sorted(after-before):
                    yield {"date": date, "security_id": sid, "status": "variant_only", "change": "仅变体候选"}
        elif table in EVALUATION_TABLES:
            selected = {**result, "daily": [record for record in result.get("daily", []) if day is None or record["date"] == day]}
            for record in iter_daily_records(store, selected):
                for row in record.get("evaluation", {}).get(table, []):
                    yield {"date": record["date"], **row}
        elif result.get("detail_mode") == "daily_artifacts":
            selected = {**result, "daily_details": [entry for entry in result["daily_details"] if day is None or entry["date"] == day]}
            yield from iter_detail_rows(store, selected, table)
        elif table in result.get("table_details", {}):
            selected = {**result, "table_details": {**result["table_details"], table: [entry for entry in result["table_details"][table]
                if day is None or entry["date"] == day]}}
            yield from iter_detail_rows(store, selected, table)
        elif table == "coverage" and not result.get("detail_refs"):
            yield from result.get("coverage", {}).get("rows", [])
        elif table.startswith("split_") and not result.get("detail_refs"):
            yield from (result.get("label_split") or result.get("time_split") or {}).get(table[6:], [])
        elif table == "group_members" and not result.get("detail_refs"):
            sections = {"main": result.get("diagnostics"), "conditional": result.get("conditional_observation_diagnostics", {}).get("result"),
                        "base": result.get("base_hit_diagnostics"), "retained": result.get("retained_diagnostics")}
            split = result.get("label_split") or result.get("time_split") or {}
            sections.update({key: split.get(key + "_diagnostics") for key in ("training", "validation")})
            for kind, diagnostic in sections.items():
                for entry in (diagnostic or {}).get("daily", []):
                    for group in entry.get("groups", []):
                        for sid in group.get("members", []):
                            yield {"diagnostic": kind, "date": entry["date"], "group": group["group"], "security_id": sid}
        else:
            yield from iter_detail_rows(store, result, table)
    for row in source():
        if ((status is None or row.get("status", row.get("factor_status")) == status)
                and (security_id is None or row.get("security_id") == security_id)
                and (day is None or row.get("date") == day)):
            yield row


def table_page(store, record, table, *, offset=0, limit=100, strategy_version=None, layer_index=None, status=None, security_id=None, day=None):
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 1000:
        raise ResearchBlocked("v04_result_page", "每页须为1至1000行，起点不能为负数。")
    result = selected_result(record, strategy_version, layer_index)
    _validate_selection(store, record, result, layer_index)
    rows, total = [], 0
    for row in iter_table(store, result, table, status=status, security_id=security_id, day=day):
        if offset <= total < offset + limit:
            rows.append(row)
        total += 1
    return {"rows": rows, "offset": offset, "limit": limit, "total": total, "has_more": offset + len(rows) < total,
        "table": table, "filters": {"status": status, "security_id": security_id, "date": day},
        "strategy_version": result.get("strategy_version"), "layer_index": layer_index, "source": "complete_saved_rows"}


def csv_rows(store, record, table, *, strategy_version=None, layer_index=None, status=None, security_id=None, day=None):
    result = selected_result(record, strategy_version, layer_index)
    _validate_selection(store, record, result, layer_index)
    metadata = {"run_id": record["id"], "strategy_version": result.get("strategy_version"),
        "review_required": record.get("review_required", False), "correction_ids": record.get("correction_ids", []),
        "dataset_id": record.get("dataset_id"), "evidence_kind": result.get("evidence_kind"), "layer_index": layer_index,
        "mode": result.get("account", {}).get("mode", "research"), "scope": record.get("request", {}).get("study", {}).get("scope")}
    options = {"status": status, "security_id": security_id, "day": day}
    names, count = set(metadata), 0
    for row in iter_table(store, result, table, **options):
        names.update(row)
        count += 1
    def generate():
        stream = io.StringIO(newline="")
        writer = csv.DictWriter(stream, fieldnames=sorted(names))
        writer.writeheader()
        yield "\ufeff" + stream.getvalue()
        stream.seek(0); stream.truncate(0)
        def cell(value):
            if isinstance(value, (dict, list)):
                return canonical(value)
            if isinstance(value, str) and value.startswith(("=", "+", "@", "\t", "\r")):
                return "'" + value
            return value
        for row in iter_table(store, result, table, **options):
            writer.writerow({key: cell(value) for key,value in {**metadata, **row}.items()})
            yield stream.getvalue()
            stream.seek(0); stream.truncate(0)
    return generate(), count


def bounded_utf8_chunks(chunks, *, chunk_bytes=64 * 1024):
    """Coalesce small serialization tokens without collecting a whole export."""
    if type(chunk_bytes) is not int or chunk_bytes <= 0:
        raise ValueError("chunk_bytes must be a positive integer")
    pending = bytearray()
    characters_per_piece = max(1, chunk_bytes // 4)
    for chunk in chunks:
        for start in range(0, len(chunk), characters_per_piece):
            encoded = chunk[start:start + characters_per_piece].encode("utf-8")
            offset = 0
            while offset < len(encoded):
                end = min(len(encoded), offset + chunk_bytes - len(pending))
                pending.extend(memoryview(encoded)[offset:end])
                offset = end
                if len(pending) == chunk_bytes:
                    yield bytes(pending)
                    pending.clear()
    if pending:
        yield bytes(pending)


def export_json(store, value):
    """Keep the saved record and inline every referenced complete detail table.

    Saved preview flags stay truthful. complete_detail_tables and
    complete_object contain all underlying rows/objects in the same download.
    """
    if isinstance(value, dict):
        if "result" in value and value.get("type") in {"factor", "backtest", "compare"}:
            for result in value["result"].get("results", []) if value["type"] == "compare" else [value["result"]]:
                _validate_selection(store, value, result, None)
        if value.get("detail_mode") == "daily_artifacts" or value.get("table_details") or value.get("daily_details_external"):
            validate_result_manifest(store, value)
        if value.get("daily_details_external"):
            for summary in value.get("daily", []):
                resolve_summary(store.root, summary, summary.get("record_ref"), external=True, embedded=True)
        elif value.get("details_external") and "record_ref" in value:
            resolve_summary(store.root, value, value["record_ref"], embedded=True)
        yield "{"
        items = list(value.items())
        for index, (key, item) in enumerate(items):
            if index:
                yield ","
            yield canonical(key) + ":"
            # A full day object supersedes its serialization fragments in an
            # export. Its immutable reference is retained beside this value.
            if key == "detail_refs":
                yield canonical(item)
            else:
                yield from export_json(store, item)
        if value.get("format") in OBJECT_FORMATS and "detail_refs" in value:
            yield ',"complete_object":'
            yield from export_json(store, read_object(store.root, value))
        elif isinstance(value.get("detail_refs"), dict):
            reader = DetailReader(store.root / "research-details", value["detail_refs"]["detail_id"])
            yield ',"complete_detail_tables":{'
            for index, table in enumerate(reader.tables):
                if index:
                    yield ","
                yield canonical(table) + ":["
                for number, row in enumerate(reader.iter_rows(table)):
                    if number:
                        yield ","
                    yield canonical(row)
                yield "]"
            yield "}"
        yield "}"
    elif isinstance(value, list):
        yield "["
        for index, item in enumerate(value):
            if index:
                yield ","
            yield from export_json(store, item)
        yield "]"
    else:
        yield canonical(value)
