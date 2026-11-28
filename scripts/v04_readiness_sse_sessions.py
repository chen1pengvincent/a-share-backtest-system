"""Validate retained SSE daily halt tables without interpreting market state.

All rows and the complete daily page-reference set survive this boundary.
Qualification, provider conflicts, and stock/session selection belong to callers.
"""
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import parse_qsl, urlsplit

from lqw.contracts import ResearchBlocked, iso_date
from lqw.v04_inputs import timestamp

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "official-sse-target-date-source-index-1"
LEGEND_SHA256 = "32fc98ea41e599f457609247ba68defb82e6d855aa2551da6923dbf7e44153a7"
LEGEND_RECEIPT_SHA256 = "75f29bd54fa21bf4d513717810e41264a7ad85aae44a2d908ccd3e02fa28a1cf"
LEGEND_URL = "https://www.sse.com.cn/xhtml/home/2021public/querySearch/search_tradeTip_2021.js"
REFERER = "https://www.sse.com.cn/disclosure/dealinstruc/suspension/stock/"
SQL_ID = "GW_PL_JYTS_TFPXX"
ROW_FIELDS = {"startStopDate", "stopReason", "productCode", "endStopReason", "controlType",
              "endStopDate", "stopTime", "type", "productName"}


def _fail(message):
    raise ResearchBlocked("readiness_sse_sessions", message)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _integer(value, minimum=0):
    if type(value) is not int or value < minimum:
        _fail("上交所分页字段必须是明确的非负整数，不能用布尔值或小数代替。")
    return value


def _pairs(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            _fail("上交所原件含重复 JSON 字段，不能选择其中一个值。")
        value[key] = item
    return value


def _json(raw):
    def invalid_constant(_value):
        _fail("上交所原件含非有限数值。")
    return json.loads(raw, object_pairs_hook=_pairs, parse_constant=invalid_constant)


def _path(value, root):
    if not isinstance(value, str) or not value:
        _fail("上交所原件必须有明确文件路径。")
    path = Path(value)
    return path if path.is_absolute() else root / path


def _read(reference, root):
    if not isinstance(reference, dict) or set(reference) != {"path", "sha256"}:
        _fail("上交所原件引用必须同时绑定路径与摘要。")
    digest = reference["sha256"]
    if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
        _fail("上交所原件摘要格式无效。")
    path = _path(reference["path"], root)
    raw = path.read_bytes()
    if _sha(raw) != digest:
        _fail("上交所原件或收取回执的摘要不一致。")
    return path, raw


def _params(on, page):
    compact = on.replace("-", "")
    return {"isPagination": "true", "sqlId": SQL_ID, "pageHelp.pageSize": 25,
            "pageHelp.pageNo": page, "productCode": "", "keyWords": "",
            "startStopDate": compact, "endStopDate": compact}


def _url(value, params):
    if not isinstance(value, str):
        _fail("上交所收取回执缺少实际请求网址。")
    parsed = urlsplit(value)
    pairs = parse_qsl(parsed.query, keep_blank_values=True, strict_parsing=True)
    expected = {key: str(val) for key, val in params.items()}
    if (parsed.scheme != "https" or parsed.netloc != "query.sse.com.cn"
            or parsed.path != "/commonSoaQuery.do" or parsed.fragment
            or len(pairs) != len(expected) or dict(pairs) != expected):
        _fail("上交所回执的网址、接口、日期或分页参数不匹配。")


def _receipt(receipt, body, *, acquired=None):
    if (not isinstance(receipt, dict) or type(receipt.get("status")) is not int
            or receipt["status"] != 200 or receipt.get("sha256") != _sha(body)
            or type(receipt.get("bytes")) is not int or receipt["bytes"] != len(body)):
        _fail("上交所回执的成功状态、正文摘要或字节数不一致。")
    began, finished = timestamp(receipt.get("started_at")), timestamp(receipt.get("finished_at"))
    if began > finished or finished > datetime.now(timezone.utc):
        _fail("上交所原件收取时刻倒置或晚于当前时刻。")
    if acquired is not None and (not isinstance(acquired, str) or acquired != receipt["finished_at"]):
        _fail("上交所索引的取得时刻与实际回执不一致。")
    if receipt.get("historical_known_at") is not None:
        _fail("上交所最新查询原件不能冒充历史当时可见资料。")
    return receipt["finished_at"]


def _source(path, body, receipt_path, receipt_raw, receipt, *, url):
    return {"id": _sha(body), "sha256": _sha(body), "path": str(path), "url": url,
            "acquired_at": receipt["finished_at"], "receipt_path": str(receipt_path),
            "receipt_sha256": _sha(receipt_raw)}


def load_sse_sessions(index_path, *, root=ROOT):
    """Return verified rows, all daily refs, archive sources, and index bytes.

    The approved legend's exact body and acquisition receipt are pinned. No map
    supplied by an input review is trusted, and no returned row is discarded.
    A missing/invalid source or incomplete date blocks the entire load.
    """
    try:
        return _load(index_path, Path(root))
    except ResearchBlocked:
        raise
    except (OSError, KeyError, TypeError, ValueError, OverflowError, AttributeError):
        _fail("上交所日表索引、原件或回执结构无效，停止载入。")


def _load(index_path, root):
    path = _path(str(index_path), root)
    raw = path.read_bytes()
    index = _json(raw)
    if (not isinstance(index, dict) or index.get("schema") != SCHEMA
            or index.get("historical_signal_visibility_granted") is not False
            or not isinstance(index.get("sources"), list) or not index["sources"]):
        _fail("上交所日表需要完整、明确且不授予历史可见性的原件索引。")
    legend = index.get("time_map_javascript")
    if not isinstance(legend, dict) or legend.get("sha256") != LEGEND_SHA256:
        _fail("上交所股票日表须绑定已审查的原始时段说明脚本。")
    legend_path, legend_raw = _read(legend, root)
    legend_receipt_path = legend_path.with_name(legend_path.name + ".receipt.json")
    legend_receipt_raw = legend_receipt_path.read_bytes()
    if _sha(legend_receipt_raw) != LEGEND_RECEIPT_SHA256:
        _fail("上交所时段说明脚本的原始取得回执不一致。")
    legend_receipt = _json(legend_receipt_raw)
    _receipt(legend_receipt, legend_raw)
    if legend_receipt.get("url") != LEGEND_URL or legend_receipt.get("final_url") != LEGEND_URL:
        _fail("上交所时段说明必须来自已核实的官方脚本网址。")
    sources = [_source(legend_path, legend_raw, legend_receipt_path, legend_receipt_raw,
                       legend_receipt, url=LEGEND_URL)]
    grouped = defaultdict(dict)
    for entry in index["sources"]:
        if not isinstance(entry, dict):
            _fail("上交所日表索引条目无效。")
        on = iso_date(entry.get("query_date"))
        page = _integer(entry.get("page"), 1)
        count, total, number = (_integer(entry.get(key)) for key in ("page_count", "total", "row_count"))
        if count != max(1, (total + 24) // 25) or page > count or number != min(25, max(0, total - (page - 1) * 25)):
            _fail("上交所索引的总行数、页数或当前页行数不一致。")
        params = _params(on, page)
        actual_params = entry.get("request_params")
        if (actual_params != params or not isinstance(actual_params, dict)
                or type(actual_params.get("pageHelp.pageNo")) is not int
                or type(actual_params.get("pageHelp.pageSize")) is not int):
            _fail("上交所索引必须使用完整的当日日表请求，不能带证券筛选条件。")
        body_path, body = _read(entry.get("body"), root)
        receipt_path, receipt_raw = _read(entry.get("receipt"), root)
        receipt = _json(receipt_raw)
        if not isinstance(entry.get("acquired_at"), str):
            _fail("上交所索引缺少实际取得时刻。")
        _receipt(receipt, body, acquired=entry["acquired_at"])
        _url(receipt.get("url"), params)
        _url(receipt.get("final_url"), params)
        if "request_params" in receipt and (receipt["request_params"] != params
                or type(receipt["request_params"].get("pageHelp.pageNo")) is not int
                or type(receipt["request_params"].get("pageHelp.pageSize")) is not int):
            _fail("上交所回执中的请求参数与原始网址不一致。")
        if (receipt.get("request_method", "GET") != "GET"
                or receipt.get("referer", REFERER) != REFERER):
            _fail("上交所回执的请求方法或页面来源不一致。")
        doc = _json(body)
        if (not isinstance(doc, dict) or doc.get("sqlId") != SQL_ID or doc.get("isPagination") != "true"
                or doc.get("actionErrors") != [] or doc.get("actionMessages") != []
                or doc.get("fieldErrors") != {}):
            _fail("上交所正文不是对应接口的成功分页响应。")
        pagination, rows = doc.get("pageHelp"), doc.get("result")
        if not isinstance(pagination, dict) or not isinstance(rows, list) or pagination.get("data") != rows:
            _fail("上交所正文的两份分页结果不一致。")
        for key, expected in (("pageNo", page), ("pageCount", count), ("total", total), ("pageSize", 25), ("pageSizeWithOutLimit", 25)):
            if _integer(pagination.get(key)) != expected:
                _fail("上交所原始分页信息与索引不一致。")
        if len(rows) != number:
            _fail("上交所实际返回行数与索引不一致。")
        for row in rows:
            if not isinstance(row, dict) or set(row) != ROW_FIELDS or any(not isinstance(value, str) for value in row.values()):
                _fail("上交所股票日表字段无效，不能混用旧表或基金表。")
            if not re.fullmatch(r"[0-9]{6}", row["productCode"]):
                _fail("上交所原始证券代码格式无效。")
            for key in ("startStopDate", "endStopDate"):
                value = row[key]
                if value:
                    if not re.fullmatch(r"[0-9]{8}", value):
                        _fail("上交所停复牌日期格式无效。")
                    iso_date(value[:4] + "-" + value[4:6] + "-" + value[6:])
            compact = on.replace("-", "")
            if not row["startStopDate"] or row["startStopDate"] > compact or (row["endStopDate"] and row["endStopDate"] < compact):
                _fail("上交所原始区间不覆盖所请求日期，不能移用到该日。")
        identity = _sha(body)
        if page in grouped[on]:
            _fail("上交所同一天的日表存在重复页。")
        grouped[on][page] = {"rows": rows, "total": total, "count": count, "source_ref": identity}
        sources.append(_source(body_path, body, receipt_path, receipt_raw, receipt, url=receipt["url"]))
    dates, day_source_refs = {}, {}
    for on, pages in sorted(grouped.items()):
        first = pages.get(1)
        if first is None or set(pages) != set(range(1, first["count"] + 1)):
            _fail("上交所日表缺页，不能依据不完整列表判断唯一记录。")
        rows, seen_rows, refs = [], set(), [LEGEND_SHA256]
        for page in sorted(pages):
            item = pages[page]
            if (item["count"], item["total"]) != (first["count"], first["total"]):
                _fail("上交所同一天的各页总数发生变化。")
            refs.append(item["source_ref"])
            for offset, row in enumerate(item["rows"]):
                canonical = json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                if canonical in seen_rows:
                    _fail("上交所同一天的完整分页包含重复行。")
                seen_rows.add(canonical)
                rows.append({"row": row, "source_ref": item["source_ref"], "row_index": offset})
        if len(rows) != first["total"]:
            _fail("上交所全页合计行数与官方总数不符。")
        dates[on], day_source_refs[on] = rows, sorted(refs)
    return {"dates": dates, "day_source_refs": day_source_refs, "sources": sources,
            "support": {"sse_sessions_index": {"path": str(path), "bytes": raw, "sha256": _sha(raw)}},
            "legend_ref": LEGEND_SHA256}
