"""通用补证链：把「事件发现→原件归档→字段解析→身份校验→证据登记→新版本」做成可复核流程。

设计约束（与交接文档一致）：

* 本模块不联网。网络取得由 ``scripts/m3_supplement.py`` 在准备阶段完成并落盘；
  正式回测只读取已落盘原件与哈希。
* 解析结果永远不直接写入数据版本。必须先用供应商原始行与发行人实施公告
  两条独立来源互相校验，任何一处不一致即拒绝（fail-closed），不做多数投票。
* 原件按字节保存：供应商响应体、供应商回执、公告 PDF。登记时重新计算哈希，
  不信任调用方传入的摘要。
* 公告只能证明公开条款，不能证明账户实收；账户到账仍由 ACCOUNT_UNKNOWN 阻断。

公开条款的证明口径：

* ``cash_gross_per_share``/``bonus_ratio``/``retained_ratio`` 由实施公告的
  分派方案段落证明；``retained_ratio`` 只有在公告没有任何拆股/缩股条款时
  才可确定为 1，出现拆股即拒绝（本模块不处理份额合并拆细）。
* 供应商行与公告解析值必须与事件现值逐字段一致，否则拒绝生成新版本。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re
from typing import Iterable, Mapping

SCHEMA = "m3-supplement-1"
ANNOUNCEMENT_PARSER = "m3-announcement-terms-v1"
RECEIPT_PARSER = "m3-provider-receipt-v1"
INDEX_SCHEMA = "generalized-evidence-index-v3-m3-supplement"

DISTRIBUTION_FIELDS = ("cash_gross_per_share", "bonus_ratio", "record_date", "ex_date", "pay_date",
                       "share_available_date", "retained_ratio", "implementation_announcement_date")
PROVIDER_FIELDS = ("cash_gross_per_share", "bonus_ratio", "record_date", "ex_date", "pay_date",
                   "share_available_date")
MONEY_FIELDS = {"cash_gross_per_share", "bonus_ratio", "retained_ratio"}
RECEIPT_PROVES = ("provider_raw_row", "raw_row_sha256", "structured_event_discovery")
ANNOUNCEMENT_PROVES = ("distribution_terms", "ex_date", "record_date", "implementation_announcement_date")

_CJK = re.compile(r"[\u4e00-\u9fff]")
_DATE_CN = r"(\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日)"
_DATE_CN_GROUPS = r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日"
_DATE_SLASH = r"\d{4}/\d{1,2}/\d{1,2}"
_DATE_RUN = re.compile(r"(\d{4})/(\d{1,2})/(\d{1,2})(?=\d{4}/|[－\-]|[^\d/]|$)|[－\-]")
_NUMBER = r"\d+(?:\.\d+)?"


class SupplementRefused(Exception):
    """补证链拒绝继续：必须人工核对，不得降级为猜测。"""

    def __init__(self, code: str, message: str, **context):
        super().__init__(message)
        self.code = code
        self.message = message
        self.context = context

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "context": self.context}


def sha256_file(path: Path) -> str:
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _decimal(value) -> Decimal:
    try:
        return Decimal(str(value).strip())
    except (InvalidOperation, AttributeError, ValueError) as error:
        raise SupplementRefused("supplement_value_not_numeric", "数值字段无法解析为十进制数",
                                value=repr(value)) from error


def normalize_money(value) -> str:
    """把金额/比例规范成不带尾随零的十进制字符串，便于逐字比对。"""
    number = _decimal(value)
    text = format(number.quantize(Decimal("0.0000000001")).normalize(), "f")
    return text if text not in {"-0", ""} else "0"


def normalize_date(value) -> str:
    raw = str(value).strip()
    for pattern in (r"^(\d{4})(\d{2})(\d{2})$", r"^(\d{4})-(\d{2})-(\d{2})$", r"^(\d{4})/(\d{1,2})/(\d{1,2})$"):
        match = re.match(pattern, raw)
        if match:
            year, month, day = (int(part) for part in match.groups())
            return f"{year:04d}-{month:02d}-{day:02d}"
    raise SupplementRefused("supplement_date_invalid", "日期无法规范为 YYYY-MM-DD", value=repr(value))


# ---------------------------------------------------------------- 供应商原始行

@dataclass(frozen=True)
class ProviderReceipt:
    path: Path
    sha256: str
    body_sha256: str
    body_path: Path
    body_size: int
    api: str
    params: dict
    fields: str | None
    http_status: int
    acquired_at: str
    attempt: int | None

    def to_dict(self) -> dict:
        return {"path": str(self.path), "sha256": self.sha256, "body_path": str(self.body_path),
                "body_sha256": self.body_sha256, "body_size": self.body_size, "api": self.api,
                "params": self.params, "fields": self.fields, "http_status": self.http_status,
                "acquired_at": self.acquired_at, "attempt": self.attempt}


def load_receipt(receipt_path: Path, body_root: Path | None = None) -> ProviderReceipt:
    """读取供应商回执并重新校验响应体字节摘要。

    ``body_root`` 用于回执只记录相对路径（``bodies/<sha>.bin``）的场景；真实
    供应商台账以回执所在目录为根。
    """
    receipt_path = Path(receipt_path)
    payload = json.loads(receipt_path.read_text())
    body_sha = str(payload.get("body_sha256") or "")
    if len(body_sha) != 64:
        raise SupplementRefused("supplement_receipt_invalid", "回执缺少响应体摘要", path=str(receipt_path))
    raw_path = Path(str(payload.get("body_path") or ""))
    candidates = [raw_path] if raw_path.is_absolute() else []
    if body_root is not None:
        candidates.append(Path(body_root) / "bodies" / f"{body_sha}.bin")
    candidates.append(receipt_path.parent / f"{body_sha}.bin")
    body = next((path for path in candidates if path.is_file()), None)
    if body is None:
        raise SupplementRefused("supplement_receipt_body_missing", "回执指向的响应体不存在",
                                path=str(receipt_path), body_sha256=body_sha)
    if sha256_file(body) != body_sha:
        raise SupplementRefused("supplement_receipt_body_hash_mismatch", "响应体字节与回执摘要不一致",
                                path=str(body), body_sha256=body_sha)
    if payload.get("body_size") is not None and body.stat().st_size != int(payload["body_size"]):
        raise SupplementRefused("supplement_receipt_body_size_mismatch", "响应体大小与回执不一致",
                                path=str(body))
    call = payload.get("call") or {}
    http = payload.get("http") or {}
    status = http.get("http_status", (payload.get("result") or {}).get("http_status"))
    if status is not None and int(status) != 200:
        raise SupplementRefused("supplement_receipt_http_status", "回执不是 200 成功响应", http_status=status)
    acquired = payload.get("finished_at") or payload.get("acquired_at")
    if not acquired:
        raise SupplementRefused("supplement_receipt_time_missing", "回执缺少实际取得时刻", path=str(receipt_path))
    return ProviderReceipt(path=receipt_path.resolve(), sha256=sha256_file(receipt_path),
                           body_sha256=body_sha, body_path=body.resolve(), body_size=body.stat().st_size,
                           api=str(call.get("api") or http.get("api") or ""),
                           params=dict(call.get("params") or {}),
                           fields=call.get("fields") or http.get("fields"),
                           http_status=int(status) if status is not None else 200,
                           acquired_at=str(acquired), attempt=payload.get("attempt"))


def read_provider_rows(receipt: ProviderReceipt) -> list[dict]:
    """把供应商响应体解析成行字典；只接受 code==0 且含 data.fields/data.items 的结构。"""
    payload = json.loads(receipt.body_path.read_text())
    if payload.get("code") not in (0, "0", None):
        raise SupplementRefused("supplement_provider_business_error", "供应商响应体为业务错误",
                                code=payload.get("code"), api=receipt.api)
    data = payload.get("data") or {}
    fields, items = data.get("fields"), data.get("items")
    if not isinstance(fields, list) or not isinstance(items, list):
        raise SupplementRefused("supplement_provider_body_shape", "供应商响应体缺少 data.fields/data.items",
                                api=receipt.api)
    return [dict(zip(fields, item)) for item in items]


def select_provider_row(rows: list[dict], *, code: str, ex_date: str, kind: str = "dividend") -> dict:
    """在供应商行中唯一定位与事件同身份的一行；多行或少行都拒绝。"""
    want = normalize_date(ex_date)
    matched = [row for row in rows
               if str(row.get("ts_code", "")).upper() == code.upper()
               and str(row.get("ex_date") or "") and normalize_date(row["ex_date"]) == want
               and (kind != "dividend" or row.get("div_proc") in (None, "实施"))]
    if len(matched) != 1:
        raise SupplementRefused("supplement_provider_row_ambiguous", "供应商行未能唯一匹配事件身份",
                                code=code, ex_date=want, matches=len(matched))
    return matched[0]


def provider_claims(row: Mapping) -> dict[str, str]:
    """把供应商行换算成与事件同口径的公开条款（每股税前现金、每股送转、日期）。"""
    claims: dict[str, str] = {}
    if row.get("cash_div_tax") is not None:
        claims["cash_gross_per_share"] = normalize_money(row["cash_div_tax"])
    shares = row.get("stk_div")
    if shares is None:
        bonus_bo, bonus_co = row.get("stk_bo_rate"), row.get("stk_co_rate")
        if bonus_bo is not None or bonus_co is not None:
            shares = Decimal(str(bonus_bo or 0)) + Decimal(str(bonus_co or 0))
    if shares is not None:
        claims["bonus_ratio"] = normalize_money(shares)
    for key, name in (("record_date", "record_date"), ("ex_date", "ex_date"), ("pay_date", "pay_date"),
                      ("div_listdate", "share_available_date")):
        if row.get(key):
            claims[name] = normalize_date(row[key])
    if row.get("imp_ann_date"):
        claims["implementation_announcement_date"] = normalize_date(row["imp_ann_date"])
    return claims


# ---------------------------------------------------------------- 公告解析

@dataclass(frozen=True)
class ParsedNotice:
    claims: dict[str, str]
    notes: dict
    text_sha256: str
    char_count: int

    def to_dict(self) -> dict:
        return {"claims": self.claims, "notes": self.notes, "text_sha256": self.text_sha256,
                "char_count": self.char_count}


def pdf_text(path: Path) -> str:
    from pypdf import PdfReader  # 局部导入：正式回测不依赖 PDF 库

    reader = PdfReader(str(path))
    if reader.is_encrypted:
        raise SupplementRefused("supplement_pdf_encrypted", "公告 PDF 加密，无法自动解析", path=str(path))
    text = "\n".join((page.extract_text() or "") for page in reader.pages)
    if sum(1 for char in text if _CJK.match(char)) < 40:
        raise SupplementRefused("supplement_text_layer_unavailable", "公告没有可解析文本层（疑为扫描件）",
                                path=str(path), chars=len(text))
    return text


def _flat(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _cn_date(raw: str) -> str:
    match = re.match(_DATE_CN_GROUPS, raw)
    if not match:
        raise SupplementRefused("supplement_date_invalid", "中文日期无法解析", value=raw)
    return "-".join(f"{int(part):02d}" if index else f"{int(part):04d}"
                    for index, part in enumerate(match.groups()))


def _collect(found: dict[str, list[str]], field_name: str, pattern: str, flat: str) -> None:
    for match in re.finditer(pattern, flat):
        found.setdefault(field_name, []).append(_cn_date(match.group(1)))


def _prose_dates(flat: str) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    _collect(found, "record_date", rf"股权登记日为?[：:]?{_DATE_CN}", flat)
    _collect(found, "ex_date", rf"除权除息日为?[：:]?{_DATE_CN}", flat)
    _collect(found, "ex_date", rf"除权（息）日为?[：:]?{_DATE_CN}", flat)
    _collect(found, "ex_date", rf"除息日为?[：:]?{_DATE_CN}", flat)
    _collect(found, "pay_date", rf"现金红利(?:发放日)?(?:将于|于|为)?[：:]?{_DATE_CN}", flat)
    _collect(found, "share_available_date", rf"新增(?:无限售条件流通)?股份上市日为?[：:]?{_DATE_CN}", flat)
    _collect(found, "share_available_date", rf"所送（?转）?股于{_DATE_CN}直接记入股东证券账户", flat)
    _collect(found, "share_available_date", rf"无限售流通股的起始交易日为{_DATE_CN}", flat)
    _collect(found, "share_available_date", rf"送转股上市日为?[：:]?{_DATE_CN}", flat)
    return found


def _table_run(flat: str, start: int, limit: int = 80) -> list[str]:
    """从表格数据行起点扫描，取出由日期与“－”组成的连续片段。"""
    tokens: list[str] = []
    index = start
    while index - start < limit:
        match = _DATE_RUN.match(flat, index)
        if not match:
            break
        tokens.append(match.group(0) if match.group(1) is None else
                      f"{int(match.group(1)):04d}/{int(match.group(2))}/{int(match.group(3))}")
        index = match.end()
    return tokens


def parse_shanghai_date_table(text: str) -> dict[str, str]:
    """上交所公告用「股份类别 股权登记日 … 现金红利发放日」表格式列示日期。

    表格列与数据行按位置一一对应；列数或取值不符即返回空字典，交给调用方拒绝。
    """
    flat = _flat(text)
    header = re.search(r"股份类别(股权登记日)(最后交易日)?(除权（息）日)(新增无限售条件流通股份上市日)?"
                       r"(现金红利发放日)", flat)
    if not header:
        return {}
    columns = [name for name in header.groups() if name]
    tail = flat[header.end():]
    position = tail.find("Ａ股")
    if position < 0:
        raise SupplementRefused("supplement_table_row_missing", "沪市日期表缺少数据行")
    tokens = _table_run(tail, position + 2)
    if not tokens:
        raise SupplementRefused("supplement_table_row_empty", "沪市日期表数据行为空")
    mapping = {"股权登记日": "record_date", "除权（息）日": "ex_date",
               "新增无限售条件流通股份上市日": "share_available_date", "现金红利发放日": "pay_date"}
    if len(tokens) != len(columns):
        raise SupplementRefused("supplement_table_shape", "沪市日期表行列数不一致",
                                columns=columns, tokens=tokens)
    result: dict[str, str] = {}
    for column, token in zip(columns, tokens):
        if token in {"－", "-"}:
            continue
        if column not in mapping:
            continue
        result[mapping[column]] = normalize_date(token)
    if "record_date" not in result or "ex_date" not in result:
        raise SupplementRefused("supplement_table_incomplete", "沪市日期表缺少股权登记日或除权（息）日",
                                parsed=result)
    return result


def _segment(flat: str, start_markers: Iterable[str], end_markers: Iterable[str]) -> str | None:
    for marker in start_markers:
        position = flat.find(marker)
        if position < 0:
            continue
        tail = flat[position:position + 3000]
        cut = len(tail)
        for end in end_markers:
            found = tail.find(end, len(marker))
            if 0 <= found < cut:
                cut = found
        return tail[:cut]
    return None


def _cash_candidates(segment: str) -> list[Decimal]:
    """从分派方案段落提取「每股税前现金」，剔除税后补缴与总额口径。"""
    head = segment.split("含税", 1)[0] if "含税" in segment else segment
    values: list[Decimal] = []
    for match in re.finditer(rf"每10股派(?:发)?(?:现金)?(?:红利)?({_NUMBER})元", head):
        values.append(_decimal(match.group(1)) / 10)
    for match in re.finditer(rf"每股派(?:发)?(?:现金)?(?:红利)?(?:为)?({_NUMBER})元", head):
        values.append(_decimal(match.group(1)))
    for match in re.finditer(rf"每股现金红利({_NUMBER})元", head):
        values.append(_decimal(match.group(1)))
    return values


def _bonus_candidates(segment: str) -> list[Decimal]:
    """提取送转比例（每股）；跳过“共计/合计”总额口径。"""
    values: list[Decimal] = []
    for match in re.finditer(rf"每10股(?:转增|送)(?:红股|股份)?({_NUMBER})股", segment):
        values.append(_decimal(match.group(1)) / 10)
    for match in re.finditer(rf"每股(?:转增|送)(?:股份|红股)?({_NUMBER})股", segment):
        values.append(_decimal(match.group(1)))
    for match in re.finditer(rf"(?:转增|送红股)({_NUMBER})股", segment):
        if any(word in segment[max(0, match.start() - 8):match.start()] for word in ("共计", "合计", "总额")):
            continue
        values.append(_decimal(match.group(1)))
    return values


def _mentions_split(text: str) -> bool:
    """出现份额合并/拆细或股票拆细条款时，retained_ratio 不再是 1，必须人工处理。"""
    return any(keyword in text for keyword in
               ("份额拆细", "股票拆细", "拆股", "缩股", "份额合并", "合并股份", "并股"))


def parse_implementation_notice(text: str) -> ParsedNotice:
    """解析“权益分派实施公告”，只返回公告明确写出的条款。"""
    flat = _flat(text)
    if not any(kind in flat for kind in ("权益分派实施公告", "分红派息实施公告", "派息实施公告")):
        raise SupplementRefused("supplement_notice_kind", "公告标题不是权益分派实施公告", head=flat[:60])
    plan = _segment(flat, ("二、权益分派方案", "二、分配、转增股本方案", "二、分配方案", "二、分红派息方案",
                           "二、利润分配方案", "权益分派方案为", "分派方案为"),
                    ("三、", "四、", "五、"))
    if plan is None:
        raise SupplementRefused("supplement_plan_section_missing", "公告缺少分派方案段落")
    notes: dict = {"plan_section_chars": len(plan)}

    cash = sorted({normalize_money(value) for value in _cash_candidates(plan)})
    if len(cash) > 1:
        raise SupplementRefused("supplement_cash_conflict", "公告税前现金出现多个取值", values=cash)
    bonus = sorted({normalize_money(value) for value in _bonus_candidates(plan)})
    if len(bonus) > 1:
        raise SupplementRefused("supplement_bonus_conflict", "公告送转比例出现多个取值", values=bonus)
    no_transfer = "不以资本公积金转增" in flat or "不送红股" in flat or "不进行资本公积金转增" in flat
    if not bonus and not no_transfer and re.search(r"转增|送红股", plan):
        raise SupplementRefused("supplement_transfer_unparsed", "公告提到送转但无法解析出比例")
    if not cash and not ("不派发现金" in flat or "不进行现金分红" in flat) and "派" in plan:
        raise SupplementRefused("supplement_cash_unparsed", "公告提到派现但无法解析出金额")

    claims: dict[str, str] = {"cash_gross_per_share": cash[0] if cash else "0",
                              "bonus_ratio": bonus[0] if bonus else "0", "retained_ratio": "1"}
    notes["cash_basis"] = "plan_section_gross_per_share" if cash else "no_cash_clause"
    notes["bonus_basis"] = "plan_section_share_ratio" if bonus else "no_transfer_clause"

    prose = _prose_dates(flat)
    table = parse_shanghai_date_table(text)
    resolved: dict[str, str] = {}
    for field_name, values in prose.items():
        distinct = sorted(set(values))
        if len(distinct) > 1:
            raise SupplementRefused("supplement_date_conflict", "公告中同一日期出现多个取值",
                                    field=field_name, values=distinct)
        resolved[field_name] = distinct[0]
    for field_name, value in table.items():
        if field_name in resolved and resolved[field_name] != value:
            raise SupplementRefused("supplement_date_source_conflict", "正文与日期表给出不同取值",
                                    field=field_name, prose=resolved[field_name], table=value)
        resolved[field_name] = value
    notes["date_sources"] = {"table": sorted(table), "prose": sorted(prose)}
    for required in ("record_date", "ex_date"):
        if required not in resolved:
            raise SupplementRefused("supplement_field_not_found", "公告中找不到该条款", field=required)
    claims.update({key: value for key, value in resolved.items()
                   if key in {"record_date", "ex_date", "pay_date", "share_available_date"}})

    if _mentions_split(flat):
        raise SupplementRefused("supplement_split_terms_unsupported", "公告出现拆细/合并/缩股条款，本模块不处理")
    return ParsedNotice(claims=claims, notes=notes,
                        text_sha256=sha256_bytes(text.encode()), char_count=len(text))


# ---------------------------------------------------------------- 交叉校验

@dataclass(frozen=True)
class Reconciliation:
    event_id: str
    security_id: str
    claims: dict[str, str]
    provider: dict[str, str]
    announcement: dict[str, str]
    mismatches: tuple[dict, ...]

    @property
    def ok(self) -> bool:
        return not self.mismatches


def _event_value(field_name: str, value) -> str:
    return normalize_money(value) if field_name in MONEY_FIELDS else normalize_date(value)


def reconcile(event: Mapping, provider: Mapping, announcement: Mapping, *,
              provider_fields: Iterable[str] = PROVIDER_FIELDS,
              announcement_fields: Iterable[str] = DISTRIBUTION_FIELDS) -> Reconciliation:
    """逐字段比对：供应商行、公告解析值、事件现值三方必须完全一致。"""
    mismatches: list[dict] = []
    for field_name in provider_fields:
        if field_name not in provider:
            continue
        if event.get(field_name) is None:
            mismatches.append({"field": field_name, "reason": "event_missing", "provider": provider[field_name]})
            continue
        expected = _event_value(field_name, event[field_name])
        if expected != provider[field_name]:
            mismatches.append({"field": field_name, "reason": "provider_mismatch",
                               "event": expected, "provider": provider[field_name]})
    for field_name in announcement_fields:
        if field_name not in announcement:
            continue
        if event.get(field_name) is None:
            mismatches.append({"field": field_name, "reason": "event_missing",
                               "announcement": announcement[field_name]})
            continue
        expected = _event_value(field_name, event[field_name])
        if expected != announcement[field_name]:
            mismatches.append({"field": field_name, "reason": "announcement_mismatch",
                               "event": expected, "announcement": announcement[field_name]})
    return Reconciliation(
        event_id=str(event["event_id"]), security_id=str(event["security_id"]),
        claims={key: str(event.get(key)) for key in DISTRIBUTION_FIELDS},
        provider=dict(provider), announcement=dict(announcement), mismatches=tuple(mismatches))


def require_reconciled(reconciliations: Iterable[Reconciliation]) -> None:
    failures = [row for row in reconciliations if not row.ok]
    if failures:
        raise SupplementRefused("supplement_claim_mismatch", "补证值与事件现值不一致，拒绝生成版本",
                                details=[{"event_id": row.event_id, "mismatches": list(row.mismatches)}
                                         for row in failures])
