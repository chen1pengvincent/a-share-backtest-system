"""Explicit units and nullable values for daily valuation/financial research.

A provider-reported null (for example PE for a loss-making company) is an
available observation, not a zero and not a missing download. Separate presence
flags preserve that distinction through the compact dataset and preflight.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from decimal import Decimal


# Public strategy field -> (Tushare daily_basic field, multiplier to public units).
# Ratios retain the provider's percent/ratio unit; money is yuan and shares are shares.
DAILY_BASIC_FIELDS = {
    "turnover_rate": ("turnover_rate", 1), "turnover_rate_f": ("turnover_rate_f", 1),
    "volume_ratio": ("volume_ratio", 1), "pe": ("pe", 1), "pe_ttm": ("pe_ttm", 1),
    "pb_ratio": ("pb", 1), "ps": ("ps", 1), "ps_ttm": ("ps_ttm", 1),
    "dv_ratio": ("dv_ratio", 1), "dv_ttm": ("dv_ttm", 1),
    "total_share": ("total_share", 10000), "float_share": ("float_share", 10000),
    "free_share": ("free_share", 10000), "total_mv": ("total_mv", 10000),
    "limit_status": ("limit_status", 1),
}
FINANCIAL_FIELDS = {"total_assets": "total_assets", "total_liability": "total_liab"}
DERIVED_VALUATION_FIELDS = {'pb_financial', 'parent_equity', 'other_equity_instruments'}
RESEARCH_FIELDS = set(DAILY_BASIC_FIELDS) | set(FINANCIAL_FIELDS) | DERIVED_VALUATION_FIELDS
OBSERVATION_FLAGS = {**{key: "daily_basic_observed" for key in DAILY_BASIC_FIELDS},
                     **{key: "financial_observed" for key in FINANCIAL_FIELDS},
                     **{key: "financial_pb_observed" for key in DERIVED_VALUATION_FIELDS}}
DAILY_BASIC_API_FIELDS = "ts_code,trade_date,close,circ_mv," + ",".join(
    source for source, _ in DAILY_BASIC_FIELDS.values())


def daily_basic_values(row):
    values = {}
    for name, (source, multiplier) in DAILY_BASIC_FIELDS.items():
        raw = row.get(source)
        if raw is None:
            values[name] = None
        else:
            number = Decimal(str(raw)) * multiplier
            if not number.is_finite():
                raise ValueError("Nonfinite daily_basic value: " + source)
            values[name] = str(number)
    # All requested columns must be present, even when their values are null.
    values["daily_basic_observed"] = all(source in row for source, _ in DAILY_BASIC_FIELDS.values())
    return values


def _day(value):
    if not isinstance(value, str) or len(value) != 8:
        raise ValueError("Financial date is absent or malformed")
    datetime.strptime(value, "%Y%m%d")
    return value


def balance_timeline(rows):
    """Dated consolidated balance observations, without backdating revisions.

Only information in a row whose announcement dates have arrived is eligible.
For each day use the newest published report period, then its newest revision.
Conflicting values at the same period/publication date remain unavailable;
update_flag is not evidence of when a revision became public.

This avoids obvious future data but is still latest-series exploration: vendor
rows acquired today cannot establish that all old report versions were retained.
"""
    events = defaultdict(list)
    diagnostics = {"ignored_report_types": 0, "invalid_dates": 0, "conflicting_versions": 0,
                   "revisions_later_than_original_announcement": 0}
    for row in rows:
        if str(row.get("report_type")) not in {"1", "4", "5"}:
            diagnostics["ignored_report_types"] += 1
            continue
        try:
            period = _day(row.get("end_date"))
            announced = _day(row.get("ann_date"))
            actual = _day(row.get("f_ann_date"))
            if min(announced, actual) < period:
                raise ValueError("Balance publication precedes the report period")
        except ValueError:
            diagnostics["invalid_dates"] += 1
            continue
        visible = max(announced, actual)
        diagnostics["revisions_later_than_original_announcement"] += actual > announced
        values = []
        for source in FINANCIAL_FIELDS.values():
            raw = row.get(source)
            value = None if raw is None else Decimal(str(raw))
            if value is not None and not value.is_finite():
                raise ValueError("Nonfinite balance value")
            values.append(value)
        events[visible].append((period, tuple(values)))
    by_period, timeline = {}, []
    for visible in sorted(events):
        observed = defaultdict(set)
        for period, values in events[visible]:
            observed[period].add(values)
        for period, values in observed.items():
            conflict = len(values) != 1
            diagnostics["conflicting_versions"] += conflict
            by_period[period] = (visible, None if conflict else next(iter(values)))
        period = max(by_period)
        published, values = by_period[period]
        # A later correction of an older period must not displace a newer period.
        item = {"effective_date": visible, "report_period": period, "published_date": published,
                "financial_observed": values is not None,
                **{name: None if values is None or values[i] is None else str(values[i])
                   for i, name in enumerate(FINANCIAL_FIELDS)}}
        if not timeline or {k: v for k, v in item.items() if k != "effective_date"} != {
            k: v for k, v in timeline[-1].items() if k != "effective_date"}:
            timeline.append(item)
    return timeline, diagnostics
