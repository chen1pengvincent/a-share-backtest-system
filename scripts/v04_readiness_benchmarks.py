"""Load four explicitly reviewed index series from retained provider originals.

This module performs no requests, writes, interpolation, or index arithmetic.
The caller supplies every required observation date, including the preceding
session used as the account baseline and any terminal execution observation.
"""
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path

from lqw.contracts import ResearchBlocked, iso_date
from lqw.v04_inputs import timestamp


SCHEMA = "v04-reviewed-benchmarks-1"
EXPECTED = {
    ("CSI300", "price_index"): {
        "ts_code": "000300.SH", "name": "沪深300", "fullname": "沪深300指数", "market": "SSE",
        "base_date": "20041231", "list_date": "20050408",
        "publishers": {"中证指数有限公司", "中证指数有限公司、上海证券交易所"}},
    ("CSI300", "total_return"): {
        "ts_code": "H00300.CSI", "name": "300收益", "fullname": "沪深300全收益指数", "market": "CSI",
        "base_date": "20041231", "list_date": "20050408", "publishers": {"中证指数有限公司"}},
    ("CSI_ALL", "price_index"): {
        "ts_code": "000985.CSI", "name": "中证全指", "fullname": "中证全指指数", "market": "CSI",
        "base_date": "20041231", "list_date": "20110802", "publishers": {"中证指数有限公司"}},
    ("CSI_ALL", "total_return"): {
        "ts_code": "H00985.CSI", "name": "中证全指全收益", "fullname": "中证全指全收益指数", "market": "CSI",
        "base_date": "20041231", "list_date": "20110802", "publishers": {"中证指数有限公司"}},
}
ENTRY_FIELDS = {"series_id", "kind", "ts_code", "identity_body_sha256", "series_body_sha256"}


def _fail(message):
    raise ResearchBlocked("readiness_benchmark_review", message)


def _hash(value):
    return hashlib.sha256(value).hexdigest()


def _digest(value):
    return _hash(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode())


def _sha(value):
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _date(value):
    if not isinstance(value, str):
        _fail("基准日期必须是明确的日期字符串。")
    return iso_date(value[:4] + "-" + value[4:6] + "-" + value[6:] if len(value) == 8 else value)


def _complete(container):
    # The wire flag is authoritative even if an earlier index mistakenly said
    # false. Unknown flag representations are not evidence of completeness.
    for key in ("has_more", "hasMore", "at_limit"):
        if key in container and container[key] is not None and container[key] is not False:
            _fail("基准原件存在后续页或截断标志，不能当作完整序列。")


def _read(originals, body_sha256, api):
    candidates = [s for s in originals.sources if s.get("body_sha256") == body_sha256 and s.get("api") == api]
    if len(candidates) != 1:
        _fail("已审基准必须唯一绑定已纳入索引的正确接口原件，不能猜选另一版本。")
    source = candidates[0]
    if (source.get("accepted") is not True or source.get("at_limit") is not False
            or source.get("wire_has_more") is True):
        _fail("基准原件未被完整接受。")
    # The shared reader validates both retained hashes and updates its exact
    # used-original tracking. Parse the same bytes with Decimal for close
    # precision; the shared general reader uses ordinary JSON floats.
    originals.read(source)
    raw = Path(source["body_path"]).read_bytes()
    receipt_raw = Path(source["receipt_path"]).read_bytes()
    if _hash(raw) != body_sha256 or _hash(receipt_raw) != source["receipt_sha256"]:
        _fail("基准正文或回执在读取期间发生变化。")
    try:
        wire = json.loads(raw, parse_float=Decimal)
        receipt = json.loads(receipt_raw)
    except (ValueError, TypeError):
        _fail("基准正文或回执格式无效。")
    if not isinstance(wire, dict) or type(wire.get("code")) is not int or wire["code"] != 0:
        _fail("基准原始响应并非成功响应。")
    data = wire.get("data")
    if not isinstance(data, dict) or not isinstance(receipt, dict):
        _fail("基准正文或回执缺少完整结构。")
    result = receipt.get("result", receipt)
    if not isinstance(result, dict):
        _fail("基准回执结果无效。")
    for part in (wire, data, receipt, result):
        _complete(part)
    request = receipt.get("call", receipt.get("request"))
    if (not isinstance(request, dict) or request.get("api", request.get("api_name")) != api
            or request.get("params") != source.get("params")
            or receipt.get("body_sha256", receipt.get("response_sha256")) != body_sha256
            or result.get("accepted") is not True or type(result.get("business_code")) is not int
            or result["business_code"] != 0 or type(result.get("http_status")) is not int
            or result["http_status"] != 200 or result.get("at_limit") is not False):
        _fail("基准回执与所选接口、请求、正文或成功状态不一致。")
    if result.get("response_sha256") != body_sha256:
        _fail("基准回执的响应摘要与正文不一致。")
    fields, items = data.get("fields"), data.get("items")
    if (not isinstance(fields, list) or any(not isinstance(x, str) for x in fields)
            or len(fields) != len(set(fields)) or not isinstance(items, list)
            or len(items) != source.get("row_count") or len(items) != result.get("row_count")
            or any(not isinstance(row, list) or len(row) != len(fields) for row in items)):
        _fail("基准原件字段、行数或回执行数不一致。")
    limit = request.get("limit")
    if type(limit) is not int or limit <= 0 or len(items) >= limit:
        _fail("基准请求缺少明确上限，或返回已达到截断上限。")
    acquired, validated = source.get("captured_at"), source.get("validated_at")
    if timestamp(validated) < timestamp(acquired):
        _fail("基准校验时刻早于真实取得时刻。")
    return source, [dict(zip(fields, row, strict=True)) for row in items]


def load_reviewed_benchmarks(originals, review, *, required_dates):
    """Return report-ready CSI300/CSI_ALL versions, or {} without a review.

    ``review`` has schema ``v04-reviewed-benchmarks-1`` and exactly four
    ``entries``. Each entry binds series_id/kind/ts_code plus the SHA-256 of
    its index_basic identity and index_daily series. A malformed/incomplete
    review blocks the entire result. Only explicit None means no benchmark.
    """
    if review is None:
        return {}
    if not isinstance(review, dict) or review.get("schema") != SCHEMA:
        _fail("基准必须提供明确的四类原件复核清单。")
    entries = review.get("entries")
    if not isinstance(entries, list) or len(entries) != len(EXPECTED):
        _fail("基准清单必须同时包含两个指数各自的价格和全收益原件。")
    if isinstance(required_dates, (str, bytes)):
        _fail("基准必需日期必须明确列出，包含账户基点和全部观察日。")
    try:
        dates = [_date(value) for value in required_dates]
    except (TypeError, ValueError):
        _fail("基准必需日期无效。")
    if not dates or len(dates) != len(set(dates)):
        _fail("基准必需日期不能为空或重复。")
    required = sorted(dates)
    bound = {}
    for entry in entries:
        if (not isinstance(entry, dict) or set(entry) != ENTRY_FIELDS
                or any(not isinstance(value, str) for value in entry.values())):
            _fail("基准条目必须明确绑定指数、类别、代码及两份原件摘要。")
        key = (entry["series_id"], entry["kind"])
        if key not in EXPECTED or key in bound or entry["ts_code"] != EXPECTED[key]["ts_code"]:
            _fail("基准代码、价格或全收益类别不匹配，不能彼此替代。")
        if not all(_sha(entry[name]) for name in ("identity_body_sha256", "series_body_sha256")):
            _fail("基准原件摘要无效。")
        bound[key] = entry
    if set(bound) != set(EXPECTED):
        _fail("基准复核清单缺少必需类别。")
    result = {"CSI300": [], "CSI_ALL": []}
    parsed = {}
    def source_rows(body_sha, api):
        key = (body_sha, api)
        if key not in parsed:
            parsed[key] = _read(originals, body_sha, api)
        return parsed[key]
    for key, expected in EXPECTED.items():
        entry = bound[key]
        identity_source, identities = source_rows(entry["identity_body_sha256"], "index_basic")
        matches = [row for row in identities if row.get("ts_code") == expected["ts_code"]]
        if (len(matches) != 1 or any(matches[0].get(name) != expected[name]
                for name in ("ts_code", "name", "fullname", "market", "base_date", "list_date"))
                or matches[0].get("publisher") not in expected["publishers"]
                or matches[0].get("category") != "规模指数"):
            _fail("基准正式身份与已核代码、名称、市场或编制机构不一致。")
        source, observations = source_rows(entry["series_body_sha256"], "index_daily")
        if source["params"].get("ts_code") != expected["ts_code"]:
            _fail("基准行情请求不是所选指数的明确代码请求。")
        values = {}
        for row in observations:
            if row.get("ts_code") != expected["ts_code"]:
                _fail("基准原件混入其他指数，不能按结果筛选后使用。")
            on = _date(row.get("trade_date"))
            if on in values:
                _fail("基准原件存在重复日期，不能覆盖其中一行。")
            try:
                number = Decimal(str(row.get("close")))
            except (InvalidOperation, ValueError):
                _fail("基准收盘值不是有效数字。")
            if not number.is_finite() or number <= 0:
                _fail("基准收盘值必须是有限正数。")
            values[on] = str(number)
        missing = [on for on in required if on not in values]
        if missing:
            _fail(f"基准 {expected['ts_code']} 缺少 {len(missing)} 个必需日期（首个 {missing[0]}），不能填补或缩小比较区间。")
        acquisition = max((identity_source["captured_at"], source["captured_at"]), key=timestamp)
        validation = max((identity_source["validated_at"], source["validated_at"]), key=timestamp)
        result[key[0]].append({
            "kind": key[1], "version": "tushare-reviewed-" + _digest(entry),
            "ts_code": expected["ts_code"], "name": expected["fullname"],
            "source_refs": sorted({entry["identity_body_sha256"], entry["series_body_sha256"]}),
            "identity_body_sha256": entry["identity_body_sha256"], "series_body_sha256": entry["series_body_sha256"],
            "acquired_at": acquisition, "validated_at": validation, "evidence_kind": "latest_series",
            "historical_signal_visibility_granted": False,
            "review_content_sha256": _digest(review),
            "required_dates": {"count": len(required), "start": required[0], "end": required[-1], "sha256": _digest(required)},
            "rows": [{"date": on, "close": values[on]} for on in sorted(values)],
        })
    return result
