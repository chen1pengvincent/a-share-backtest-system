#!/usr/bin/env python3
"""Build a rebuild-compatible dataset from JoinQuant exports (parity fixture).

Input  rebuild/parity_jq/parity_{px,st,mv,div_raw,info}.csv
Output rebuild/data_jq/{bars.npz,day_index.npz,meta.json,corporate.json,manifest.json}

Why: the acceptance question is whether our engine, fed *the same market data*
as JoinQuant, reproduces JoinQuant's NAV.  So everything price-related comes
from the JoinQuant export, and our own vendor feed is not used at all.

Precision policy mirrors convert2.py: prices are fixed-point int32 at 10^4,
volume int64 at 10^4 shares, adj_factor float64 = qfq_close / raw_close.
"""
from __future__ import annotations

import csv
import json
import pathlib
from decimal import Decimal

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
SRC = HERE / "parity_jq"
OUT = HERE / "data_jq"
SCALE = 10_000

BOARD = {"688": "SSE_STAR", "300": "SZ_CHINEXT", "301": "SZ_CHINEXT", "302": "SZ_CHINEXT"}


def fixed(text):
    if text in (None, "", "None", "nan"):
        return 0
    value = Decimal(str(text)) * SCALE
    if value != value.to_integral_value():
        raise SystemExit("non-tick price %r" % (text,))
    return int(value)


def tone(text, default=0):
    if text in (None, "", "None", "nan"):
        return default
    return int(float(text))


def jq_to_ours(code):
    base, _, ex = code.partition(".")
    if ex == "XSHG":
        return base + ".SH", "SSE", "SH"
    if ex == "XSHE":
        return base + ".SZ", "SZSE", "SZ"
    raise SystemExit("unknown exchange %r" % (code,))


def main():
    OUT.mkdir(exist_ok=True)
    px = list(csv.DictReader(open(SRC / "parity_px.csv")))
    st = {(r["date"], r["code"]): r["is_st"] for r in csv.DictReader(open(SRC / "parity_st.csv"))}
    mv = {(r["date"], r["code"]): float(r["circ_mv_yuan"]) for r in csv.DictReader(open(SRC / "parity_mv.csv"))}
    info = {r["jq_code"]: r for r in csv.DictReader(open(SRC / "parity_info.csv"))}
    div = list(csv.DictReader(open(SRC / "parity_div_raw.csv")))

    codes = sorted({r["code"] for r in px})
    calendar = sorted({r["date"] for r in px})
    day_of = {d: i for i, d in enumerate(calendar)}

    first_bar = {}
    for r in px:
        first_bar.setdefault(r["code"], r["date"])
    securities, sid_of, rule_of = [], {}, {}
    for ordinal, code in enumerate(codes):
        ours, market, short = jq_to_ours(code)
        plain = ours[:6]
        row = info.get(code, {})
        start = (row.get("start_date") or "2010-01-01").replace("-", "")
        sid = "CN_A_%s_%s_%s" % (short, plain, start)
        sid_of[code] = sid
        board = BOARD.get(plain[:3], "SZ_MAIN" if market == "SZSE" else "SH_MAIN")
        rule_of[code] = 1 if board == "SSE_STAR" else (2 if market == "SZSE" else 0)
        securities.append({"security_id": sid, "code": ours, "market": market, "board": board,
                           "list_date": first_bar.get(code, calendar[0]),
                           "delist_date": None, "membership_status": "known",
                           "membership_intervals": [], "provider_addresses": {}})

    rules = [
        {"buy_min": 100, "buy_step": 100, "identity": "parity-sse-main", "max_order_quantity": 1000000,
         "price_tick": "0.01", "sell_min": 100, "sell_odd_lot": True, "sell_step": 100,
         "stamp_tax_sell": "0.0005", "t_plus": 1, "transfer_basis": "notional",
         "transfer_fee": "0", "transfer_minimum": "0"},
        {"buy_min": 200, "buy_step": 1, "identity": "parity-sse-star", "max_order_quantity": 1000000,
         "price_tick": "0.01", "sell_min": 200, "sell_odd_lot": True, "sell_step": 1,
         "stamp_tax_sell": "0.0005", "t_plus": 1, "transfer_basis": "notional",
         "transfer_fee": "0", "transfer_minimum": "0"},
        {"buy_min": 100, "buy_step": 100, "identity": "parity-szse-main", "max_order_quantity": 1000000,
         "price_tick": "0.01", "sell_min": 100, "sell_odd_lot": True, "sell_step": 100,
         "stamp_tax_sell": "0.0005", "t_plus": 1, "transfer_basis": "notional",
         "transfer_fee": "0", "transfer_minimum": "0"},
    ]

    columns = {k: [] for k in ("sid", "date", "open", "high", "low", "close", "limit_up", "limit_down",
                               "provider_reference_price", "adj_factor", "circ_mv", "circ_mv_unit",
                               "price_limit_status", "st", "suspended", "delisting",
                               "corporate_action_pending", "share_unit_changed", "opening_blocked",
                               "rule", "volume", "has_terms", "terms_rule", "ca_quantity_factor",
                               "ca_revisions", "ca_price_basis", "reference_price", "upper_price",
                               "lower_price", "buy_open_min", "buy_open_max")}
    last_close, last_mv, last_factor = {}, {}, {}
    rows_by_code = {}
    px.sort(key=lambda r: (r["code"], r["date"]))
    for row in px:
        code, day = row["code"], row["date"]
        close_raw = float(row["close"] or 0)
        pre_adj = float(row["pre_close_adj"] or 0)
        if close_raw and pre_adj:
            factor = pre_adj / close_raw
            last_factor[code] = factor
        else:
            factor = last_factor.get(code, 1.0)
        mv_val = mv.get((day, code))
        if mv_val is None:
            mv_val = last_mv.get(code, 0.0)
        else:
            last_mv[code] = mv_val
        up, down = fixed(row["high_limit"]), fixed(row["low_limit"])
        ref = fixed(last_close.get(code, row["close"]))
        last_close[code] = row["close"]
        flag_st = 1 if str(st.get((day, code), "False")) == "True" else 0
        columns["sid"].append(securities.index(next(s for s in securities if s["code"] == jq_to_ours(code)[0])))
        columns["date"].append(day_of[day])
        for name in ("open", "high", "low", "close"):
            columns[name].append(fixed(row[name]))
        columns["limit_up"].append(up)
        columns["limit_down"].append(down)
        columns["provider_reference_price"].append(ref)
        columns["adj_factor"].append(factor)
        # export wrote circulating_market_cap (unit: 亿元) * 1e4; restore yuan
        columns["circ_mv"].append(mv_val * 1e4)
        columns["circ_mv_unit"].append(2)
        columns["price_limit_status"].append(0 if up > 0 and down > 0 else 3)
        columns["st"].append(flag_st)
        columns["suspended"].append(1 if tone(row["paused"]) == 1 else 0)
        for name in ("delisting", "corporate_action_pending", "share_unit_changed", "opening_blocked"):
            columns[name].append(0)
        columns["rule"].append(rule_of[code])
        columns["volume"].append(int(round(float(row["volume"] or 0) * SCALE)))
        rows_by_code.setdefault(code, []).append(len(columns["sid"]) - 1)
        columns["has_terms"].append(0)
        columns["terms_rule"].append(-1)
        columns["ca_quantity_factor"].append(1.0)
        columns["ca_revisions"].append(0)
        columns["ca_price_basis"].append(0)
        for name in ("reference_price", "upper_price", "lower_price", "buy_open_min", "buy_open_max"):
            columns[name].append(0)

    # T-visible execution terms for the *next* session (reference/limits/rule),
    # exactly what the delivered dataset carries on each bar.
    for code, indices in rows_by_code.items():
        for pos, index in enumerate(indices):
            nxt = indices[pos + 1] if pos + 1 < len(indices) else None
            columns["has_terms"][index] = 0 if nxt is None else 1
            if nxt is None:
                continue
            columns["reference_price"][index] = columns["close"][index]
            columns["upper_price"][index] = columns["limit_up"][nxt]
            columns["lower_price"][index] = columns["limit_down"][nxt]
            columns["terms_rule"][index] = columns["rule"][nxt]

    arrays = {}
    for name, values in columns.items():
        if name in ("adj_factor", "circ_mv", "ca_quantity_factor"):
            arrays[name] = np.asarray(values, dtype=np.float64)
        elif name == "volume":
            arrays[name] = np.asarray(values, dtype=np.int64)
        elif name in ("sid", "date", "rule", "circ_mv_unit", "price_limit_status", "has_terms", "terms_rule",
                      "ca_revisions", "ca_price_basis", "reference_price", "upper_price", "lower_price",
                      "buy_open_min", "buy_open_max"):
            arrays[name] = np.asarray(values, dtype=np.int32)
        elif name in ("open", "high", "low", "close", "limit_up", "limit_down", "provider_reference_price"):
            arrays[name] = np.asarray(values, dtype=np.int32)
        else:
            arrays[name] = np.asarray(values, dtype=np.int8)
    order = np.lexsort((arrays["date"], arrays["sid"]))
    arrays = {k: v[order] for k, v in arrays.items()}
    sessions = arrays["date"].astype(np.int32)
    counts = np.bincount(sessions, minlength=len(calendar))
    day_ptr = np.concatenate([[0], np.cumsum(counts)]).astype(np.int64)
    day_rows = np.argsort(sessions, kind="stable").astype(np.int32)
    np.savez_compressed(OUT / "bars.npz", **arrays)
    np.savez_compressed(OUT / "day_index.npz", day_ptr=day_ptr, day_rows=day_rows)

    distributions = []
    for row in div:
        code = row["code"]
        if code not in sid_of:
            continue
        ex = row.get("a_xr_date") or ""
        if ex < calendar[0] or ex > calendar[-1]:
            continue
        cash10 = float(row.get("bonus_ratio_rmb") or 0)
        bonus10 = float(row.get("dividend_ratio") or 0) + float(row.get("transfer_ratio") or 0)
        if cash10 <= 0 and bonus10 <= 0:
            continue
        distributions.append({
            "security_id": sid_of[code], "event_id": "jq-xr-%s-%s" % (code, row["id"]),
            "kind": "distribution", "ex_date": ex, "record_date": row.get("a_registration_date") or None,
            "pay_date": row.get("dividend_arrival_date") or ex,
            "announcement_date": row.get("implementation_pub_date") or None,
            "cash_gross_per_share": str(cash10 / 10.0), "cash_net_per_share": str(cash10 / 10.0),
            "bonus_ratio": str(bonus10 / 10.0), "retained_ratio": "0",
            "evidence_kind": "latest_series", "revision_id": None, "contemporaneous": False,
        })
    (OUT / "corporate.json").write_text(json.dumps({"distributions": distributions, "issues": []}, ensure_ascii=False))

    meta = {"dataset_identity": "jq-parity-export", "evidence_kind": "latest_series",
            "calendar": calendar, "securities": securities, "rules": rules,
            "row_count": int(len(arrays["sid"])), "generated_at": "2026-11-05",
            "source_dataset_sha256": "n/a-joinquant-export"}
    (OUT / "meta.json").write_text(json.dumps(meta, ensure_ascii=False))
    (OUT / "manifest.json").write_text(json.dumps({
        "format": "lqw-rebuild-bars-v1", "row_count": int(len(arrays["sid"])),
        "calendar": len(calendar), "securities": len(securities), "distinct_rules": len(rules),
        "distributions": len(distributions)}, ensure_ascii=False, indent=1))
    print("rows", len(arrays["sid"]), "sessions", len(calendar), "securities", len(securities),
          "distributions", len(distributions))


if __name__ == "__main__":
    main()
