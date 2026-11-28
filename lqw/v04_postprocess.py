"""Resume full-range report preparation without redoing a completed account."""
from __future__ import annotations
from collections import Counter
from .contracts import ResearchBlocked
from .detail_store import DetailReader, DetailSink
from .store import digest
from .v04_objects import read_object

FIELDS = ("open", "high", "low", "close", "suspended", "st", "delisting")
PREVIEW_ROWS = 200


def _decision_summary(record):
    if record is None:
        return False, []
    excluded = record.get("draft", {}).get("excluded", [])
    incomplete = (record.get("status") == "blocked_execution_unknown" or record.get("evaluation", {}).get("status") == "partial"
                  or any(row.get("status") == "unknown" for row in excluded))
    return incomplete, [{"date": record["date"], **row} for row in excluded]


def validate_summary_checkpoint(root, saved, *, security_count):
    reader = DetailReader(root / "research-details", saved["detail_refs"]["detail_id"])
    if reader.refs != saved["detail_refs"] or set(reader.tables) - {"coverage", "execution_constraints"}:
        raise ResearchBlocked("v04_report_checkpoint", "报告检查点明细引用不一致。")
    rows = list(reader.iter_rows("coverage"))
    counts = Counter(row["status"] for row in rows)
    if (len(rows) > security_count or len({row["security_id"] for row in rows}) != len(rows)
            or any(row["date"] != saved["date"] or row["status"] not in {"covered", "missing", "unknown_membership"} for row in rows)):
        raise ResearchBlocked("v04_report_checkpoint", "报告检查点的逐日覆盖样本重复或不属于当前日期。")
    if security_count > len(rows):
        counts["excluded"] = security_count - len(rows)
    coverage = saved["coverage"]
    if (coverage["counts"] != dict(counts) or coverage["expected"] != len(rows) or coverage["covered"] != counts["covered"]
            or coverage["complete"] != (len(rows) > 0 and counts["covered"] == len(rows)) or coverage["rows"] != []
            or coverage["dataset_id"] != saved["dataset_id"]):
        raise ResearchBlocked("v04_report_checkpoint", "报告检查点的覆盖汇总不能由完整样本重算。")
    record = read_object(root, saved["record_ref"]) if saved.get("record_ref") else None
    if record is not None and record["date"] != saved["date"]:
        raise ResearchBlocked("v04_report_checkpoint", "报告检查点绑定了另一日期的账户决定。")
    incomplete, expected = _decision_summary(record)
    if saved["incomplete"] != incomplete or saved["constraint_count"] != len(expected) or list(reader.iter_rows("execution_constraints")) != expected:
        raise ResearchBlocked("v04_report_checkpoint", "报告检查点的执行限制与逐日账户决定不一致。")
    return reader


def backtest_summary_streaming(store, dataset, days, daily, session_id, cancelled=None):
    entries = {entry["date"]: entry for entry in daily.entries}
    totals, coverage_preview, constraints_preview, references = Counter(), [], [], []
    incomplete, constraint_count = False, 0
    for day in days:
        if cancelled and cancelled():
            raise ResearchBlocked("cancelled", "报告整理已取消，已完成日期和连续账户检查点保留。")
        identity = "v04-report-step-" + digest([session_id, day])
        reference = entries.get(day, {}).get("record_ref")
        try:
            saved = store.get_document(identity)
        except KeyError:
            saved = None
        if saved is None:
            sink = DetailSink(store.root / "research-details", compressed=True)
            try:
                coverage = dataset.coverage([day], fields=FIELDS, row_sink=lambda row: sink.append("coverage", row), include_rows=False)
                record = read_object(store.root, reference) if reference else None
                unfinished, constraints = _decision_summary(record)
                for row in constraints:
                    sink.append("execution_constraints", row)
                refs = sink.finish(); store.publish_detail_files(refs["detail_id"])
                saved = store.add_document("v04_backtest_report_step", {"session_id": session_id, "dataset_id": dataset.identity,
                    "date": day, "coverage": coverage, "record_ref": reference, "incomplete": unfinished,
                    "constraint_count": len(constraints), "detail_refs": refs}, identity)
            except BaseException:
                sink.abort(); raise
        if saved["session_id"] != session_id or saved["dataset_id"] != dataset.identity or saved["date"] != day or saved["record_ref"] != reference:
            raise ResearchBlocked("v04_report_checkpoint", "报告检查点归属与本次研究或逐日决定不一致。")
        reader = validate_summary_checkpoint(store.root, saved, security_count=len(dataset.securities))
        totals.update(saved["coverage"]["counts"])
        incomplete |= saved["incomplete"]
        constraint_count += saved["constraint_count"]
        if len(coverage_preview) < PREVIEW_ROWS:
            for row in reader.iter_rows("coverage"):
                if len(coverage_preview) < PREVIEW_ROWS:
                    coverage_preview.append(row)
        if len(constraints_preview) < PREVIEW_ROWS:
            for row in reader.iter_rows("execution_constraints"):
                if len(constraints_preview) < PREVIEW_ROWS:
                    constraints_preview.append({key:value for key,value in row.items() if key != "date"})
        references.append({"date": day, "checkpoint_id": identity, "detail_refs": saved["detail_refs"]})
    expected = sum(count for status,count in totals.items() if status != "excluded")
    coverage = {"expected": expected, "covered": totals["covered"], "counts": dict(totals), "rows": coverage_preview,
        "rows_are_preview": True, "detail_table": "coverage", "complete": expected > 0 and totals["covered"] == expected,
        "dataset_id": dataset.identity, "evidence_kind": dataset.evidence}
    return {"coverage": coverage, "incomplete": incomplete, "constraints": constraints_preview, "constraint_count": constraint_count,
            "table_details": {"coverage": references, "execution_constraints": references}}
