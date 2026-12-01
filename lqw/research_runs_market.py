"""Read period observations from the selected, frozen local market panel."""
from decimal import Decimal, InvalidOperation
from pathlib import Path

import numpy as np

from .contracts import ResearchBlocked
from .daily_chart import catalog, checked_hash, metadata, security_rows, stamp


def panel_inputs(root):
    root = Path(root)
    names = ("meta.json", "bars.npz", "day_index.npz", "corporate.json")
    if any(not (root / name).is_file() for name in names):
        raise ResearchBlocked("research_panel", "所选版本缺少行情、日历或公司行为文件。")
    return {name: checked_hash(stamp(root / name)) for name in names}


def benchmark_catalog(meta):
    values = meta.get("benchmarks") or {}
    if not isinstance(values, dict):
        return {}
    return {key: v for key, v in values.items() if isinstance(v, dict) and isinstance(v.get("rows"), list)
            and any(isinstance(row, dict) and "close" in row and "date" in row for row in v["rows"])}


def panel_options(root):
    meta = metadata(stamp(Path(root) / "meta.json"))
    return {"dataset_identity": meta["dataset_identity"], "calendar": meta["calendar"],
            "securities": catalog(meta), "indices": [
                {"code": key, "name": item.get("name") or ("沪深300" if key == "CSI300" else key),
                 "provider_code": item.get("ts_code")} for key, item in benchmark_catalog(meta).items()]}


def positive(value):
    try:
        number = Decimal(str(value))
        return number if number.is_finite() and number > 0 else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def series(code, name, unit, values, dates):
    raw_start, adjusted_start = values.get(dates[0], (None, None))
    raw_end, _ = values.get(dates[-1], (None, None))
    points = []
    for day in dates:
        raw, adjusted = values.get(day, (None, None))
        change = adjusted / adjusted_start - 1 if adjusted is not None and adjusted_start is not None else None
        points.append({"date": day, "raw": str(raw) if raw is not None else None,
                       "change": float(change) if change is not None else None})
    return {"code": code, "name": name, "unit": unit, "start_value": str(raw_start) if raw_start else None,
            "end_value": str(raw_end) if raw_end else None, "change": points[-1]["change"],
            "missing_days": sum(values.get(d, (None, None))[1] is None for d in dates), "points": points}


def observe(root, period, stocks, indices):
    root = Path(root)
    meta = metadata(stamp(root / "meta.json"))
    calendar = meta["calendar"]
    start, end = period["start"], period["end"]
    if start not in calendar or end not in calendar or start > end:
        raise ResearchBlocked("observation_dates", "宏观时段起止日必须都是所选数据内的交易日。")
    if not (isinstance(stocks, list) and isinstance(indices, list)
            and all(isinstance(x, str) for x in [*stocks, *indices]) and (stocks or indices)):
        raise ResearchBlocked("observation_assets", "请选择至少一只股票或一个已有指数。")
    securities = {s["code"]: (i, s) for i, s in enumerate(meta["securities"])}
    benchmarks = benchmark_catalog(meta)
    if set(stocks) - securities.keys() or set(indices) - benchmarks.keys():
        raise ResearchBlocked("observation_assets", "股票或指数不在所选数据版本内。")
    dates = [d for d in calendar if start <= d <= end]
    curves = []
    for code in dict.fromkeys(stocks):
        ordinal, security = securities[code]
        arrays = security_rows(stamp(root / "bars.npz"), ordinal)
        values = {}
        for i, date_ordinal in enumerate(arrays["date"]):
            day = calendar[int(date_ordinal)]
            if not start <= day <= end:
                continue
            raw = positive(int(arrays["close"][i]))
            raw = raw.scaleb(-4) if raw is not None else None
            factor = positive(float(arrays["adj_factor"][i])) if "adj_factor" in arrays else None
            trading = "suspended" not in arrays or int(arrays["suspended"][i]) != 1
            adjusted = raw * factor if trading and raw is not None and factor is not None else None
            values[day] = raw if trading else None, adjusted
        curves.append(series(code, security.get("name") or code, "元", values, dates))
    for code in dict.fromkeys(indices):
        entry = benchmarks[code]
        values = {r["date"]: (positive(r.get("close")), positive(r.get("close"))) for r in entry["rows"]}
        curves.append(series(code, "沪深300" if code == "CSI300" else entry.get("name", code), "点", values, dates))
    reference = next((curve for curve in curves if curve["code"] in indices), None)
    for curve in curves:
        curve["excess"] = (curve["change"] - reference["change"] if reference and
                           curve["change"] is not None and reference["change"] is not None else None)
    return {"dates": dates, "series": curves, "reference": reference["name"] if reference else None,
            "basis": "个股列示原收盘价（元），涨跌按收盘价乘同期复权因子的比值计算。指数列示收盘点位，涨跌采用价格指数。缺失和停牌保持空白。"}


def factor_coverage(root, factor, start, end, codes, scope, horizon):
    """Count available bars. Factor values, fields and membership still go through the study engine."""
    root = Path(root)
    meta = metadata(stamp(root / "meta.json"))
    calendar = meta["calendar"]
    if start not in calendar or end not in calendar or start > end:
        raise ResearchBlocked("research_dates", "请选择数据版本内的起止交易日。")
    if type(horizon) != int or not 1 <= horizon <= 252:
        raise ResearchBlocked("research_factor", "标签持有期应为 1–252 个交易日。")
    if not isinstance(codes, list) or any(not isinstance(x, str) for x in codes):
        raise ResearchBlocked("research_scope", "请选择有效股票范围。")
    if scope not in {"subset", "dataset", "declared_full_shsz"}:
        raise ResearchBlocked("research_scope", "请明确研究范围。")
    universe = {s["code"]: i for i, s in enumerate(meta["securities"])}
    selected = set(codes) if scope == "subset" else set(universe)
    if not selected or selected - universe.keys():
        raise ResearchBlocked("research_scope", "请从数据版本内选择股票。")
    ordinals = [universe[code] for code in selected]
    first, last = calendar.index(start), calendar.index(end)
    needed = factor["window"] + int(factor["kind"] in {"momentum", "volatility"})
    with np.load(root / "bars.npz", allow_pickle=False) as bars:
        security, date = bars["sid"], bars["date"]
        in_scope = np.isin(security, ordinals)
        usable = in_scope & (bars["suspended"] != 1)
        period = (date >= first) & (date <= last)
        past = np.bincount(security[usable & (date <= first)], minlength=len(universe))
        on_first = np.bincount(security[usable & (date == first)], minlength=len(universe)) > 0
        ready = (past >= needed) & on_first
        observed = int(np.count_nonzero(period & in_scope))
        trading = int(np.count_nonzero(period & usable))
    return {"securities": len(selected), "sessions": last-first+1, "observed": observed, "unsuspended": trading,
            "needed": needed, "first_bar_coverage": int(np.count_nonzero(ready)), "python": factor["kind"] == "python",
            "label_calendar_sessions": max(0, min(last, len(calendar)-1-horizon)-first+1)}
