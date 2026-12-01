"""Plan bounded requests from the provider's documented interface and historical A-share master.

The persisted page originals contain all request fields. User-selected fields and market
restrictions are applied only to the derived rows, after pagination of the original response.
"""
from __future__ import annotations

import calendar
from collections.abc import Sequence
from itertools import product
from datetime import date, datetime, timedelta
from fnmatch import fnmatchcase
import hashlib
import json
import math
import re

from .contracts import ResearchBlocked

MARKETS = {"sh_main": "沪市主板", "sz_main": "深市主板", "gem": "创业板", "star": "科创板", "bj": "北交所"}
EXCHANGE = {"sh_main": "SSE", "sz_main": "SZSE", "gem": "SZSE", "star": "SSE", "bj": "BSE"}
ROSTER_FIELDS = ["ts_code", "symbol", "name", "market", "exchange", "curr_type", "list_status", "list_date", "delist_date"]
MAPPING_FIELDS = ["name", "o_code", "n_code", "list_date"]
# Individual contracts with all-stock trade_date examples even where ts_code is marked Y.
DAY_ALTERNATIVES = {"daily", "daily_basic", "adj_factor", "stk_limit", "suspend_d", "weekly", "monthly", "stock_st"}
FINANCIAL = {"income", "balancesheet", "cashflow", "forecast", "express", "fina_indicator", "fina_audit",
             "fina_mainbz", "top10_holders", "top10_floatholders", "disclosure_date"}
# Product paths containing these series refer to industries, indices, market totals or non-A securities.
NON_EQUITY_APIS = {"ggt_top10", "moneyflow_hsgt", "hk_hold", "bak_fund",
                   "moneyflow_ind_ths", "moneyflow_ind_dc", "moneyflow_cnt_ths", "moneyflow_mkt_dc",
                   "ths_index", "ths_daily", "dc_index", "dc_daily", "tdx_index", "tdx_daily", "sw_daily",
                   "ci_daily", "limit_cpt_list", "margin", "ccass_hold", "ccass_hold_detail"}
READ_ONLY_EXCLUSIONS = {"portfolio_save", "portfolio_delete", "pro_bar"}
KNOWN_CAPS = {"stock_basic": 6000, "bse_mapping": 1000, "namechange": 1000, "balancesheet": 100,
              "fina_indicator": 100, "stock_st": 1000, "stk_limit": 5800, "dividend": 2000}
RESERVED = {"token", "api_name", "fields", "limit", "offset", "page", "page_size"}
DAY = re.compile(r"^(?:\d{8}|\d{4}-\d{2}-\d{2})$")
IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
FIELD = re.compile(r"^[A-Za-z0-9_]+$")


def _fail(message):
    raise ResearchBlocked("tushare_sync", message)


def _date(value, label="日期"):
    if not isinstance(value, str) or not DAY.fullmatch(value):
        _fail(label + "须为 YYYY-MM-DD 或 YYYYMMDD。")
    try:
        return date.fromisoformat(value)
    except ValueError:
        _fail(label + "无效。")


def _span(start, end):
    first, last = _date(start, "开始日期"), _date(end, "结束日期")
    if first > last:
        _fail("结束日期早于开始日期。")
    return first, last


def _ymd(value):
    return value.strftime("%Y%m%d")


def _markets(markets):
    if (not isinstance(markets, (list, tuple, set)) or not markets
            or any(not isinstance(m, str) or m not in MARKETS for m in markets)):
        _fail("请从沪深主板、创业板、科创板和北交所选择至少一个市场。")
    return [key for key in MARKETS if key in markets]


def _compact(value):
    return str(value or "").strip().replace("-", "")


def _board(row):
    code, exchange, market = row.get("ts_code"), row.get("exchange"), row.get("market")
    if not isinstance(code, str) or not re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", code):
        return None
    if row.get("curr_type") not in {None, "", "CNY", "RMB", "人民币"} or market in {"CDR", "B股", "新三板"}:
        return None
    if exchange == "SSE" and code.endswith(".SH"):
        if code.startswith("688") and market in {"科创板", None, ""}:
            return "star"
        if code.startswith("60") and market in {"主板", None, ""}:
            return "sh_main"
    if exchange == "SZSE" and code.endswith(".SZ"):
        if code.startswith("30") and market in {"创业板", None, ""}:
            return "gem"
        if code.startswith("00") and market in {"主板", "中小板", None, ""}:
            return "sz_main"
    if exchange == "BSE" and code.endswith(".BJ") and code.startswith(("4", "8", "92")) and market in {"北交所", None, ""}:
        return "bj"
    return None


def _overlaps(row, start, end):
    left, right = _compact(row.get("list_date")), _compact(row.get("delist_date"))
    # An absent boundary is unknown. Retain the security as a candidate, never infer a delisting.
    return (not left or left <= end) and (not right or right >= start)


def _batch(api, params, fields, selected, limit, *, group=None, scope=False, date_field=None, first=None, last=None,
           require_empty=False):
    group = str(group or api)
    sig = hashlib.sha256(json.dumps([params, fields, selected], ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:24]
    return {"api": api, "group": group, "params": params, "fields": list(fields), "selected": list(selected),
            "limit": limit, "dest": "catalog/" + api + "/" + sig, "market_filter": scope,
            "date_field": date_field, "start": _ymd(first) if first else None, "end": _ymd(last) if last else None,
            "require_empty": require_empty}


def roster_batches(markets):
    """Official master sweeps by exchange and trading/listing status. Never imply a delisted row is active today."""
    exchanges = list(dict.fromkeys(EXCHANGE[m] for m in _markets(markets)))
    batches = [_batch("stock_basic", {"exchange": ex, "list_status": status}, ROSTER_FIELDS, ROSTER_FIELDS, 3000)
               for ex in exchanges for status in ("L", "D", "P")]
    if "BSE" in exchanges:
        batches.append(_batch("bse_mapping", {}, MAPPING_FIELDS, MAPPING_FIELDS, 1000))
    return batches


def select_roster(rows, markets, start, end, mappings=()):
    allowed = set(_markets(markets))
    first, last = _span(start, end)
    first, last = _ymd(first), _ymd(last)
    aliases = {}
    for row in mappings or ():
        old, new = row.get("o_code"), row.get("n_code")
        if any(not isinstance(x, str) or not re.fullmatch(r"\d{6}\.BJ", x) for x in (old, new)):
            _fail("北交所代码对照表含无效的旧代码或新代码。")
        for code, related in ((old, new), (new, old)):
            if code in aliases and aliases[code] != related:
                _fail("北交所代码映射出现一对多，须核对原始名录。")
            aliases[code] = related
    selected = {}
    for row in rows:
        board = _board(row)
        if board not in allowed or row.get("list_status") not in {"L", "D", "P"} or (board == "bj" and last < "20211115"):
            continue
        for field in ("list_date", "delist_date"):
            if row.get(field):
                _date(str(row[field]), "证券名录中的" + field)
        if not _overlaps(row, first, last):
            continue
        code = row["ts_code"]
        key = (code, _compact(row.get("list_date")))
        item = dict(row, board=board, aliases=[aliases[code]] if code in aliases else [])
        if item.get("list_status") == "D" and not item.get("delist_date") or not item.get("list_date"):
            item["scope_note"] = "名录缺少上市或退市边界，按可能与区间重合保留。"
        if key in selected and selected[key] != item:
            _fail("同一证券名录身份出现不同的上市信息，请刷新名录。")
        selected[key] = item
    return [selected[k] for k in sorted(selected)]


def _input_rows(entry):
    return {p["name"]: p for p in entry.get("inputs", []) if isinstance(p.get("name"), str) and IDENT.fullmatch(p["name"])}


def _output_rows(entry):
    return {p["name"]: p for p in entry.get("outputs", []) if isinstance(p.get("name"), str) and FIELD.fullmatch(p["name"])}


def _stock_member(inputs, outputs):
    if "con_code" not in outputs:
        return False
    # Some official schemas shorten the output title to 成分代码 and identify it as 股票 in the input.
    return any("股票" in str(table.get("con_code", {}).get("description", "")) for table in (inputs, outputs))


def _is_equity(entry):
    api = entry.get("api") or ""
    if entry.get("product") != "股票数据" or api in NON_EQUITY_APIS:
        return False
    if api in {"stock_basic", "bse_mapping", "trade_cal"}:
        return True
    inputs, outputs = _input_rows(entry), _output_rows(entry)
    if _stock_member(inputs, outputs):
        return True
    if "ts_code" not in outputs:
        return False
    meaning = str(outputs["ts_code"].get("description", "")) + str(inputs.get("ts_code", {}).get("description", ""))
    if any(x in meaning for x in ("行业代码", "指数代码", "板块代码", "概念代码", "基金代码", "转债代码", "港股代码")):
        return False
    return True


def _strategy(entry):
    api, inputs = entry.get("api"), _input_rows(entry)
    if api in {"stock_basic", "bse_mapping", "trade_cal"}:
        return api
    if entry.get("query_mode") == "realtime" or "实时" in entry.get("title", ""):
        return "realtime"
    if api == "stk_mins" or "分钟" in entry.get("title", ""):
        return "intraday"
    if _is_equity(entry):
        if api in {"disclosure_date", "stk_rewards"} and "end_date" in inputs:
            return "report_end" if api == "disclosure_date" else "report_end_stock"
        if api in {"st", "pledge_stat"} and "ts_code" in inputs:
            return "stock_history"
        ordinary = api.removesuffix("_vip")
        if api.endswith("_vip") and ordinary in FINANCIAL and "period" in inputs:
            return "quarter"
        if ordinary in FINANCIAL and "period" in inputs:
            return "quarter_stock"
        if api == "namechange":
            return "name_history"
        if api == "dividend":
            return "announcements"
        if "trade_date" in inputs and (not inputs.get("ts_code", {}).get("required") or api in DAY_ALTERNATIVES):
            return "stock_day"
        if {"ts_code", "start_date", "end_date"} <= inputs.keys():
            return "stock_range"
        if "exchange" in inputs and api == "stock_company":
            return "stock_exchange"
    if not _is_equity(entry) and ("trade_date" in inputs or "nav_date" in inputs) and not inputs.get("ts_code", {}).get("required"):
        return "native_day"
    if {"start_date", "end_date"} <= inputs.keys() and not {"start_date", "end_date"} & {
            name for name, row in inputs.items() if "分钟" in str(row.get("description", "")) or "HH" in str(row.get("description", ""))}:
        # Some providers use these names for months or timestamps: do not change their units.
        dates_text = " ".join(str(inputs[key].get("description") or "") for key in ("start_date", "end_date")).lower()
        if not any(word in dates_text for word in ("yyyy-mm-dd hh", "hh:", "季度", "月份", "yyyymm（", "yyyymm)", "yyyymm ")):
            return "range"
    if not _is_equity(entry) and ("start_m" in inputs and "end_m" in inputs or "start_q" in inputs and "end_q" in inputs):
        return "macro_period"
    return "custom"


def _generated_inputs(mode):
    return {
        "stock_basic": {"exchange", "list_status"}, "trade_cal": {"exchange", "start_date", "end_date"},
        "bse_mapping": set(), "stock_day": {"ts_code", "trade_date"}, "stock_range": {"ts_code", "start_date", "end_date"},
        "stock_exchange": {"exchange"}, "name_history": {"ts_code"}, "announcements": {"ts_code", "ann_date"},
        "quarter": {"ts_code", "period"}, "quarter_stock": {"ts_code", "period"},
        "range": {"start_date", "end_date"}, "native_day": {"trade_date", "nav_date"},
        "report_end":{"end_date"}, "report_end_stock":{"ts_code", "end_date"}, "stock_history":{"ts_code"}, "macro_period": {"start_m", "end_m", "start_q", "end_q"},
    }.get(mode, set())



def _required_user_inputs(entry, mode):
    generated = _generated_inputs(mode)
    return [key for key, field in _input_rows(entry).items()
            if field.get("required") and key not in generated and key not in RESERVED]


def endpoint_info(entry):
    api = entry.get("api") or ""
    invalid = (not IDENT.fullmatch(api) or api in READ_ONLY_EXCLUSIONS or entry.get("transport") != "http"
               or entry.get("query_mode") == "write" or not _output_rows(entry))
    applies = _is_equity(entry)
    if invalid:
        return {"mode": "unavailable", "market_applies": applies, "hint": "该资料没有可用于本地采集的只读 Pro HTTP 表格合同。"}
    mode = _strategy(entry)
    required = _required_user_inputs(entry, mode)
    if mode == "intraday":
        required = list(dict.fromkeys([*required, "ts_code", "freq"]))
    hints = {"native_day":"按接口自己的证券、市场日历和日期分页；可指定标的。",
             "stock_history":"逐股读取官方历史记录，按该资料的有效日期筛选。",
             "report_end":"按财报期末读取披露计划。", "report_end_stock":"按股票与财报期末读取。",
             "stock_basic": "按交易所读上市、退市和暂停上市证券，保留与所选区间相交的名录。",
             "trade_cal": "按交易所读取日历，北交所参考沪深日历。", "stock_day": "按交易日分批，或按较少的指定证券一次读取一段行情。",
             "quarter": "按区间内的财务报告期末分批，包含当期不同版本。", "quarter_stock": "按股票与区间内的财报期末读取。普通接口与全市场 VIP 接口权限分别核验。",
             "name_history": "按证券读取更名记录，保留在区间开始前已经生效的名称。", "announcements": "按公告日期读取并按证券范围筛选。",
             "realtime": "按当前时点采集一次，不能还原所选历史区间。", "intraday": "需选择频率及明确的标的，按日期分段采集分钟资料。",
             "stock_range": "按证券与日期区间读取。", "range": "按区间分批读取；非股票资料使用接口自己的标的与单位。",
             "macro_period": "按接口定义的月份或季度读取。", "bse_mapping": "保留北交所旧代码、新代码及原始上市日期。",
             "stock_exchange": "公司资料为采集时点的名录快照。", "custom": "按官方参数限定本次原始资料的请求范围。"}
    return {"mode": "custom" if required or mode in {"custom", "intraday", "realtime"} else "auto",
            "market_applies": applies, "required_inputs": required,
            "requires_filter": bool(mode == "custom" and _input_rows(entry) and entry.get("query_mode") != "snapshot"),
            "hint": ("官方已停更，仅可采集仍开放的历史记录。" if entry.get("discontinued") else "") + hints[mode] + (" 还需填写 " + "、".join(required) + "。" if required else "")}


def endpoint_mode(entry):
    return endpoint_info(entry)["mode"]


def _days(first, last, candidates):
    if candidates is not None:
        for day in sorted({_date(d) for d in candidates}):
            if first <= day <= last:
                yield _ymd(day)
    else:
        while first <= last:
            yield _ymd(first)
            first += timedelta(days=1)


def _windows(first, last, span):
    while first <= last:
        stop = min(last, first + timedelta(days=span - 1))
        yield _ymd(first), _ymd(stop)
        first = stop + timedelta(days=1)


def _periods(first, last):
    for year in range(first.year, last.year + 1):
        for month in (3, 6, 9, 12):
            period = date(year, month, calendar.monthrange(year, month)[1])
            if first <= period <= last:
                yield _ymd(period)


def _params(entry, params):
    allowed = _input_rows(entry)
    if params is None:
        return {}
    if not isinstance(params, dict) or len(params) > 80 or set(params) - set(allowed) or set(params) & RESERVED:
        _fail("输入参数包含当前接口未声明的名称或保留的分页字段。")
    out = {}
    for key, value in params.items():
        if value is None or value == "":
            continue
        if type(value) not in {str, int, float, bool} or len(str(value)) > 1024:
            _fail("参数 " + key + " 须为单一有效值。")
        val = value.strip() if isinstance(value, str) else value
        if key in {"trade_date","ann_date","cal_date","ex_date","imp_ann_date","record_date","nav_date","imp_date","pub_date"}:
            val = _ymd(_date(val, key))
        elif key in {"start_date", "end_date"} and _strategy(entry) == "intraday":
            if isinstance(val, str) and DAY.fullmatch(val):
                val = _date(val, key).isoformat()
            else:
                try:
                    if not isinstance(val, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", val):
                        raise ValueError
                    datetime.strptime(val, "%Y-%m-%d %H:%M:%S")
                except ValueError:
                    _fail(key + " 须为明确日期，或 YYYY-MM-DD HH:MM:SS。")
        elif key in {"start_date","end_date","period"} and isinstance(val, str) and DAY.fullmatch(val):
            val = _ymd(_date(val, key))
        elif key in {"start_date","end_date","period"} and _strategy(entry) in {
                "stock_day","native_day","quarter","quarter_stock","report_end","report_end_stock","trade_cal","stock_range","range"}:
            _fail(key + " 须为有效日期。")
        kind = str(allowed[key].get("type") or "").lower()
        if isinstance(val, float) and not math.isfinite(val):
            _fail("参数 " + key + " 须为有限数值。")
        if kind in {"int", "integer"}:
            if isinstance(val, bool) or not re.fullmatch(r"-?\d+", str(val)):
                _fail("参数 " + key + " 须为整数。")
            val = int(val)
        elif kind in {"float", "double", "number"}:
            try:
                val = float(val)
                if not math.isfinite(val):
                    raise ValueError
            except (TypeError, ValueError, OverflowError):
                _fail("参数 " + key + " 须为有限数值。")
        elif kind in {"str", "string"} and not isinstance(val, str):
            _fail("参数 " + key + " 须按文档填写为文本。")
        out[key] = val
    if len(json.dumps(out, ensure_ascii=False).encode()) > 3900:
        _fail("输入参数超出接口单次请求大小。")
    return out


def validate_selection(entry, params=None):
    """Validate form-supplied parameters without reading a roster or touching the network."""
    info = endpoint_info(entry)
    if info["mode"] == "unavailable":
        _fail(info["hint"])
    args = _params(entry, params)
    mode = _strategy(entry)
    required = _required_user_inputs(entry, mode)
    if mode == "intraday":
        required = list(dict.fromkeys([*required, "ts_code", "freq"]))
    missing = [name for name in required if name not in args]
    if missing:
        _fail("该接口还需要填写 " + "、".join(missing) + "。")
    if mode == "intraday" and "start_date" in args and "end_date" in args and args["start_date"] > (
            args["end_date"] + " 23:59:59" if len(args["end_date"]) == 10 else args["end_date"]):
        _fail("分钟资料的开始时刻晚于结束时刻。")
    if mode == "custom" and not args and _input_rows(entry) and entry.get("query_mode") != "snapshot":
        _fail("请按接口文档至少填写一个限定范围的查询参数。")
    return args


def _selected(entry, fields):
    outputs = _output_rows(entry)
    chosen = [k for k, info in outputs.items() if info.get("default")] or list(outputs)
    if fields is not None:
        if not isinstance(fields, (tuple, list)) or not fields or any(not isinstance(f, str) or f not in outputs for f in fields):
            _fail("请至少选择一项该接口真实提供的输出字段。")
        chosen = list(dict.fromkeys(fields))
    return chosen


def _code_dates(securities):
    dates = {}
    for item in securities:
        for code in [item["ts_code"], *item.get("aliases", [])]:
            first = _compact(item.get("list_date"))
            if item.get("board") == "bj":
                first = max("20211115", first)
            dates.setdefault(code, []).append((first, _compact(item.get("delist_date"))))
    return dates


class _Partitions(Sequence):
    """An immutable ordering of request partitions, represented by independent axes."""

    def __init__(self, axes, fixed, build):
        self.axes = tuple(tuple(part for part in axis if all(k not in fixed or fixed[k] == v for k, v in part.items()))
                          for axis in axes)
        self.count = math.prod(len(axis) for axis in self.axes)
        self.build = build

    def __len__(self):
        return self.count

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(self.count))]
        if index < 0:
            index += self.count
        if not 0 <= index < self.count:
            raise IndexError(index)
        parts = []
        for axis in reversed(self.axes):
            index, slot = divmod(index, len(axis))
            parts.append(axis[slot])
        return self.build({k: v for part in reversed(parts) for k, v in part.items()})

    def __iter__(self):
        for selected in product(*self.axes):
            yield self.build({k: v for part in selected for k, v in part.items()})


def _axis(key, values):
    return ({key: v} for v in values)


def _date_ranges(first, last):
    return ({"start_date": a, "end_date": b} for a, b in _windows(first, last, 366))


def plan_endpoint(entry, start, end, markets, securities, fields=None, params=None, *, trade_days=None):
    """Return replayable partitions. Caller saves pages, verifies progress and applies project_rows."""
    info = endpoint_info(entry)
    if info["mode"] == "unavailable":
        _fail(info["hint"])
    first, last = _span(start, end)
    api, group = entry["api"], str(entry.get("id") or entry["api"])
    mode, inputs, outputs = _strategy(entry), _input_rows(entry), _output_rows(entry)
    args, chosen = validate_selection(entry, params), _selected(entry, fields)
    equity = info["market_applies"]
    boards = _markets(markets) if equity else []
    scoped = [r for r in securities or () if r.get("board", _board(r)) in boards]
    dates_by_code = _code_dates(scoped)
    codes = sorted(dates_by_code)
    equity_key = "con_code" if equity and _stock_member(inputs, outputs) else "ts_code"
    if equity and args.get(equity_key):
        wanted = str(args[equity_key]).upper()
        if mode == "realtime" and ("*" in wanted or "," in wanted):
            description = inputs[equity_key].get("description", "")
            if "*" in wanted and "通配符" not in description or "," in wanted and not any(
                    token in description for token in ("多个", "多只", "多股票", "逗号")):
                _fail("该实时接口没有登记这类多证券代码格式。")
            parts = [part.strip() for part in wanted.split(",")]
            if not all(re.fullmatch(r"[0-9*]{1,6}\.(SH|SZ|BJ)", part) or part == "*" for part in parts):
                _fail("实时股票代码或通配符不符合官方接口格式。")
            if any(not any(fnmatchcase(code, part) for code in codes) for part in parts):
                _fail("指定的股票代码不属于所选市场与上市区间。")
            args[equity_key] = ",".join(parts)
        else:
            if wanted not in dates_by_code:
                _fail("指定的股票代码不属于所选市场与上市区间。")
            codes = [wanted]
            args[equity_key] = wanted
    # Include only published fields. Retain identifying columns even when users select values alone.
    identity_names = ("ts_code", "con_code", "trade_date", "trade_time", "date", "nav_date", "imp_date", "ipo_date", "ann_date", "end_date", "period", "cal_date", "exchange",
                      "report_type", "update_flag", "f_ann_date", "start_date", "month", "quarter", "o_code", "n_code")
    request_fields = list(dict.fromkeys(chosen + [k for k in identity_names if k in outputs]))
    if "hk_code" in args and "hk_code" in outputs and "hk_code" not in request_fields:
        request_fields.append("hk_code")
    if mode == "stock_basic":
        request_fields = list(dict.fromkeys(request_fields + [k for k in ROSTER_FIELDS if k in outputs]))
    if mode == "trade_cal" and "is_open" in outputs and "is_open" not in request_fields:
        request_fields.append("is_open")
    if mode == "name_history" and "name" in outputs and "name" not in request_fields:
        request_fields.append("name")
    advertised = entry.get("max_rows")
    ceiling = KNOWN_CAPS.get(api, 1000)
    limit = min(1000, ceiling, advertised if type(advertised) is int and advertised > 0 else ceiling)
    # Wide tables can exceed the HTTP client's response-size cap long before the vendor's row cap.
    limit = min(limit, max(10, 50000 // len(request_fields)))
    date_field = None
    if mode == "stock_day":
        date_field = "trade_date"
    elif mode == "announcements":
        date_field = next((k for k in ("ex_date","imp_ann_date","record_date","ann_date") if k in args), "ann_date")
    elif mode == "native_day":
        date_field = "nav_date" if "nav_date" in inputs else "trade_date"
    elif mode == "stock_history":
        date_field = "imp_date" if api == "st" else "end_date"
    elif mode in {"report_end", "report_end_stock"}:
        date_field = "end_date"
    elif mode in {"quarter", "quarter_stock"}:
        date_field = "end_date"
    elif mode in {"range", "stock_range", "intraday"}:
        date_field = "ipo_date" if api == "new_share" else next((k for k in ("trade_time", "trade_date", "date", "ann_date") if k in outputs), None)
    if date_field in outputs and date_field not in request_fields:
        request_fields.append(date_field)
    def build(part):
        request = {**args, **part}
        missing = [k for k, spec in inputs.items() if spec.get("required") and k not in request and k not in RESERVED
                   and not (k == "ts_code" and ((mode == "stock_day" and api in DAY_ALTERNATIVES and "trade_date" in request) or mode == "quarter"))]
        if missing:
            _fail("该接口还需要填写 " + "、".join(missing) + "。")
        b = _batch(api, request, request_fields, chosen, limit, group=group, scope=equity and api != "trade_cal",
                   date_field=date_field, first=first, last=last, require_empty=not advertised and api not in KNOWN_CAPS)
        b["mode"] = mode
        b["security_field"] = equity_key
        if mode == "stock_history":
            b["local_date_filter"] = True
        b["markets"] = boards
        return b

    # A specific documented date narrows the outer window. It cannot silently select a different period.
    for key in (("trade_date",) if mode == "stock_day" else (date_field,) if mode in {"announcements","native_day","report_end","report_end_stock"} else ("period",) if mode.startswith("quarter") else ()):
        if key in args:
            day = _date(args[key], key)
            if not first <= day <= last:
                _fail("单日或报告期参数超出选择的时间范围。")
            first = last = day
    if mode in {"stock_day", "native_day", "stock_range", "range", "intraday", "trade_cal"}:
        for key, outer in (("start_date", first), ("end_date", last)):
            if key in args:
                value = str(args[key])
                day = _date(value[:10] if "-" in value[:10] else value[:8], key)
                if not first <= day <= last:
                    _fail(key + " 超出已选区间。")
                if mode != "intraday":
                    args.pop(key)
                if key == "start_date":
                    first = day
                else:
                    last = day
    if first > last:
        _fail("请求参数中的日期范围倒置。")
    axes = []
    if mode in {"stock_basic", "stock_exchange", "trade_cal"}:
        exchanges = dict.fromkeys("SSE" if mode == "trade_cal" and board == "bj" else EXCHANGE[board] for board in boards)
        axes.append(_axis("exchange", exchanges))
        if mode == "stock_basic":
            axes.append(_axis("list_status", ("L", "D", "P")))
        elif mode == "trade_cal":
            axes.append(_date_ranges(first, last))
    elif mode == "bse_mapping":
        if "bj" not in boards:
            _fail("北交所新旧代码对照仅适用于北交所。")
    elif mode in {"quarter", "quarter_stock", "report_end", "report_end_stock"}:
        period_key = "end_date" if mode.startswith("report_end") else "period"
        periods = list(_periods(first, last))
        if not periods:
            _fail("所选区间没有财务报告期末，请覆盖一个季度末。")
        axes.append(_axis(period_key, periods))
        if mode.endswith("_stock"):
            axes.append(_axis("ts_code", codes))
    elif mode in {"stock_day", "announcements", "native_day"}:
        days = list(_days(first, last, trade_days if mode == "stock_day" else None))
        stock_ranges = (mode == "stock_day" and equity_key == "ts_code" and date_field not in args
                        and {"ts_code", "start_date", "end_date"} <= inputs.keys()
                        and len(codes) * ((last-first).days // 366 + 1) < len(days))
        if stock_ranges:
            axes = [_axis("ts_code", codes), _date_ranges(first, last)]
        elif mode == "native_day" and date_field not in args and args.get("ts_code") and {"start_date", "end_date"} <= inputs.keys():
            axes = [_date_ranges(first, last)]
        else:
            axes = [_axis(date_field, days)]
    elif mode in {"stock_range", "range"}:
        axes.append(_date_ranges(first, last))
        if mode == "stock_range":
            axes.append(_axis("ts_code", codes))
    elif mode in {"name_history", "stock_history"}:
        axes.append(_axis("ts_code", codes))
    elif mode == "macro_period":
        if "start_m" in inputs:
            axes.append([{"start_m": first.strftime("%Y%m"), "end_m": last.strftime("%Y%m")}])
        else:
            axes.append([{"start_q": f"{first.year}Q{(first.month-1)//3+1}", "end_q": f"{last.year}Q{(last.month-1)//3+1}"}])
    elif mode == "intraday":
        if not {"start_date", "end_date"} <= inputs.keys():
            _fail("该分钟接口需要使用文档规定的原生时间参数。")
        opening, closing = args.pop("start_date", None), args.pop("end_date", None)
        def intraday_windows():
            for left, right in _windows(first, last, 5):
                a, b = _date(left).isoformat(), _date(right).isoformat()
                yield {"start_date": opening if opening and a == first.isoformat() and len(opening) > 10 else a + " 00:00:00",
                       "end_date": closing if closing and b == last.isoformat() and len(closing) > 10 else b + " 23:59:59"}
        axes.append(intraday_windows())
    batches = _Partitions(axes, args, build)
    if not batches:
        _fail("所选范围没有适用的日期、市场或股票；请核对名录与接口参数。")
    return batches


def project_rows(batch, rows, securities):
    """Filter a frozen response without changing the rows stored as original page evidence."""
    code_dates = securities if isinstance(securities, dict) else _code_dates(securities or [])
    chosen = batch["selected"]
    output = []
    for row in rows:
        if not isinstance(row, dict) or set(batch["fields"]) - set(row):
            _fail("服务商输出缺少本批登记的字段。")
        date_field = batch.get("date_field")
        day = _compact(row.get(date_field))[:8]
        request = batch["params"]
        if date_field in batch["fields"] and batch.get("mode") in {"stock_day", "native_day"}:
            day = _ymd(_date(str(row[date_field] or ""), "服务商返回的行情日期"))
        if batch.get("mode") == "intraday" and date_field == "trade_time":
            try:
                raw_time = str(row["trade_time"])
                if len(raw_time) <= 10:
                    raise ValueError
                stamp = datetime.fromisoformat(raw_time)
                first = datetime.fromisoformat(request["start_date"])
                last = datetime.fromisoformat(request["end_date"])
                within = first <= stamp <= last
            except (TypeError, ValueError):
                _fail("服务商返回的分钟时间无法按本批时段核对，本页未写入。")
            if not within:
                _fail("服务商返回了超出本批分钟时段的行情，本页未写入。")
        if day and batch.get("start"):
            lower, upper = batch["start"], batch["end"]
            if batch.get("mode") in {"range", "stock_range", "intraday", "native_day", "stock_day"}:
                lower = _compact(request.get("start_date"))[:8] or lower
                upper = _compact(request.get("end_date"))[:8] or upper
            if not lower <= day <= upper:
                if batch.get("local_date_filter"):
                    continue
                _fail("服务商返回了超出本批登记区间的日期。")
        if batch.get("mode") == "name_history":
            left, right = _compact(row.get("start_date")), _compact(row.get("end_date"))
            if (left and left > batch["end"]) or (right and right < batch["start"]):
                continue
        if request.get("ts_code") and row.get("ts_code"):
            permitted = str(request["ts_code"]).split(",")
            if not any(fnmatchcase(str(row["ts_code"]), p.strip()) for p in permitted):
                _fail("证券请求返回了未指定的代码，本页未写入。")
        for key in ("con_code", "hk_code"):
            if key in request and key in batch["fields"] and row[key] != request[key]:
                _fail("服务商响应与本批 " + key + " 不一致。")
        for key in ("list_status", "exchange", "trade_date", "nav_date", "period", "ann_date", "imp_ann_date", "ex_date", "record_date"):
            field = "end_date" if key == "period" and "end_date" in row else key
            if request.get(key) and field in row and row[field] not in (None, "") and str(row[field]) != str(request[key]):
                _fail("服务商响应与本批 " + key + " 不一致。")
        if batch.get("market_filter"):
            if batch["api"] == "bse_mapping":
                if not {row.get("n_code"), row.get("o_code")} & code_dates.keys():
                    continue
            else:
                code = row.get(batch.get("security_field", "ts_code"))
                if not code:
                    _fail("该市场过滤请求缺少证券身份字段。")
                if code not in code_dates:
                    continue
                if day and batch.get("date_field") in {"trade_date", "trade_time"} and not any(
                        (not a or a <= day) and (not b or day <= b) for a, b in code_dates[code]):
                    continue
                if batch["api"] == "stock_basic" and (
                        _board(row) not in batch["markets"] or not _overlaps(row, batch["start"], batch["end"])):
                    continue
        output.append({key: row[key] for key in chosen})
    return output


def scope_index(securities):
    """Build once per frozen job for repeated page projections."""
    return _code_dates(securities or [])
