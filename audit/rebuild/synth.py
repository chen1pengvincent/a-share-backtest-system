#!/usr/bin/env python3
"""Synthetic microstructure fixtures for acceptance tests A1/A3.

Builds a dataset directory that mirrors `convert2.py`'s schema exactly, so the
engine reads it through the same `indicators.load(root=...)` path as the real
data.  Nothing here imports the engine: the fixture is a data writer only.
"""
from __future__ import annotations

import json
import pathlib
from datetime import date, timedelta
from decimal import Decimal

import numpy as np

SCALE = 10_000
LIMITED, UNLIMITED, UNKNOWN, NONE = 0, 1, 2, 3

ARRAY_FIELDS = (
    "sid", "date", "open", "high", "low", "close", "limit_up", "limit_down",
    "provider_reference_price", "adj_factor", "circ_mv", "circ_mv_unit",
    "price_limit_status", "st", "suspended", "delisting",
    "corporate_action_pending", "share_unit_changed", "opening_blocked",
    "rule", "has_terms", "reference_price", "upper_price", "lower_price",
    "buy_open_min", "buy_open_max", "terms_rule", "ca_quantity_factor",
    "ca_revisions", "ca_price_basis", "volume",
)


def px(value):
    """Yuan -> fixed point (10^-4), the scale every price column uses."""
    return int(round(Decimal(str(value)) * SCALE))


def trading_days(start: date, count: int):
    days, cursor = [], start
    while len(days) < count:
        if cursor.weekday() < 5:
            days.append(cursor.isoformat())
        cursor += timedelta(days=1)
    return days


def bar(day, o, h, l, c, *, limit_pct=Decimal("0.10"), limit_style="limited",
        suspended=0, st=0, volume=1_000_000_00, adj=1.0, circ_mv=1.2e11,
        rule_index=0, **extra):
    """One synthetic session row; limit prices derive from the previous close."""
    o, h, l, c = (Decimal(str(x)) for x in (o, h, l, c))
    row = {
        "day": day, "open": px(o), "high": px(h), "low": px(l), "close": px(c),
        "provider_reference_price": px(c), "adj_factor": float(adj),
        "circ_mv": float(circ_mv), "circ_mv_unit": 2,  # yuan
        "price_limit_status": {"limited": LIMITED, "unlimited": UNLIMITED,
                               "unknown": UNKNOWN, "none": NONE}[limit_style], "st": st, "suspended": suspended,
        "delisting": 0, "corporate_action_pending": 0, "share_unit_changed": 0,
        "opening_blocked": 0, "rule": rule_index, "has_terms": 0,
        "reference_price": 0, "upper_price": 0, "lower_price": 0,
        "buy_open_min": 0, "buy_open_max": 0, "terms_rule": -1,
        "ca_quantity_factor": 1.0, "ca_revisions": 0, "ca_price_basis": 0,
        "volume": int(volume),
    }
    row["limit_up"] = 0
    row["limit_down"] = 0
    if limit_style == "limited" and extra.get("prev_close") is not None:
        prev = Decimal(str(extra.pop("prev_close")))
        up = (prev * (1 + limit_pct)).quantize(Decimal("0.01"))
        down = (prev * (1 - limit_pct)).quantize(Decimal("0.01"))
        row["limit_up"], row["limit_down"] = px(up), px(down)
    row.update({key: value for key, value in extra.items() if key in ARRAY_FIELDS})
    status = row["price_limit_status"]
    row["_synthetic_price_limits"] = {
        "price_limit_status": ["limited", "unlimited", "unknown", "none"][status],
        "limited": status == LIMITED,
        "up_ratio": str(limit_pct) if status == LIMITED else None,
        "down_ratio": str(limit_pct) if status == LIMITED else None,
        "rounding": "ROUND_HALF_UP"}
    return row


def write_dataset(out_dir, calendar, securities, rows_by_sid, rules, *, corporate=None):
    """Write bars.npz / day_index.npz / meta.json / corporate.json."""
    out = pathlib.Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    day_index = {day: i for i, day in enumerate(calendar)}
    sid_index = {row["security_id"]: i for i, row in enumerate(securities)}
    records = []
    price_limits = {}
    for sid, bars in rows_by_sid.items():
        for row in bars:
            body = dict(row)
            day = body.pop("day")
            if body.get("_synthetic_price_limits") is not None:
                price_limits.setdefault(sid, {})[day] = body["_synthetic_price_limits"]
            body["sid"], body["date"] = sid_index[sid], day_index[day]
            records.append(body)
    # Match the production panel: indicators and per-security history slices
    # require contiguous security rows. day_index below keeps session access.
    records.sort(key=lambda item: (item["sid"], item["date"]))

    arrays = {name: [] for name in ARRAY_FIELDS}
    for record in records:
        for name in ARRAY_FIELDS:
            arrays[name].append(record[name])
    int32 = {"open", "high", "low", "close", "limit_up", "limit_down", "provider_reference_price",
             "reference_price", "upper_price", "lower_price", "buy_open_min", "buy_open_max",
             "circ_mv_unit", "price_limit_status"}
    int8 = {"st", "suspended", "delisting", "corporate_action_pending", "share_unit_changed", "opening_blocked"}
    out_arrays = {}
    for name, values in arrays.items():
        if name in int32:
            out_arrays[name] = np.asarray(values, dtype=np.int32)
        elif name in int8:
            out_arrays[name] = np.asarray(values, dtype=np.int8)
        elif name in {"sid", "date", "rule", "has_terms", "terms_rule", "ca_revisions", "ca_price_basis"}:
            out_arrays[name] = np.asarray(values, dtype=np.int16)
        elif name == "volume":
            out_arrays[name] = np.asarray(values, dtype=np.int64)
        else:
            out_arrays[name] = np.asarray(values, dtype=np.float64)

    sessions = out_arrays["date"].astype(np.int32)
    day_counts = np.bincount(sessions, minlength=len(calendar))
    day_ptr = np.concatenate([[0], np.cumsum(day_counts)]).astype(np.int64)
    day_rows = np.argsort(sessions, kind="stable").astype(np.int32)
    np.savez_compressed(out / "bars.npz", **out_arrays)
    np.savez_compressed(out / "day_index.npz", day_ptr=day_ptr, day_rows=day_rows)

    meta = {
        "dataset_identity": "synthetic-" + pathlib.Path(out_dir).name,
        "evidence_kind": "synthetic",
        "calendar": calendar,
        "securities": securities,
        "rules": rules,
        "row_count": len(records),
        "generated_at": "synthetic",
        "source_dataset_sha256": "0" * 64,
        "synthetic_price_limits": price_limits,
    }
    (out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False))
    (out / "corporate.json").write_text(json.dumps(corporate or {"distributions": [], "issues": []}, ensure_ascii=False))
    return out


def security(security_id, code, market="SSE", board="main", list_date="2000-01-04", **extra):
    payload = {"security_id": security_id, "code": code, "market": market, "board": board,
               "list_date": list_date, "delist_date": None, "membership_status": "listed",
               "membership_intervals": [], "provider_addresses": []}
    payload.update(extra)
    return payload
