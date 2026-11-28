"""Self-contained zero-external-dependency A-share precision data bootstrap & updater.

Builds a full-precision backtest panel strictly from:
  1. The user's own Tushare Pro token (via lqw.tushare_client.TushareClient)
  2. The repository's bundled public curated facts (curated_facts/)

Reproduces the exact TUSHARE_DATA_SPEC.md methodology:
  - Exact 4-decimal Tushare adj_factor (1e-4 integer grid) with non-ex-date halt carry
  - Point-in-time ordinary equity & financial PB (effective_date < trade_day)
  - 5 accounting reconciliation rules + fina_indicator_vip.bps (0.00005 tolerance)
  - Bundled 1,302 CNINFO issuer-verified equity supplement versions
  - Full masked negative-control gate (must have 0 false-positive zeroings)
  - Corporate actions (Tushare dividend + bundled share exchanges/transfers/reviews)
  - Historical exchange rule catalog & CSI300 benchmark series
"""
from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np

from .curated_facts import (
    load_canonical_security_ids,
    load_corporate_curated_facts,
    load_delisted_share_facts,
    load_historical_rule_catalog,
    load_issuer_equity_supplements,
    load_security_aliases,
    load_smoke30_codes,
    resolve_repo_root,
    verify_curated_facts,
)
from .data_integrity import canonical, sha256
from .financial_valuation import EQUITY_DETAILS, equity_timeline
from .tushare_client import TushareClient, TushareError


SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
PAR_VALUE_EXCEPTIONS = {"601899.SH": Decimal("0.1"), "603993.SH": Decimal("0.2")}
PRICE_SCALE = 10000

DAILY_FIELDS = "ts_code,trade_date,open,high,low,close,pre_close,vol,amount"
ADJ_FIELDS = "ts_code,trade_date,adj_factor"
STK_LIMIT_FIELDS = "ts_code,trade_date,up_limit,down_limit"
DAILY_BASIC_FIELDS = (
    "ts_code,trade_date,turnover_rate,turnover_rate_f,volume_ratio,pe,pe_ttm,pb,ps,ps_ttm,"
    "dv_ratio,dv_ttm,total_share,float_share,free_share,total_mv,circ_mv"
)
BALANCE_FIELDS = (
    "ts_code,ann_date,f_ann_date,end_date,report_type,comp_type,update_flag,"
    "total_hldr_eqy_exc_min_int,oth_eqt_tools,oth_eqt_tools_p_shr,oth_eq_ppbond,"
    "total_share,cap_rese,surplus_rese,undistr_porfit,special_rese,oth_comp_income,"
    "forex_differ,ordin_risk_reser,treasury_share,invest_loss_unconf,total_assets,total_liab"
)
BPS_FIELDS = "ts_code,ann_date,end_date,bps,update_flag"
DIVIDEND_FIELDS = (
    "ts_code,end_date,ann_date,div_proc,stk_div,stk_bo_rate,stk_co_rate,"
    "cash_div,cash_div_tax,record_date,ex_date,pay_date,div_listdate,imp_ann_date,base_date,base_share"
)
SUSPEND_FIELDS = "ts_code,trade_date,suspend_timing,suspend_type"
NAMECHANGE_FIELDS = "ts_code,name,start_date,end_date,ann_date,change_reason"
STOCK_BASIC_FIELDS = "ts_code,symbol,name,market,exchange,list_status,list_date,delist_date"
INDEX_FIELDS = "ts_code,trade_date,close"

BALANCE_DECIMAL_KEYS = (
    "total_hldr_eqy_exc_min_int",
    "oth_eqt_tools",
    "oth_eqt_tools_p_shr",
    "oth_eq_ppbond",
    "total_share",
    "cap_rese",
    "surplus_rese",
    "undistr_porfit",
    "special_rese",
    "oth_comp_income",
    "forex_differ",
    "ordin_risk_reser",
    "treasury_share",
    "invest_loss_unconf",
    "total_assets",
    "total_liab",
)


def default_end_date(*, close_hour: int = 22) -> str:
    now = datetime.now(SHANGHAI_TZ)
    d = now.date() if now.hour >= close_hour else now.date() - timedelta(days=1)
    return d.isoformat()


def _ymd_to_iso(value: str | None) -> str | None:
    if not value:
        return None
    s = str(value).strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    if len(s) == 10 and s[4] == "-" and s[7] == "-":
        return s
    return None


def _iso_to_ymd(value: str) -> str:
    return value.replace("-", "")


def _to_decimal(val: Any) -> Decimal | None:
    if val is None or val == "":
        return None
    try:
        d = Decimal(str(val))
        return d if d.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def _to_float(val: Any) -> float:
    if val is None or val == "":
        return float("nan")
    try:
        v = float(val)
        return v if np.isfinite(v) else float("nan")
    except (TypeError, ValueError):
        return float("nan")


def _price_i32(val: Any) -> int:
    d = _to_decimal(val)
    if d is None or d <= 0:
        return 0
    return int((d * PRICE_SCALE).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _adj_unit_i32(val: Any) -> int:
    d = _to_decimal(val)
    if d is None or d <= 0:
        return 0
    return int((d * 10000).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


def _atomic_write_pretty_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _quarter_periods(start_iso: str, end_iso: str) -> list[str]:
    start_year = max(2009, int(start_iso[:4]) - 2)
    end_year = int(end_iso[:4])
    end_ymd = _iso_to_ymd(end_iso)
    quarters = []
    for y in range(start_year, end_year + 1):
        for mmdd in ("0331", "0630", "0930", "1231"):
            p = f"{y}{mmdd}"
            if p <= end_ymd:
                quarters.append(p)
    return quarters


def _security_id(code: str, list_date_iso: str, canonical_ids: dict[str, str] | None = None) -> str:
    if canonical_ids and code in canonical_ids:
        return canonical_ids[code]
    symbol, _, suffix = code.partition(".")
    exchange = "SSE" if suffix == "SH" else "SZSE"
    return f"VENDOR_IDENTITY_{exchange}_{symbol}_{list_date_iso.replace('-', '')}"


def _classify_board(code: str, market_field: str | None) -> tuple[str, str]:
    symbol, _, suffix = code.partition(".")
    exchange = "SSE" if suffix == "SH" else "SZSE"
    if symbol.startswith("688") or symbol.startswith("689"):
        return exchange, "STAR"
    if symbol.startswith("300") or symbol.startswith("301"):
        return exchange, "CHINEXT"
    return exchange, ("SH_MAIN" if exchange == "SSE" else "SZ_MAIN")


def _is_st_name(name: str | None) -> bool:
    if not name:
        return False
    upper = name.upper()
    return "ST" in upper or upper.startswith("PT")


def _compute_price_limit(pre_close: Decimal, board: str, is_st: bool, day_iso: str) -> tuple[int, int]:
    if pre_close <= 0:
        return 0, 0
    if board == "STAR":
        pct = Decimal("0.20")
    elif board == "CHINEXT":
        pct = Decimal("0.20") if day_iso >= "2020-08-24" else (Decimal("0.05") if is_st else Decimal("0.10"))
    else:
        pct = Decimal("0.05") if is_st else Decimal("0.10")
    up = (pre_close * (Decimal("1") + pct)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    down = (pre_close * (Decimal("1") - pct)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return _price_i32(up), _price_i32(down)


def _log(msg: str, *, quiet: bool = False) -> None:
    if not quiet:
        print(f"[ashare] {msg}", flush=True)


# ---------------------------------------------------------------------------
# Precision ordinary-equity reconciliation (verbatim TUSHARE_DATA_SPEC §8.2)
# ---------------------------------------------------------------------------


class InMemoryBPS:
    def __init__(self, bps_rows: dict[tuple[str, str, str], set[Decimal]]):
        self.rows = bps_rows

    def confirms(self, row: dict[str, Any]) -> bool:
        code = row["ts_code"]
        visible = max(row["ann_date"], row["f_ann_date"])
        values = self.rows.get((code, row["end_date"], visible), ())
        if len(values) != 1 or not row.get("total_share") or row["total_share"] <= 0:
            return False
        per_share = next(iter(values))
        implied = row["total_hldr_eqy_exc_min_int"] * PAR_VALUE_EXCEPTIONS.get(code, Decimal(1)) / row["total_share"]
        return per_share > 0 and abs(per_share - implied) <= Decimal("0.00005")


class InMemoryShareHistory:
    def __init__(self, calendar_ymd: list[str], streams: dict[str, tuple[np.ndarray, np.ndarray]]):
        self.calendar = calendar_ymd
        self.streams = streams

    def at(self, code: str, day_ymd: str) -> Decimal | None:
        if code not in self.streams:
            return None
        ds, vs = self.streams[code]
        pos = bisect_right(self.calendar, day_ymd) - 1
        if pos < 0:
            return None
        i = int(ds.searchsorted(pos, side="right")) - 1
        if i < 0 or pos - int(ds[i]) > 10:
            return None
        return Decimal(str(vs[i])).quantize(Decimal("1"))


def evaluate_equity_row(
    row: dict[str, Any],
    shares: InMemoryShareHistory,
    *,
    masked: bool = False,
    bps: InMemoryBPS | None = None,
) -> tuple[Decimal | None, Decimal | None, str, str | None]:
    """Exact port of scripts/precision_equity.py::evaluate."""
    total, other = row["total_hldr_eqy_exc_min_int"], row["oth_eqt_tools"]
    if not masked and other is not None:
        return total, other, "disclosed", None
    if total is None or not all(k in row for k in EQUITY_DETAILS):
        return total, None, "unresolved", None
    if row["total_share"] is None or row["undistr_porfit"] is None:
        return total, None, "insufficient_components", None
    cap = row["total_share"]
    keys = (
        "cap_rese",
        "surplus_rese",
        "undistr_porfit",
        "special_rese",
        "oth_comp_income" if row["oth_comp_income"] is not None else "forex_differ",
        "ordin_risk_reser",
        "treasury_share",
    )
    reserve, surplus, profit, special, fx, general, treasury = [row[k] or Decimal(0) for k in keys]
    numbers = (total, cap, reserve, surplus, profit, special, fx, general, treasury)
    residual = total - (cap + reserve + surplus + profit + special + fx + general - treasury)
    v, code = abs(residual), row["ts_code"]
    par = PAR_VALUE_EXCEPTIONS.get(code, Decimal(1))
    if v <= 1:
        rule = "components_reconcile"
    elif v <= 5 and v % 1:
        rule = "sub1_rounding"
    elif v <= 50000 and v % 100 == 0 and all(abs(n) % 100 == 0 for n in numbers):
        rule = "unit_rounding"
    elif code in PAR_VALUE_EXCEPTIONS and abs(residual - cap * (par - 1)) <= 1000:
        rule = "par_value"
    elif 1 < v <= cap / 2 and v % 1 == 0 and any(abs(n) % 1 for n in (total, reserve, surplus, profit)):
        rule = "share_lag"
    else:
        rule = None
    if row.get("oth_eqt_tools_p_shr") or row.get("oth_eq_ppbond"):
        return total, None, "explicit_subinstrument", rule
    if row.get("invest_loss_unconf"):
        return total, None, "unconfirmed_investment_loss", rule
    if not rule:
        return total, None, "unreconciled_components", None
    end_shares = shares.at(code, row["end_date"])
    if rule == "share_lag":
        visible = max(row["ann_date"], row["f_ann_date"])
        pub_shares = shares.at(code, visible)
        if (
            end_shares is None
            or pub_shares is None
            or end_shares == pub_shares
            or abs(pub_shares * par - cap) > 1
            or abs(end_shares * par - cap - residual) > 1
        ):
            if bps and bps.confirms(row):
                return total, Decimal(0), "share_lag_bps_reconciled", rule
            return total, None, "unconfirmed_share_change", rule
    elif rule == "components_reconcile" and end_shares is not None:
        if min(abs(cap - end_shares), abs(cap - end_shares * par)) > max(Decimal(1000), abs(cap) * Decimal("0.001")):
            pub_shares = shares.at(code, max(row["ann_date"], row["f_ann_date"]))
            if pub_shares is not None and abs(pub_shares * par - cap) <= 1:
                if bps and bps.confirms(row):
                    return total, Decimal(0), "components_bps_reconciled", rule
                return total, None, "period_share_capital_conflict", rule
    return total, Decimal(0), rule, rule


def _normalize_balance_row(raw: dict[str, Any], source_sha: str) -> dict[str, Any] | None:
    if str(raw.get("report_type") or "") != "1":
        return None
    ann = str(raw.get("ann_date") or "").strip()
    f_ann = str(raw.get("f_ann_date") or ann).strip()
    end = str(raw.get("end_date") or "").strip()
    code = str(raw.get("ts_code") or "").strip()
    if not (code and len(end) == 8 and len(ann) == 8):
        return None
    if len(f_ann) != 8:
        f_ann = ann
    out: dict[str, Any] = {
        "ts_code": code,
        "ann_date": ann,
        "f_ann_date": f_ann,
        "end_date": end,
        "report_type": "1",
        "comp_type": str(raw.get("comp_type") or ""),
        "update_flag": str(raw.get("update_flag") or "0"),
        "source_sha256": source_sha,
    }
    for key in BALANCE_DECIMAL_KEYS:
        out[key] = _to_decimal(raw.get(key))
    return out


# ---------------------------------------------------------------------------
# Stage 1: Resumable raw data collection from Tushare Pro
# ---------------------------------------------------------------------------


def _is_a_share_code(code: str) -> bool:
    """Strictly match Shanghai/Shenzhen A-share equity codes (exclude B-shares 900/200 and BSE)."""
    if len(code) != 9:
        return False
    if code.endswith(".SH"):
        return code[:2] in ("60", "68")
    if code.endswith(".SZ"):
        return code[:2] in ("00", "30")
    return False


def _is_delisting_name(name: str | None) -> bool:
    if not name:
        return False
    return "退" in str(name)


def _cached_has_rows(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return bool(data.get("rows"))
    except Exception:
        return False


def collect_raw(
    client: TushareClient,
    raw_dir: Path,
    *,
    profile: str = "full",
    start: str = "2010-11-01",
    end: str | None = None,
    codes: list[str] | None = None,
    force: bool = False,
    refresh_financials: bool = False,
    quiet: bool = False,
) -> dict[str, Any]:
    """Collect all required Tushare tables with atomic per-partition checkpointing."""
    if profile not in ("full", "smoke30", "custom"):
        raise ValueError(f"不支持的采集配置: {profile}（可选 full / smoke30 / custom）")
    end_iso = end or default_end_date()
    start_ymd, end_ymd = _iso_to_ymd(start), _iso_to_ymd(end_iso)
    raw_dir.mkdir(parents=True, exist_ok=True)

    _log(f"正在校验内置公开核验事实包 curated_facts/ ...", quiet=quiet)
    curated_info = verify_curated_facts()
    aliases_by_code, _ = load_security_aliases()

    # 1. Trade calendar (SSE) — refresh if either start or end expanded
    cal_path = raw_dir / "meta" / "trade_cal.json"
    need_cal = force or not cal_path.is_file()
    cal_dates: list[str] = []
    if not need_cal:
        cal_cached = json.loads(cal_path.read_text(encoding="utf-8"))
        cal_dates = cal_cached.get("calendar") or []
        cached_start = cal_cached.get("start") or (cal_dates[0] if cal_dates else "")
        cached_end = cal_cached.get("end") or (cal_dates[-1] if cal_dates else "")
        if not cal_dates or start < cached_start or end_iso > cached_end:
            need_cal = True
    if need_cal:
        _log(f"拉取上交所交易日历 ({start} -> {end_iso}) ...", quiet=quiet)
        cal_rows = client.query_all(
            "trade_cal",
            {"exchange": "SSE", "start_date": start_ymd, "end_date": end_ymd, "is_open": "1"},
            "exchange,cal_date,is_open,pretrade_date",
        )
        cal_dates = sorted({_ymd_to_iso(r["cal_date"]) for r in cal_rows if _ymd_to_iso(r.get("cal_date"))})
        if not cal_dates:
            raise TushareError(f"交易日历为空 ({start} -> {end_iso})")
        _atomic_write_json(cal_path, {"start": start, "end": end_iso, "calendar": cal_dates, "rows": cal_rows})

    effective_end = cal_dates[-1]
    effective_end_ymd = _iso_to_ymd(effective_end)

    # 2. Stock basic (SSE + SZSE A-shares only, all L / D / P statuses, exclude B-shares & BSE)
    sb_path = raw_dir / "meta" / "stock_basic.json"
    if force or not sb_path.is_file() or json.loads(sb_path.read_text(encoding="utf-8")).get("end") != effective_end:
        _log("拉取沪深全量 A 股证券清单（含上市/退市/暂停，自动剔除 B 股与北交所）...", quiet=quiet)
        all_sb = {}
        for status in ("L", "D", "P"):
            rows = client.query_all("stock_basic", {"list_status": status}, STOCK_BASIC_FIELDS)
            for r in rows:
                code = str(r.get("ts_code") or "")
                if _is_a_share_code(code):
                    all_sb[code] = r
        _atomic_write_json(sb_path, {"end": effective_end, "securities": sorted(all_sb.values(), key=lambda x: x["ts_code"])})
    sb_list = [r for r in json.loads(sb_path.read_text(encoding="utf-8"))["securities"] if _is_a_share_code(str(r.get("ts_code") or ""))]
    sb_by_code = {r["ts_code"]: r for r in sb_list}

    # Resolve target universe codes
    if profile == "smoke30":
        _, target_codes, _ = load_smoke30_codes()
    elif profile == "custom":
        if not codes:
            raise ValueError("custom 模式必须提供 --codes 或 --codes-file")
        target_codes = sorted({c.strip().upper() for c in codes if c.strip()})
    else:
        target_codes = sorted(sb_by_code.keys())

    # Include any historical alias codes for targeted securities
    query_codes = set(target_codes)
    for code in list(query_codes):
        for addr in aliases_by_code.get(code, []):
            if addr.get("code"):
                query_codes.add(addr["code"])
    sorted_query_codes = sorted(query_codes)

    # 3. Benchmark indices (CSI300 000300.SH & CSI_ALL 000985.CSI if available)
    bench_dir = raw_dir / "benchmarks"
    for bench_name, ts_code in (("CSI300", "000300.SH"), ("CSI_ALL", "000985.CSI")):
        bpath = bench_dir / f"{bench_name}.json"
        if force or not bpath.is_file() or json.loads(bpath.read_text(encoding="utf-8")).get("end") != effective_end:
            _log(f"拉取基准指数 {bench_name} ({ts_code}) ...", quiet=quiet)
            try:
                brows = client.query_all(
                    "index_daily",
                    {"ts_code": ts_code, "start_date": start_ymd, "end_date": effective_end_ymd},
                    INDEX_FIELDS,
                )
            except TushareError:
                brows = []
            _atomic_write_json(bpath, {"name": bench_name, "ts_code": ts_code, "end": effective_end, "rows": brows})

    # 4. Namechange (ST & delisting-period flags and historical names)
    nc_dir = raw_dir / "namechange"
    if profile in ("smoke30", "custom"):
        for code in sorted_query_codes:
            p = nc_dir / f"{code}.json"
            if force or not p.is_file() or json.loads(p.read_text(encoding="utf-8")).get("end") != effective_end:
                rows = client.query_all("namechange", {"ts_code": code}, NAMECHANGE_FIELDS)
                _atomic_write_json(p, {"ts_code": code, "end": effective_end, "rows": rows})
    else:
        p = nc_dir / "_all.json"
        if force or not p.is_file() or json.loads(p.read_text(encoding="utf-8")).get("end") != effective_end:
            _log("拉取全市场证券更名与 ST/退市整理期历史 (namechange) ...", quiet=quiet)
            all_nc = []
            for y in range(1990, int(effective_end[:4]) + 1):
                y_rows = client.query_all(
                    "namechange",
                    {"start_date": f"{y}0101", "end_date": f"{y}1231"},
                    NAMECHANGE_FIELDS,
                )
                all_nc.extend(y_rows)
            _atomic_write_json(p, {"end": effective_end, "rows": all_nc})

    # Probe stk_limit availability once (exact exchange price limits, gracefully optional on low-tier tokens)
    stk_limit_available = True
    try:
        client.query("stk_limit", {"ts_code": "600519.SH", "start_date": "20240102", "end_date": "20240105"}, STK_LIMIT_FIELDS)
    except TushareError:
        stk_limit_available = False

    # 5. Market daily, adj_factor, daily_basic, suspend_d, stk_limit, dividend
    if profile in ("smoke30", "custom"):
        _log(f"按证券拉取 {len(sorted_query_codes)} 只标的的日线/复权因子/每日基本面/涨跌停/停牌/分红 ...", quiet=quiet)
        market_tables = [
            ("daily", "daily", DAILY_FIELDS),
            ("adj_factor", "adj_factor", ADJ_FIELDS),
            ("daily_basic", "daily_basic", DAILY_BASIC_FIELDS),
            ("suspend_d", "suspend_d", SUSPEND_FIELDS),
        ]
        if stk_limit_available:
            market_tables.append(("stk_limit", "stk_limit", STK_LIMIT_FIELDS))
        for idx, code in enumerate(sorted_query_codes, 1):
            for table, api, fields in market_tables:
                part = raw_dir / table / f"{code}.json"
                existing_meta = json.loads(part.read_text(encoding="utf-8")) if part.is_file() and not force else None
                existing_end = existing_meta.get("end") if existing_meta else None
                existing_start = existing_meta.get("start") if existing_meta else None
                if existing_end == effective_end and existing_start == start:
                    continue
                if existing_end and existing_start == start and existing_end < effective_end:
                    prev_rows = existing_meta.get("rows", [])
                    next_start = (date.fromisoformat(existing_end) + timedelta(days=1)).strftime("%Y%m%d")
                    inc_rows = client.query_all(
                        api,
                        {"ts_code": code, "start_date": next_start, "end_date": effective_end_ymd},
                        fields,
                    )
                    rows = prev_rows + inc_rows
                else:
                    rows = client.query_all(
                        api,
                        {"ts_code": code, "start_date": start_ymd, "end_date": effective_end_ymd},
                        fields,
                    )
                # Guard against freezing intraday empty responses for daily/adj/basic
                recorded_end = effective_end
                if table in ("daily", "adj_factor", "daily_basic"):
                    if not rows:
                        recorded_end = existing_end or ""
                    else:
                        max_td = max((str(r.get("trade_date") or "") for r in rows), default="")
                        if effective_end == default_end_date(close_hour=0) and max_td < effective_end_ymd:
                            recorded_end = _ymd_to_iso(max_td) or (existing_end or "")
                _atomic_write_json(part, {"ts_code": code, "start": start, "end": recorded_end, "rows": rows})

            div_part = raw_dir / "dividend" / f"{code}.json"
            if force or not div_part.is_file() or json.loads(div_part.read_text(encoding="utf-8")).get("end") != effective_end:
                drows = client.query_all("dividend", {"ts_code": code}, DIVIDEND_FIELDS)
                _atomic_write_json(div_part, {"ts_code": code, "end": effective_end, "rows": drows})

            if idx % 10 == 0 or idx == len(sorted_query_codes):
                _log(f"  行情与分红进度: {idx}/{len(sorted_query_codes)}", quiet=quiet)
    else:
        _log(f"全市场按交易日批量拉取日线/复权因子/每日基本面/涨跌停/停牌 ({len(cal_dates)} 交易日，支持断点续传) ...", quiet=quiet)
        day_tables = [
            ("daily", "daily", DAILY_FIELDS, True),
            ("adj_factor", "adj_factor", ADJ_FIELDS, True),
            ("daily_basic", "daily_basic", DAILY_BASIC_FIELDS, True),
            ("suspend_d", "suspend_d", SUSPEND_FIELDS, False),
        ]
        if stk_limit_available:
            day_tables.append(("stk_limit", "stk_limit", STK_LIMIT_FIELDS, False))
        for idx, day_iso in enumerate(cal_dates, 1):
            day_ymd = _iso_to_ymd(day_iso)
            for table, api, fields, require_nonempty in day_tables:
                part = raw_dir / table / f"day_{day_ymd}.json"
                if not force and part.is_file():
                    # Never permanently freeze an empty daily/adj/basic partition (e.g. from intraday run)
                    if not require_nonempty or _cached_has_rows(part):
                        continue
                rows = client.query_all(api, {"trade_date": day_ymd}, fields)
                if require_nonempty and not rows and part.is_file() and _cached_has_rows(part):
                    continue
                _atomic_write_json(part, {"trade_date": day_ymd, "rows": rows})
            if idx % 100 == 0 or idx == len(cal_dates):
                _log(f"  日频行情进度: {idx}/{len(cal_dates)} ({day_iso})", quiet=quiet)

        # Dividends: full per-code pull once, then fast date-based incremental pull on updates!
        div_marker = raw_dir / "dividend" / "_full_index.json"
        div_prev_end = None
        if not force and div_marker.is_file():
            div_prev_end = json.loads(div_marker.read_text(encoding="utf-8")).get("end")
        if div_prev_end is None:
            _log(f"首次全市场按证券拉取历史分红送转 ({len(sorted_query_codes)} 只，支持断点续传) ...", quiet=quiet)
            for code_idx, code in enumerate(sorted_query_codes, 1):
                div_part = raw_dir / "dividend" / f"{code}.json"
                if not force and div_part.is_file():
                    continue
                drows = client.query_all("dividend", {"ts_code": code}, DIVIDEND_FIELDS)
                _atomic_write_json(div_part, {"ts_code": code, "end": effective_end, "rows": drows})
                if code_idx % 500 == 0 or code_idx == len(sorted_query_codes):
                    _log(f"  分红进度: {code_idx}/{len(sorted_query_codes)}", quiet=quiet)
            _atomic_write_json(div_marker, {"end": effective_end, "mode": "full_per_code"})
        elif div_prev_end < effective_end:
            inc_days = [d for d in cal_dates if d > div_prev_end]
            _log(f"增量按日期拉取新增分红送转 ({div_prev_end} -> {effective_end}，{len(inc_days)} 个交易日) ...", quiet=quiet)
            inc_rows: list[dict[str, Any]] = []
            for day_iso in inc_days:
                day_ymd = _iso_to_ymd(day_iso)
                for key in ("ann_date", "imp_ann_date", "ex_date"):
                    inc_rows.extend(client.query_all("dividend", {key: day_ymd}, DIVIDEND_FIELDS))
            inc_path = raw_dir / "dividend" / f"inc_{_iso_to_ymd(div_prev_end)}_{effective_end_ymd}.json"
            _atomic_write_json(inc_path, {"from": div_prev_end, "end": effective_end, "rows": inc_rows})
            _atomic_write_json(div_marker, {"end": effective_end, "mode": "incremental"})

    # 6. Financial statements: balancesheet(_vip) + fina_indicator(_vip) for BPS
    quarters = _quarter_periods(start, effective_end)
    use_vip = profile == "full"
    if use_vip:
        probe = client.probe_permissions()
        if not probe.get("vip_financial_ok"):
            raise TushareError(
                "全市场完整构建需要 Tushare VIP 财报接口权限（balancesheet_vip / fina_indicator_vip，通常需 5000+ 积分）。"
                "若积分暂不足，可使用 --profile smoke30 模式进行 30 股端到端验证。"
            )
    if not use_vip:
        _log(f"按证券拉取 {len(sorted_query_codes)} 只标的资产负债表与每股净资产 BPS ...", quiet=quiet)
        for idx, code in enumerate(sorted_query_codes, 1):
            bs_part = raw_dir / "balancesheet" / f"code_{code}.json"
            if force or refresh_financials or not bs_part.is_file() or json.loads(bs_part.read_text(encoding="utf-8")).get("end") != effective_end:
                rows = client.query_all("balancesheet", {"ts_code": code, "report_type": "1"}, BALANCE_FIELDS)
                _atomic_write_json(bs_part, {"ts_code": code, "end": effective_end, "rows": rows})
            bps_part = raw_dir / "bps" / f"code_{code}.json"
            if force or refresh_financials or not bps_part.is_file() or json.loads(bps_part.read_text(encoding="utf-8")).get("end") != effective_end:
                rows = client.query_all("fina_indicator", {"ts_code": code}, BPS_FIELDS)
                _atomic_write_json(bps_part, {"ts_code": code, "end": effective_end, "rows": rows})
            if idx % 10 == 0 or idx == len(sorted_query_codes):
                _log(f"  单股财报进度: {idx}/{len(sorted_query_codes)}", quiet=quiet)
    else:
        _log(f"按季度拉取全市场资产负债表与 BPS ({len(quarters)} 个报告期，服务端每页 2000 自动翻页，含全量负控校验队列) ...", quiet=quiet)
        recent_cutoff = quarters[-8] if len(quarters) >= 8 else quarters[0]
        for idx, period in enumerate(quarters, 1):
            is_recent = refresh_financials or (period >= recent_cutoff)
            bs_part = raw_dir / "balancesheet" / f"q_{period}.json"
            if force or not bs_part.is_file() or (is_recent and json.loads(bs_part.read_text(encoding="utf-8")).get("end") != effective_end):
                rows = client.query_all("balancesheet_vip", {"period": period, "report_type": "1"}, BALANCE_FIELDS)
                _atomic_write_json(bs_part, {"period": period, "end": effective_end, "rows": rows})
            bps_part = raw_dir / "bps" / f"q_{period}.json"
            if force or not bps_part.is_file() or (is_recent and json.loads(bps_part.read_text(encoding="utf-8")).get("end") != effective_end):
                rows = client.query_all("fina_indicator_vip", {"period": period}, BPS_FIELDS)
                _atomic_write_json(bps_part, {"period": period, "end": effective_end, "rows": rows})
            if idx % 12 == 0 or idx == len(quarters):
                _log(f"  季度财报/BPS 进度: {idx}/{len(quarters)} ({period})", quiet=quiet)

    summary = {
        "schema": "ashare-raw-collection-v1",
        "profile": profile,
        "start": start,
        "end": effective_end,
        "calendar_days": len(cal_dates),
        "target_codes": target_codes,
        "query_codes": sorted_query_codes,
        "vip_financial": use_vip,
        "stk_limit_available": stk_limit_available,
        "quarters": quarters,
        "curated_manifest_sha256": curated_info["manifest_sha256"],
        "collected_at": datetime.now(timezone.utc).isoformat(),
        "requests_this_run": client.request_count,
    }
    _atomic_write_pretty_json(raw_dir / "collection-summary.json", summary)
    return summary


# ---------------------------------------------------------------------------
# Stage 2: Build binary & JSON precision panel from raw collection + curated_facts
# ---------------------------------------------------------------------------


def _iter_table_rows(raw_dir: Path, table: str):
    """Stream (file_sha256, row) one partition file at a time to keep RAM bounded."""
    folder = raw_dir / table
    if not folder.is_dir():
        return
    for path in sorted(folder.glob("*.json")):
        if path.name.startswith("_"):
            continue
        digest = sha256(path)
        payload = json.loads(path.read_text(encoding="utf-8"))
        for row in payload.get("rows") or []:
            yield digest, row


def _extract_nested_sids(obj: Any, out: set[str]) -> None:
    """Recursively collect security_id fields from nested curated corporate action objects."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ("security_id", "assigned_security_id", "source_security_id", "target_security_id") and isinstance(v, str) and v:
                out.add(v)
            elif isinstance(v, (dict, list)):
                _extract_nested_sids(v, out)
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, (dict, list)):
                _extract_nested_sids(item, out)


def _normalize_dividends(
    raw_dir: Path,
    sec_by_code: dict[str, dict[str, Any]],
    corp_curated: dict[str, Any],
    *,
    calendar: list[str],
    start_iso: str,
    end_iso: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Normalize Tushare dividend rows with strict corporate_model.py invariants.

    Returns ``(distributions, exclusions, issues)``. Any anomalous or date-inverted
    raw dividend row is quarantined into ``issues`` rather than crashing ``Corporate``.
    """
    exclusions = corp_curated.get("reviewed_distribution_exclusions") or []
    excluded_keys: set[tuple[str, str]] = set()
    for ex in exclusions:
        orig = ex.get("original_event") if isinstance(ex.get("original_event"), dict) else {}
        facts = ex.get("facts") if isinstance(ex.get("facts"), dict) else {}
        sid = ex.get("security_id") or orig.get("security_id") or facts.get("assigned_security_id") or facts.get("security_id")
        ed = ex.get("ex_date") or orig.get("ex_date") or facts.get("ex_date")
        if sid and ed:
            excluded_keys.add((str(sid), str(ed)))

    # Index reviewed corporate price/terms corrections by (security_id, ex_date),
    # supporting both nested {"expected": {...}, "quotes": {...}} and flat dicts.
    reviews_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for rev in corp_curated.get("corporate_price_reviews") or []:
        exp = rev.get("expected") if isinstance(rev.get("expected"), dict) else {}
        sid = rev.get("security_id") or exp.get("security_id")
        ed = rev.get("ex_date") or exp.get("ex_date")
        if sid and ed:
            merged_rev = dict(exp)
            for k in ("cash_gross_per_share", "bonus_ratio", "record_date", "pay_date", "share_available_date", "implementation_announcement_date"):
                if rev.get(k) is not None:
                    merged_rev[k] = rev[k]
            reviews_by_key[(str(sid), str(ed))] = merged_rev

    def _prev_trading_day(ex_iso: str) -> str | None:
        pos = bisect_right(calendar, ex_iso) - 1
        if pos >= 0 and calendar[pos] == ex_iso:
            pos -= 1
        return calendar[pos] if pos >= 0 else None

    by_econ_key: dict[tuple[str, str, str], tuple[tuple[str, str, int], dict[str, Any]]] = {}
    issues: list[dict[str, Any]] = []
    seen_issue_keys: set[tuple[str, str, str]] = set()

    def _quarantine(sid: str, code: str, ex_date: str, reason: str, raw_row: dict[str, Any], digest: str) -> None:
        ikey = (sid, ex_date, reason)
        if ikey in seen_issue_keys:
            return
        seen_issue_keys.add(ikey)
        issues.append(
            {
                "issue_id": "v04-ca-issue-" + hashlib.sha256(canonical([sid, ex_date, reason]).encode()).hexdigest()[:24],
                "security_id": sid,
                "code": code,
                "ex_date": ex_date,
                "reason": reason,
                "status": "quarantined_raw_dividend",
                "source_refs": [digest],
                "raw_dates": {
                    "record_date": raw_row.get("record_date"),
                    "ex_date": raw_row.get("ex_date"),
                    "pay_date": raw_row.get("pay_date"),
                    "div_listdate": raw_row.get("div_listdate"),
                    "imp_ann_date": raw_row.get("imp_ann_date"),
                    "ann_date": raw_row.get("ann_date"),
                },
            }
        )

    for digest, r in _iter_table_rows(raw_dir, "dividend"):
        code = str(r.get("ts_code") or "")
        sec = sec_by_code.get(code)
        if sec is None:
            continue
        if str(r.get("div_proc") or "").strip() != "实施":
            continue
        ex_date = _ymd_to_iso(r.get("ex_date"))
        if not ex_date or ex_date < start_iso or ex_date > end_iso:
            continue
        sid = sec["security_id"]
        if (sid, ex_date) in excluded_keys:
            continue
        cash = _to_decimal(r.get("cash_div_tax"))
        if cash is None:
            cash = _to_decimal(r.get("cash_div")) or Decimal(0)
        bonus = _to_decimal(r.get("stk_div"))
        if bonus is None:
            bo = _to_decimal(r.get("stk_bo_rate")) or Decimal(0)
            co = _to_decimal(r.get("stk_co_rate")) or Decimal(0)
            bonus = bo + co
        if cash == 0 and bonus == 0:
            continue

        rec = _ymd_to_iso(r.get("record_date"))
        pay = _ymd_to_iso(r.get("pay_date")) if cash > 0 else None
        list_d = _ymd_to_iso(r.get("div_listdate")) if bonus > 0 else None
        ann = _ymd_to_iso(r.get("ann_date"))
        imp_ann = _ymd_to_iso(r.get("imp_ann_date")) or ann or ex_date

        rev = reviews_by_key.get((sid, ex_date))
        if rev:
            if rev.get("cash_gross_per_share") is not None:
                parsed_c = _to_decimal(rev["cash_gross_per_share"])
                if parsed_c is not None:
                    cash = parsed_c
            if rev.get("bonus_ratio") is not None:
                parsed_b = _to_decimal(rev["bonus_ratio"])
                if parsed_b is not None:
                    bonus = parsed_b
            if rev.get("record_date"):
                rec = _ymd_to_iso(rev["record_date"]) or rec
            if rev.get("pay_date") and cash > 0:
                pay = _ymd_to_iso(rev["pay_date"]) or pay
            if rev.get("share_available_date") and bonus > 0:
                list_d = _ymd_to_iso(rev["share_available_date"]) or list_d
            if rev.get("implementation_announcement_date"):
                imp_ann = _ymd_to_iso(rev["implementation_announcement_date"]) or imp_ann

        # Enforce all audit/rebuild/corporate_model.py:84-99 invariants before emitting
        if cash < 0 or bonus < 0:
            _quarantine(sid, code, ex_date, "negative_cash_or_bonus", r, digest)
            continue
        if not rec or rec >= ex_date:
            derived_rec = _prev_trading_day(ex_date)
            if derived_rec and derived_rec < ex_date:
                rec = derived_rec
            else:
                _quarantine(sid, code, ex_date, "invalid_record_date_ge_ex_date", r, digest)
                continue
        if imp_ann and imp_ann > ex_date:
            if ann and ann <= ex_date:
                imp_ann = ann
            else:
                _quarantine(sid, code, ex_date, "implementation_announcement_after_ex_date", r, digest)
                continue
        if cash > 0:
            if pay and pay < ex_date:
                pay = ex_date
            pay = pay or ex_date
        else:
            pay = None
        if bonus > 0:
            if list_d and list_d < ex_date:
                list_d = ex_date
            list_d = list_d or ex_date
        else:
            list_d = None

        event_id = "v04-ca-" + hashlib.sha256(canonical([sid, rec, ex_date, "distribution"]).encode()).hexdigest()
        event = {
            "event_id": event_id,
            "security_id": sid,
            "code": code,
            "kind": "distribution",
            "ex_date": ex_date,
            "record_date": rec,
            "pay_date": pay,
            "share_available_date": list_d,
            "retained_ratio": "1",
            "announced_date": imp_ann,
            "announcement_date": ann,
            "implementation_announcement_date": imp_ann,
            "cash_gross_per_share": str(cash),
            "bonus_ratio": str(bonus),
            "source_refs": [digest],
        }
        rank = (imp_ann or "", ann or "", int(pay is not None) + int(list_d is not None))
        ek = (sid, rec, ex_date)
        prev = by_econ_key.get(ek)
        if prev is None or rank >= prev[0]:
            by_econ_key[ek] = (rank, event)

    distributions = [item[1] for item in by_econ_key.values()]
    distributions.sort(key=lambda x: (x["ex_date"], x["security_id"], x["event_id"]))
    issues.sort(key=lambda x: (x["ex_date"], x["security_id"], x["issue_id"]))
    return distributions, exclusions, issues


def build_panel_from_raw(
    raw_dir: Path,
    out_dir: Path,
    *,
    quiet: bool = False,
) -> dict[str, Any]:
    """Compile raw Tushare cache + bundled curated_facts into a frozen precision panel."""
    summary_path = raw_dir / "collection-summary.json"
    if not summary_path.is_file():
        raise FileNotFoundError(f"缺少原始采集摘要文件: {summary_path}")
    raw_summary = json.loads(summary_path.read_text(encoding="utf-8"))
    profile = raw_summary["profile"]
    calendar = json.loads((raw_dir / "meta" / "trade_cal.json").read_text(encoding="utf-8"))["calendar"]
    cal_ymd = [_iso_to_ymd(d) for d in calendar]
    cal_int = np.array([int(y) for y in cal_ymd], dtype=np.int32)
    day_to_idx = {y: i for i, y in enumerate(cal_ymd)}

    _log(f"加载并校验内置核验事实包 curated_facts/ ...", quiet=quiet)
    curated_info = verify_curated_facts()
    issuer_rows_by_code, issuer_info = load_issuer_equity_supplements()
    corp_curated, corp_curated_sha = load_corporate_curated_facts()
    rule_catalog, rules_sha = load_historical_rule_catalog()
    aliases_by_code, aliases_sha = load_security_aliases()
    delisted_facts, delisted_sha = load_delisted_share_facts()

    # Build securities metadata list
    sb_all = json.loads((raw_dir / "meta" / "stock_basic.json").read_text(encoding="utf-8"))["securities"]
    sb_by_code = {r["ts_code"]: r for r in sb_all}
    target_codes = sorted(set(raw_summary["target_codes"]))

    # Load namechange history
    namechange_by_code: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for _, row in _iter_table_rows(raw_dir, "namechange"):
        c = str(row.get("ts_code") or "")
        if c:
            namechange_by_code[c].append(row)

    canonical_sids = load_canonical_security_ids()
    securities: list[dict[str, Any]] = []
    sec_by_code: dict[str, dict[str, Any]] = {}
    alias_to_primary: dict[str, tuple[str, str, str]] = {}
    for code in target_codes:
        sb = sb_by_code.get(code)
        if not sb:
            continue
        list_date = _ymd_to_iso(sb.get("list_date")) or "1990-12-19"
        delist_date = _ymd_to_iso(sb.get("delist_date"))
        exchange, board = _classify_board(code, sb.get("market"))
        sid = _security_id(code, list_date, canonical_sids)
        nc_rows = sorted(namechange_by_code.get(code, []), key=lambda x: str(x.get("start_date") or ""))
        name_history = [
            {
                "name": str(r.get("name") or ""),
                "start_date": str(r.get("start_date") or _iso_to_ymd(list_date)),
                "end_date": str(r["end_date"]) if r.get("end_date") else None,
            }
            for r in nc_rows
            if r.get("name")
        ]
        aliases_names = sorted({r["name"] for r in name_history} | {str(sb.get("name") or "")} - {""})
        provider_addrs = aliases_by_code.get(code) or [
            {"code": code, "start": list_date, "end": delist_date}
        ]
        for addr in provider_addrs:
            acode = addr.get("code")
            if acode and acode != code:
                alias_to_primary[acode] = (
                    code,
                    _iso_to_ymd(addr.get("start") or "1900-01-01"),
                    _iso_to_ymd(addr.get("end") or "9999-12-31"),
                )
        end_excl = (date.fromisoformat(delist_date or calendar[-1]) + timedelta(days=1)).isoformat()
        sec_obj = {
            "security_id": sid,
            "code": code,
            "market": exchange,
            "board": board,
            "list_date": list_date,
            "delist_date": delist_date,
            "name": str(sb.get("name") or ""),
            "aliases": aliases_names,
            "name_history": name_history,
            "provider_addresses": provider_addrs,
            "membership_intervals": [
                {
                    "start": list_date,
                    "end_exclusive": end_excl,
                    "status": "known",
                    "reason": "Tushare dated listing roster",
                }
            ],
        }
        securities.append(sec_obj)
        sec_by_code[code] = sec_obj

    securities.sort(key=lambda x: x["security_id"])
    code_to_ordinal = {s["code"]: i for i, s in enumerate(securities)}

    def _map_code(code: str, day_ymd: str) -> str | None:
        if code in code_to_ordinal:
            return code
        if code in alias_to_primary:
            primary, astart, aend = alias_to_primary[code]
            if astart <= day_ymd <= aend and primary in code_to_ordinal:
                return primary
        return None

    _log(f"两阶段流式索引行情、复权因子、涨跌停、每日基本面与停牌 ({len(securities)} 只证券 x {len(calendar)} 日) ...", quiet=quiet)

    n_sec = len(securities)
    n_days = len(calendar)
    first_d_arr = np.full(n_sec, n_days, dtype=np.int32)
    last_daily_arr = np.full(n_sec, -1, dtype=np.int32)

    # Pass 1: Stream daily/*.json once to measure exact [first_d, last_d] per security (O(N_sec) RAM)
    for _, row in _iter_table_rows(raw_dir, "daily"):
        d_ymd = str(row.get("trade_date") or "")
        d_idx = day_to_idx.get(d_ymd)
        if d_idx is None:
            continue
        if _price_i32(row.get("close")) <= 0:
            continue
        pcode = _map_code(str(row.get("ts_code") or ""), d_ymd)
        if pcode is None:
            continue
        o_idx = code_to_ordinal[pcode]
        if d_idx < first_d_arr[o_idx]:
            first_d_arr[o_idx] = d_idx
        if d_idx > last_daily_arr[o_idx]:
            last_daily_arr[o_idx] = d_idx

    last_d_arr = np.full(n_sec, -1, dtype=np.int32)
    sec_offset = np.zeros(n_sec + 1, dtype=np.int64)
    for ordinal, sec in enumerate(securities):
        if last_daily_arr[ordinal] < 0:
            sec_offset[ordinal + 1] = sec_offset[ordinal]
            continue
        f_d = int(first_d_arr[ordinal])
        l_d = n_days - 1
        delist_ymd = _iso_to_ymd(sec["delist_date"]) if sec.get("delist_date") else None
        if delist_ymd:
            pos = bisect_right(cal_ymd, delist_ymd) - 1
            if pos >= 0:
                l_d = min(l_d, pos)
        if l_d < f_d:
            l_d = int(last_daily_arr[ordinal])
        last_d_arr[ordinal] = l_d
        sec_offset[ordinal + 1] = sec_offset[ordinal] + (l_d - f_d + 1)

    nrows = int(sec_offset[n_sec])
    if nrows <= 0:
        raise ValueError("未能从原始采集目录中构建出任何有效证券行")

    def _row_pos(pcode: str, d_idx: int) -> int | None:
        o_idx = code_to_ordinal.get(pcode)
        if o_idx is None:
            return None
        f_d = int(first_d_arr[o_idx])
        l_d = int(last_d_arr[o_idx])
        if d_idx < f_d or d_idx > l_d:
            return None
        return int(sec_offset[o_idx] + (d_idx - f_d))

    # Pre-allocate flat typed NumPy arrays directly (eliminates 35-65 GB Python dict overhead)
    sid_a = np.empty(nrows, dtype=np.int16)
    date_a = np.empty(nrows, dtype=np.int16)
    for ordinal in range(n_sec):
        s0, s1 = int(sec_offset[ordinal]), int(sec_offset[ordinal + 1])
        if s1 > s0:
            sid_a[s0:s1] = ordinal
            date_a[s0:s1] = np.arange(int(first_d_arr[ordinal]), int(last_d_arr[ordinal]) + 1, dtype=np.int16)

    has_bar_a = np.zeros(nrows, dtype=np.int8)
    open_a = np.zeros(nrows, dtype=np.int32)
    high_a = np.zeros(nrows, dtype=np.int32)
    low_a = np.zeros(nrows, dtype=np.int32)
    close_a = np.zeros(nrows, dtype=np.int32)
    pref_a = np.zeros(nrows, dtype=np.int32)
    lim_up_a = np.zeros(nrows, dtype=np.int32)
    lim_dn_a = np.zeros(nrows, dtype=np.int32)
    stk_up_a = np.zeros(nrows, dtype=np.int32)
    stk_dn_a = np.zeros(nrows, dtype=np.int32)
    vol_a = np.zeros(nrows, dtype=np.int64)
    amt_a = np.zeros(nrows, dtype=np.int64)
    susp_a = np.zeros(nrows, dtype=np.int8)
    explicit_susp_a = np.zeros(nrows, dtype=np.int8)
    st_a = np.zeros(nrows, dtype=np.int8)
    delist_a = np.zeros(nrows, dtype=np.int8)
    adj_units = np.zeros(nrows, dtype=np.int32)

    db_obs = np.zeros(nrows, dtype=np.int8)
    total_mv_a = np.full(nrows, np.nan, dtype=np.float64)
    circ_mv_a = np.full(nrows, np.nan, dtype=np.float64)
    # 3 = "none" (matches audit/rebuild/convert2.py:52,96 and signals.py:116-117)
    circ_mv_unit_a = np.full(nrows, 3, dtype=np.int8)
    total_share_a = np.full(nrows, np.nan, dtype=np.float64)
    float_share_a = np.full(nrows, np.nan, dtype=np.float64)
    free_share_a = np.full(nrows, np.nan, dtype=np.float64)
    turn_a = np.full(nrows, np.nan, dtype=np.float64)
    turn_f_a = np.full(nrows, np.nan, dtype=np.float64)
    vol_ratio_a = np.full(nrows, np.nan, dtype=np.float64)
    pe_a = np.full(nrows, np.nan, dtype=np.float64)
    pe_ttm_a = np.full(nrows, np.nan, dtype=np.float64)
    pb_a = np.full(nrows, np.nan, dtype=np.float64)
    ps_a = np.full(nrows, np.nan, dtype=np.float64)
    ps_ttm_a = np.full(nrows, np.nan, dtype=np.float64)
    dv_a = np.full(nrows, np.nan, dtype=np.float64)
    dv_ttm_a = np.full(nrows, np.nan, dtype=np.float64)
    price_limit_status_a = np.zeros(nrows, dtype=np.int32)

    # Pass 2: Stream daily, adj_factor, stk_limit, daily_basic, suspend_d directly into flat arrays
    for _, row in _iter_table_rows(raw_dir, "daily"):
        d_ymd = str(row.get("trade_date") or "")
        d_idx = day_to_idx.get(d_ymd)
        if d_idx is None:
            continue
        pcode = _map_code(str(row.get("ts_code") or ""), d_ymd)
        if pcode is None:
            continue
        pos = _row_pos(pcode, d_idx)
        if pos is None:
            continue
        c_i = _price_i32(row.get("close"))
        if c_i <= 0:
            continue
        o_i = _price_i32(row.get("open"))
        h_i = _price_i32(row.get("high"))
        l_i = _price_i32(row.get("low"))
        pc_i = _price_i32(row.get("pre_close"))
        v_f = _to_float(row.get("vol"))
        a_f = _to_float(row.get("amount"))
        has_bar_a[pos] = 1
        open_a[pos] = o_i if o_i > 0 else c_i
        high_a[pos] = h_i if h_i > 0 else c_i
        low_a[pos] = l_i if l_i > 0 else c_i
        close_a[pos] = c_i
        pref_a[pos] = pc_i
        vol_a[pos] = int(round(v_f * 100.0 * PRICE_SCALE)) if np.isfinite(v_f) and v_f > 0 else 0
        amt_a[pos] = int(round(a_f * 1000.0 * PRICE_SCALE)) if np.isfinite(a_f) and a_f > 0 else 0

    for _, row in _iter_table_rows(raw_dir, "adj_factor"):
        d_ymd = str(row.get("trade_date") or "")
        d_idx = day_to_idx.get(d_ymd)
        if d_idx is None:
            continue
        pcode = _map_code(str(row.get("ts_code") or ""), d_ymd)
        if pcode is None:
            continue
        pos = _row_pos(pcode, d_idx)
        if pos is None:
            continue
        u = _adj_unit_i32(row.get("adj_factor"))
        if u > 0:
            adj_units[pos] = u

    for _, row in _iter_table_rows(raw_dir, "stk_limit"):
        d_ymd = str(row.get("trade_date") or "")
        d_idx = day_to_idx.get(d_ymd)
        if d_idx is None:
            continue
        pcode = _map_code(str(row.get("ts_code") or ""), d_ymd)
        if pcode is None:
            continue
        pos = _row_pos(pcode, d_idx)
        if pos is None:
            continue
        up_i = _price_i32(row.get("up_limit"))
        dn_i = _price_i32(row.get("down_limit"))
        if up_i > 0 and dn_i > 0:
            stk_up_a[pos] = up_i
            stk_dn_a[pos] = dn_i

    extra_share_points: dict[str, dict[int, float]] = defaultdict(dict)
    for _, row in _iter_table_rows(raw_dir, "daily_basic"):
        d_ymd = str(row.get("trade_date") or "")
        d_idx = day_to_idx.get(d_ymd)
        if d_idx is None:
            continue
        raw_code = str(row.get("ts_code") or "")
        pcode = _map_code(raw_code, d_ymd)
        pos = _row_pos(pcode, d_idx) if pcode is not None else None
        if pos is None:
            ts_val = _to_float(row.get("total_share"))
            if np.isfinite(ts_val) and ts_val > 0:
                extra_share_points[raw_code][d_idx] = ts_val * 10000.0
            continue
        db_obs[pos] = 1
        ts_v = _to_float(row.get("total_share"))
        fs_v = _to_float(row.get("float_share"))
        frs_v = _to_float(row.get("free_share"))
        tmv_v = _to_float(row.get("total_mv"))
        cmv_v = _to_float(row.get("circ_mv"))
        if np.isfinite(ts_v):
            total_share_a[pos] = ts_v * 10000.0
        if np.isfinite(fs_v):
            float_share_a[pos] = fs_v * 10000.0
        if np.isfinite(frs_v):
            free_share_a[pos] = frs_v * 10000.0
        if np.isfinite(tmv_v):
            total_mv_a[pos] = tmv_v * 10000.0
        if np.isfinite(cmv_v):
            circ_mv_a[pos] = cmv_v
            circ_mv_unit_a[pos] = 0
        turn_a[pos] = _to_float(row.get("turnover_rate"))
        turn_f_a[pos] = _to_float(row.get("turnover_rate_f"))
        vol_ratio_a[pos] = _to_float(row.get("volume_ratio"))
        pe_a[pos] = _to_float(row.get("pe"))
        pe_ttm_a[pos] = _to_float(row.get("pe_ttm"))
        pb_a[pos] = _to_float(row.get("pb"))
        ps_a[pos] = _to_float(row.get("ps"))
        ps_ttm_a[pos] = _to_float(row.get("ps_ttm"))
        dv_a[pos] = _to_float(row.get("dv_ratio"))
        dv_ttm_a[pos] = _to_float(row.get("dv_ttm"))

    for _, row in _iter_table_rows(raw_dir, "suspend_d"):
        d_ymd = str(row.get("trade_date") or "")
        d_idx = day_to_idx.get(d_ymd)
        if d_idx is None:
            continue
        if str(row.get("suspend_type") or "").upper() == "R":
            continue
        pcode = _map_code(str(row.get("ts_code") or ""), d_ymd)
        if pcode is None:
            continue
        pos = _row_pos(pcode, d_idx)
        if pos is not None:
            explicit_susp_a[pos] = 1

    # Corporate actions (strictly validated against corporate_model.py invariants)
    distributions, exclusions, dividend_issues = _normalize_dividends(
        raw_dir,
        sec_by_code,
        corp_curated,
        calendar=calendar,
        start_iso=calendar[0],
        end_iso=calendar[-1],
    )
    ex_dates_by_sid: dict[str, set[str]] = defaultdict(set)
    for ev in distributions:
        ex_dates_by_sid[ev["security_id"]].add(ev["ex_date"])

    # Filter curated corporate events to active securities (recursively inspecting nested dicts!)
    active_sids = {s["security_id"] for s in securities}
    legacy_sid_remap = {}
    if "600102.SH" in sec_by_code:
        legacy_sid_remap["CN_A_SH_600102_19970828"] = sec_by_code["600102.SH"]["security_id"]

    def _remap_event(obj: Any) -> Any:
        if not legacy_sid_remap:
            return obj
        if isinstance(obj, dict):
            return {
                k: (legacy_sid_remap.get(v, v) if k in ("security_id", "assigned_security_id", "source_security_id", "target_security_id") and isinstance(v, str) else _remap_event(v))
                for k, v in obj.items()
            }
        if isinstance(obj, list):
            return [_remap_event(item) for item in obj]
        return obj

    def _filter_events(items: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
        if not items:
            return []
        kept = []
        for raw_it in items:
            it = _remap_event(raw_it)
            sids_in_event: set[str] = set()
            _extract_nested_sids(it, sids_in_event)
            if sids_in_event and sids_in_event.issubset(active_sids):
                kept.append(it)
        return kept

    corporate_payload = {
        "distributions": distributions,
        "share_exchanges": _filter_events(corp_curated.get("share_exchanges")),
        "share_transfers": _filter_events(corp_curated.get("share_transfers")),
        "issues": dividend_issues,
        "corporate_price_reviews": _filter_events(corp_curated.get("corporate_price_reviews")),
        "resolved_entitlement_reviews": _filter_events(corp_curated.get("resolved_entitlement_reviews")),
        "reviewed_distribution_exclusions": _filter_events(exclusions),
        "merged_event_evidence": _filter_events(corp_curated.get("merged_event_evidence")),
    }

    # Build ShareHistory directly from flat total_share_a slices + any non-universe extra streams
    _log("运行五类会计勾稽 + BPS 旁证 + 1,302 条发行人补证与遮蔽负控校验 ...", quiet=quiet)
    share_streams: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    for ordinal, sec in enumerate(securities):
        s0, s1 = int(sec_offset[ordinal]), int(sec_offset[ordinal + 1])
        if s1 <= s0:
            continue
        ts_slice = total_share_a[s0:s1]
        valid = np.isfinite(ts_slice) & (ts_slice > 0)
        if np.any(valid):
            ds_arr = date_a[s0:s1][valid].astype(np.int32)
            vs_arr = ts_slice[valid]
            share_streams[sec["code"]] = (ds_arr, vs_arr)
    for scode, pts in extra_share_points.items():
        if pts and scode not in share_streams:
            ds_arr = np.array(sorted(pts.keys()), dtype=np.int32)
            vs_arr = np.array([pts[i] for i in ds_arr], dtype=np.float64)
            share_streams[scode] = (ds_arr, vs_arr)
    extra_share_points.clear()
    shares_helper = InMemoryShareHistory(cal_ymd, share_streams)

    bps_rows_map: dict[tuple[str, str, str], set[Decimal]] = defaultdict(set)
    for _, row in _iter_table_rows(raw_dir, "bps"):
        bps_val = _to_decimal(row.get("bps"))
        if bps_val is not None:
            key = (str(row.get("ts_code") or ""), str(row.get("end_date") or ""), str(row.get("ann_date") or ""))
            bps_rows_map[key].add(bps_val)
    bps_helper = InMemoryBPS(bps_rows_map)

    bs_by_code: dict[str, list[dict[str, Any]]] = defaultdict(list)
    total_bs_rows = 0
    for digest, raw in _iter_table_rows(raw_dir, "balancesheet"):
        norm = _normalize_balance_row(raw, digest)
        if norm is not None:
            bs_by_code[norm["ts_code"]].append(norm)
            total_bs_rows += 1

    # Merge bundled 1,302 CNINFO issuer-verified equity supplements
    for icode, irows in issuer_rows_by_code.items():
        if profile == "full" or icode in code_to_ordinal or icode in bs_by_code:
            bs_by_code[icode].extend(irows)

    # Run masked negative-control check across all known-positive other_equity rows
    controls_counter = Counter()
    raw_hits = Counter()
    guarded_hits = Counter()
    checked_errors: list[list[str]] = []

    def _resolve_equity(row: dict[str, Any]):
        if "issuer_status" in row:
            return row["total_hldr_eqy_exc_min_int"], row["oth_eqt_tools"], row["issuer_status"]
        return evaluate_equity_row(row, shares_helper, bps=bps_helper)[:3]

    timelines: dict[str, list[dict[str, Any]]] = {}
    assets_timelines: dict[str, list[tuple[int, int, int, float, float]]] = {}
    equity_states = Counter()

    for bcode, rows in bs_by_code.items():
        # Run negative control across every known positive other-equity row in our universe
        for row in rows:
            other = row["oth_eqt_tools"]
            if "issuer_status" in row or other is None or other <= 0:
                continue
            # In smoke30 mode, only test stocks whose share history we actually downloaded
            if profile != "full" and bcode not in share_streams:
                continue
            controls_counter["known_positive"] += 1
            _, guessed, why, raw_rule = evaluate_equity_row(row, shares_helper, masked=True, bps=bps_helper)
            if raw_rule:
                raw_hits[raw_rule] += 1
                if why not in ("explicit_subinstrument", "unconfirmed_investment_loss"):
                    guarded_hits[raw_rule] += 1
            if guessed == 0:
                checked_errors.append([bcode, row["end_date"], str(other), why])

        if bcode not in code_to_ordinal:
            continue

        seq, _ = equity_timeline(rows, component_resolver=_resolve_equity, keep_verified=True)
        timelines[bcode] = seq
        for v in seq:
            equity_states.update(v["ordinary_equity_evidence"])

        # Also construct PIT total_assets / total_liability timeline
        by_eff: dict[tuple[str, str], dict[str, Any]] = {}
        for r in rows:
            if "issuer_status" in r:
                continue
            eff = max(r["ann_date"], r["f_ann_date"])
            k = (eff, r["end_date"])
            prev = by_eff.get(k)
            if prev is None or str(r.get("update_flag") or "0") >= str(prev.get("update_flag") or "0"):
                by_eff[k] = r
        ordered_fin = sorted(by_eff.values(), key=lambda x: (max(x["ann_date"], x["f_ann_date"]), x["end_date"]))
        best_end = ""
        atl: list[tuple[int, int, int, float, float]] = []
        for r in ordered_fin:
            if r["end_date"] < best_end:
                continue
            best_end = r["end_date"]
            eff_int = int(max(r["ann_date"], r["f_ann_date"]))
            ta = float(r["total_assets"]) if r.get("total_assets") is not None else float("nan")
            tl = float(r["total_liab"]) if r.get("total_liab") is not None else float("nan")
            atl.append((eff_int, eff_int, int(r["end_date"]), ta, tl))
        assets_timelines[bcode] = atl

    if checked_errors:
        raise ValueError(f"权益规则未通过遮蔽负控红线（必须为 0 误置零）: {checked_errors[:5]}")

    negative_control_report = {
        "known_positive": int(controls_counter["known_positive"]),
        "raw_rule_false_positives": dict(raw_hits),
        "after_subinstrument_checks": dict(guarded_hits),
        "accepted_false_positives": len(checked_errors),
        "errors": checked_errors,
    }

    # Pass 3: Per-security post-processing directly in pre-allocated flat NumPy arrays
    _log("组装二进制面板 bars.npz 与 day_index.npz ...", quiet=quiet)
    peq_a = np.full(nrows, np.nan, dtype=np.float64)
    oeq_a = np.full(nrows, np.nan, dtype=np.float64)
    eq_pub_a = np.zeros(nrows, dtype=np.int32)
    eq_per_a = np.zeros(nrows, dtype=np.int32)
    fpb_obs_a = np.zeros(nrows, dtype=np.int8)
    ta_a = np.full(nrows, np.nan, dtype=np.float64)
    tl_a = np.full(nrows, np.nan, dtype=np.float64)
    fin_pub_a = np.zeros(nrows, dtype=np.int32)
    fin_per_a = np.zeros(nrows, dtype=np.int32)
    fin_obs_a = np.zeros(nrows, dtype=np.int8)

    halt_carried = 0
    for ordinal, sec in enumerate(securities):
        s0, s1 = int(sec_offset[ordinal]), int(sec_offset[ordinal + 1])
        if s1 <= s0:
            continue
        code = sec["code"]
        sid_str = sec["security_id"]
        board = sec["board"]
        list_ymd = _iso_to_ymd(sec["list_date"])
        delist_ymd = _iso_to_ymd(sec["delist_date"]) if sec.get("delist_date") else None
        sec_ex_dates = ex_dates_by_sid.get(sid_str, set())

        d_indices = date_a[s0:s1]
        n = s1 - s0
        sday = cal_int[d_indices]

        # Precompute ST & delisting-consolidation flags per day from name_history & delist_date
        st_slice = st_a[s0:s1]
        delist_slice = delist_a[s0:s1]
        nh = sec.get("name_history") or []
        if nh:
            for h in nh:
                start_i = int(str(h.get("start_date") or list_ymd).replace("-", ""))
                end_i = int(str(h["end_date"]).replace("-", "")) if h.get("end_date") else 99991231
                mask = (sday >= start_i) & (sday <= end_i)
                if _is_st_name(h.get("name")):
                    st_slice[mask] = 1
                if _is_delisting_name(h.get("name")):
                    delist_slice[mask] = 1
        else:
            if _is_st_name(sec.get("name")):
                st_slice[:] = 1
            if _is_delisting_name(sec.get("name")):
                delist_slice[:] = 1
        if delist_ymd:
            delist_slice[sday >= int(delist_ymd)] = 1

        last_close_i32 = 0
        last_close_dec = Decimal(0)
        for j in range(n):
            pos = s0 + j
            di = int(d_indices[j])
            day_iso = calendar[di]
            if has_bar_a[pos]:
                c_i = int(close_a[pos])
                pc_i = int(pref_a[pos])
                pc_dec = Decimal(pc_i) / Decimal(PRICE_SCALE) if pc_i > 0 else last_close_dec
                if stk_up_a[pos] > 0 and stk_dn_a[pos] > 0:
                    lim_up_a[pos] = stk_up_a[pos]
                    lim_dn_a[pos] = stk_dn_a[pos]
                elif pc_dec > 0:
                    lu, ld = _compute_price_limit(pc_dec, board, bool(st_slice[j]), day_iso)
                    lim_up_a[pos], lim_dn_a[pos] = lu, ld
                susp_a[pos] = 1 if (vol_a[pos] == 0 and explicit_susp_a[pos]) else 0
                last_close_i32 = c_i
                last_close_dec = Decimal(c_i) / Decimal(PRICE_SCALE)
            else:
                susp_a[pos] = 1
                open_a[pos] = high_a[pos] = low_a[pos] = close_a[pos] = last_close_i32
                pref_a[pos] = last_close_i32
                if stk_up_a[pos] > 0 and stk_dn_a[pos] > 0:
                    lim_up_a[pos] = stk_up_a[pos]
                    lim_dn_a[pos] = stk_dn_a[pos]
                elif last_close_dec > 0:
                    lu, ld = _compute_price_limit(last_close_dec, board, bool(st_slice[j]), day_iso)
                    lim_up_a[pos], lim_dn_a[pos] = lu, ld

            if adj_units[pos] == 0 and j > 0 and susp_a[pos] == 1 and day_iso not in sec_ex_dates and adj_units[pos - 1] > 0:
                adj_units[pos] = adj_units[pos - 1]
                halt_carried += 1

            if lim_up_a[pos] <= 0 or lim_dn_a[pos] <= 0:
                price_limit_status_a[pos] = 1

        # Apply delisted share facts if any
        for item in delisted_facts.get(code, []):
            tick = int(item["date"].replace("-", ""))
            local_p = int(np.searchsorted(sday, tick))
            if local_p < n and sday[local_p] == tick:
                pos = s0 + local_p
                if close_a[pos] > 0 and vol_a[pos] > 0:
                    if item.get("total_share") is not None and not np.isfinite(total_share_a[pos]):
                        total_share_a[pos] = float(item["total_share"])
                    if item.get("float_share") is not None and not np.isfinite(float_share_a[pos]):
                        float_share_a[pos] = float(item["float_share"])
                    if item.get("total_mv") is not None and not np.isfinite(total_mv_a[pos]):
                        total_mv_a[pos] = float(item["total_mv"])
                    if item.get("circ_mv") is not None and not np.isfinite(circ_mv_a[pos]):
                        circ_mv_a[pos] = float(item["circ_mv"])
                        circ_mv_unit_a[pos] = 2

        # PIT ordinary equity timeline (strictly effective_date < sday)
        seq = timelines.get(code, [])
        if seq:
            pub_days = np.array([int(v["effective_date"]) for v in seq], dtype=np.int32)
            ix = np.searchsorted(pub_days, sday, side="left") - 1
            chosen = ix >= 0
            if np.any(chosen):
                peq_vals = np.array([np.nan if v["parent_equity"] is None else float(v["parent_equity"]) for v in seq], dtype=np.float64)
                oeq_vals = np.array([np.nan if v["other_equity_instruments"] is None else float(v["other_equity_instruments"]) for v in seq], dtype=np.float64)
                pub_vals = np.array([int(v["published_date"] or 0) for v in seq], dtype=np.int32)
                per_vals = np.array([int(v["report_period"] or 0) for v in seq], dtype=np.int32)
                obs_vals = np.array([int(v["observed"] or 0) for v in seq], dtype=np.int8)
                peq_a[s0:s1][chosen] = peq_vals[ix[chosen]]
                oeq_a[s0:s1][chosen] = oeq_vals[ix[chosen]]
                eq_pub_a[s0:s1][chosen] = pub_vals[ix[chosen]]
                eq_per_a[s0:s1][chosen] = per_vals[ix[chosen]]
                fpb_obs_a[s0:s1][chosen] = obs_vals[ix[chosen]]

        # PIT total_assets / total_liability
        atl = assets_timelines.get(code, [])
        if atl:
            eff_days = np.array([x[0] for x in atl], dtype=np.int32)
            ix2 = np.searchsorted(eff_days, sday, side="left") - 1
            chosen2 = ix2 >= 0
            if np.any(chosen2):
                ta_vals = np.array([x[3] for x in atl], dtype=np.float64)
                tl_vals = np.array([x[4] for x in atl], dtype=np.float64)
                fp_vals = np.array([x[1] for x in atl], dtype=np.int32)
                fr_vals = np.array([x[2] for x in atl], dtype=np.int32)
                ta_a[s0:s1][chosen2] = ta_vals[ix2[chosen2]]
                tl_a[s0:s1][chosen2] = tl_vals[ix2[chosen2]]
                fin_pub_a[s0:s1][chosen2] = fp_vals[ix2[chosen2]]
                fin_per_a[s0:s1][chosen2] = fr_vals[ix2[chosen2]]
                fin_obs_a[s0:s1][chosen2] = 1

    # Free temporary helper buffers before saving
    del has_bar_a, explicit_susp_a, stk_up_a, stk_dn_a

    # Vectorized adj_factor & pb_financial computation across all rows
    adj_a = adj_units.astype(np.float64) / 10000.0
    adj_a[adj_units == 0] = np.nan
    del adj_units

    den = peq_a - oeq_a
    valid_pb = np.isfinite(den) & (den > 0) & (peq_a > 0) & np.isfinite(total_mv_a) & (total_mv_a > 0)
    pb_fin_a = np.full(nrows, np.nan, dtype=np.float64)
    pb_fin_a[valid_pb] = total_mv_a[valid_pb] / den[valid_pb]
    # Align financial_pb_observed strictly with build_precision_runtime.py (requires both equity & daily_basic observed)
    fpb_obs_a = ((fpb_obs_a > 0) & (db_obs > 0)).astype(np.int8)

    zeros_i32 = np.zeros(nrows, dtype=np.int32)
    zeros_i16 = np.zeros(nrows, dtype=np.int16)
    zeros_i8 = np.zeros(nrows, dtype=np.int8)
    neg1_i16 = np.full(nrows, -1, dtype=np.int16)

    arrays: dict[str, np.ndarray] = {
        "sid": sid_a,
        "date": date_a,
        "open": open_a,
        "high": high_a,
        "low": low_a,
        "close": close_a,
        "provider_reference_price": pref_a,
        "limit_up": lim_up_a,
        "limit_down": lim_dn_a,
        "reference_price": pref_a,
        "upper_price": lim_up_a,
        "lower_price": lim_dn_a,
        "buy_open_min": zeros_i32,
        "buy_open_max": zeros_i32,
        "volume": vol_a,
        "amount": amt_a,
        "adj_factor": adj_a,
        "circ_mv": circ_mv_a,
        "circ_mv_unit": circ_mv_unit_a,
        "total_mv": total_mv_a,
        "total_share": total_share_a,
        "float_share": float_share_a,
        "free_share": free_share_a,
        "turnover_rate": turn_a,
        "turnover_rate_f": turn_f_a,
        "volume_ratio": vol_ratio_a,
        "pe": pe_a,
        "pe_ttm": pe_ttm_a,
        "pe_ttm_provider": pe_ttm_a,
        "pb": pb_a,
        "pb_ratio": pb_a,
        "ps": ps_a,
        "ps_ttm": ps_ttm_a,
        "dv_ratio": dv_a,
        "dv_ttm": dv_ttm_a,
        "daily_basic_observed": db_obs,
        "price_limit_status": price_limit_status_a,
        "limit_status": np.zeros(nrows, dtype=np.float64),
        "ca_price_basis": zeros_i16,
        "ca_quantity_factor": np.ones(nrows, dtype=np.float64),
        "ca_revisions": zeros_i16,
        "has_terms": zeros_i16,
        "reviewed_profit_ttm": np.full(nrows, np.nan, dtype=np.float64),
        "parent_equity": peq_a,
        "other_equity_instruments": oeq_a,
        "pb_financial": pb_fin_a,
        "equity_published_date": eq_pub_a,
        "equity_report_period": eq_per_a,
        "financial_pb_observed": fpb_obs_a,
        "other_equity_blank_assumed_zero": zeros_i8,
        "total_assets": ta_a,
        "total_liability": tl_a,
        "financial_published_date": fin_pub_a,
        "financial_report_period": fin_per_a,
        "financial_observed": fin_obs_a,
        "suspended": susp_a,
        "st": st_a,
        "delisting": delist_a,
        "opening_blocked": zeros_i8,
        "corporate_action_pending": zeros_i8,
        "pe_ttm_reviewed": zeros_i8,
        "share_unit_changed": zeros_i8,
        "rule": neg1_i16,
        "terms_rule": neg1_i16,
    }

    # Build day_index.npz sorted by (date, sid)
    day_order = np.lexsort((arrays["sid"], arrays["date"])).astype(np.int32)
    day_counts = np.bincount(arrays["date"], minlength=len(calendar))
    day_ptr = np.zeros(len(calendar) + 1, dtype=np.int64)
    np.cumsum(day_counts, out=day_ptr[1:])

    # Compute dual-denominator PB coverage metrics (exact TUSHARE_DATA_SPEC §8.3)
    traded = (arrays["volume"] > 0) & (arrays["close"] > 0)
    backtest_traded = traded & (cal_int[arrays["date"]] >= 20120104)
    peq = arrays["parent_equity"]
    oeq = arrays["other_equity_instruments"]
    ord_eq = peq - oeq
    pos_pb = np.isfinite(arrays["pb_financial"]) & (arrays["pb_financial"] > 0)

    def _pb_metrics(mask: np.ndarray) -> dict[str, Any]:
        denom_all = int(mask.sum())
        parent_nonpos = int((mask & np.isfinite(peq) & (peq <= 0)).sum())
        ord_nonpos = int((mask & np.isfinite(peq) & (peq > 0) & np.isfinite(oeq) & (ord_eq <= 0)).sum())
        denom_pos_eq = denom_all - parent_nonpos - ord_nonpos
        num_pos_pb = int((mask & pos_pb).sum())
        factor_missing = int((mask & ~np.isfinite(arrays["adj_factor"])).sum())
        return {
            "all_traded_denominator": denom_all,
            "parent_equity_nonpositive_excluded": parent_nonpos,
            "ordinary_equity_nonpositive_excluded": ord_nonpos,
            "positive_equity_denominator": denom_pos_eq,
            "positive_pb_rows": num_pos_pb,
            "all_traded_coverage_pct": round(100.0 * num_pos_pb / denom_all, 4) if denom_all else 0.0,
            "positive_equity_coverage_pct": round(100.0 * num_pos_pb / denom_pos_eq, 4) if denom_pos_eq else 0.0,
            "adj_factor_missing_rows": factor_missing,
        }

    coverage = {
        "full_window_traded": _pb_metrics(traded),
        "backtest_2012_traded": _pb_metrics(backtest_traded),
    }

    # Load benchmarks
    benchmarks: dict[str, Any] = {}
    for bench_name in ("CSI300", "CSI_ALL"):
        bpath = raw_dir / "benchmarks" / f"{bench_name}.json"
        if bpath.is_file():
            bdata = json.loads(bpath.read_text(encoding="utf-8"))
            rows = [
                {"date": _ymd_to_iso(r["trade_date"]), "close": str(r["close"])}
                for r in (bdata.get("rows") or [])
                if _ymd_to_iso(r.get("trade_date")) and r.get("close") is not None
            ]
            rows.sort(key=lambda x: x["date"])
            if rows:
                benchmarks[bench_name] = {
                    "ts_code": bdata.get("ts_code"),
                    "rows": rows,
                    "source_refs": [sha256(bpath)],
                    "version": f"tushare:{bdata.get('ts_code')}:{calendar[-1]}",
                }

    financial_policy = {
        "blank_other_equity": "unavailable",
        "blank_other_equity_zero_evidence": "issuer_review_or_mask_tested_components_and_share_history",
        "financial_date_policy": "max(ann_date,f_ann_date); next session; prefer updated same-date version; later revisions forward only",
    }

    precision_report = {
        "schema": "ashare-precision-report-v1",
        "profile": profile,
        "factor_basis": "tushare_decimal_1e4",
        "curated_manifest_sha256": curated_info["manifest_sha256"],
        "issuer_supplements": {
            "curated_sha256": issuer_info["curated_sha256"],
            "blocks": issuer_info["blocks"],
            "versions": issuer_info["versions"],
        },
        "negative_controls": negative_control_report,
        "equity_states": dict(equity_states),
        "coverage": coverage,
        "counts": {
            "securities": len(securities),
            "calendar_days": len(calendar),
            "rows": nrows,
            "balancesheet_rows": total_bs_rows,
            "distributions": len(distributions),
            "halt_carried_adj_factor": halt_carried,
        },
        "financial_policy": financial_policy,
    }

    # Write atomically into stage dir then rename
    out_dir.parent.mkdir(parents=True, exist_ok=True)
    if out_dir.exists():
        shutil.rmtree(out_dir)

    with tempfile.TemporaryDirectory(dir=out_dir.parent) as tmp:
        stage = Path(tmp) / "panel"
        stage.mkdir()

        np.savez_compressed(stage / "bars.npz", **arrays)
        np.savez_compressed(stage / "day_index.npz", day_ptr=day_ptr, day_rows=day_order)
        _atomic_write_json(stage / "corporate.json", corporate_payload)
        _atomic_write_pretty_json(stage / "precision-report.json", precision_report)

        prec_sha = sha256(stage / "precision-report.json")
        dataset_id = f"ashare-{profile}-{calendar[0]}-{calendar[-1]}:TS4PIT:{prec_sha[:20]}"

        meta_payload = {
            "schema": "ashare-panel-meta-v1",
            "dataset_identity": dataset_id,
            "profile": profile,
            "calendar": calendar,
            "securities": securities,
            "benchmarks": benchmarks,
            "historical_rule_catalog": rule_catalog,
            "rules": [],
            "row_count": nrows,
            "precision": precision_report,
            "financial_valuation": {
                **financial_policy,
                "issuer_equity_supplements_versions": issuer_info["versions"],
                "issuer_equity_supplements_sha256": issuer_info["curated_sha256"],
            },
            "curated_facts": {
                "manifest_sha256": curated_info["manifest_sha256"],
                "corporate_curated_sha256": corp_curated_sha,
                "historical_rule_catalog_sha256": rules_sha,
                "security_aliases_sha256": aliases_sha,
                "delisted_share_facts_sha256": delisted_sha,
            },
            "built_at": datetime.now(timezone.utc).isoformat(),
        }
        _atomic_write_json(stage / "meta.json", meta_payload)
        _atomic_write_pretty_json(
            stage / "financial-valuation.json",
            {**financial_policy, "precision": precision_report},
        )

        # Save benchmark_csi300.json inside panel for direct run_backtest reference
        if "CSI300" in benchmarks:
            _atomic_write_json(stage / "benchmark_csi300.json", benchmarks["CSI300"])

        files_sha256 = {
            name: sha256(stage / name)
            for name in ("bars.npz", "day_index.npz", "meta.json", "corporate.json", "financial-valuation.json", "precision-report.json")
        }
        manifest = {
            "schema": "ashare-panel-manifest-v1",
            "dataset_identity": dataset_id,
            "profile": profile,
            "start": calendar[0],
            "end": calendar[-1],
            "files_sha256": files_sha256,
            "precision": precision_report,
        }
        _atomic_write_pretty_json(stage / "manifest.json", manifest)
        os.replace(stage, out_dir)

    _log(
        f"面板构建完成: {out_dir} | 证券={len(securities)} | 交易日={len(calendar)} | "
        f"正净资产PB覆盖率(2012+)={coverage['backtest_2012_traded']['positive_equity_coverage_pct']}% | "
        f"负控误置零={negative_control_report['accepted_false_positives']}/{negative_control_report['known_positive']}",
        quiet=quiet,
    )
    return {
        "panel_dir": str(out_dir),
        "dataset_identity": dataset_id,
        "coverage": coverage,
        "negative_controls": negative_control_report,
        "counts": precision_report["counts"],
    }


# ---------------------------------------------------------------------------
# Stage 3: Cross-platform current pointer + Web workbench binding + verification
# ---------------------------------------------------------------------------


def resolve_current_panel(work_dir: str | Path) -> Path | None:
    """Resolve current panel directory (supports symlink and cross-platform current.json)."""
    root = Path(work_dir).expanduser().resolve()
    current_link = root / "current"
    if current_link.is_symlink() or current_link.is_dir():
        resolved = current_link.resolve()
        if (resolved / "manifest.json").is_file():
            return resolved
    pointer = root / "current.json"
    if pointer.is_file():
        data = json.loads(pointer.read_text(encoding="utf-8"))
        rel = data.get("panel_dir")
        if rel:
            candidate = Path(rel)
            if not candidate.is_absolute():
                candidate = (root / candidate).resolve()
            if (candidate / "manifest.json").is_file():
                return candidate
    return None


def activate_panel(work_dir: str | Path, panel_dir: str | Path, *, bind_repo_config: bool = True) -> dict[str, str]:
    """Atomically switch work_dir/current and bind .daily-research.json for Web workbench."""
    work_dir = Path(work_dir).expanduser().resolve()
    panel_dir = Path(panel_dir).expanduser().resolve()
    rel = os.path.relpath(panel_dir, work_dir)
    _atomic_write_pretty_json(
        work_dir / "current.json",
        {
            "panel_dir": rel,
            "absolute_panel_dir": str(panel_dir),
            "activated_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    # Best-effort atomic symlink on POSIX (Windows without Developer Mode falls back cleanly to current.json)
    try:
        tmp_link = work_dir / f".current-next-{os.getpid()}"
        tmp_link.unlink(missing_ok=True)
        tmp_link.symlink_to(rel)
        os.replace(tmp_link, work_dir / "current")
    except OSError:
        pass

    result = {"work_dir": str(work_dir), "current_panel": str(panel_dir)}
    if bind_repo_config:
        repo_root = resolve_repo_root()
        if (repo_root / "curated_facts" / "curated_manifest.json").is_file():
            cfg_path = repo_root / ".daily-research.json"
            _atomic_write_pretty_json(cfg_path, {"data_path": str(panel_dir), "work_dir": str(work_dir)})
            result["daily_research_config"] = str(cfg_path)
    return result


def verify_panel(
    panel_dir: str | Path,
    *,
    run_backtest_smoke: bool = True,
    strategy_path: str | Path | None = None,
    smoke_days: int = 20,
    quiet: bool = False,
) -> dict[str, Any]:
    """Independently verify panel hashes, negative controls, PB coverage, and backtest engine smoke run."""
    pdir = Path(panel_dir).expanduser().resolve()
    manifest_path = pdir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"面板缺少 manifest.json: {pdir}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    hash_checks = {}
    for name, expected in (manifest.get("files_sha256") or {}).items():
        fp = pdir / name
        if not fp.is_file():
            raise FileNotFoundError(f"面板文件缺失: {fp}")
        actual = sha256(fp)
        if actual != expected:
            raise ValueError(f"面板文件 SHA-256 校验失败: {name}")
        hash_checks[name] = actual

    report = json.loads((pdir / "precision-report.json").read_text(encoding="utf-8"))
    nc = report.get("negative_controls") or {}
    if nc.get("accepted_false_positives", 1) != 0:
        raise ValueError(f"面板未通过权益负控红线: {nc}")

    meta = json.loads((pdir / "meta.json").read_text(encoding="utf-8"))
    calendar = meta["calendar"]

    # Re-verify PB coverage independently from bars.npz
    with np.load(pdir / "bars.npz") as z:
        cal_int = np.array([int(d.replace("-", "")) for d in calendar], dtype=np.int32)
        traded = (z["volume"] > 0) & (z["close"] > 0) & (cal_int[z["date"]] >= 20120104)
        peq = z["parent_equity"]
        oeq = z["other_equity_instruments"]
        pb = z["pb_financial"]
        denom_all = int(traded.sum())
        nonpos = int((traded & np.isfinite(peq) & (peq <= 0)).sum()) + int(
            (traded & np.isfinite(peq) & (peq > 0) & np.isfinite(oeq) & ((peq - oeq) <= 0)).sum()
        )
        pos_pb = int((traded & np.isfinite(pb) & (pb > 0)).sum())
        pos_eq_denom = denom_all - nonpos
        recomputed_pct = round(100.0 * pos_pb / pos_eq_denom, 4) if pos_eq_denom else 0.0
        adj_missing = int((traded & ~np.isfinite(z["adj_factor"])).sum())

    smoke_result = None
    if run_backtest_smoke:
        repo_root = resolve_repo_root()
        strat = Path(strategy_path) if strategy_path else (repo_root / "示例策略_18策略对照/F01_BP.json")
        if strat.is_file():
            valid_cal = [d for d in calendar if d >= "2012-01-04"] or calendar
            start_day = valid_cal[-min(smoke_days, len(valid_cal))] if smoke_days > 0 else valid_cal[0]
            end_day = valid_cal[-1]
            with tempfile.TemporaryDirectory(prefix="ashare-smoke-") as tmp:
                cmd = [
                    sys.executable,
                    str(repo_root / "audit/rebuild/run_backtest.py"),
                    "--data",
                    str(pdir),
                    "--strategy",
                    str(strat),
                    "--start",
                    start_day,
                    "--end",
                    end_day,
                    "--cash",
                    "1000000",
                    "--jq-parity",
                    "--quantity-mode",
                    "jq_100",
                    "--out",
                    tmp,
                    "--tag",
                    "smoke",
                ]
                _log(f"运行引擎端到端烟雾回测 ({strat.name}, {start_day} -> {end_day}) ...", quiet=quiet)
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    check=False,
                    env={**os.environ, "LQW_ALLOW_STANDARD_SQLITE": "1"},
                )
                if proc.returncode != 0:
                    raise RuntimeError(f"引擎烟雾回测失败 (exit={proc.returncode}): {proc.stderr[-800:]}")
                daily_files = list(Path(tmp).rglob("daily-*.jsonl"))
                parsed_metrics = None
                try:
                    raw_out = proc.stdout.strip()
                    brace = raw_out.find("{")
                    if brace >= 0:
                        parsed_metrics = json.loads(raw_out[brace:]).get("metrics")
                except Exception:
                    parsed_metrics = None
                smoke_result = {
                    "strategy": strat.name,
                    "start": start_day,
                    "end": end_day,
                    "exit_code": proc.returncode,
                    "daily_logs": len(daily_files),
                    "metrics": parsed_metrics,
                }

    return {
        "status": "PASS",
        "panel_dir": str(pdir),
        "dataset_identity": manifest.get("dataset_identity"),
        "profile": manifest.get("profile"),
        "calendar_range": [calendar[0], calendar[-1]],
        "securities": len(meta.get("securities") or []),
        "files_verified": len(hash_checks),
        "negative_controls": nc,
        "recomputed_2012_positive_equity_pb_coverage_pct": recomputed_pct,
        "recomputed_2012_positive_pb_rows": pos_pb,
        "recomputed_2012_positive_equity_denominator": pos_eq_denom,
        "recomputed_2012_adj_factor_missing_rows": adj_missing,
        "smoke_backtest": smoke_result,
    }


def setup_workspace(
    client: TushareClient,
    work_dir: str | Path,
    *,
    profile: str = "full",
    start: str = "2010-11-01",
    end: str | None = None,
    codes: list[str] | None = None,
    force: bool = False,
    refresh_financials: bool = False,
    verify: bool = True,
    bind_repo_config: bool = True,
    quiet: bool = False,
) -> dict[str, Any]:
    """One-stop end-to-end bootstrap: collect -> build -> activate -> verify."""
    root = Path(work_dir).expanduser().resolve()
    raw_dir = root / "raw" / profile
    collect_summary = collect_raw(
        client,
        raw_dir,
        profile=profile,
        start=start,
        end=end,
        codes=codes,
        force=force,
        refresh_financials=refresh_financials,
        quiet=quiet,
    )
    release_tag = f"{profile}-{collect_summary['end']}-{datetime.now(SHANGHAI_TZ).strftime('%Y%m%d%H%M%S')}"
    panel_dir = root / "releases" / release_tag
    build_summary = build_panel_from_raw(raw_dir, panel_dir, quiet=quiet)
    activation = activate_panel(root, panel_dir, bind_repo_config=bind_repo_config)
    verification = verify_panel(panel_dir, run_backtest_smoke=verify, quiet=quiet) if verify else None
    return {
        "collection": collect_summary,
        "build": build_summary,
        "activation": activation,
        "verification": verification,
    }


def update_workspace(
    client: TushareClient,
    work_dir: str | Path,
    *,
    end: str | None = None,
    refresh_financials: bool = False,
    verify: bool = True,
    bind_repo_config: bool = True,
    quiet: bool = False,
) -> dict[str, Any]:
    """Incremental update on top of the active workspace profile & raw cache."""
    root = Path(work_dir).expanduser().resolve()
    current = resolve_current_panel(root)
    if current is None:
        raise FileNotFoundError(f"工作目录 {root} 尚未初始化，请先运行 `ashare setup`")
    manifest = json.loads((current / "manifest.json").read_text(encoding="utf-8"))
    profile = manifest.get("profile") or "full"
    old_end = manifest.get("end")
    target_end = end or default_end_date()
    raw_summary_path = root / "raw" / profile / "collection-summary.json"
    if not raw_summary_path.is_file():
        raise FileNotFoundError(f"缺少原始缓存摘要 {raw_summary_path}，请重新运行 `ashare setup --profile {profile}`")
    raw_summary = json.loads(raw_summary_path.read_text(encoding="utf-8"))
    _log(f"正在增量更新 ({profile}): {old_end} -> {target_end} ...", quiet=quiet)
    return setup_workspace(
        client,
        root,
        profile=profile,
        start=raw_summary.get("start", "2010-11-01"),
        end=target_end,
        codes=raw_summary.get("target_codes") if profile == "custom" else None,
        force=False,
        refresh_financials=refresh_financials,
        verify=verify,
        bind_repo_config=bind_repo_config,
        quiet=quiet,
    )
