"""Vectorised signal funnel: universe filter, BBI/MA60/J test, candidate order.

Mirrors `lqw.v04_strategy._eligibility` + `_entry` + the candidate sort of
`evaluate_strategy` for the frozen BBI strategy:

    universe    SSE/SZSE，行情存在且未停牌/ST/退市，流通市值 >= 门槛
    entry       BBI > MA60 且 J < -13（严格不等号）
    order       流通市值降序，security_id 升序

The whole market is evaluated for a session in one vectorised pass; only the
survivors are converted to Decimal, so a 3,582-session scan costs seconds
instead of the 30+ hours the per-security Decimal loop needed.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from decimal import Decimal

import numpy as np

import indicators as I

UNIVERSE_EXCLUDED, UNIVERSE_UNKNOWN, UNIVERSE_ELIGIBLE = -1, 0, 1
MARKET_CAP_FACTOR = {"wan_yuan": Decimal(10) ** 4, "yi_yuan": Decimal(10) ** 8, "yuan": Decimal(1)}
MARKET_CAP_FLOAT = {"wan_yuan": 1e4, "yi_yuan": 1e8, "yuan": 1.0, "none": 0.0}


def circ_mv_yuan(value, unit):
    """Exact Decimal conversion of the vendor market-cap field."""
    factor = MARKET_CAP_FACTOR.get(unit)
    if value is None or factor is None:
        return None
    return Decimal(repr(float(value))) * factor


def _membership_matrix(panel):
    """Per security x session membership code (+1 included, 0 unknown, -1 excluded)."""
    days = panel.calendar
    total = len(panel.calendar)
    matrix = np.zeros((len(panel.securities), total), dtype=np.int8)
    for ordinal, row in enumerate(panel.securities):
        if row["market"] not in ("SSE", "SZSE"):
            matrix[ordinal, :] = -1
            continue
        intervals = row.get("membership_intervals") or []
        if not intervals:
            listed = row.get("list_date")
            if listed:
                start = bisect_left(days, listed)
                matrix[ordinal, :start] = -1
                if row.get("membership_status") == "known":
                    matrix[ordinal, start:] = 1
            if row.get("delist_date"):
                end = bisect_right(days, row["delist_date"])
                matrix[ordinal, end:] = -1
            continue
        for interval in intervals:
            start = bisect_left(days, interval["start"])
            end = bisect_left(days, interval["end_exclusive"])
            code = 1 if interval.get("status") == "known" else (0 if interval.get("status") == "unknown" else -1)
            matrix[ordinal, start:end] = code
    return matrix


def _gap_prefix(panel):
    """Per security, prefix count of calendar sessions with no bar at all."""
    total = len(panel.calendar)
    prefix = np.zeros((len(panel.securities), total + 1), dtype=np.int32)
    sid_of_row, date_of_row = panel.arrays["sid"], panel.arrays["date"]
    starts = np.searchsorted(sid_of_row, np.arange(len(panel.securities) + 1))
    has = np.zeros(total + 1, dtype=np.int8)
    for ordinal in range(len(panel.securities)):
        lo, hi = starts[ordinal], starts[ordinal + 1]
        if hi <= lo:
            prefix[ordinal] = np.arange(total + 1)
            continue
        has[:] = 0
        has[date_of_row[lo:hi]] = 1
        prefix[ordinal] = np.cumsum(1 - has)
    return prefix


def _window_start(panel, window=80):
    """Row -> session ordinal of the first bar of its trailing 80-effective window."""
    start = np.zeros(panel.rows, dtype=np.int32)
    sid_of_row, date_of_row = panel.arrays["sid"], panel.arrays["date"]
    suspended = panel.arrays["suspended"]
    starts = np.searchsorted(sid_of_row, np.arange(len(panel.securities) + 1))
    for ordinal in range(len(panel.securities)):
        lo, hi = starts[ordinal], starts[ordinal + 1]
        if hi <= lo:
            continue
        index = np.nonzero(suspended[lo:hi] != 1)[0]
        if not len(index):
            continue
        rows = index + lo
        start[rows] = date_of_row[rows[np.maximum(np.arange(len(rows)) - (window - 1), 0)]]
    return start


class Funnel:
    def __init__(self, panel, table, strategy):
        self.panel, self.table, self.strategy = panel, table, strategy
        self.membership = _membership_matrix(panel)
        self.gap = _gap_prefix(panel)
        self.window_start = _window_start(panel)
        self.min_circ_mv = strategy["universe"].get("min_circ_mv_yuan")
        self.min_circ_mv = None if self.min_circ_mv is None else Decimal(str(self.min_circ_mv))
        self.min_circ_mv_float = None if self.min_circ_mv is None else float(self.min_circ_mv)
        self.j_threshold = float(strategy["entry"]["j_threshold"])
        self.exclude_st = strategy["universe"]["exclude_st"]
        self.exclude_delisting = strategy["universe"]["exclude_delisting"]
        self.markets = set(strategy["universe"]["markets"])
        self.include_codes = set(strategy["universe"].get("include_codes") or ())
        self.target_weight = strategy["portfolio"]["target_weight"]
        units = np.array(["wan_yuan", "yi_yuan", "yuan", "none"], dtype=object)
        self.unit_codes = units[np.clip(panel.arrays["circ_mv_unit"], 0, 3)]
        self.has_terms = panel.arrays["date"]

    def scan(self, day_ordinal):
        """One vectorised pass over a session; returns masks and row ids."""
        panel, table = self.panel, self.table
        rows = panel.day_slice(day_ordinal)
        ordinals = panel.arrays["sid"][rows].astype(np.int32)
        eligible = self.membership[ordinals, day_ordinal] == 1
        states = np.where(eligible, np.int8(1), np.int8(0))
        states[self.membership[ordinals, day_ordinal] == -1] = -1
        markets = np.array([panel.securities[o]["market"] in self.markets for o in ordinals], dtype=bool)
        eligible &= markets
        states[~markets] = -1
        if self.include_codes:
            allowed = np.array([panel.securities[o].get("code") in self.include_codes for o in ordinals], dtype=bool)
            eligible &= allowed
            states[(states == 1) & ~allowed] = -1
        suspended = panel.arrays["suspended"][rows]
        unknown_suspension = suspended == -1
        stopped = suspended == 1
        eligible &= ~unknown_suspension & ~stopped
        states[(states == 1) & unknown_suspension] = 0
        states[stopped] = -1
        for column, flag in (("st", self.exclude_st), ("delisting", self.exclude_delisting)):
            if not flag:
                continue
            values = panel.arrays[column][rows]
            unknown, excluded = values == -1, values == 1
            eligible &= ~(unknown | excluded)
            states[(states == 1) & unknown] = 0
            states[(states == 1) & excluded] = -1
        caps = panel.arrays["circ_mv"][rows]
        missing_cap = np.isnan(caps)
        factors = np.array([MARKET_CAP_FLOAT[self.unit_codes[row]] for row in rows])
        cap_float = np.where(missing_cap, np.nan, caps * factors)
        eligible &= ~missing_cap
        states[(states == 1) & missing_cap] = 0
        if self.min_circ_mv_float is not None:
            below = (~missing_cap) & (cap_float < self.min_circ_mv_float)
            eligible &= ~below
            states[(states == 1) & below] = -1
        status = table["status"][rows]
        known = status == I.STATUS_KNOWN
        missing = status == I.STATUS_MISSING
        j_value, bbi, ma60 = table["j"][rows], table["bbi"][rows], table["ma60"][rows]
        hits = eligible & known & (bbi > ma60) & (j_value < self.j_threshold)
        start = self.window_start[rows]
        holes = (self.gap[ordinals, day_ordinal]
                 - self.gap[ordinals, np.minimum(start, len(panel.calendar) - 1)]) > 0
        hits &= ~holes
        return rows, ordinals, eligible, known, missing, hits, holes, states, cap_float

    def candidates(self, day_ordinal):
        rows, ordinals, eligible, known, missing, hits, holes, states, cap_float = self.scan(day_ordinal)
        day = self.panel.calendar[day_ordinal]
        picked = np.nonzero(hits)[0]
        out = []
        for index in picked:
            row = int(rows[index])
            unit = self.unit_codes[row]
            market_cap = circ_mv_yuan(float(self.panel.arrays["circ_mv"][row]), unit)
            out.append({
                "security_id": self.panel.securities[int(ordinals[index])]["security_id"],
                "base_score": str(market_cap),
                "target_weight": self.target_weight,
                "indicators": {"bbi": float(self.table["bbi"][row]), "ma60": float(self.table["ma60"][row]),
                               "j": float(self.table["j"][row]), "valid_bars": int(self.table["valid_bars"][row])},
                "anchors": {"signal_date": day,
                            "signal_low": _dec(self.panel.arrays["low"][row]),
                            "signal_close": _dec(self.panel.arrays["close"][row]),
                            "signal_adj_factor": None if np.isnan(self.panel.arrays["adj_factor"][row])
                            else repr(float(self.panel.arrays["adj_factor"][row])),
                            "signal_adj_factor_known_at": None},
                "reason": "满足完整入场规则",
            })
        out.sort(key=lambda item: (-Decimal(item["base_score"]), item["security_id"]))
        trace = {"date": day, "rows": int(len(rows)), "eligible": int(eligible.sum()),
                 "known": int(known.sum()), "missing": int(missing.sum()),
                 "holes": int((eligible & known & holes).sum()), "hits": len(out),
                 "unknown": int((states == 0).sum()), "excluded": int((states == -1).sum())}
        return out, trace

    def entry_results(self, day_ordinal):
        """Expose the same base BBI decisions to subsequent factor layers."""
        picked, trace = self.candidates(day_ordinal)
        rows, ordinals, eligible, known, missing, hits, holes, states, _ = self.scan(day_ordinal)
        output = {}
        for index, row in enumerate(rows):
            sid = self.panel.securities[int(ordinals[index])]["security_id"]
            unknown = states[index] == 0 or (eligible[index] and (missing[index] or holes[index]))
            output[sid] = {"status": "unknown" if unknown else "not_hit",
                           "reason": "基础BBI输入不完整" if unknown else "未满足完整入场条件"}
        output.update({row["security_id"]: {**row, "status": "hit"} for row in picked})
        return output, trace


def _dec(fixed):
    return str(Decimal(int(fixed)).scaleb(-4))
