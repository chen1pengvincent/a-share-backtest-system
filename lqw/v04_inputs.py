"""Versioned observations and explicit evidence levels for v0.4 research.

The daily view never hands the complete dataset to a strategy. Unknown
membership remains in the denominator; latest-series exploration is never
upgraded to a contemporaneous record by assigning invented timestamps.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime, time, timezone
from decimal import Decimal
from functools import lru_cache
import hashlib
import json
import marshal
import types
from zoneinfo import ZoneInfo

from .contracts import ResearchBlocked, decimal, iso_date
from .store import canonical, digest
from .v04_corporate_partitions import CorporateSequence
from .v04_immutable import FrozenDict, FrozenList, thaw_json, canonical_row_chunks, cached_row_json_metrics
from .research_fields import RESEARCH_FIELDS, OBSERVATION_FLAGS

ZONE = ZoneInfo("Asia/Shanghai")
MAX_DATASET_BYTES = 1024 * 1024**2
EVIDENCE = {"synthetic", "recorded", "reconstructed", "latest_series"}
MARKETS = {"SSE", "SZSE", "BSE"}
PRICES = ("open", "high", "low", "close")
BAR_VIEW_FIELDS = {*PRICES, "security_id", "date", "volume", "amount", "adj_factor", "circ_mv", "circ_mv_unit",
    "suspended", "st", "delisting", "published_at", "acquired_at", "validated_at", "revision", "source_ref",
    "adj_known_at", "state_known_at", "circ_mv_known_at", "rule_known_at", "limits_known_at", "field_times",
    "rule", "rule_evidence", "opening_blocked", "next_session", "limit_up", "limit_down", "price_limit_status", "corporate_action_pending", "share_unit_changed",
    "availability_evidence", "publication_time_status", "field_source_refs", "corporate_action_check"}
BAR_VIEW_FIELDS.update(RESEARCH_FIELDS | set(OBSERVATION_FLAGS.values()))
TERMS_VIEW_FIELDS = {"execute_date", "rule", "reference_price", "upper_price", "lower_price", "buy_open_min", "buy_open_max",
    "planning_basis",
    "source_refs", "corporate_action_policy", "corporate_action_revisions", "corporate_quantity_factor", "corporate_price_basis",
    "known_at", "published_at", "acquired_at", "validated_at", "dependency_sources"}


def dataset_json_chunks(value):
    """Exact canonical bytes; encode bounded subtrees with the C JSON path."""
    encoder = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    limit = 1024 * 1024
    def bounded(item):
        # A conservative UTF-8/escaping bound avoids allocating a large
        # encoded history map. The traversal itself stops after a fixed budget.
        stack, size, nodes = [item], 0, 0
        while stack:
            child = stack.pop(); kind = type(child); nodes += 1
            if nodes > 16384:
                return False
            if kind is str:
                size += len(child)*6 + 2
            elif kind is int:
                size += (abs(child).bit_length()*30103)//100000 + 3
            elif kind in (float,bool) or child is None:
                size += 32
            elif kind in (list,tuple):
                size += 2 + len(child)
                if len(child)>16384-nodes:
                    return False
                stack.extend(child)
            elif kind is dict:
                size += 2 + 2*len(child)
                if len(child)>16384-nodes:
                    return False
                for key, val in child.items():
                    if type(key) is not str:
                        return False
                    size += len(key)*6 + 2
                    stack.append(val)
            else:
                return False
            if size > limit:
                return False
        return True
    ancestors = set()
    def pieces(item):
        cached=canonical_row_chunks(item)
        if cached is not None:
            yield from cached
            return
        if bounded(item):
            yield encoder.encode(item).encode("utf-8")
            return
        kind = type(item)
        if isinstance(item,(dict,FrozenDict)) and all(type(key) is str for key in item):
            if id(item) in ancestors:
                raise ValueError("Circular reference detected")
            ancestors.add(id(item))
            yield b"{"
            for n,key in enumerate(sorted(item)):
                if n:
                    yield b","
                yield encoder.encode(key).encode("utf-8")
                yield b":"
                yield from pieces(item[key])
            yield b"}"
            ancestors.remove(id(item))
        elif isinstance(item,(list,tuple,CorporateSequence)):
            if id(item) in ancestors:
                raise ValueError("Circular reference detected")
            ancestors.add(id(item));yield b"["
            for n,child in enumerate(item):
                if n:
                    yield b","
                yield from pieces(child)
            yield b"]";ancestors.remove(id(item))
        else:
            # Preserve the existing encoder's handling of uncommon key types,
            # unsupported values and a single already-large scalar string.
            for part in encoder.iterencode(item):
                yield part.encode("utf-8")
    parts, size = [], 0
    for part in pieces(value):
        offset = 0
        while offset < len(part):
            piece = part[offset:offset+limit-size]
            parts.append(piece);size += len(piece);offset += len(piece)
            if size == limit:
                yield b"".join(parts)
                parts, size = [], 0
    if parts:
        yield b"".join(parts)


def dataset_digest(value):
    result, size = hashlib.sha256(), 0
    for block in dataset_json_chunks(value):
        size += len(block)
        if size > MAX_DATASET_BYTES:
            raise ResearchBlocked("v04_input_size", "单份新版资料超过1GiB容量上限，请明确拆分研究范围后重新登记。")
        result.update(block)
    return result.hexdigest()


def timestamp(value, name="timestamp"):
    try:
        if not isinstance(value, str):
            raise ValueError
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if result.tzinfo is None:
            raise ValueError
    except (TypeError, ValueError):
        raise ResearchBlocked("timestamp", f"{name} 必须有真实时区和明确精度，不能填造时刻。") from None
    return result


@lru_cache(maxsize=4096)
def _cutoff_cached(day):
    return datetime.combine(datetime.fromisoformat(iso_date(day)).date(), time(21, 30), ZONE)


def cutoff(day):
    if not isinstance(day,str):
        iso_date(day)
    return _cutoff_cached(day)


def availability_time(value, *, source_ref=None):
    """Actual publication or an observed response bound, never an invented first publication."""
    proof = value.get("availability_evidence")
    observed = None
    if proof is not None:
        if (not isinstance(proof, (dict,FrozenDict)) or set(proof) != {"kind", "available_no_later_than", "source_ref"}
                or proof["kind"] not in {"observed_provider_response", "observed_original_upload"} or not isinstance(proof["source_ref"], str)
                or not proof["source_ref"] or (source_ref is not None and proof["source_ref"] != source_ref)):
            raise ResearchBlocked("availability_evidence", "可取得证明须绑定实际响应或上传原件，不能代替或捏造首次发布时间。")
        observed = timestamp(proof["available_no_later_than"], "available_no_later_than")
        if not value.get("acquired_at") or observed != timestamp(value["acquired_at"]):
            raise ResearchBlocked("availability_evidence", "原件可取得上界须等于实际取得时刻，不能向前回填。")
        if value.get("validated_at") and timestamp(value["validated_at"]) < observed:
            raise ResearchBlocked("availability_evidence", "原件校验不能早于其实际取得时刻。")
        if value.get("publication_time_status") not in {None, "unknown"} and not value.get("published_at"):
            raise ResearchBlocked("availability_evidence", "未知发布时间不能标为已知。")
    if value.get("published_at"):
        return timestamp(value["published_at"])
    return observed


def circ_mv_yuan(value, unit):
    if value is None:
        return None
    factors = {"yuan": Decimal(1), "wan_yuan": Decimal(10000), "yi_yuan": Decimal(100000000)}
    if unit not in factors:
        raise ResearchBlocked("circ_mv_unit", "流通市值必须明确为元、万元或亿元，不能与总市值混用。")
    result = decimal(value, "circ_mv") * factors[unit]
    if result < 0:
        raise ResearchBlocked("circ_mv", "流通市值不能为负。")
    return result


def normalize_dataset_metadata(value):
    """Validate the bounded header without copying a possibly huge bar stream."""
    if not isinstance(value, dict):
        raise ResearchBlocked("dataset", "资料须为对象。")
    result = deepcopy({k: v for k, v in value.items() if k not in {"bars", "id", "content_sha256"}})
    if result.get("evidence_kind") not in EVIDENCE:
        raise ResearchBlocked("evidence_kind", "须明确当时保存、历史发布重建、最新序列探索或合成资料。")
    calendar = result.get("calendar")
    if not isinstance(calendar, list) or not calendar or calendar != sorted(set(calendar)):
        raise ResearchBlocked("calendar", "须提供明确、不重复且递增的交易日历。")
    for day in calendar:
        iso_date(day)
    securities = result.get("securities")
    if not isinstance(securities, list) or not securities:
        raise ResearchBlocked("universe", "须提供应纳证券范围，不能由有行情的股票倒推。")
    identities = set()
    for item in securities:
        if not isinstance(item, dict):
            raise ResearchBlocked("security", "证券稳定身份或市场缺失、重复。")
        sid = item.get("security_id")
        if not isinstance(sid, str) or not sid or sid in identities or item.get("market") not in MARKETS:
            raise ResearchBlocked("security", "证券稳定身份或市场缺失、重复。")
        identities.add(sid)
        if item.get("list_date") is not None:
            iso_date(item["list_date"])
        if item.get("delist_date") is not None:
            iso_date(item["delist_date"])
            if item.get("list_date") and item["delist_date"] < item["list_date"]:
                raise ResearchBlocked("security_dates", "退市日期不能早于上市日期。")
        if item.get("membership_status") not in {"known", "unknown"}:
            raise ResearchBlocked("membership_status", "历史资格须明确已知或未知。")
        ending = None
        intervals = item.get("membership_intervals", [])
        if not isinstance(intervals, list):
            raise ResearchBlocked("membership_intervals", "分期资格须为明确区间列表。")
        for interval in intervals:
            if not isinstance(interval, dict):
                raise ResearchBlocked("membership_intervals", "分期资格区间无效。")
            start, end = iso_date(interval.get("start")), iso_date(interval.get("end_exclusive"))
            if (start >= end or (ending is not None and start < ending)
                    or interval.get("status") not in {"known", "unknown", "excluded"}
                    or (interval["status"] != "unknown" and not interval.get("source_refs"))):
                raise ResearchBlocked("membership_intervals", "分期资格须递增、不重叠、右端不含，并有独立来源。")
            if interval.get("known_at"):
                timestamp(interval["known_at"])
            ending = end
    result["schema_version"] = "v04-dataset-1"
    field_origin_sources(result)
    return result


def field_origin_sources(metadata):
    """Validate the explicit latest-series origin contract, never a PIT proof."""
    if not metadata.get("field_source_refs_contract"):
        return None
    if metadata.get("evidence_kind") != "latest_series":
        raise ResearchBlocked("field_origins_evidence", "压缩字段来源映射仅用于最新序列探索，不能替代正式字段时点。")
    sources = {}
    for source in metadata.get("source_manifest", []):
        if not isinstance(source, dict) or not isinstance(source.get("id"), str) or not source["id"]:
            raise ResearchBlocked("field_origins_source", "字段来源清单须有明确原件身份。")
        prior = sources.get(source["id"])
        if prior is not None and any(prior.get(k) != source.get(k) for k in
                ("published_at", "acquired_at", "validated_at", "body_sha256", "availability_evidence")):
            raise ResearchBlocked("field_origins_source", "同一原件身份的时点或内容摘要冲突。")
        if source.get("body_sha256") != source["id"]:
            raise ResearchBlocked("field_origins_source", "字段原件身份须等于响应内容摘要。")
        availability_time(source, source_ref=source["id"])
        sources[source["id"]] = source
    return sources


def validate_field_origins(row, sources):
    refs = row.get("field_source_refs")
    if refs is None and sources is None:
        return
    if sources is None or not isinstance(refs, dict):
        raise ResearchBlocked("field_origins_contract", "字段原件引用缺少明确探索合同。")
    required = (*PRICES, "volume", "amount", "adj_factor", "circ_mv", "st", "suspended", "delisting", "limit_up", "limit_down")
    if any(row.get(field) is not None and field not in refs for field in required):
        raise ResearchBlocked("field_origins_missing", "已知原始字段缺少其独立来源映射，不能用价格原件代替其他字段来源。")
    for field, identities in refs.items():
        if (not isinstance(field, str) or not isinstance(identities, list) or not identities
                or any(not isinstance(identity, str) or identity not in sources for identity in identities)):
            raise ResearchBlocked("field_origins_missing", "字段引用的原始响应不在冻结来源清单中。")


def normalize_dataset_bar(value, identities, calendar, evidence, *, copy_row=True):
    """One row, the same validation for in-memory and partitioned datasets."""
    if not isinstance(value, dict):
        raise ResearchBlocked("bar_identity", "行情必须是有明确日期和证券的对象。")
    row = deepcopy(value) if copy_row else value
    if (row.get("security_id") not in identities or row.get("date") not in calendar
            or not isinstance(row.get("revision", "original"), str)):
        raise ResearchBlocked("bar_identity", "行情版本引用未知日期/证券或版本身份无效。")
    for field in (*PRICES, "volume", "amount", "adj_factor", "circ_mv"):
        if row.get(field) is not None:
            number = decimal(row[field], field)
            if number < 0 or (field in (*PRICES, "adj_factor") and number == 0):
                raise ResearchBlocked("bar_number", f"{field} 数值无效。")
            row[field] = str(number)
    if all(row.get(field) is not None for field in PRICES):
        low, high = decimal(row["low"]), decimal(row["high"])
        if not low <= min(decimal(row["open"]), decimal(row["close"])) <= max(decimal(row["open"]), decimal(row["close"])) <= high:
            raise ResearchBlocked("bar_ohlc", "原始高低价不能与开收盘价冲突。")
    for field in ("suspended", "st", "delisting"):
        if row.get(field) is not None and type(row[field]) is not bool:
            raise ResearchBlocked("state_type", f"{field} 必须是布尔或未知，不能用0冒充未知。")
    if "corporate_action_check" in row:
        from .v04_corporate_evidence import validate_market_check
        validate_market_check(row["corporate_action_check"], row["date"])
    if row.get("circ_mv") is not None:
        circ_mv_yuan(row["circ_mv"], row.get("circ_mv_unit"))
    for field in ("published_at", "acquired_at", "validated_at", "adj_known_at", "state_known_at", "circ_mv_known_at"):
        if row.get(field) is not None:
            timestamp(row[field], field)
    if not isinstance(row.get("field_times", {}), dict):
        raise ResearchBlocked("field_times", "字段时点必须按字段登记。")
    for field, times in row.get("field_times", {}).items():
        if not isinstance(times, dict) or set(times) - {"published_at", "acquired_at", "validated_at", "availability_evidence", "publication_time_status"}:
            raise ResearchBlocked("field_times", "字段时点只接受公开、取得和校验时刻。")
        for key, item in times.items():
            if key in {"published_at", "acquired_at", "validated_at"} and item is not None:
                timestamp(item, field + "." + key)
        availability_time(times)
    available = availability_time(row, source_ref=row.get("source_ref"))
    terms = row.get("next_session")
    if terms is not None and not isinstance(terms, dict):
        raise ResearchBlocked("next_session", "次日条款须为明确对象。")
    if terms is not None and "corporate_action_revisions" in terms:
        revisions = terms["corporate_action_revisions"]
        if (not isinstance(revisions, list) or any(not isinstance(item, str) or not item for item in revisions)
                or len(revisions) != len(set(revisions))):
            raise ResearchBlocked("corporate_action_revisions", "次日条款的公司事件版本须明确且不重复。")
    if terms is not None and any(key in terms for key in ("corporate_quantity_factor", "corporate_price_basis")):
        if (terms.get("corporate_price_basis") != "execution_date_units"
                or decimal(terms.get("corporate_quantity_factor")) <= 0
                or "corporate_action_revisions" not in terms):
            raise ResearchBlocked("corporate_action_units", "公司事件数量因子必须为正数，且明确绑定执行日股份单位和事件版本。")
    if evidence == "recorded" and (available is None or any(row.get(k) is None for k in ("acquired_at", "validated_at"))):
        raise ResearchBlocked("recorded_times", "当时保存资料须有公开时刻或原件可取得证明，以及实际取得和校验时刻。")
    if evidence == "reconstructed" and (not row.get("published_at") or not row.get("source_ref")):
        raise ResearchBlocked("reconstruction_evidence", "历史重建须有原发布版本和来源，不能凭最新序列倒填。")
    return row


def validate_dataset(value):
    result = normalize_dataset_metadata(value)
    rows = value.get("bars", [])
    if not isinstance(rows, list):
        raise ResearchBlocked("bars", "行情必须是有明确日期和证券的行列表。")
    identities, calendar = {r["security_id"] for r in result["securities"]}, set(result["calendar"])
    origins = field_origin_sources(result)
    seen, normalized = set(), []
    for source in rows:
        row = normalize_dataset_bar(source, identities, calendar, result["evidence_kind"])
        validate_field_origins(row, origins)
        key = (row.get("security_id"), row.get("date"), row.get("revision", "original"))
        if key in seen:
            raise ResearchBlocked("bar_identity", "行情版本重复或引用未知日期/证券。")
        seen.add(key)
        normalized.append(row)
    result["bars"] = sorted(normalized, key=lambda r: (r["date"], r["security_id"], _revision_time(r), r.get("revision", "original")))
    result["content_sha256"] = dataset_digest({k: v for k, v in result.items() if k != "content_sha256"})
    return result


def _revision_time(row):
    return availability_time(row, source_ref=row.get("source_ref")) or datetime.min.replace(tzinfo=timezone.utc)


def corporate_selector(values):
    if values is None:
        return None
    if isinstance(values,(str,bytes,dict)):
        raise ResearchBlocked("corporate_query","公司事件筛选须为明确身份集合，不能把一个字符串拆成字符。")
    try:
        result=set(values)
    except TypeError:
        raise ResearchBlocked("corporate_query","公司事件筛选须为明确身份集合。") from None
    if any(not isinstance(item,str) or not item for item in result):
        raise ResearchBlocked("corporate_query","公司事件筛选包含空或无效身份。")
    return result


def corporate_issue_record_date(issue):
    value=issue.get("record_date") or (issue.get("dates") or {}).get("record_date")
    if not value:
        return None
    if isinstance(value,str) and len(value)==8 and value.isdigit():
        value=value[:4]+"-"+value[4:6]+"-"+value[6:]
    try:
        return iso_date(value)
    except (ResearchBlocked,TypeError,ValueError):
        return None


VISIBILITY_GROUPS = {"adj_known_at": ("adj_factor",), "state_known_at": ("st", "delisting"),
    "circ_mv_known_at": ("circ_mv",), "rule_known_at": ("rule",),
    "limits_known_at": ("limit_up", "limit_down", "price_limit_status")}
STATIC_PROJECTION_CONTRACT = "v04-static-projection-1"


def dependency_unavailable(source,day,end,evidence,*,formal=False,publication_only=False):
    if not isinstance(source,dict):
        return True
    keys=("known_at","acquired_at","validated_at") if not publication_only and (formal or evidence=="recorded") else ("known_at",)
    try:
        historical=source.get("historical_availability")
        if historical is not None and evidence in {"latest_series","reconstructed"} and not formal:
            if (not isinstance(historical,dict) or historical.get("kind")!="official_rule_date_reconstruction"
                    or historical.get("contemporaneous_capture") is not False
                    or source.get("purpose")!="historical_reconstruction" or not source.get("source_refs")):
                return True
            if iso_date(historical.get("announced_no_later_than_date"))>=day:
                return True
            return bool(source.get("acquired_at") and source.get("validated_at")
                        and timestamp(source["validated_at"])<timestamp(source["acquired_at"]))
        return any(not source.get(k) or timestamp(source[k])>end for k in keys) or bool(
            source.get("acquired_at") and source.get("validated_at")
            and timestamp(source["validated_at"])<timestamp(source["acquired_at"]))
    except ResearchBlocked:
        return True


def projection_token(row,day,evidence,*,formal=False,publication_only=False):
    """Every date-dependent branch used by _visible_fields, without copying."""
    end=cutoff(day)
    groups=tuple(key for key in VISIBILITY_GROUPS if row.get(key) and timestamp(row[key])>end)
    fields=[]
    for field,times in row.get("field_times",{}).items():
        keys=("published_at","acquired_at","validated_at") if not publication_only and (formal or evidence=="recorded") else ("published_at",)
        available=availability_time(times)
        incomplete=(formal or evidence=="recorded") and times.get("availability_evidence") and any(not times.get(k) for k in ("acquired_at","validated_at"))
        if incomplete or (not publication_only and (formal or evidence=="recorded") and available and available>end) or any(times.get(key) and timestamp(times[key])>end for key in keys):
            fields.append(field)
    hide_rule=bool(row.get("rule_evidence") and dependency_unavailable(row["rule_evidence"],day,end,evidence,formal=formal,publication_only=publication_only))
    terms=row.get("next_session")
    keys=("known_at","published_at","acquired_at","validated_at") if not publication_only and (formal or evidence=="recorded") else ("known_at","published_at")
    hide_terms=bool(terms and (any(terms.get(key) and timestamp(terms[key])>end for key in keys)
        or any(dependency_unavailable(source,day,end,evidence,formal=formal,publication_only=publication_only) for source in terms.get("dependency_sources",[]))))
    return groups,tuple(fields),hide_rule,hide_terms


def stable_projection_row(row,evidence,last_date):
    """Conservative proof over all dates, for monotone visibility branches."""
    if evidence not in {"synthetic","latest_series"}:
        return False
    try:
        if row.get("published_at") and timestamp(row["published_at"])>cutoff(row["date"]):
            return False
        return projection_token(row,row["date"],evidence)==projection_token(row,last_date,evidence)
    except (ResearchBlocked,TypeError,ValueError,KeyError):
        return False


def projection_algorithm_identity():
    # Fingerprint executable display logic, independent of checkout paths and
    # line-number changes. No file reads can accidentally describe code loaded
    # before a concurrent source edit.
    def normalized(code):
        return code.replace(co_filename="",co_firstlineno=1,co_linetable=b"",
            co_consts=tuple(normalized(value) if isinstance(value,types.CodeType) else value for value in code.co_consts))
    funcs=(Dataset.visible,Dataset._visible_fields,projection_token,dependency_unavailable,
           stable_projection_row,availability_time,timestamp,cutoff,_cutoff_cached.__wrapped__)
    codes=tuple((normalized(fn.__code__),fn.__defaults__,fn.__kwdefaults__) for fn in funcs)
    payload=marshal.dumps(codes)+canonical({"contract":STATIC_PROJECTION_CONTRACT,"bar_fields":sorted(BAR_VIEW_FIELDS),
        "terms_fields":sorted(TERMS_VIEW_FIELDS),"groups":VISIBILITY_GROUPS,"zone":str(ZONE)}).encode()
    return hashlib.sha256(payload).hexdigest()


class Dataset:
    def __init__(self, value):
        self.data = validate_dataset(value)
        self.identity = self.data["content_sha256"]
        self.evidence = self.data["evidence_kind"]
        self.calendar = self.data["calendar"]
        self.securities = {x["security_id"]: x for x in self.data["securities"]}
        self.rows = defaultdict(list)
        self.by_day = defaultdict(dict)
        for row in self.data["bars"]:
            self.rows[row["security_id"]].append(row)
            self.by_day[row["date"]].setdefault(row["security_id"], []).append(row)

    @property
    def row_count(self):
        return len(self.data["bars"])

    def iter_bars(self, start=None, end=None, securities=None):
        ids = None if securities is None else set(securities)
        for row in self.data["bars"]:
            if (start is None or row["date"] >= start) and (end is None or row["date"] <= end) and (ids is None or row["security_id"] in ids):
                yield deepcopy(row)

    def iter_day(self, day):
        yield from self.iter_bars(start=day, end=day)

    def day_versions(self, day):
        return deepcopy(self.by_day.get(day, {}))

    def iter_corporate_actions(self, *, securities=None, event_ids=None, through_date=None):
        """All matching originals in retained order; dates are economic only.

        Selectors intersect. Empty selectors select nothing. This method never
        chooses a revision or certifies the source's decision-time visibility.
        """
        ids,events=corporate_selector(securities),corporate_selector(event_ids)
        if through_date is not None:
            iso_date(through_date)
        for action in self.data.get("corporate_actions",[]):
            if (ids is not None and action["security_id"] not in ids) or (events is not None and action["event_id"] not in events):
                continue
            if through_date is not None and action["record_date"]>through_date:
                continue
            yield deepcopy(action)

    def find_corporate_action(self, event_id, revision_id=None):
        if not isinstance(event_id,str) or not event_id or (revision_id is not None and (not isinstance(revision_id,str) or not revision_id)):
            raise ResearchBlocked("corporate_query","公司事件查找须提供明确事件身份及可选精确版本。")
        result=None
        for action in self.iter_corporate_actions(event_ids=[event_id]):
            if revision_id is not None and action.get("revision_id")!=revision_id:
                continue
            if result is not None:
                raise ResearchBlocked("corporate_query_ambiguous","同一查询对应多个公司事件版本，不能按排列顺序选择。")
            result=action
        return result

    def iter_corporate_issues(self, *, securities=None, through_date=None):
        ids=corporate_selector(securities)
        if through_date is not None:
            iso_date(through_date)
        if ids==set():
            return
        for issue in self.data.get("corporate_action_issues",[]):
            if ids is not None and issue.get("security_id") is not None and issue["security_id"] not in ids:
                continue
            first=corporate_issue_record_date(issue)
            if through_date is not None and first is not None and first>through_date:
                continue
            yield deepcopy(issue)

    def iter_corporate_no_distributions(self, *, securities=None, through_date=None):
        ids=corporate_selector(securities)
        if through_date is not None:
            iso_date(through_date)
        if ids==set():
            return
        for item in self.data.get("corporate_no_distributions",[]):
            if ids is not None and item.get("security_id") is not None and item["security_id"] not in ids:
                continue
            first=corporate_issue_record_date(item)
            if through_date is not None and first is not None and first>through_date:
                continue
            yield deepcopy(item)

    def membership(self, sid, day):
        # Effective listing dates decide the historical denominator; they are
        # not necessarily information that a strategy may inspect in advance.
        factual = self.securities[sid]
        item = self._visible_metadata(sid, day)
        if item["market"] == "BSE":
            return {"status": "excluded", "reason": "本轮沪深A股范围外；原资料保留"}
        interval = self._membership_interval(factual, day)
        if interval is not None:
            status = interval["status"]
            if interval.get("known_at") and timestamp(interval["known_at"]) > cutoff(day):
                status = "unknown"
            return {"status":"included" if status == "known" else status,
                    "reason":interval.get("reason") if status != "known" else None}
        if factual.get("membership_intervals"):
            return {"status":"unknown", "reason":"该日期不在已核验历史资格区间内"}
        if factual.get("list_date") and day < factual["list_date"]:
            return {"status": "excluded", "reason": "该历史日尚未上市"}
        if item.get("membership_status") != "known" or not item.get("list_date"):
            return {"status": "unknown", "reason": "缺少该历史时点的资格依据"}
        if day < item["list_date"] or (item.get("delist_date") and day > item["delist_date"]):
            return {"status": "excluded", "reason": "该历史日尚未上市或已经退市"}
        return {"status": "included", "reason": None}

    @staticmethod
    def _membership_interval(item, day):
        return next((r for r in item.get("membership_intervals", []) if r["start"] <= day < r["end_exclusive"]), None)

    def _visible_metadata(self, sid, day):
        item, end = self.securities[sid], cutoff(day)
        fields = {"security_id", "market", "board", "list_date", "delist_date", "membership_status", "name", "source_refs",
                  "published_at", "acquired_at", "validated_at", "list_known_at", "delist_known_at", "membership_known_at"}
        result = {k: deepcopy(v) for k,v in item.items() if k in fields}
        if item.get("membership_intervals"):
            interval = self._membership_interval(item, day)
            result["membership_status"] = "unknown"
            if interval and not (interval.get("known_at") and timestamp(interval["known_at"]) > end):
                result["membership_status"] = interval["status"]
                result["source_refs"] = deepcopy(interval.get("source_refs", []))
        for field, time_key in (("list_date", "list_known_at"), ("delist_date", "delist_known_at")):
            known = item.get(time_key)
            if (known and timestamp(known) > end) or (not known and item.get(field) and item[field] > day):
                result.pop(field, None)
                result.pop(time_key, None)
        if item.get("membership_known_at") and timestamp(item["membership_known_at"]) > end:
            result["membership_status"] = "unknown"
            result.pop("membership_known_at", None)
        return result

    def visible(self, row, day, *, formal=False):
        end = cutoff(day)
        if row["date"] > day:
            return False
        if formal and self.evidence != "recorded":
            return False
        published = row.get("published_at")
        if published and timestamp(published) > end:
            return False
        if self.evidence == "recorded" or formal:
            available = availability_time(row, source_ref=row.get("source_ref"))
            return bool(available and available <= end and all(row.get(k) and timestamp(row[k]) <= end for k in ("acquired_at", "validated_at")))
        if self.evidence == "reconstructed":
            return bool(published and row.get("source_ref"))
        # Explicitly exploratory business-date view; no fabricated publication.
        return True

    def history(self, sid, day, count=None, *, formal=False):
        selected = {}
        for row in self.rows.get(sid, []):
            if self.visible(row, day, formal=formal):
                old = selected.get(row["date"])
                if old is not None and _revision_time(old) == _revision_time(row) and old != row:
                    raise ResearchBlocked("ambiguous_revision", "相同可用时点存在冲突版本，不能按文件顺序选值。")
                selected[row["date"]] = row
        values = [self._visible_fields(selected[d], day, formal=formal) for d in sorted(selected)]
        return values if count is None else values[-count:]

    def _visible_fields(self, row, day, *, formal=False, publication_only=False):
        # Source references are consumed before a partition context returns.
        borrow_origins = (getattr(self,"_context_current",None) is not None
                          and bool(self.data.get("field_source_refs_contract")))
        result = {k: v if type(v) in (str,int,float,bool,type(None)) or (borrow_origins and k=="field_source_refs")
                  else deepcopy(v) for k,v in row.items() if k in BAR_VIEW_FIELDS}
        groups, fields, hide_rule, hide_terms = projection_token(row,day,self.evidence,formal=formal,publication_only=publication_only)
        for key in groups:
            for field in VISIBILITY_GROUPS[key]:
                result[field] = None
            result.pop(key,None)
        for field in fields:
            result[field] = None
            result.get("field_times",{}).pop(field,None)
        if hide_rule:
            result["rule"] = None
            result.pop("rule_evidence",None)
        terms = row.get("next_session")
        if terms:
            if hide_terms:
                result.pop("next_session",None)
            else:
                result["next_session"] = {k:deepcopy(v) for k,v in terms.items() if k in TERMS_VIEW_FIELDS}
        return result

    def at(self, sid, day, *, formal=False):
        history = self.history(sid, day, 1, formal=formal)
        return history[-1] if history and history[-1]["date"] == day else None

    def _context_history(self, sid, day, history_window, *, formal=False):
        # Storage backends may obtain this exact view without scanning inception.
        all_rows = self.history(sid, day, formal=formal)
        effective = [r for r in all_rows if r.get("suspended") is not True]
        selected = effective[-history_window:] if history_window else effective
        start = selected[0]["date"] if selected else day
        observed = {r["date"] for r in all_rows}
        gaps = [d for d in self.calendar if start <= d <= day and d not in observed]
        return selected, gaps

    def context(self, day, *, securities=None, history_window=80, formal=False, account=None, readonly_history=False):
        if day not in self.calendar:
            raise ResearchBlocked("calendar_day", "业务日期不在已提供交易日历中。")
        if formal and self.evidence != "recorded":
            raise ResearchBlocked("formal_evidence", "探索或历史重建不能冒充当时已保存的正式输入。")
        ids = sorted(self.securities if securities is None else securities)
        if set(ids) - self.securities.keys():
            raise ResearchBlocked("context_security", "请求了未登记证券。")
        membership = {sid: self.membership(sid, day) for sid in ids}
        history, gaps = {}, {}
        for sid in ids:
            if membership[sid]["status"] != "excluded":
                # Filter paused rows before truncating: 80 effective bars != 80 dates.
                history[sid], gaps[sid] = self._context_history(sid, day, history_window, formal=formal)
        context = {"date": day, "decision_at": cutoff(day).isoformat(), "evidence_kind": self.evidence,
                   "dataset_id": self.identity, "securities": ids, "membership": membership,
                   "security_metadata": {sid: self._visible_metadata(sid, day) for sid in ids},
                   "history": history, "history_gaps": gaps,
                   "current": {sid: self.at(sid, day, formal=formal) for sid in ids},
                   "calendar_through_date": [d for d in self.calendar if d <= day]}
        if self.data.get("field_source_refs_contract"):
            # The exact originals are included once per decision window,
            # instead of repeating large timestamp proofs on every daily bar.
            # This only records origin; formal mode was rejected above.
            if not hasattr(self, "_field_origin_index"):
                self._field_origin_index = field_origin_sources(self.data)
            origins, consumed, unresolved = self._field_origin_index, {}, {}
            from .v04_scope import membership_origin_proof, identity_mapping_origin_proof, IDENTITY_MAPPING_FIELDS, _address_on
            mapping_proof = identity_mapping_origin_proof(self, day)
            mapping_uses = {}
            def consume_ref(identity, field):
                if identity in origins:
                    consumed.setdefault(identity, set()).add(field)
                else:
                    unresolved.setdefault(identity, set()).add(field)
            def consume(row):
                if not row:
                    return
                refs = (getattr(self,"_context_origins",{}).get(id(row),{}) if isinstance(row,FrozenDict)
                        else row.pop("field_source_refs", {}))
                mapping = mapping_proof["mappings"].get(row["security_id"]) if mapping_proof else None
                address = _address_on(mapping["provider_addresses"], row["date"]) if mapping else None
                for field, identities in refs.items():
                    if row.get(field) is not None:
                        # The issuer document establishes which instrument a
                        # response belongs to. It cannot supply that response's
                        # price/state value or become its publication proof.
                        provider = bool(mapping and field in IDENTITY_MAPPING_FIELDS and any(origins.get(ref, {}).get("api") != "official_support_original"
                            and origins.get(ref, {}).get("availability_evidence", {}).get("kind") == "observed_provider_response"
                            for ref in identities))
                        for identity in identities:
                            if (mapping and address and provider and field in IDENTITY_MAPPING_FIELDS
                                    and identity in mapping["source_refs"]
                                    and origins.get(identity) == mapping_proof["originals"].get(identity)):
                                consume_ref(identity, "historical_identity_mapping")
                                usage = mapping_uses.setdefault(identity, {}).setdefault((row["security_id"], address),
                                    {"dates":set(), "fields":set()})
                                usage["dates"].add(row["date"]); usage["fields"].add(field)
                            else:
                                consume_ref(identity, field)
                for identity in (row.get("rule") or {}).get("source_refs", []):
                    consume_ref(identity, "execution_rule")
                for identity in (row.get("rule_evidence") or {}).get("source_refs", []):
                    consume_ref(identity, "execution_rule")
                for identity in row.get("next_session", {}).get("source_refs", []):
                    consume_ref(identity, "next_session")
            for values in history.values():
                for row in values:
                    consume(row)
            for row in context["current"].values():
                consume(row)
            for item in context["security_metadata"].values():
                for identity in item.get("source_refs", []):
                    consume_ref(identity, "historical_membership")
            context["input_sources"] = [{"id":identity, "role":"market_field_original",
                "fields":sorted(fields), **{key:deepcopy(origins[identity][key]) for key in
                ("published_at", "acquired_at", "validated_at", "availability_evidence", "publication_time_status")
                if key in origins[identity]}} for identity, fields in sorted(consumed.items())]
            membership_proof = membership_origin_proof(self, day)
            for source in context["input_sources"]:
                origin = origins[source["id"]]
                if ((origin.get("role") == "historical_qualification_original" or source["id"] in mapping_uses)
                        and (set(source["fields"]) & IDENTITY_MAPPING_FIELDS or "historical_identity_mapping" in source["fields"])):
                    source["identity_mapping_required"] = True
                if membership_proof:
                    if "historical_membership" in source["fields"] and source["id"] in membership_proof["source_refs"]:
                        source["membership_reconstruction"] = {key:deepcopy(value) for key,value in membership_proof.items()
                            if key != "source_refs"}
                        source["membership_reconstruction"]["source_ref"] = source["id"]
                if source["id"] in mapping_uses:
                    uses = mapping_uses[source["id"]]
                    source["identity_mapping_reconstruction"] = {key:deepcopy(value) for key,value in mapping_proof.items()
                        if key not in {"mappings", "originals"}}
                    source["identity_mapping_reconstruction"].update(source_ref=source["id"], mappings=[
                        {"security_id":sid, **deepcopy(mapping_proof["mappings"][sid]), "uses":[
                            {"historical_exchange_address":address, "dates":sorted(usage["dates"]), "fields":sorted(usage["fields"])}
                            for (used_sid,address),usage in sorted(uses.items()) if used_sid == sid]}
                        for sid in sorted({key[0] for key in uses})])
            context["input_sources"].extend({"id":identity,"role":"unresolved_origin_reference",
                "fields":sorted(fields),"origin_status":"not_in_frozen_source_manifest"}
                for identity,fields in sorted(unresolved.items()))
        if account is not None:
            context.update({k: deepcopy(account[k]) for k in ("cash", "lots", "pending_sells") if k in account})
        return context

    def iter_coverage(self, days, *, fields=("close",), formal=False):
        for day in days:
            if day not in self.calendar:
                raise ResearchBlocked("coverage_date", "覆盖日期不在已登记日历。")
            for sid in sorted(self.securities):
                member = self.membership(sid, day)
                if member["status"] == "excluded":
                    yield {"date": day, "security_id": sid, "status": "excluded", "missing_fields": [], "reason": member["reason"]}
                    continue
                row = self.at(sid, day, formal=formal)
                missing = [name for name in fields if row is None or row.get(name) is None]
                status = "unknown_membership" if member["status"] == "unknown" else "missing" if missing else "covered"
                yield {"date": day, "security_id": sid, "status": status, "missing_fields": missing,
                       "reason": member["reason"] if member["status"] == "unknown" else None}

    def coverage(self, days, *, fields=("close",), formal=False, row_sink=None, include_rows=True):
        rows, counts = [], Counter()
        for row in self.iter_coverage(days, fields=fields, formal=formal):
            counts[row["status"]] += 1
            if row["status"] != "excluded":
                if row_sink is not None:
                    row_sink(row)
                if include_rows:
                    rows.append(row)
        expected = sum(n for status,n in counts.items() if status != "excluded")
        return {"expected": expected, "covered": counts["covered"], "counts": dict(counts), "rows": rows,
                "complete": expected > 0 and counts["covered"] == expected,
                "evidence_kind": self.evidence, "dataset_id": self.identity}


def _next_session_rule_originals(row, context_day, originals):
    """Bind a declared historical planning rule to its retained originals only."""
    terms = row.get("next_session") or {}
    if terms.get("planning_basis") != "decision_time_rule_projection":
        return ()
    mapping, sequence = (dict, FrozenDict), (list, FrozenList)
    def fail():
        raise ResearchBlocked("v04_input_rule_provenance", "次日规则的原件引用、适用日期或历史公告证明不完整，停止冻结。")
    rule = terms.get("rule") or {}
    if not isinstance(rule, mapping):
        fail()
    identity = rule.get("identity")
    dependencies = terms.get("dependency_sources", [])
    if not isinstance(dependencies, sequence):
        fail()
    candidates = [source for source in dependencies if isinstance(source, mapping) and (
        (isinstance(source.get("historical_availability"), mapping)
            and source["historical_availability"].get("kind") == "official_rule_date_reconstruction")
        or (source.get("id") == identity and isinstance(identity, str) and identity.startswith("v04-planning-rule-")))]
    if not candidates:
        return ()
    current_refs = (row.get("rule_evidence") or {}).get("source_refs", [])
    # A normal day's originals already use the existing rule/manifest path.
    # Recheck the complete projection proof only when adding an association.
    if isinstance(current_refs, sequence) and all(isinstance(source.get("source_refs"), sequence)
            and source["source_refs"] and all(isinstance(ref, str) and ref in current_refs for ref in source["source_refs"])
            for source in candidates):
        return ()
    def references(value):
        return (isinstance(value, sequence) and bool(value) and all(isinstance(ref, str) and len(ref) == 64
            and all(char in "0123456789abcdef" for char in ref) for ref in value) and len(set(value)) == len(value))
    matched = [source for source in candidates if source.get("id") == identity]
    if len(matched) != 1:
        fail()
    source = matched[0]
    historical, applicability = source.get("historical_availability"), source.get("applicability")
    refs, term_refs = source.get("source_refs"), terms.get("source_refs")
    if (not isinstance(identity, str) or not identity.startswith("v04-planning-rule-")
            or not references([identity.removeprefix("v04-planning-rule-")])
            or source.get("catalog_id") != identity or source.get("entry_id") != identity
            or source.get("role") not in (None, "execution_rule") or source.get("purpose") != "historical_reconstruction"
            or not isinstance(historical, mapping) or historical.get("kind") != "official_rule_date_reconstruction"
            or historical.get("contemporaneous_capture") is not False
            or not isinstance(applicability, mapping) or applicability.get("kind") != "decision_time_rule_projection"
            or applicability.get("signal_date") != row.get("date")
            or applicability.get("intended_execution_date") != terms.get("execute_date")
            or applicability.get("legal_applicability_at_execution_certified") is not False
            or applicability.get("execution_must_revalidate_actual_rule") is not True
            or not references(refs) or not references(term_refs) or not set(refs) <= set(term_refs)):
        fail()
    day, execute_date = iso_date(row["date"]), iso_date(terms["execute_date"])
    if (not day <= iso_date(context_day) or execute_date <= day
            or iso_date(historical.get("announced_no_later_than_date")) >= day
            or not iso_date(source.get("effective_from")) <= execute_date <= iso_date(source.get("effective_to"))
            or timestamp(source.get("validated_at")) < timestamp(source.get("acquired_at"))
            or (source.get("published_at") and timestamp(source["published_at"]) > cutoff(day))):
        fail()
    # Existing current-day rule bindings retain their original behavior. Only
    # newly referenced originals need the missing planning-rule bridge.
    result = []
    for ref in refs:
        if ref in current_refs:
            continue
        matches = originals.get(ref, [])
        if len(matches) != 1:
            fail()
        original = matches[0]
        proof, fields = original.get("availability_evidence"), original.get("fields")
        if (original.get("role") != "market_field_original" or original.get("origin_status")
                or not isinstance(fields, sequence) or not all(isinstance(field, str) for field in fields)
                or "next_session" not in fields
                or not set(fields) <= {"next_session", "execution_rule"}
                or not isinstance(proof, mapping) or proof.get("kind") != "observed_original_upload"
                or not original.get("validated_at")):
            fail()
        availability_time(original, source_ref=ref)
        if original.get("published_at") and timestamp(original["published_at"]) > cutoff(day):
            fail()
        # Keep the actual original's times and upload proof. The planning
        # dependency's aggregate validation time does not replace them.
        result.append((ref, {**original, "historical_availability": historical, "purpose": source["purpose"]}))
    return result


def input_manifest(context):
    sources = {}
    immutable_signatures={}
    immutable_payloads={}
    fields=("published_at", "acquired_at", "validated_at", "availability_evidence", "publication_time_status",
            "known_at","role","fields","origin_status","historical_availability","purpose","membership_reconstruction",
            "identity_mapping_required", "identity_mapping_reconstruction")
    def include(identity, times, *, role=None):
        role=times.get("role") if role is None else role
        certified=cached_row_json_metrics(times) is not None
        # Pooled proof dictionaries have one cached byte string. Whole market
        # rows use fragmented canonical tuples and do not fill this small memo.
        memo_key=(id(times),role) if certified and type(times._canonical) is bytes else None
        memo=immutable_payloads.get(memo_key) if memo_key is not None else None
        if memo is not None and memo[0] is times:
            _,timing,values,signature=memo
        else:
            timing=(times.get("published_at"),times.get("acquired_at"),times.get("validated_at"),role)
            values=[(field,role if field=="role" else times.get(field)) for field in fields]
            values=[(field,value) for field,value in values if value]
            signature=(tuple((field,type(value),id(value) if isinstance(value,(FrozenDict,FrozenList)) else value)
                             for field,value in values) if certified else None)
            if memo_key is not None:
                if len(immutable_payloads)>=256:
                    immutable_payloads.pop(next(iter(immutable_payloads)))
                immutable_payloads[memo_key]=(times,timing,values,signature)
        key=(identity,*timing)
        if certified:
            # A repeated immutable proof has exactly the same payload. Keep
            # the original last-write semantics whenever any field differs;
            # ordinary mutable sources always use the full materialization.
            if immutable_signatures.get(key)==signature:
                return
            immutable_signatures[key]=signature
        else:
            immutable_signatures.pop(key,None)
        sources[key] = {"id": identity, **{field:thaw_json(value) for field,value in values}}
    originals = {}
    for source in context.get("input_sources", []):
        include(source["id"], source)
        originals.setdefault(source["id"], []).append(source)
    for values in context["history"].values():
        for row in values:
            identity=row.get("source_ref")
            if not identity:
                cached=canonical_row_chunks(row)
                if cached is None:
                    identity=digest(row)
                else:
                    hasher=hashlib.sha256()
                    for block in cached:
                        hasher.update(block)
                    identity=hasher.hexdigest()
            include(identity,row,role="market_bar" if context["evidence_kind"] == "latest_series" else None)
            for field,times in row.get("field_times",{}).items():
                if row.get(field) is not None:
                    source_ref=times.get("availability_evidence",{}).get("source_ref")
                    if source_ref:
                        include(source_ref,times,role="market_field_original" if context["evidence_kind"] == "latest_series" else None)
            if row.get("rule") and row.get("rule_evidence"):
                for source_ref in row["rule_evidence"].get("source_refs",[]):
                    include(source_ref,row["rule_evidence"],role="execution_rule")
            for source in row.get("next_session",{}).get("dependency_sources",[]):
                include(source["id"],source)
            if context["evidence_kind"] in {"latest_series", "reconstructed"}:
                for source_ref, proof in _next_session_rule_originals(row, context["date"], originals):
                    include(source_ref, proof, role="execution_rule")
    evidence = {"recorded": "recorded", "reconstructed": "historical_reconstruction", "latest_series": "latest_exploration", "synthetic": "synthetic"}
    # Preserve canonical SHA without allocating a second complete JSON string
    # and bytes object next to an already full-market decision window.
    hasher = hashlib.sha256()
    for block in dataset_json_chunks(context):
        hasher.update(block)
    identity = hasher.hexdigest()
    return {"id": identity, "dataset_id": context["dataset_id"], "business_date": context["date"],
            "decision_at": context["decision_at"], "evidence_kind": context["evidence_kind"],
            "evidence_type": evidence[context["evidence_kind"]], "sources": list(sources.values()),
            "source_resolution_complete": (not any(s.get("origin_status") for s in sources.values())) if "input_sources" in context else None,
            "availability_policy": "business_date_exploration" if context["evidence_kind"] in {"synthetic", "latest_series"} else "publication_version",
            "input_sha256": identity, "securities": list(context["securities"]),
            "row_count": sum(len(x) for x in context["history"].values())}
