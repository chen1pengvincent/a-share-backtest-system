"""Derive exact same-day sessions from retained SZSE disclosure full texts.

Every article returned by a complete daily channel query is read. A caller's
candidate flags and extracted text are not authoritative. Unknown or competing
same-code articles remain unresolved rather than being filtered away.
"""
from collections import defaultdict
from datetime import datetime, timezone
from html.parser import HTMLParser
import hashlib
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo

from lqw.contracts import ResearchBlocked, iso_date
from lqw.v04_inputs import timestamp

ROOT = Path(__file__).resolve().parents[1]
ENDPOINT = "https://www.szse.cn/api/search/content"
ZONE = ZoneInfo("Asia/Shanghai")
CLOCK = r"([0-9]{1,2})时([0-9]{1,2})分(?:([0-9]{1,2})秒)?"
INTERVAL = re.compile(r"本所自今日" + CLOCK + r"起对该(?:股|证券)实施临时停牌，于" + CLOCK + r"复牌。")
CODE = re.compile(r"(?<![0-9])[0-9]{6}(?![0-9])")


def _fail(message):
    raise ResearchBlocked("readiness_szse_disclosures", message)


def _json(raw):
    def pairs(values):
        result = {}
        for key, value in values:
            if key in result:
                _fail("深交所公告资料包含重复 JSON 字段。")
            result[key] = value
        return result
    def constant(_value):
        _fail("深交所公告资料包含非有限数值。")
    return json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _read(reference, root):
    if not isinstance(reference, dict) or set(reference) != {"path", "sha256"}:
        _fail("公告原件须绑定明确路径与摘要。")
    if (not isinstance(reference["path"], str) or not isinstance(reference.get("sha256"), str)
            or not re.fullmatch(r"[a-f0-9]{64}", reference["sha256"])):
        _fail("公告原件路径或摘要格式不正确。")
    path = Path(reference["path"])
    path = path if path.is_absolute() else Path(root) / path
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != reference["sha256"]:
        _fail("公告原件或回执摘要不一致。")
    return path, raw


def _int(value, minimum=0):
    if type(value) is not int or value < minimum:
        _fail("公告日期、页数或数量须为明确整数。")
    return value


def _date_millis(value):
    _int(value, 1)
    try:
        return datetime.fromtimestamp(value / 1000, ZONE).date().isoformat()
    except (ValueError, OverflowError, OSError):
        _fail("公告原文日期无效。")


def _source(item, url, params, root):
    path, raw = _read(item["body"], root)
    receipt_path, receipt_raw = _read(item["receipt"], root)
    receipt = _json(receipt_raw)
    identity = item["body"]["sha256"]
    if (receipt.get("accepted_transport") is not True or receipt.get("request_url") != url
            or receipt.get("method") != ("POST" if params is not None else "GET")
            or _canonical(receipt.get("params")) != _canonical(params)
            or receipt.get("body_sha256") != identity
            or type(receipt.get("body_bytes")) is not int or receipt["body_bytes"] != len(raw)
            or receipt.get("acquired_at") != item.get("acquired_at")
            or receipt.get("historical_known_at") is not None):
        _fail("公告回执与原件、请求或实际取得时刻不一致。")
    acquired = timestamp(receipt["acquired_at"])
    started = timestamp(receipt["started_at"])
    if not started <= acquired <= datetime.now(timezone.utc):
        _fail("公告回执的实际取得时间无效。")
    transport = receipt.get("transport")
    if transport is not None:
        if (type(receipt.get("returncode")) is not int or receipt["returncode"] != 0
                or not isinstance(transport, dict) or type(transport.get("http_code")) is not int
                or transport["http_code"] != 200 or type(transport.get("ssl_verify_result")) is not int
                or transport["ssl_verify_result"] != 0 or transport.get("url_effective") != url):
            _fail("公告原件没有成功且核验过证书的官方响应回执。")
    elif (type(receipt.get("http_status")) is not int or receipt["http_status"] != 200
            or receipt.get("final_url") != url or receipt.get("tls_verification_disabled") is not False):
        _fail("公告原件没有成功且核验过证书的官方响应回执。")
    return _json(raw), {"id": identity, "sha256": identity, "path": str(path), "url": url,
        "acquired_at": receipt["acquired_at"], "receipt_path": str(receipt_path),
        "receipt_sha256": item["receipt"]["sha256"]}


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.unsupported = [], False

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "iframe"}:
            self.unsupported = True

    def handle_data(self, data):
        self.parts.append(data)


def _text(html):
    parser = _Text()
    parser.feed(html)
    parser.close()
    # Keep flattened identity text even for unsupported markup. Otherwise a
    # competing article with a code split across inline tags could disappear
    # from the same-code group merely because it cannot establish a fact.
    return re.sub(r"\s+", " ", "".join(parser.parts)).strip(), not parser.unsupported


def _clock(hour, minute, second):
    h, m, s = int(hour), int(minute), int(second or "0")
    if h >= 24 or m >= 60 or s >= 60:
        return None
    return h * 3600 + m * 60 + s


def _interval(article, code):
    content = article["text"]
    if (article.get("text_supported") is not True or set(CODE.findall(content)) != {code}
            or article["document_path_date"] != article["query_date"]):
        return None
    matches = list(INTERVAL.finditer(content))
    if (len(matches) != 1 or content.count("本所自今日") != 1 or content.count("实施临时停牌") != 1
            or content.count("复牌") != 1 or "全天" in content):
        return None
    match = matches[0]
    values = match.groups()
    start, end = _clock(*values[:3]), _clock(*values[3:])
    if start is None or end is None or not 34200 <= start < end <= 54000:
        return None
    if 41400 < start < 46800 or 41400 < end < 46800:
        return None
    return {"start_seconds_after_midnight": start, "end_seconds_after_midnight": end,
            "start_precision": "second" if values[2] else "minute",
            "end_precision": "second" if values[5] else "minute", "exact_sentence": match.group(0)}


def _covers(intervals, start, end):
    reached = start
    for interval in intervals:
        if interval["end_seconds_after_midnight"] <= reached:
            continue
        if interval["start_seconds_after_midnight"] > reached:
            return False
        reached = interval["end_seconds_after_midnight"]
        if reached >= end:
            return True
    return False


def load_szse_disclosures(query_index_path, article_index_path, *, root=ROOT):
    query_path, article_path = Path(query_index_path), Path(article_index_path)
    query_path = query_path if query_path.is_absolute() else Path(root) / query_path
    article_path = article_path if article_path.is_absolute() else Path(root) / article_path
    query_bytes, article_bytes = query_path.read_bytes(), article_path.read_bytes()
    query_index, article_index = _json(query_bytes), _json(article_bytes)
    if (query_index.get("schema") != "szse-residual-exact-date-query-index-1"
            or article_index.get("schema") != "szse-residual-official-articles-1"
            or query_index.get("historical_signal_visibility_granted") is not False
            or query_index.get("failures") != [] or article_index.get("failures") != []
            or not isinstance(query_index.get("sources"), list) or not isinstance(article_index.get("sources"), list)):
        _fail("公告索引不完整，不能从部分查询选择停牌事实。")
    pages, sources, references = defaultdict(dict), [], defaultdict(set)
    expected_articles = {}
    for item in query_index["sources"]:
        on = iso_date(item["date"])
        page, total = _int(item["page"], 1), _int(item["total"])
        if page in pages[on]:
            _fail("同一日期的公告查询页重复。")
        stamp = int(datetime.fromisoformat(on).replace(tzinfo=ZONE).timestamp() * 1000)
        params = {"keyword": "", "time": stamp, "endTime": stamp, "range": "title",
                  "currentPage": page, "pageSize": 20, "scope": 1, "channelCode[]": "tempsuspension_news"}
        value, source = _source(item, ENDPOINT, params, root)
        if (_int(value.get("totalSize")) != total or _int(value.get("pageSize"), 1) != 20
                or not isinstance(value.get("data"), list)):
            _fail("公告查询原件的数量或分页条件不一致。")
        actual_page = _int(value.get("currentPage"))
        if actual_page != page and not (page == 1 and total == 0 and actual_page == 0 and value["data"] == []):
            _fail("公告查询原件页码与请求不一致。")
        pages[on][page] = (total, value["data"])
        sources.append(source)
        references[on].add(source["id"])
    for on, day_pages in pages.items():
        totals = {value[0] for value in day_pages.values()}
        if len(totals) != 1:
            _fail("同一天各页公告总数不一致。")
        total = totals.pop()
        count = max(1, (total + 19) // 20)
        if set(day_pages) != set(range(1, count + 1)):
            _fail("公告查询缺少完整分页。")
        for page, (_, rows) in sorted(day_pages.items()):
            if len(rows) != (min(20, total - (page - 1) * 20) if total else 0):
                _fail("公告查询分页行数不完整。")
            for row in rows:
                identifier = row.get("id")
                if (not isinstance(identifier, str) or not re.fullmatch(r"[0-9]+", identifier)
                        or identifier in expected_articles or row.get("chnlcode") != "tempsuspension_news"
                        or row.get("doctype") != "html" or _date_millis(row.get("docpubtime")) != on):
                    _fail("公告查询含重复身份、错误频道或错误日期。")
                suffix = row.get("docpubjsonurl")
                path_match = re.fullmatch(r"/disclosure/notice/temp/t([0-9]{8})_" + identifier + r"\.json", suffix or "")
                if not path_match:
                    _fail("公告查询所指的全文地址无效。")
                compact = path_match.group(1)
                iso_date(compact[:4] + "-" + compact[4:6] + "-" + compact[6:])
                if (row.get("docpuburl") not in
                        {"http://www.szse.cn" + suffix[:-5] + ".html", "https://www.szse.cn" + suffix[:-5] + ".html"}
                        or not isinstance(row.get("doctitle"), str) or not row["doctitle"]):
                    _fail("公告查询所指的全文地址或标题无效。")
                expected_articles[identifier] = (on, row)
    articles, grouped = {}, defaultdict(list)
    for item in article_index["sources"]:
        identifier = item.get("doc_id")
        if not isinstance(identifier, str) or identifier not in expected_articles or identifier in articles:
            _fail("全文索引有重复公告或不属于已完整查询的公告。")
        on, row = expected_articles[identifier]
        url = "https://www.szse.cn" + row["docpubjsonurl"]
        if (item.get("query_date") != on or item.get("url") != url or item.get("title") != row["doctitle"]
                or _canonical(item.get("publication_timestamp")) != _canonical(row["docpubtime"])):
            _fail("全文索引与实际公告查询身份或日期不一致。")
        value, source = _source(item, url, None, root)
        data = value.get("data")
        if (_int(value.get("code")) != 0 or not isinstance(data, dict)
                or str(_int(data.get("docId"), 1)) != identifier or data.get("chnlCode") != "tempsuspension_news"
                or data.get("jsonPath") != row["docpubjsonurl"]
                or data.get("url") != row["docpubjsonurl"][:-5] + ".html"
                or data.get("title") != row["doctitle"] or _int(data.get("pubTime"), 1) != row["docpubtime"]
                or _date_millis(data["pubTime"]) != on or not isinstance(data.get("content"), str)):
            _fail("公告全文与查询原件的身份、频道或日期不一致。")
        text, text_supported = _text(data["content"])
        if not text:
            _fail("已查询公告的全文为空，不能据此排除同股其它公告。")
        compact = re.search(r"/t([0-9]{8})_", row["docpubjsonurl"]).group(1)
        article = {"doc_id": identifier, "title": data["title"], "publication_timestamp": data["pubTime"],
                   "query_date": on, "document_path_date": compact[:4] + "-" + compact[4:6] + "-" + compact[6:],
                   "source_ref": source["id"], "text": text, "text_supported": text_supported,
                   "locator": "JSON data.content"}
        articles[identifier] = article
        sources.append(source)
        references[on].add(source["id"])
        for code in set(CODE.findall(text)):
            if code.startswith(("0", "3")):
                grouped[(code + ".SZ", on)].append(article)
    if set(articles) != set(expected_articles):
        _fail("已查询公告缺少全文，不能凭摘要排除同股其它公告。")
    facts = {}
    for (provider_code, on), values in grouped.items():
        if not 1 <= len(values) <= 3:
            continue
        intervals = [_interval(value, provider_code[:6]) for value in values]
        if any(value is None for value in intervals):
            continue
        intervals.sort(key=lambda value: value["start_seconds_after_midnight"])
        if any(left["end_seconds_after_midnight"] > right["start_seconds_after_midnight"]
               for left, right in zip(intervals, intervals[1:])):
            continue
        # This narrow supplement admits direct intraday facts only. Check
        # both trading sessions; the lunch break cannot make a full halt partial.
        if _covers(intervals, 34200, 41400) and _covers(intervals, 46800, 54000):
            continue
        facts[(provider_code, on)] = {"suspended": False,
            "opening_blocked": any(value["start_seconds_after_midnight"] <= 34200 < value["end_seconds_after_midnight"] for value in intervals),
            "official_time_semantics": {"timezone": "Asia/Shanghai", "intervals": intervals},
            "official_rows": values, "source_refs": sorted(references[on])}
    return {"facts": facts, "sources": sources, "support": {
        "szse_disclosure_query_index": {"path": str(query_path), "bytes": query_bytes, "sha256": hashlib.sha256(query_bytes).hexdigest()},
        "szse_disclosure_article_index": {"path": str(article_path), "bytes": article_bytes, "sha256": hashlib.sha256(article_bytes).hexdigest()}}}
