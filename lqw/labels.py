"""Mature stock-level price labels, separate from executable account returns."""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, time, timezone, timedelta
from decimal import Decimal, InvalidOperation, localcontext
import hashlib

from .store import canonical

HORIZONS = (1, 3, 5, 7, 10)
VERSION = "raw-open-close-label-v2"
ZONE = timezone(timedelta(hours=8))


class LabelError(ValueError):
    pass


def _day(value):
    try:
        if type(value) is not str or date.fromisoformat(value).isoformat() != value:
            raise ValueError()
    except (ValueError, TypeError):
        raise LabelError("标签日期必须是明确的 YYYY-MM-DD。") from None
    return value


def _positive(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        result = Decimal(str(value))
    except (ValueError, InvalidOperation):
        return None
    return result if result.is_finite() and result > 0 else None


def build_label_report(snapshot, *, as_of, anchor_start, anchor_end, horizons=HORIZONS,
                       max_rows=100000, include_rows=True, cancelled=None, decision_time="21:30", detail_sink=None):
    """Calculate bounded rows or a streaming summary of all declared anchors.

    Labels are unadjusted entry-open/exit-close price returns. An intervening
    corporate action is blocked rather than treated as a shareholder return.
    This function never supplies labels to Strategy.on_close or creates orders.
    """
    as_of, anchor_start, anchor_end = map(_day, (as_of, anchor_start, anchor_end))
    if anchor_start > anchor_end or anchor_end > as_of:
        raise LabelError("标签观察区间不得倒置或超过截止日期。")
    if type(include_rows) is not bool or type(max_rows) is not int or not 1 <= max_rows <= 100000:
        raise LabelError("标签输出预算无效。")
    if not isinstance(horizons, (list, tuple)) or not horizons or any(type(h) is not int or h not in HORIZONS for h in horizons) or len(set(horizons)) != len(horizons):
        raise LabelError("标签期限只支持不重复的 1/3/5/7/10 个交易日。")
    horizons = sorted(horizons)
    from .contracts import decision_clock, ResearchBlocked
    try:
        hour, minute = decision_clock(decision_time)
    except ResearchBlocked:
        raise LabelError("标签可见截止时间必须是15:00至23:59的明确上海时间。") from None
    reader = snapshot if hasattr(snapshot, "iter_rows") and hasattr(snapshot, "metadata") else None
    if reader is not None:
        reader.verify()
        snapshot = {**reader.metadata, "id": reader.identity}
    if snapshot.get("evidence") not in {"synthetic", "verified"} or snapshot.get("quality", {}).get("complete") is not True:
        raise LabelError("标签需要完整的合成或已验收快照；代表样本不能计算正式标签。")
    if snapshot.get("evidence") == "verified" and not {"identity", "calendar", "raw_prices", "corporate_actions", "point_in_time"} <= set(snapshot["quality"].get("validated_contracts", [])):
        raise LabelError("真实标签缺少身份、日历、未复权价格或公司行为验收。")
    if snapshot.get("price_basis", "raw" if snapshot.get("evidence") == "synthetic" else None) != "raw":
        raise LabelError("本标签口径只接受明确的未复权价格。")
    calendar = snapshot.get("calendar")
    if not isinstance(calendar, list) or not calendar or calendar != sorted(set(calendar)):
        raise LabelError("标签交易日历为空或顺序不合法。")
    for day in calendar:
        _day(day)
    calendar_set = set(calendar)
    if not calendar[0] <= anchor_start <= anchor_end <= calendar[-1] or as_of > calendar[-1]:
        raise LabelError("标签区间或截止日期超出快照交易日覆盖。")
    securities = snapshot.get("securities", [])
    security_map = {}
    for security in securities:
        identity = security.get("security_id")
        if not isinstance(identity, str) or not identity or identity in security_map:
            raise LabelError("标签证券身份重复或缺失。")
        _day(security.get("list_date"))
        if security.get("delist_date"):
            _day(security["delist_date"])
            if security["delist_date"] < security["list_date"]:
                raise LabelError("证券上市退市日期倒置。")
        security_map[identity] = security
    if not security_map:
        raise LabelError("标签股票池为空。")
    def row_key(bar):
        if not isinstance(bar, dict):
            raise LabelError("标签行情行必须是对象。")
        key = (_day(bar.get("date")), bar.get("security_id"))
        if not isinstance(key[1], str) or key[1] not in security_map or key[0] not in calendar_set:
            raise LabelError("标签行情存在无法识别的日期与身份。")
        return key
    # Full validation is a repeatable sequential scan, not a second full-row
    # index. Legacy in-memory inputs keep their existing unordered compatibility.
    legacy_rows = sorted(snapshot.get("bars", []), key=row_key) if reader is None else None
    previous = None
    for count, bar in enumerate(reader.iter_rows() if reader is not None else legacy_rows):
        key = row_key(bar)
        if previous is not None and key <= previous:
            raise LabelError("标签行情存在重复或顺序不合法。")
        previous = key
        if count % 8192 == 0 and cancelled and cancelled():
            raise LabelError("标签计算已取消。")
    events = {identity: [] for identity in security_map}
    for action in snapshot.get("corporate_actions", []):
        identity = action.get("security_id")
        if identity not in security_map:
            raise LabelError("公司行为证券身份无法识别。")
        if action.get("schema_version") == "lqw-corporate-action-v2":
            from .corporate_actions import validate_event
            try:
                event = validate_event(action, securities=security_map, calendar=calendar)
            except ResearchBlocked:
                raise LabelError("公司行为分阶段合同未通过校验，不能计算相关标签。") from None
            events[identity].append(event["stages"]["entitlement"]["date"])
        else:
            events[identity].append(_day(action.get("ex_date")))
    rows, total, inactive = [], 0, 0
    cutoff = datetime.combine(date.fromisoformat(as_of), time(hour, minute), ZONE)
    counts = {h: Counter() for h in horizons}
    content = hashlib.sha256()
    def finish(row):
        nonlocal total
        total += 1
        if include_rows and detail_sink is None and total > max_rows:
            raise LabelError("标签行数超过本次预算，请按日期分块，不能截断后冒称完整。")
        counts[row["horizon"]][row["status"]] += 1
        if row.get("reason"):
            counts[row["horizon"]]["reason:" + row["reason"]] += 1
        content.update(canonical(row).encode() + b"\n")
        if detail_sink is not None:
            detail_sink.append("labels", row)
        elif include_rows:
            rows.append(row)
    identities = sorted(security_map)
    # At most ten future trading dates are retained for each anchor. Prices
    # beyond the observation cutoff are never loaded into the calculation.
    source_rows = reader.iter_rows(start=anchor_start, end=as_of) if reader is not None else (
        row for row in legacy_rows if anchor_start <= row["date"] <= as_of)
    source_rows = iter(source_rows)
    pending = next(source_rows, None)
    window, buffered, peak_buffered = {}, 0, 0
    for index, anchor in enumerate(calendar):
        if not anchor_start <= anchor <= anchor_end:
            continue
        if cancelled and cancelled():
            raise LabelError("标签计算已取消。")
        for old in [day for day in window if day <= anchor]:
            buffered -= len(window.pop(old))
        last = min(calendar[min(index+max(horizons), len(calendar)-1)], as_of)
        while pending is not None and pending["date"] <= last:
            if pending["date"] > anchor:
                window.setdefault(pending["date"], {})[pending["security_id"]] = pending
                buffered += 1
                peak_buffered = max(peak_buffered, buffered)
            pending = next(source_rows, None)
        for identity in identities:
            security = security_map[identity]
            if anchor < security["list_date"] or (security.get("delist_date") and anchor >= security["delist_date"]):
                inactive += 1
                continue
            for horizon in horizons:
                entry = calendar[index + 1] if index + 1 < len(calendar) else None
                end = calendar[index + horizon] if index + horizon < len(calendar) else None
                row = {"security_id": identity, "anchor_date": anchor, "horizon": horizon,
                       "entry_date": entry, "label_end_date": end, "return": None}
                if end is None or end > as_of:
                    finish({**row, "status": "immature", "reason": "future_close_not_available"})
                    continue
                if security.get("delist_date") and end >= security["delist_date"]:
                    finish({**row, "status": "invalid", "reason": "delisted_before_label_end"})
                    continue
                entering, exiting = window.get(entry, {}).get(identity), window.get(end, {}).get(identity)
                if entering is None or exiting is None:
                    finish({**row, "status": "invalid", "reason": "entry_or_exit_price_row_missing"})
                    continue
                publication_status = "available"
                for observed in (entering, exiting):
                    known_at = observed.get("known_at")
                    if known_at is None and snapshot["evidence"] == "synthetic":
                        continue
                    try:
                        published = datetime.fromisoformat(known_at)
                        if published.tzinfo is None:
                            raise ValueError()
                    except (TypeError, ValueError):
                        publication_status = "unknown"
                        break
                    if published > cutoff:
                        publication_status = "pending"
                if publication_status != "available":
                    finish({**row, "status": "immature" if publication_status == "pending" else "invalid",
                            "reason": "price_not_public_at_cutoff" if publication_status == "pending" else "price_publication_time_unknown"})
                    continue
                if type(entering.get("suspended")) is not bool or type(exiting.get("suspended")) is not bool:
                    finish({**row, "status": "invalid", "reason": "suspension_state_unknown"})
                    continue
                if entering["suspended"] or exiting["suspended"]:
                    finish({**row, "status": "invalid", "reason": "entry_or_exit_suspended"})
                    continue
                if any(entry < event <= end for event in events[identity]):
                    finish({**row, "status": "invalid", "reason": "corporate_action_requires_total_return_contract"})
                    continue
                opening, closing = _positive(entering.get("open")), _positive(exiting.get("close"))
                if opening is None or closing is None:
                    finish({**row, "status": "invalid", "reason": "entry_or_exit_price_invalid"})
                    continue
                with localcontext() as context:
                    context.prec = 38
                    value = format(closing / opening - Decimal(1), "f")
                finish({**row, "status": "valid", "entry_open": str(opening), "exit_close": str(closing), "return": value})
    summary = [{"horizon": h, "valid": counts[h]["valid"], "invalid": counts[h]["invalid"],
                "immature": counts[h]["immature"], "reasons": {key[7:]: count for key, count in sorted(counts[h].items()) if key.startswith("reason:")}}
               for h in horizons]
    report = {"status": "completed", "version": VERSION, "snapshot_id": snapshot.get("id"),
              "evidence": snapshot["evidence"], "as_of": as_of,
              "information_cutoff": cutoff.isoformat(),
              "decision_time": decision_time,
              "anchor_start": anchor_start, "anchor_end": anchor_end, "horizons": horizons,
              "return_basis": "unadjusted_entry_open_to_exit_close_price_return",
              "taxes_and_fees_included": False, "shareholder_total_return": False,
              "executable_account_return": False, "rows_count": total,
              "rows_sha256": content.hexdigest(), "inactive_security_anchor_pairs": inactive,
              "summary": summary, "rows_included": include_rows and detail_sink is None,
              "peak_buffered_bar_rows": peak_buffered,
              "warnings": ["标签不是卖出规则，也不是税费后账户收益；可观测价格不保证开盘或收盘实际成交。", "跨公司行为窗口受阻，未以未复权价格跌幅替代含权益收益。"]}
    if include_rows and detail_sink is None:
        report["rows"] = rows
    if reader is not None:
        reader.verify()
    if detail_sink is not None:
        report["detail_refs"] = detail_sink.finish()
        report["detail_counts"] = {"labels": total}
    return report
