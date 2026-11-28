"""Verify retained SZSE monthly halt tables without requests or state overrides.

The tables enumerate positive halt events. A missing row is not proof of normal
trading, and an old month's open-ended event is not a confirmed later interval.
"""
from datetime import datetime, timezone
from html import unescape
from html.parser import HTMLParser
import gzip
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urljoin, urlsplit, urlunsplit

from lqw.contracts import ResearchBlocked, iso_date
from lqw.v04_inputs import timestamp

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "v04-official-szse-halt-month-index-1"
CATALOG_URL = "https://www.szse.cn/market/periodical/month/index.html"
ALLOWED_HOSTS = {"www.szse.cn", "docs.static.szse.cn"}
HEADERS = ["代码 Code", "证券简称 Securities", "停牌原因 Reason for Suspension", "停牌时间 Susp. Time", "复牌时间 Resume Time"]
ROW_LOCATOR_KIND = "html_table_tr_zero_based"


def _fail(message):
    raise ResearchBlocked("readiness_szse_sessions", message)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _loads(raw):
    def pairs(values):
        output = {}
        for key, value in values:
            if key in output:
                _fail("停牌索引或回执包含重复 JSON 键。")
            output[key] = value
        return output
    return json.loads(raw, object_pairs_hook=pairs)


def _path(root, name):
    if not isinstance(name, str) or not name:
        _fail("深交所原件路径缺失。")
    path = Path(name)
    return path if path.is_absolute() else root / path


def _html(raw):
    try:
        value = raw.decode("utf-8")
    except UnicodeDecodeError:
        try:
            value = raw.decode("gb18030")
        except UnicodeDecodeError:
            _fail("深交所表格不能按原编码完整读取。")
    if "\ufffd" in value or "\x00" in value:
        _fail("深交所表格含损坏字符。")
    return value


def _official_url(url):
    if not isinstance(url, str):
        return False
    parsed = urlsplit(url)
    return (parsed.scheme == "https" and parsed.hostname in ALLOWED_HOSTS
            and parsed.username is None and parsed.password is None and parsed.port in (None, 443))


def _read_source(value, root):
    if not isinstance(value, dict) or not _official_url(value.get("url")):
        _fail("深交所原件必须使用已核对的官方 HTTPS 地址。")
    path, receipt_path = _path(root, value.get("path")), _path(root, value.get("receipt_path"))
    raw, receipt_raw = path.read_bytes(), receipt_path.read_bytes()
    identity = _sha(raw)
    if (len(raw) > 2_000_000 or value.get("id") != identity or value.get("sha256") != identity
            or value.get("receipt_sha256") != _sha(receipt_raw)):
        _fail("深交所正文或回执摘要不一致。")
    receipt = _loads(receipt_raw)
    if not isinstance(receipt, dict):
        _fail("深交所回执结构无效。")
    transport = receipt.get("transport", {})
    if not isinstance(transport, dict):
        _fail("深交所传输回执结构无效。")
    if (receipt.get("request_url") != value["url"] or receipt.get("method") != "GET"
            or receipt.get("body_sha256") != identity or receipt.get("acquired_at") != value.get("acquired_at")
            or receipt.get("accepted_transport") is not True
            or type(receipt.get("returncode")) is not int or receipt["returncode"] != 0
            or type(transport.get("http_code")) is not int or transport["http_code"] != 200
            or type(transport.get("ssl_verify_result")) is not int or transport["ssl_verify_result"] != 0
            or transport.get("url_effective") != value["url"]
            or receipt.get("historical_known_at") is not None
            or type(receipt.get("body_bytes")) is not int or receipt["body_bytes"] != len(raw)
            or _path(root, receipt.get("body_path")).resolve() != path.resolve()):
        _fail("深交所响应状态、网址、时间或正文绑定不一致。")
    acquired, started = timestamp(receipt["acquired_at"]), timestamp(receipt["started_at"])
    if started > acquired or acquired > datetime.now(timezone.utc):
        _fail("深交所请求或取得时间无效。")
    if _sha(_path(root, receipt.get("headers_path")).read_bytes()) != receipt.get("headers_sha256"):
        _fail("深交所 HTTP 响应头摘要不一致。")
    public = {key: value[key] for key in ("id", "sha256", "path", "url", "acquired_at", "receipt_path", "receipt_sha256")}
    return raw, public


class _Table(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables, self.table, self.row, self.cell = [], None, None, None
        self.in_caption = False
        self.caption_parts = []

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            if self.table is not None:
                _fail("停牌表不能包含未解析的嵌套表格。")
            self.table = {"caption": "", "rows": [], "cell_kinds": []}
            self.tables.append(self.table)
        if self.table is None:
            return
        if tag == "caption":
            self.in_caption = True
        if tag == "tr":
            if self.row is not None:
                _fail("停牌表行未闭合。")
            self.row, self.kinds = [], []
        if tag in {"td", "th"}:
            if self.cell is not None or self.row is None or any(k.lower() in {"rowspan", "colspan"} for k, _ in attrs):
                _fail("停牌表列未闭合或存在未支持的合并单元格。")
            self.cell, self.cell_kind = [], tag
        if tag == "br" and self.cell is not None:
            self.cell.append(" ")
        if tag in {"script", "style"}:
            _fail("停牌表中不能包含执行内容。")

    def handle_endtag(self, tag):
        # The exchange's historical HTML uses </br> for its bilingual headers.
        if tag == "br" and self.cell is not None:
            self.cell.append(" ")
        if tag == "table":
            if self.table is None or self.row is not None or self.cell is not None or self.in_caption:
                _fail("停牌表结构未完整闭合。")
            self.table = None
            return
        if self.table is None:
            return
        if tag in {"td", "th"}:
            if self.cell is None or tag != self.cell_kind:
                _fail("停牌表列边界不一致。")
            self.row.append(" ".join("".join(self.cell).split()))
            self.kinds.append(tag)
            self.cell = None
        if tag == "tr":
            if self.row is None or self.cell is not None:
                _fail("停牌表行边界不一致。")
            self.table["rows"].append(self.row)
            self.table["cell_kinds"].append(self.kinds)
            self.row = None
        if tag == "caption":
            self.in_caption = False
            self.table["caption"] = " ".join("".join(self.caption_parts).split())
            self.caption_parts = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)
        if self.table is not None and self.in_caption:
            self.caption_parts.append(data)


def _parse_table(raw, month):
    parser = _Table()
    parser.feed(_html(raw))
    parser.close()
    if parser.table is not None or len(parser.tables) != 1:
        _fail("月报停牌明细必须是一张完整表格。")
    table = parser.tables[0]
    if ("证券停牌情况" not in table["caption"] or f"（{month.replace('-', '.')}）" not in table["caption"]
            or not table["rows"] or table["rows"][0] != HEADERS
            or table["cell_kinds"][0] != ["th"] * 5):
        _fail("停牌表月份或五列表头不匹配。")
    rows = []
    for row_index, cells in enumerate(table["rows"][1:], start=1):
        if (len(cells) != 5 or table["cell_kinds"][row_index] != ["td"] * 5
                or not re.fullmatch(r"[0-9]{6}", cells[0])):
            _fail("停牌表证券代码或列结构不明确。")
        rows.append({"row": {"code": cells[0], "name": cells[1], "reason": cells[2],
            "suspend_at_raw": cells[3], "resume_at_raw": cells[4], "cells": list(cells)},
            "row_index": row_index, "table_index": 0, "row_locator_kind": ROW_LOCATOR_KIND})
    return rows, table["caption"]


def _date_prefix(value):
    match = re.match(r"^([0-9]{4})/([0-9]{2})/([0-9]{2})(?:\s|$)", value)
    if not match or match[1] == "9999":
        return None
    try:
        return iso_date("-".join(match.groups()))
    except ResearchBlocked:
        return None


def _targets(index, root):
    origin = index["target_input"]
    raw = _path(root, origin["path"]).read_bytes()
    if _sha(raw) != origin["sha256"]:
        _fail("停牌目标集合摘要不一致。")
    rows = [_loads(line) for line in gzip.decompress(raw).decode().splitlines() if line]
    expected = sorted({(item["security_id"], item["provider_code"], item["date"])
        for item in rows if item["provider_code"].endswith(".SZ")})
    targets = index.get("targets", [])
    actual = [(item["security_id"], item["provider_code"], item["date"]) for item in targets]
    if not expected or actual != expected or len(actual) != len(set(actual)):
        _fail("停牌目标须等于冻结队列中的完整深市集合。")
    for _, code, on in actual:
        if not re.fullmatch(r"[0-9]{6}\.SZ", code):
            _fail("深市目标代码无效。")
        iso_date(on)
    return targets


def load_szse_sessions(index_path, *, root=ROOT):
    """Return exact retained rows and all sources needed to inspect each day.

    Dates contain every current-month row starting/resuming on that day, plus
    rows whose supplied boundaries overlap it. Missing or malformed boundaries
    stay visible; this helper never derives permissive suspension booleans.
    """
    root = Path(root)
    try:
        index_path = _path(root, str(index_path))
        index_raw = index_path.read_bytes()
        index = _loads(index_raw)
        if not isinstance(index, dict) or index.get("schema") != SCHEMA:
            _fail("深交所月报索引版本不受支持。")
        targets = _targets(index, root)
        dates = sorted({item["date"] for item in targets})
        expected_months = sorted({on[:7] for on in dates})
        months = index["months"]
        if [item["month"] for item in months] != expected_months:
            _fail("深交所月表索引必须完整且唯一覆盖目标月份。")
        catalog_raw, catalog_source = _read_source(index["catalog"], root)
        if catalog_source["url"] != CATALOG_URL:
            _fail("深交所月报目录地址不匹配。")
        pairs = re.findall(r"value:\s*'([^']+)'\s*,\s*text:\s*'([0-9]{4}-[0-9]{2})'", _html(catalog_raw))
        catalog = {}
        for url, month in pairs:
            if month in catalog:
                _fail("官方月报目录有重复月份。")
            catalog[month] = urljoin(CATALOG_URL, url)
        sources = {catalog_source["id"]: catalog_source}
        output, day_refs, month_details = {}, {}, []
        for item in months:
            month = item["month"]
            directory_raw, directory_source = _read_source(item["directory"], root)
            table_raw, table_source = _read_source(item["table"], root)
            if directory_source["url"] != catalog.get(month):
                _fail("月目录地址不在官方月份目录中。")
            links = [urljoin(directory_source["url"], href) for href, label in re.findall(
                r'<a[^>]+href=[\"\']([^\"\']+)[\"\'][^>]*>(.*?)</a>', _html(directory_raw), re.S)
                if " ".join(unescape(re.sub(r"<[^>]+>", " ", label)).split()) == "证券停牌情况"]
            if len(links) != 1:
                _fail("月目录必须唯一指向证券停牌明细。")
            parsed = urlsplit(links[0])
            upgraded = parsed.scheme == "http" and parsed.hostname == "docs.static.szse.cn"
            official_link = urlunsplit(("https", parsed.netloc, parsed.path, parsed.query, parsed.fragment)) if upgraded else links[0]
            if table_source["url"] != official_link:
                _fail("停牌表地址与月目录链接不一致。")
            parsed_rows, caption = _parse_table(table_raw, month)
            for source in (directory_source, table_source):
                if source["id"] in sources and sources[source["id"]] != source:
                    _fail("同一官方正文出现不同来源绑定。")
                sources[source["id"]] = source
            refs = sorted([catalog_source["id"], directory_source["id"], table_source["id"]])
            for on in [value for value in dates if value.startswith(month)]:
                output[on] = []
                day_refs[on] = refs
                for parsed_row in parsed_rows:
                    row = parsed_row["row"]
                    start, resume = _date_prefix(row["suspend_at_raw"]), _date_prefix(row["resume_at_raw"])
                    if (start is None or start == on or resume == on
                            or (start < on and (resume is None or on < resume))):
                        relation = ("start_on_date" if start == on else "resume_on_date" if resume == on
                            else "finite_interval_spans_date" if start is not None and resume is not None
                            else "unknown_boundary_context_not_active_interval_proof")
                        output[on].append({**parsed_row, "source_ref": table_source["id"], "date_relation": relation})
            month_details.append({"month": month, "caption": caption, "rows": len(parsed_rows),
                "source_ref": table_source["id"], "directory_source_ref": directory_source["id"],
                "catalog_source_ref": catalog_source["id"], "original_table_link": links[0], "https_upgrade_only": upgraded})
        support = {"szse_halt_month_index": {"path": str(index_path), "bytes": index_raw, "sha256": _sha(index_raw)}}
        return {"dates": output, "day_source_refs": day_refs, "sources": list(sources.values()), "support": support,
            "targets": targets, "month_details": month_details, "row_locator_kind": ROW_LOCATOR_KIND,
            "field_meanings": dict(zip(("code", "name", "reason", "suspend_at_raw", "resume_at_raw"), HEADERS)),
            "scope": "Positive events from each target month's complete HTML; absence does not establish trading. Cross-month event completeness is not granted.",
            "unknown_resume_sentinel": "9999/12/31 00:00"}
    except ResearchBlocked:
        raise
    except (KeyError, TypeError, ValueError, OSError, UnicodeError) as exc:
        _fail("深交所停牌原件结构或文件无效：" + str(exc))
