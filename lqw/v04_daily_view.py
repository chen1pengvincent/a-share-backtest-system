"""Read-only trace views for one immutable daily calculation and its orders.

Later execution records join by account plus frozen order ID, never just by
date or security. Views and exports do not recompute a strategy or an account.
"""
from copy import deepcopy
import csv
import io

from .contracts import ResearchBlocked
from .store import canonical


TABLES = ("base_hits", "candidate_trace", "candidates", "universe_results",
          "exit_checks", "position_management", "draft_orders", "orders", "excluded",
          "execution_outcomes", "fills")


def daily_summary(record):
    """Bounded list view; full observations and candidate tables stay on detail."""
    evaluation = record.get("evaluation") or {}
    draft = record.get("draft") or {}
    return {**{key: record.get(key) for key in
               ("kind", "id", "account_id", "date", "strategy_id", "dataset_id", "status", "computed_at")},
            "evaluation": {"status": evaluation.get("status")},
            "unknown_constraint_count": sum(row.get("status") == "unknown"
                                            for row in draft.get("excluded", [])),
            "detail_available": True}


def read_daily(store, identity):
    from .v04_service import document, pending_review
    record = document(store, identity, "v04_daily")
    evaluation = record.get("evaluation") or {}
    publication = record.get("publication") or {}
    draft = record.get("draft") or {}
    lot_map = {row.get("lot_id"): row.get("security_id")
               for row in draft.get("baseline", {}).get("lots", [])}
    tables = {}
    for key in TABLES:
        if key == "draft_orders":
            rows = draft.get("orders", [])
        elif key == "orders":
            rows = publication.get("orders", [])
        elif key == "excluded":
            rows = publication.get("excluded", draft.get("excluded", []))
        else:
            rows = evaluation.get(key, [])
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ResearchBlocked("v04_daily_shape", "每日记录的追溯表结构不合法，未猜补内容。")
        tables[key] = []
        for source in rows:
            row = deepcopy(source)
            if row.get("security_id") is None and row.get("lot_id") in lot_map:
                row["security_id"] = lot_map[row["lot_id"]]
            row.setdefault("signal_date", record["date"])
            tables[key].append(row)
    order_ids = {row["order_id"] for row in tables["orders"] if row.get("order_id")}
    openings = []
    for opening in store.iter_documents("v04_opening"):
        if opening.get("account_id") != record["account_id"]:
            continue
        related = False
        for source_key, target in (("outcomes", "execution_outcomes"), ("fills", "fills")):
            for source in opening.get(source_key, []):
                if source.get("order_id") not in order_ids:
                    continue
                related = True
                row = deepcopy(source)
                row.setdefault("date", opening.get("execute_date"))
                row.setdefault("signal_date", record["date"])
                row["opening_record_id"] = opening["id"]
                row["execution_event_id"] = opening.get("event_id")
                tables[target].append(row)
        if related:
            openings.append({key: opening.get(key) for key in
                             ("id", "execute_date", "status", "event_id", "computed_at", "simulation_time")})
    for key in ("fills", "execution_outcomes"):
        tables[key].sort(key=lambda row: (row.get("date") or "", row.get("opening_record_id") or "", row.get("order_id") or ""))
    corrections = pending_review(store, identity)
    return {**record, "review_required": bool(corrections), "correction_ids": corrections,
            "trace": {"schema_version": "v04-daily-view-1", "tables": tables,
                      "opening_records": openings, "frozen_order_count": len(order_ids),
                      "publication_status": publication.get("status"),
                      "interpretation": "冻结指令保留发布时状态；后续核验和成交按同账户、同指令编号关联。未发现成交记录不等于确认未成交。原计划、判断与账本均未改写。"}}


def filtered_rows(record, table, *, status=None, security_id=None):
    if table not in TABLES:
        raise ResearchBlocked("v04_daily_table", "不支持的每日追溯表。")
    rows = record["trace"]["tables"][table]
    return [row for row in rows
            if (not status or row.get("status", row.get("factor_status")) == status)
            and (not security_id or row.get("security_id") == security_id)]


def csv_export(record, table, *, status=None, security_id=None):
    rows = filtered_rows(record, table, status=status, security_id=security_id)
    metadata = {"daily_id": record["id"], "account_id": record["account_id"],
                "dataset_id": record.get("dataset_id"), "strategy_id": record.get("strategy_id"),
                "strategy_version": record.get("evaluation", {}).get("strategy_version"),
                "evidence_kind": record.get("input_manifest", {}).get("evidence_kind"),
                "publication_status": (record.get("publication") or {}).get("status"),
                "review_required": record["review_required"], "correction_ids": record["correction_ids"],
                "table": table, "filter_status": status, "filter_security_id": security_id}
    enriched = [{**metadata, **row} for row in rows]
    names = sorted(set(metadata) | {key for row in rows for key in row})
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=names)
    writer.writeheader()
    def cell(value):
        if isinstance(value, (dict, list)):
            return canonical(value)
        if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")):
            return "'" + value
        return value
    writer.writerows({key: cell(value) for key, value in row.items()} for row in enriched)
    return "\ufeff" + output.getvalue(), len(rows)
