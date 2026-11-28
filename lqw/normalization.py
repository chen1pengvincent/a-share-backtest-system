"""Raw-to-account normalization with field-level evidence and bounded joins.

A successful HTTP request is not historical evidence. This module preserves a
complete scope and blocks missing identity, action, rule or publication facts.
It never creates publication timestamps from a trading date or download date.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib
from pathlib import Path
import re
import sqlite3
import tempfile
from urllib.parse import urlparse

from .data import DataError, canonical, _decode, write_snapshot_stream
from .ingestion import validate_collection, iter_collection_rows
from .rules import RuleBook
from .corporate_actions import validate_event
from .contracts import ResearchBlocked
from .research_scope import evidence_scope, ScopeError

VERSION = "lqw-normalization-v2"
SCOPED_VERSION = "lqw-normalization-frozen-case-v1"
PACK_VERSION = "lqw-evidence-pack-v1"
CONTRACTS = ("identity", "calendar", "raw_prices", "corporate_actions", "historical_rules", "point_in_time")
ZONE = timezone(timedelta(hours=8))
ACTION_TYPES = {"cash_dividend", "bonus_shares", "split", "rights_issue", "share_exchange"}
FACT_TABLES = {"publications", "states", "corporate_actions", "corporate_action_coverage", "price_limit_exemptions"}
VENDOR_MAPPING_APIS = frozenset({"daily", "adj_factor", "stk_limit", "suspend_d", "stock_st"})
MAX_FACT_FILE_BYTES = 2 * 1024**3
MAX_SOURCE_TOTAL_BYTES = 32 * 1024**3
MAX_FACT_LINE_BYTES = 1024**2
MAX_FACT_ROWS = 150_000_000


def evidence_vendor_code_mappings(pack):
    """Separate immutable vendor response keys from actual trading aliases.

    Date bounds refer to the historical row and are inclusive. Collection IDs
    bind the observation to a captured version, never to every future download.
    This structural checker is shared by import, review and portable validation.
    """
    rows = pack.get("vendor_code_mappings", [])
    fields = {"provider", "api", "code", "security_id", "start_date", "end_date", "collection_ids", "source_refs"}
    if not isinstance(rows, list) or len(rows) > 100_000:
        raise NormalizationError("NORMALIZE_VENDOR_CODE_MAPPING_CONTRACT")
    if rows and (not isinstance(pack.get("sources"), list) or not isinstance(pack.get("securities"), list)):
        raise NormalizationError("NORMALIZE_VENDOR_CODE_MAPPING_CONTRACT")
    sources = {row.get("id") for row in pack.get("sources", []) if isinstance(row, dict) and isinstance(row.get("id"), str)}
    securities = {row.get("security_id") for row in pack.get("securities", []) if isinstance(row, dict) and isinstance(row.get("security_id"), str)}
    intervals = defaultdict(list)
    for row in rows:
        try:
            if (type(row) is not dict or set(row) != fields or row["provider"] != "tushare"
                    or row["api"] not in VENDOR_MAPPING_APIS or not isinstance(row["code"], str)
                    or not re.fullmatch(r"\d{6}\.(?:SH|SZ|BJ)", row["code"])
                    or not isinstance(row["security_id"], str) or row["security_id"] not in securities
                    or not isinstance(row["collection_ids"], list) or not 1 <= len(row["collection_ids"]) <= 10_000
                    or any(not isinstance(cid, str) or not re.fullmatch(r"collection-[a-f0-9]{64}", cid) for cid in row["collection_ids"])
                    or len(set(row["collection_ids"])) != len(row["collection_ids"])
                    or not isinstance(row["source_refs"], list) or not row["source_refs"]
                    or any(not isinstance(ref, str) or ref not in sources for ref in row["source_refs"])
                    or len(set(row["source_refs"])) != len(row["source_refs"])):
                raise ValueError()
            first, last = _date(row["start_date"]), _date(row["end_date"])
            if first != row["start_date"] or last != row["end_date"] or first > last:
                raise ValueError()
            for collection in row["collection_ids"]:
                intervals[(collection, row["api"], row["code"])].append((first, last))
        except (KeyError, TypeError, ValueError):
            raise NormalizationError("NORMALIZE_VENDOR_CODE_MAPPING_CONTRACT") from None
    for values in intervals.values():
        values.sort()
        if any(left[1] >= right[0] for left, right in zip(values, values[1:])):
            raise NormalizationError("NORMALIZE_VENDOR_CODE_MAPPING_OVERLAP")
    return [dict(row) for row in rows]


def checked_vendor_code_mappings(store, pack):
    rows = evidence_vendor_code_mappings(pack)
    for identity in sorted({cid for row in rows for cid in row["collection_ids"]}):
        try:
            document = store.get_document(identity)
        except KeyError:
            raise NormalizationError("NORMALIZE_VENDOR_CODE_MAPPING_COLLECTION") from None
        if document.get("kind") != "data_collection" or document.get("manifest_id") != identity.removeprefix("collection-"):
            raise NormalizationError("NORMALIZE_VENDOR_CODE_MAPPING_COLLECTION")
    return rows


def evidence_raw_scope_exclusions(pack):
    from .scope_contracts import raw_scope_exclusions, ScopeContractError
    try:
        return raw_scope_exclusions(pack)
    except ScopeContractError as exc:
        raise NormalizationError(str(exc)) from None


def checked_raw_scope_exclusions(store, pack):
    rows = evidence_raw_scope_exclusions(pack)
    for identity in sorted({cid for row in rows for cid in row["collection_ids"]}):
        try:
            document = store.get_document(identity)
        except KeyError:
            raise NormalizationError("NORMALIZE_RAW_SCOPE_EXCLUSION_COLLECTION") from None
        if document.get("kind") != "data_collection" or document.get("manifest_id") != identity.removeprefix("collection-"):
            raise NormalizationError("NORMALIZE_RAW_SCOPE_EXCLUSION_COLLECTION")
    return rows


def evidence_fact_files(pack):
    """Validate the portable, immutable JSONL descriptor contract for importers."""
    rows = pack.get("fact_files", [])
    if not isinstance(rows, list) or len(rows) > 4096:
        raise NormalizationError("NORMALIZE_FACT_FILE_CONTRACT")
    seen, counts = set(), Counter()
    for row in rows:
        if (type(row) is not dict or set(row) != {"table", "source_id", "rows", "encoding"}
                or not isinstance(row["table"], str) or row["table"] not in FACT_TABLES or not isinstance(row["source_id"], str) or not row["source_id"]
                or row["source_id"] in seen or type(row["rows"]) is not int or not 0 <= row["rows"] <= MAX_FACT_ROWS
                or row["encoding"] != "canonical-jsonl"):
            raise NormalizationError("NORMALIZE_FACT_FILE_CONTRACT")
        seen.add(row["source_id"])
        counts[row["table"]] += row["rows"]
        if counts[row["table"]] > MAX_FACT_ROWS:
            raise NormalizationError("NORMALIZE_FACT_ROW_BUDGET")
    return [dict(row) for row in rows]


class NormalizationError(ValueError):
    """Fixed diagnostics; raw remote errors and secrets never enter reports."""


def _hash(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def publication_value_hash(day, security_id, field, value):
    """Bind publication evidence to the exact field, identity, date and values."""
    return _hash({"date": day, "security_id": security_id, "field": field, "value": value})


def evidence_pack_identity(pack):
    return "evidence-pack-" + _hash(pack)


def evidence_facts_hash(pack):
    return _hash({key: value for key, value in pack.items() if key not in {"schema_version", "sources"}})


def checked_evidence_scope(pack):
    try:
        return evidence_scope(pack)
    except ScopeError as exc:
        raise NormalizationError(str(exc)) from None


def _local_review(store, pack, pack_id, issues):
    """A portable self-authored file is never its own trust authority.

    This local metadata can only be written by the dedicated human-review
    workflow. It is intentionally not exported or accepted in task payloads.
    """
    expected_sources = sorted([{"source_id": str(row.get("id")), "sha256": row.get("sha256")}
                               for row in pack.get("sources", [])], key=lambda row: row["source_id"])
    expected = {"schema_version": "lqw-local-evidence-review-v1", "decision": "accepted", "reviewer_kind": "human",
                "pack_sha256": _hash(pack), "facts_sha256": evidence_facts_hash(pack), "sources": expected_sources,
                "contracts": {contract: True for contract in CONTRACTS}}
    review = store.meta("evidence_reviews", {}).get(pack_id) if pack_id else None
    try:
        document = store.get_document(pack_id) if pack_id else None
        registered = (document is not None and document.get("kind") == "evidence_pack"
                      and document.get("schema_version") == "lqw-evidence-pack-document-v1"
                      and document.get("pack") == pack and document.get("pack_sha256") == expected["pack_sha256"]
                      and document.get("facts_sha256") == expected["facts_sha256"])
    except KeyError:
        registered = False
    valid = registered and isinstance(review, dict) and all(review.get(key) == value for key, value in expected.items())
    if valid:
        try:
            valid = bool(re.fullmatch(r"evidence-review-[a-f0-9]{32}", str(review.get("review_record_id"))))
            if _timestamp(review.get("reviewed_at")) > datetime.now(timezone.utc):
                valid = False
        except NormalizationError:
            valid = False
    if not valid:
        for contract in CONTRACTS:
            issues.add(contract, "LOCAL_SOURCE_FACT_REVIEW_REQUIRED", evidence_pack_id=pack_id)
        return {"status": "unreviewed", "review_record_id": None,
                "meaning": "文件完整性和字段匹配不证明原文内容或历史公开时间；须在本机逐项核对原文后登记人工审查。"}
    return {"status": "accepted", "review_record_id": review["review_record_id"], "reviewed_at": review["reviewed_at"],
            "reviewer_kind": "human", "meaning": "来源与事实由人工逐项核验；程序只核对该审查记录和不可变输入的一致性。"}


def _date(value):
    if not isinstance(value, str):
        raise NormalizationError("NORMALIZE_DATE")
    if re.fullmatch(r"\d{8}", value):
        value = value[:4] + "-" + value[4:6] + "-" + value[6:]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise NormalizationError("NORMALIZE_DATE")
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise NormalizationError("NORMALIZE_DATE") from None


def _timestamp(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.utcoffset() is None:
            raise ValueError()
        return parsed
    except (AttributeError, TypeError, ValueError):
        raise NormalizationError("NORMALIZE_PUBLICATION_TIMESTAMP") from None


def _number(value, *, positive=False, nonnegative=False):
    if value is None or isinstance(value, bool):
        raise NormalizationError("NORMALIZE_NUMERIC_FIELD")
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        raise NormalizationError("NORMALIZE_NUMERIC_FIELD") from None
    if not result.is_finite() or (positive and result <= 0) or (nonnegative and result < 0):
        raise NormalizationError("NORMALIZE_NUMERIC_FIELD")
    return result


class _Issues:
    def __init__(self):
        self.counts = Counter()
        self.samples = defaultdict(list)

    def add(self, contract, reason_code, **detail):
        self.counts[(contract, reason_code)] += 1
        if len(self.samples[(contract, reason_code)]) < 8:
            self.samples[(contract, reason_code)].append(detail)

    def rows(self):
        return [{"contract": contract, "code": code, "count": count, "examples": self.samples[(contract, code)]}
                for (contract, code), count in sorted(self.counts.items())]

    def blocked(self, contract):
        return any(key[0] == contract for key in self.counts)


def _source_files(root, pack, issues, cancel=None):
    sources, files = {}, []
    fact_ids = {row["source_id"] for row in evidence_fact_files(pack)}
    total_bytes = 0
    rows = pack.get("sources", [])
    if not isinstance(rows, list):
        raise NormalizationError("NORMALIZE_SOURCE_CONTRACT")
    for source in rows:
        if type(source) is not dict:
            raise NormalizationError("NORMALIZE_SOURCE_CONTRACT")
        identity, relative, sha = source.get("id"), source.get("path"), source.get("sha256")
        try:
            if not isinstance(identity, str) or not identity or identity in sources or not isinstance(relative, str):
                raise ValueError()
            path_parts = relative.split("/")
            if len(path_parts) < 2 or path_parts[0] != "evidence-sources" or any(part in {"", ".", ".."} for part in path_parts):
                raise ValueError()
            path = root
            for part in path_parts:
                path = path / part
                if path.is_symlink():
                    raise ValueError()
            size = path.stat().st_size
            total_bytes += size
            limit = MAX_FACT_FILE_BYTES if identity in fact_ids else 64 * 1024**2
            if not path.is_file() or size > limit or total_bytes > MAX_SOURCE_TOTAL_BYTES or not re.fullmatch(r"[a-f0-9]{64}", str(sha)):
                raise ValueError()
            h = hashlib.sha256()
            with path.open("rb") as f:
                for block in iter(lambda: f.read(1024**2), b""):
                    if cancel is not None and cancel():
                        raise NormalizationError("NORMALIZE_CANCELLED")
                    h.update(block)
            if h.hexdigest() != sha:
                raise ValueError()
            url = urlparse(source.get("url", ""))
            if url.scheme != "https" or not url.hostname or url.username or url.password:
                raise ValueError()
            retrieved = _timestamp(source.get("retrieved_at"))
            if source.get("published_at") is not None and _timestamp(source["published_at"]) > retrieved:
                raise ValueError()
        except (ValueError, OSError, NormalizationError) as exc:
            if str(exc) == "NORMALIZE_CANCELLED":
                raise
            issues.add("point_in_time", "EVIDENCE_SOURCE_INVALID", source_id=str(identity)[:100])
            continue
        sources[identity] = dict(source)
        files.append({"path": relative, "sha256": sha, "bytes": path.stat().st_size, "source_id": identity})
    return sources, files


def _iter_fact_rows(root, pack, table, sources, issues, cancel=None):
    """Yield bounded canonical rows; content and exact count are fail-closed."""
    count = 0
    for row in pack.get(table, []):
        count += 1
        if count > MAX_FACT_ROWS:
            raise NormalizationError("NORMALIZE_FACT_ROW_BUDGET")
        if count % 8192 == 0 and cancel is not None and cancel():
            raise NormalizationError("NORMALIZE_CANCELLED")
        yield row
    for descriptor in evidence_fact_files(pack):
        if descriptor["table"] != table:
            continue
        identity = descriptor["source_id"]
        if identity not in sources:
            issues.add("point_in_time", "FACT_FILE_SOURCE_INVALID", table=table, source_id=identity)
            continue
        path = root / sources[identity]["path"]
        parsed, digest = 0, hashlib.sha256()
        with path.open("rb") as stream:
            while True:
                line = stream.readline(MAX_FACT_LINE_BYTES + 1)
                if not line:
                    break
                if len(line) > MAX_FACT_LINE_BYTES or not line.endswith(b"\n"):
                    raise NormalizationError("NORMALIZE_FACT_LINE_INVALID")
                try:
                    row = _decode(line[:-1])
                except (ValueError, DataError):
                    raise NormalizationError("NORMALIZE_FACT_LINE_INVALID") from None
                if type(row) is not dict or canonical(row) + b"\n" != line:
                    raise NormalizationError("NORMALIZE_FACT_LINE_INVALID")
                parsed += 1
                count += 1
                if parsed > descriptor["rows"] or count > MAX_FACT_ROWS:
                    raise NormalizationError("NORMALIZE_FACT_ROW_BUDGET")
                if parsed % 8192 == 0 and cancel is not None and cancel():
                    raise NormalizationError("NORMALIZE_CANCELLED")
                digest.update(line)
                yield row
        if parsed != descriptor["rows"] or digest.hexdigest() != sources[identity]["sha256"]:
            raise NormalizationError("NORMALIZE_FACT_FILE_MISMATCH")


def _fact_insert(db, table, key, row, issues, contract, *, sid="", first="", last=""):
    try:
        db.execute("INSERT INTO facts VALUES(?,?,?,?,?,?,?)", (table, canonical(key).decode(), sid, first, last, canonical(row).decode(), 1))
    except sqlite3.IntegrityError:
        # Even identical duplicate assertions must be resolved explicitly; no
        # ordering of files can silently select a revision or double an event.
        issues.add(contract, "DUPLICATE_FACT_KEY", table=table, key=key)
        db.execute("UPDATE facts SET valid=0 WHERE table_name=? AND fact_key=?", (table, canonical(key).decode()))


def _fact_get(db, table, key):
    row = db.execute("SELECT data FROM facts WHERE table_name=? AND fact_key=? AND valid=1", (table, canonical(key).decode())).fetchone()
    return _decode(row[0].encode()) if row else None


def _refs(record, sources):
    refs = record.get("source_refs") if isinstance(record, dict) else None
    return isinstance(refs, list) and bool(refs) and len(refs) == len(set(refs)) and all(isinstance(ref, str) and ref in sources for ref in refs)


def _key(api, row):
    if api == "trade_cal":
        return [row.get("exchange"), row.get("cal_date")]
    if api == "stock_basic":
        return [row.get("ts_code")]
    if api == "bse_mapping":
        return [row.get("o_code"), row.get("n_code")]
    if api == "namechange":
        return [row.get(k) for k in ("ts_code", "start_date", "end_date", "ann_date", "name")]
    if api == "dividend":
        return [row.get(k) for k in ("ts_code", "end_date", "ann_date", "div_proc", "imp_ann_date")]
    if api == "suspend_d":
        return [row.get(k) for k in ("ts_code", "trade_date", "suspend_type", "suspend_timing")]
    return [row.get("ts_code"), row.get("trade_date")]


def _load_inputs(store, collection_ids, db, issues, max_rows, cancel):
    manifests, scope, count = [], [], 0
    for identity in collection_ids:
        document = store.get_document(identity)
        manifest_id = identity.removeprefix("collection-")
        if document.get("kind") != "data_collection" or document.get("manifest_id") != manifest_id:
            raise NormalizationError("NORMALIZE_REGISTERED_COLLECTION_REQUIRED")
        manifest = validate_collection(store.root, manifest_id)
        if any(document.get(key) != manifest["metadata"].get(key) for key in ("job_id", "evidence", "config", "quality", "requests", "receipts")):
            raise NormalizationError("NORMALIZE_REGISTERED_METADATA_MISMATCH")
        manifests.append(manifest)
        config = manifest["metadata"]["config"]
        scope.append((config["start_date"], config["end_date"]))
        if manifest["metadata"]["status"] != "completed":
            issues.add("raw_prices", "RAW_COLLECTION_INCOMPLETE", collection_id=identity, status=manifest["metadata"]["status"])
        for item in iter_collection_rows(store.root, manifest_id, manifest=manifest):
            count += 1
            if count > max_rows * 12:
                raise NormalizationError("NORMALIZE_INPUT_ROW_BUDGET")
            if count % 8192 == 0 and cancel is not None and cancel():
                raise NormalizationError("NORMALIZE_CANCELLED")
            api, row = item["api"], item["record"]
            key, encoded = canonical(_key(api, row)).decode(), canonical(row).decode()
            day = row.get("trade_date", row.get("cal_date", ""))
            code = row.get("ts_code", "")
            provenance = {**item["provenance"], "api": api, "raw_code": code, "raw_row_sha256": _hash(row)}
            existing = db.execute("SELECT data,provenance FROM raw WHERE api=? AND key=?", (api, key)).fetchone()
            if existing and existing[0] != encoded:
                contract = "identity" if api in {"stock_basic", "bse_mapping"} else "corporate_actions" if api == "dividend" else "raw_prices"
                issues.add(contract, "CONFLICTING_SOURCE_VERSIONS", api=api, code=code, date=day)
                continue
            if existing:
                # Equal values from another download do not inherit the first
                # download's mapping. Keep and independently check all origins.
                origins = _raw_origins(_decode(existing[1].encode())) + [provenance]
                origins = sorted({canonical(value).decode(): value for value in origins}.values(), key=canonical)
                combined = dict(origins[0])
                if len(origins) > 1:
                    combined["identical_row_sources"] = origins[1:]
                db.execute("UPDATE raw SET provenance=? WHERE api=? AND key=?", (canonical(combined).decode(), api, key))
            else:
                db.execute("INSERT INTO raw VALUES(?,?,?,?,?,?)", (api, key, code, day, encoded, canonical(provenance).decode()))
    db.commit()
    return manifests, min(value[0] for value in scope), max(value[1] for value in scope), count


def _rows(db, api, day=None):
    query = "SELECT data,provenance FROM raw WHERE api=?"
    args = [api]
    if day is not None:
        query += " AND day=?"
        args.append(day.replace("-", ""))
    for raw, provenance in db.execute(query, args):
        yield _decode(raw.encode()), _decode(provenance.encode())


def _calendar(db, start, end, pack, sources, issues, research_scope=None):
    values = {"SSE": {}, "SZSE": {}}
    for row, _ in _rows(db, "trade_cal"):
        if row.get("exchange") in values:
            values[row["exchange"]][_date(row["cal_date"])] = row.get("is_open")
    day, last, days = date.fromisoformat(start), date.fromisoformat(end), []
    while day <= last:
        text = day.isoformat()
        a, b = values["SSE"].get(text), values["SZSE"].get(text)
        if type(a) is not int or a not in {0, 1} or a != b:
            issues.add("calendar", "CALENDAR_DATE_MISSING_OR_CONFLICTING", date=text)
        elif a == 1:
            days.append(text)
        day += timedelta(days=1)
    evidence = pack.get("calendar", {})
    exchanges = {"SSE", "SZSE"} if research_scope or pack.get("research_scope") else {"SSE", "SZSE", "BSE"}
    if not _refs(evidence, sources) or evidence.get("trading_dates") != days or set(evidence.get("exchanges", [])) != exchanges:
        issues.add("calendar", "OFFICIAL_CALENDAR_SCOPE_EVIDENCE_MISSING", start_date=start, end_date=end)
    return days


def _identity(db, start, end, pack, sources, issues):
    raw = [row for row, _ in _rows(db, "stock_basic")]
    supplied, aliases = pack.get("securities", []), pack.get("aliases", [])
    if not isinstance(supplied, list) or not isinstance(aliases, list):
        raise NormalizationError("NORMALIZE_IDENTITY_CONTRACT")
    securities, by_code = {}, defaultdict(list)
    for row in supplied:
        try:
            sid = row["security_id"]
            if not isinstance(sid, str) or not sid or sid in securities or not row.get("board") or not _refs(row, sources):
                raise ValueError()
            _date(row["list_date"])
            if row.get("delist_date") and _date(row["delist_date"]) < row["list_date"]:
                raise ValueError()
            securities[sid] = dict(row)
        except (KeyError, TypeError, ValueError, NormalizationError):
            issues.add("identity", "SECURITY_IDENTITY_EVIDENCE_INVALID", security_id=str(row.get("security_id"))[:100] if isinstance(row, dict) else None)
    for row in aliases:
        try:
            if not _refs(row, sources) or row["security_id"] not in securities or not isinstance(row["code"], str):
                raise ValueError()
            first = _date(row["effective_from"])
            last = _date(row["effective_to"]) if row.get("effective_to") else "9999-12-31"
            if first > last:
                raise ValueError()
            by_code[row["code"]].append((first, last, row["security_id"]))
        except (KeyError, TypeError, ValueError, NormalizationError):
            issues.add("identity", "CODE_EFFECTIVE_DATE_UNPROVEN")
    for code, intervals in by_code.items():
        intervals.sort()
        if any(left[1] >= right[0] for left, right in zip(intervals, intervals[1:])):
            issues.add("identity", "CODE_ALIAS_INTERVAL_OVERLAP", code=code)
    # Vendor rows are retained even where they are outside the research period.
    # Those exclusions are explicit date facts, never a silent survivor filter.
    outside, unresolved = [], []
    for row in raw:
        code = row["ts_code"]
        try:
            listed = _date(row["list_date"]) if row.get("list_date") else None
            delisted = _date(row["delist_date"]) if row.get("delist_date") else None
        except NormalizationError:
            listed, delisted = None, None
        if delisted and delisted <= start:
            outside.append({"code": code, "reason": "vendor_delisted_before_scope", "date": delisted})
            continue
        if listed and listed > end:
            outside.append({"code": code, "reason": "vendor_listed_after_scope", "date": listed})
            continue
        if row.get("list_status") in {"G", "UN"}:
            outside.append({"code": code, "reason": "vendor_not_yet_traded", "list_status": row["list_status"]})
            continue
        if not by_code.get(code):
            unresolved.append(code)
            issues.add("identity", "HISTORICAL_IDENTITY_NOT_CERTIFIED", code=code)
    coverage = pack.get("identity_coverage", {})
    if (not _refs(coverage, sources) or coverage.get("start_date") != start or coverage.get("end_date") != end
            or set(coverage.get("security_ids", [])) != set(securities) or not securities):
        issues.add("identity", "HISTORICAL_UNIVERSE_COVERAGE_NOT_CERTIFIED", start_date=start, end_date=end)
    # An inspectable candidate identity can be built without falsely certifying
    # it. Its opaque vendor code remains visible until alias evidence is supplied.
    if not securities:
        for row in raw:
            try:
                listed = _date(row.get("list_date"))
                delisted = _date(row["delist_date"]) if row.get("delist_date") else None
            except NormalizationError:
                continue
            if row.get("list_status") in {"G", "UN"}:
                continue
            sid = "vendor:" + row["ts_code"]
            securities[sid] = {"security_id": sid, "board": row.get("market"), "list_date": listed,
                               "delist_date": delisted, "vendor_code": row["ts_code"], "identity_certified": False}
            by_code[row["ts_code"]].append((listed, "9999-12-31", sid))
    return securities, by_code, {"raw_security_count": len(raw), "dated_identity_count": len(securities),
                                "unresolved_code_count": len(unresolved), "outside_scope": outside,
                                "bse_mapping_rows": sum(1 for _ in _rows(db, "bse_mapping"))}


def _active(security, day):
    return security["list_date"] <= day and (not security.get("delist_date") or day < security["delist_date"])


def _resolve(aliases, code, day, issues):
    matches = [sid for first, last, sid in aliases.get(code, []) if first <= day <= last]
    if len(matches) != 1:
        issues.add("identity", "CODE_MISSING_OR_AMBIGUOUS_ON_DATE", code=code, date=day)
        return None
    return matches[0]


def _raw_origins(provenance):
    return [{key: value for key, value in provenance.items() if key != "identical_row_sources"},
            *provenance.get("identical_row_sources", [])]


def _vendor_bindings(rows, securities, sources, issues):
    bindings = defaultdict(list)
    for row in rows:
        if row["security_id"] not in securities or not _refs(row, sources):
            issues.add("identity", "VENDOR_CODE_MAPPING_EVIDENCE_INVALID", code=row["code"], api=row["api"])
            continue
        for collection in row["collection_ids"]:
            bindings[(collection, row["api"], row["code"])].append(row)
    return bindings


def _scope_bindings(db, rows, aliases, securities, vendor_mappings, sources, issues):
    # The input master declares the A-share universe. An exclusion cannot erase
    # a target just because its current state/alias falls outside this day.
    forbidden = {row.get("ts_code") for row, _ in _rows(db, "stock_basic")}
    forbidden.update(aliases)
    forbidden.update(row["code"] for row in vendor_mappings if row["security_id"] in securities)
    forbidden.update(value for row in securities.values() for key in ("code", "vendor_code", "ts_code")
                     if isinstance(value := row.get(key), str))
    bindings = defaultdict(list)
    for row in rows:
        if not _refs(row, sources):
            issues.add("identity", "RAW_SCOPE_EXCLUSION_EVIDENCE_INVALID", code=row["code"], api=row["api"])
            continue
        if row["code"] in forbidden:
            issues.add("identity", "RAW_SCOPE_EXCLUSION_CONFLICT", code=row["code"], api=row["api"])
            continue
        for collection in row["collection_ids"]:
            bindings[(collection, row["api"], row["code"])].append(row)
    return bindings


def _raw_scope_exclusion(bindings, api, source, provenance, day, issues):
    code = source.get("ts_code")
    origins = _raw_origins(provenance)
    matched = [[row for row in bindings.get((origin["collection_id"], api, code), [])
                if row["start_date"] <= day <= row["end_date"]] for origin in origins]
    if not any(matched):
        return None
    if any(len(rows) > 1 for rows in matched):
        issues.add("identity", "RAW_SCOPE_EXCLUSION_AMBIGUOUS", code=code, date=day, api=api)
        return None
    if any(not rows for rows in matched):
        issues.add("identity", "RAW_SCOPE_EXCLUSION_SOURCE_MISSING", code=code, date=day, api=api)
        return None
    return {"api": api, "raw_code": code, "date": day, "instrument_type": "b_share",
            "raw_row_sha256": _hash(source), "provenance": provenance,
            "exclusion_facts": [{"collection_id": origin["collection_id"], "exclusion_sha256": _hash(rows[0]),
                                 "start_date": rows[0]["start_date"], "end_date": rows[0]["end_date"],
                                 "source_refs": rows[0]["source_refs"]} for origin, rows in zip(origins, matched)]}


def _resolve_vendor_row(bindings, aliases, securities, api, source, provenance, day, issues):
    code = source.get("ts_code")
    actual = [sid for first, last, sid in aliases.get(code, []) if first <= day <= last]
    if len(actual) > 1:
        issues.add("identity", "CODE_MISSING_OR_AMBIGUOUS_ON_DATE", code=code, date=day, api=api)
        return None
    resolved, explanations = [], []
    for origin in _raw_origins(provenance):
        collection = origin["collection_id"]
        matches = [row for row in bindings.get((collection, api, code), []) if row["start_date"] <= day <= row["end_date"]]
        if len(matches) > 1:
            issues.add("identity", "VENDOR_CODE_MAPPING_AMBIGUOUS", code=code, date=day, api=api, collection_id=collection)
            return None
        if matches and actual and matches[0]["security_id"] != actual[0]:
            issues.add("identity", "VENDOR_CODE_CONFLICTS_WITH_TRADING_ALIAS", code=code, date=day, api=api, collection_id=collection)
            return None
        sid = matches[0]["security_id"] if matches else actual[0] if actual else None
        if sid is None:
            issues.add("identity", "CODE_MISSING_OR_AMBIGUOUS_ON_DATE", code=code, date=day, api=api, collection_id=collection)
            return None
        if sid not in securities or not _active(securities[sid], day):
            issues.add("identity", "RAW_ROW_OUTSIDE_SECURITY_LIFETIME", code=code, date=day, api=api,
                       collection_id=collection, security_id=sid)
            return None
        resolved.append(sid)
        explanation = {"kind": "vendor_code_mapping" if matches else "effective_trading_alias", "collection_id": collection,
                       "api": api, "raw_code": code, "date": day, "security_id": sid}
        if matches:
            mapping = matches[0]
            explanation.update(mapping_sha256=_hash(mapping), start_date=mapping["start_date"], end_date=mapping["end_date"],
                               source_refs=mapping["source_refs"])
        explanations.append(explanation)
    if len(set(resolved)) != 1:
        issues.add("identity", "VENDOR_CODE_SOURCE_IDENTITY_CONFLICT", code=code, date=day, api=api)
        return None
    return resolved[0], explanations


def _trading_code(aliases, sid, day, issues):
    codes = [code for code, intervals in aliases.items()
             for first, last, identity in intervals if identity == sid and first <= day <= last]
    if len(codes) != 1:
        issues.add("identity", "TRADING_CODE_MISSING_OR_AMBIGUOUS_ON_DATE", security_id=sid, date=day)
        return None
    return codes[0]


def _publications(db, root, pack, sources, issues, cancel):
    for row in _iter_fact_rows(root, pack, "publications", sources, issues, cancel):
        try:
            key = (_date(row["date"]), row["security_id"], row["field"])
            if (row["field"] not in {"raw_prices", "opening_state", "price_limits"}
                    or not isinstance(row["security_id"], str) or not row["security_id"]
                    or not _refs(row, sources) or not re.fullmatch(r"[a-f0-9]{64}", row["value_sha256"])):
                raise ValueError()
            known = _timestamp(row["known_at"])
            # A dated source must actually bind the claimed publication time.
            if not any(source.get("published_at") and _timestamp(source["published_at"]) == known for source in (sources[ref] for ref in row["source_refs"])):
                raise ValueError()
            _fact_insert(db, "publications", key, row, issues, "point_in_time", sid=key[1], first=key[0])
        except (KeyError, TypeError, ValueError, NormalizationError):
            issues.add("point_in_time", "PUBLICATION_EVIDENCE_INVALID")
    db.commit()


def _known(db, day, sid, field, value, cutoff, issues):
    row = _fact_get(db, "publications", (day, sid, field))
    if row is None or row["value_sha256"] != publication_value_hash(day, sid, field, value):
        issues.add("point_in_time", "HISTORICAL_PUBLICATION_OR_VINTAGE_MISSING", security_id=sid, date=day, field=field)
        return None
    known = _timestamp(row["known_at"])
    latest = datetime.combine(date.fromisoformat(day), cutoff, ZONE)
    if known > latest or (field == "raw_prices" and known < datetime.combine(date.fromisoformat(day), time(15), ZONE)):
        issues.add("point_in_time", "PUBLICATION_NOT_AVAILABLE_AT_DECISION", security_id=sid, date=day, field=field)
        return None
    return row["known_at"]


def _states(db, root, pack, sources, issues, cancel):
    for row in _iter_fact_rows(root, pack, "states", sources, issues, cancel):
        try:
            first = _date(row["effective_from"])
            last = _date(row["effective_to"]) if row.get("effective_to") else "9999-12-31"
            if first > last or not _refs(row, sources) or not isinstance(row.get("state"), str):
                raise ValueError()
            _timestamp(row["known_at"])
            sid = row["security_id"]
            if not isinstance(sid, str) or not sid:
                raise ValueError()
            _fact_insert(db, "states", (sid, first, last), row, issues, "historical_rules", sid=sid, first=first, last=last)
        except (KeyError, ValueError, TypeError, NormalizationError):
            issues.add("historical_rules", "HISTORICAL_STATE_EVIDENCE_INVALID")
    db.commit()


def _state(db, sid, day, issues):
    matched = [_decode(row[0].encode()) for row in db.execute(
        "SELECT data FROM facts WHERE table_name='states' AND sid=? AND first_day<=? AND last_day>=? AND valid=1 LIMIT 2", (sid, day, day))]
    if len(matched) != 1 or _timestamp(matched[0]["known_at"]) > datetime.combine(date.fromisoformat(day), time(9, 30), ZONE):
        issues.add("historical_rules", "HISTORICAL_STATE_MISSING_OR_LATE", security_id=sid, date=day)
        return None
    return matched[0]["state"]


def _rules(pack, sources, issues):
    rows = pack.get("rules", [])
    if not isinstance(rows, list):
        raise NormalizationError("NORMALIZE_RULE_CONTRACT")
    for row in rows:
        if not _refs(row, sources):
            issues.add("historical_rules", "RULE_SOURCE_MISSING")
        try:
            known = _timestamp(row.get("known_at"))
            if known > datetime.combine(date.fromisoformat(_date(row.get("effective_from"))), time(9, 30), ZONE):
                issues.add("historical_rules", "RULE_PUBLISHED_AFTER_EFFECTIVE_DATE")
        except NormalizationError:
            issues.add("historical_rules", "RULE_PUBLICATION_MISSING")
    try:
        return RuleBook(rows, "verified")
    except ValueError:
        issues.add("historical_rules", "HISTORICAL_RULES_INCOMPLETE_OR_INVALID")
        return None


def _actions(db, root, pack, sources, securities, days, start, end, issues, cancel):
    for row in _iter_fact_rows(root, pack, "corporate_action_coverage", sources, issues, cancel):
        try:
            sid, first, last = row["security_id"], _date(row["start_date"]), _date(row["end_date"])
            if (not isinstance(sid, str) or not sid or first > last or not _refs(row, sources)
                    or not isinstance(row.get("event_types"), list) or not set(row["event_types"]) >= ACTION_TYPES):
                raise ValueError()
            _fact_insert(db, "corporate_action_coverage", (sid, first, last), row, issues, "corporate_actions", sid=sid, first=first, last=last)
        except (KeyError, TypeError, ValueError, NormalizationError):
            issues.add("corporate_actions", "CORPORATE_ACTION_COVERAGE_INVALID")
    for sid, security in securities.items():
        first, last = max(start, security["list_date"]), min(end, security.get("delist_date") or end)
        if first > last:
            continue
        covered = db.execute("SELECT 1 FROM facts WHERE table_name='corporate_action_coverage' AND sid=? AND first_day<=? AND last_day>=? AND valid=1 LIMIT 1", (sid, first, last)).fetchone()
        if not covered:
            issues.add("corporate_actions", "ALL_EQUITY_EVENT_COVERAGE_MISSING", security_id=sid, start_date=first, end_date=last)
    for event in _iter_fact_rows(root, pack, "corporate_actions", sources, issues, cancel):
        try:
            event = validate_event(event, securities=securities, calendar=days)
            for phase, stage in event["stages"].items():
                known = _timestamp(stage["known_at"])
                if not _refs(stage, sources) or not any(source.get("published_at") and _timestamp(source["published_at"]) == known for source in (sources[ref] for ref in stage["source_refs"])):
                    raise NormalizationError("NORMALIZE_ACTION_SOURCE_BINDING")
                cutoff = time(15) if phase == "registration" else time(9, 30)
                if known > datetime.combine(date.fromisoformat(stage["date"]), cutoff, ZONE):
                    raise NormalizationError("NORMALIZE_ACTION_PUBLICATION_LATE")
            _fact_insert(db, "corporate_actions", event["id"], event, issues, "corporate_actions", sid=event["security_id"], first=event["stages"]["registration"]["date"])
        except (ResearchBlocked, NormalizationError, KeyError, TypeError, ValueError):
            issues.add("corporate_actions", "CORPORATE_ACTION_V2_EVIDENCE_INVALID", event_id=str(event.get("id"))[:100])
    events, event_bytes = [], 2
    for (raw,) in db.execute("SELECT data FROM facts WHERE table_name='corporate_actions' AND valid=1 ORDER BY first_day,fact_key"):
        event_bytes += len(raw.encode()) + 1
        if event_bytes > 32 * 1024**2:
            issues.add("corporate_actions", "SNAPSHOT_ACTION_METADATA_BUDGET_EXCEEDED", limit_bytes=32 * 1024**2)
            return []
        events.append(_decode(raw.encode()))
    return events


def _build_bars(db, root, days, securities, aliases, pack, sources, issues, decision_time, max_rows, cancel,
                vendor_mappings=(), scope_exclusions=()):
    _publications(db, root, pack, sources, issues, cancel)
    _states(db, root, pack, sources, issues, cancel)
    rulebook = _rules(pack, sources, issues)
    cutoff = time.fromisoformat(decision_time)
    counts, preview = Counter(), []
    bindings = _vendor_bindings(vendor_mappings, securities, sources, issues)
    exclusion_bindings = _scope_bindings(db, scope_exclusions, aliases, securities, vendor_mappings, sources, issues)
    excluded, price_decisions = [], []
    for row in _iter_fact_rows(root, pack, "price_limit_exemptions", sources, issues, cancel):
        try:
            day, sid = _date(row["date"]), row["security_id"]
            if row.get("status") != "unrestricted" or not _refs(row, sources) or not isinstance(sid, str) or not sid:
                raise ValueError()
            _fact_insert(db, "price_limit_exemptions", (day, sid), row, issues, "historical_rules", sid=sid, first=day)
        except (KeyError, TypeError, ValueError, NormalizationError):
            issues.add("historical_rules", "PRICE_LIMIT_EXEMPTION_INVALID")
    for day in days:
        if cancel is not None and cancel():
            raise NormalizationError("NORMALIZE_CANCELLED")
        tables = {}
        for api in ("daily", "adj_factor", "stk_limit", "suspend_d", "stock_st"):
            entries = defaultdict(list)
            for source, provenance in _rows(db, api, day):
                exclusion = _raw_scope_exclusion(exclusion_bindings, api, source, provenance, day, issues)
                if exclusion is not None:
                    excluded.append(exclusion)
                    continue
                resolution = _resolve_vendor_row(bindings, aliases, securities, api, source, provenance, day, issues)
                if resolution is not None:
                    sid, explanations = resolution
                    entries[sid].append((source, {**provenance, "identity_resolutions": explanations}))
            tables[api] = entries
        for sid, security in securities.items():
            if not _active(security, day):
                continue
            counts["expected_security_days"] += 1
            if counts["expected_security_days"] > max_rows:
                raise NormalizationError("NORMALIZE_OUTPUT_ROW_BUDGET")
            trading_code = _trading_code(aliases, sid, day, issues)
            daily, susp = tables["daily"].get(sid, []), tables["suspend_d"].get(sid, [])
            suspended = any(row.get("suspend_type") == "S" and row.get("suspend_timing") in {None, ""} for row, _ in susp)
            if len(daily) > 1:
                issues.add("raw_prices", "DUPLICATE_DATED_PRICE", security_id=sid, date=day)
                continue
            if not daily and not suspended:
                issues.add("raw_prices", "MISSING_BAR_NOT_SUSPENSION", security_id=sid, date=day)
                continue
            if daily and suspended:
                issues.add("raw_prices", "PRICE_AND_FULL_DAY_SUSPENSION_CONFLICT", security_id=sid, date=day)
                continue
            if any(row.get("suspend_timing") not in {None, ""} for row, _ in susp):
                issues.add("historical_rules", "INTRADAY_SUSPENSION_OPEN_STATE_UNRESOLVED", security_id=sid, date=day)
            original, provenance = daily[0] if daily else ({}, susp[0][1])
            provenance = {**provenance, "market_inputs": {
                api: [origin for _, origin in tables[api].get(sid, [])]
                for api in tables if tables[api].get(sid)}}
            state = _state(db, sid, day, issues)
            if tables["stock_st"].get(sid) and state == "normal":
                issues.add("historical_rules", "ST_LIST_CONFLICTS_WITH_NORMAL_STATE", security_id=sid, date=day)
            board = security.get("board")
            row = {"security_id": sid, "date": day, "trading_code": trading_code, "board": board, "state": state, "suspended": suspended,
                   "open": None, "high": None, "low": None, "close": None, "volume": None, "amount": None,
                   "adjustment_factor": None, "previous_close_reference": None, "limit_up": None, "limit_down": None,
                   "price_limit_status": "limited", "known_at": None, "opening_state_known_at": None,
                   "price_limits_known_at": None, "row_provenance": canonical(provenance).decode()}
            try:
                if daily:
                    for field in ("open", "high", "low", "close"):
                        row[field] = str(_number(original.get(field), positive=True))
                    if not _number(row['low']) <= min(_number(row['open']), _number(row['close'])) <= max(_number(row['open']), _number(row['close'])) <= _number(row['high']):
                        raise NormalizationError("NORMALIZE_OHLC_ORDER")
                    row["volume"] = str(_number(original.get("vol"), nonnegative=True) * 100)
                    row["amount"] = str(_number(original.get("amount"), nonnegative=True) * 1000)
                    row["previous_close_reference"] = str(_number(original.get("pre_close"), positive=True))
                factor = tables["adj_factor"].get(sid, [])
                if len(factor) != 1:
                    issues.add("raw_prices", "ADJUSTMENT_FACTOR_MISSING_OR_AMBIGUOUS", security_id=sid, date=day)
                else:
                    row["adjustment_factor"] = str(_number(factor[0][0].get("adj_factor"), positive=True))
                limits = tables["stk_limit"].get(sid, [])
                exemption = _fact_get(db, "price_limit_exemptions", (day, sid))
                if len(limits) > 1:
                    issues.add("historical_rules", "PRICE_LIMIT_SOURCE_AMBIGUOUS", security_id=sid, date=day)
                if exemption and exemption.get("status") == "unrestricted" and _refs(exemption, sources):
                    row["price_limit_status"] = "unrestricted"
                    # The publication fingerprint binds the exact adopted fact,
                    # including its source references, not vendor placeholders.
                    limit_source = exemption
                    price_decisions.append({"date": day, "security_id": sid, "adopted_status": "unrestricted",
                        "basis": "source_backed_price_limit_exemption", "exemption_sha256": _hash(exemption),
                        "source_refs": exemption["source_refs"], "vendor_limits_overridden": bool(limits),
                        "conflict": "vendor_numeric_limits_overridden_by_exemption" if limits else None,
                        "vendor_limits": [{"value": original_limit, "provenance": origin} for original_limit, origin in limits]})
                elif len(limits) == 1:
                    limit_source = limits[0][0]
                    row["limit_up"] = str(_number(limit_source.get("up_limit"), positive=True))
                    row["limit_down"] = str(_number(limit_source.get("down_limit"), positive=True))
                    if _number(row["limit_down"]) > _number(row["limit_up"]):
                        raise NormalizationError("NORMALIZE_LIMIT_ORDER")
                else:
                    issues.add("historical_rules", "PRICE_LIMITS_OR_EXEMPTION_MISSING", security_id=sid, date=day)
                    limit_source = None
                state_value = {"board": board, "state": state, "suspended": suspended}
                row["known_at"] = _known(db, day, sid, "raw_prices", original if daily else {"suspended": True}, cutoff, issues)
                row["opening_state_known_at"] = _known(db, day, sid, "opening_state", state_value, time(9, 30), issues)
                row["price_limits_known_at"] = _known(db, day, sid, "price_limits", limit_source, time(9, 30), issues)
                if rulebook is not None and state is not None:
                    try:
                        rulebook.at(day, board, state)
                    except ValueError:
                        issues.add("historical_rules", "RULE_MISSING_OR_OVERLAPPING_ON_DATE", security_id=sid, date=day)
            except (NormalizationError, InvalidOperation):
                issues.add("raw_prices", "INVALID_PRICE_VOLUME_OR_LIMIT_VALUE", security_id=sid, date=day)
                continue
            db.execute("INSERT INTO bars VALUES(?,?,?)", (day, sid, canonical(row).decode()))
            counts["normalized_rows"] += 1
            counts["suspended_rows"] += int(suspended)
            if len(preview) < 12:
                preview.append(row)
        db.commit()
    return dict(counts), preview, {"count": len(excluded), "rows": excluded}, {"count": len(price_decisions), "rows": price_decisions}


def normalize_collections(store, collection_ids, *, evidence_pack=None, evidence_pack_id=None, cancel=None, max_rows=5_000_000):
    """Build a reviewable evidence report, and publish files only if it passes.

    No catalogue or task is changed. Callers register the report regardless of
    status; only completed results have a snapshot_id eligible for publication.
    """
    if (not isinstance(collection_ids, list) or not collection_ids or len(collection_ids) > 10_000
            or len(set(collection_ids)) != len(collection_ids)
            or any(not isinstance(x, str) or not re.fullmatch(r"collection-[a-f0-9]{64}", x) for x in collection_ids)):
        raise NormalizationError("NORMALIZE_COLLECTION_IDS")
    if type(max_rows) is not int or not 1 <= max_rows <= 50_000_000:
        raise NormalizationError("NORMALIZE_ROW_BUDGET")
    if evidence_pack_id is not None:
        if not isinstance(evidence_pack_id, str) or not re.fullmatch(r"evidence-pack-[a-f0-9]{64}", evidence_pack_id):
            raise NormalizationError("NORMALIZE_EVIDENCE_PACK_ID")
        registered_pack = store.get_document(evidence_pack_id)
        if registered_pack.get("kind") != "evidence_pack" or type(registered_pack.get("pack")) is not dict:
            raise NormalizationError("NORMALIZE_EVIDENCE_PACK_NOT_REGISTERED")
        if evidence_pack is not None and evidence_pack != registered_pack["pack"]:
            raise NormalizationError("NORMALIZE_EVIDENCE_PACK_MISMATCH")
        evidence_pack = registered_pack["pack"]
    pack = {} if evidence_pack is None else _decode(canonical(evidence_pack))
    allowed = {"schema_version", "sources", "identity_coverage", "securities", "aliases", "calendar", "states", "rules",
               "corporate_actions", "corporate_action_coverage", "publications", "price_limit_exemptions", "benchmark_code", "decision_time", "fact_files", "vendor_code_mappings", "raw_scope_exclusions", "research_scope"}
    if type(pack) is not dict or (pack and pack.get("schema_version") != PACK_VERSION) or set(pack) - allowed:
        raise NormalizationError("NORMALIZE_EVIDENCE_PACK_CONTRACT")
    for field in ("sources", "securities", "aliases", "states", "rules", "corporate_actions", "corporate_action_coverage", "publications", "price_limit_exemptions"):
        if field in pack and (not isinstance(pack[field], list) or any(type(row) is not dict for row in pack[field])):
            raise NormalizationError("NORMALIZE_EVIDENCE_PACK_CONTRACT")
    for field in ("identity_coverage", "calendar"):
        if field in pack and type(pack[field]) is not dict:
            raise NormalizationError("NORMALIZE_EVIDENCE_PACK_CONTRACT")
    evidence_fact_files(pack)
    research_scope = checked_evidence_scope(pack)
    vendor_mappings = checked_vendor_code_mappings(store, pack)
    scope_exclusions = checked_raw_scope_exclusions(store, pack)
    decision_time = pack.get("decision_time", "21:30")
    if not isinstance(decision_time, str) or not re.fullmatch(r"\d{2}:\d{2}", decision_time) or not "15:00" <= decision_time <= "23:59":
        raise NormalizationError("NORMALIZE_DECISION_TIME")
    try:
        time.fromisoformat(decision_time)
    except ValueError:
        raise NormalizationError("NORMALIZE_DECISION_TIME") from None
    issues = _Issues()
    sources, source_files = _source_files(store.root, pack, issues)
    pack_id = evidence_pack_identity(pack) if pack else None
    if evidence_pack_id is not None and evidence_pack_id != pack_id:
        raise NormalizationError("NORMALIZE_EVIDENCE_PACK_MISMATCH")
    local_review = _local_review(store, pack, pack_id, issues)
    report = {"schema_version": SCOPED_VERSION if research_scope else VERSION, "input_collection_ids": list(collection_ids), "evidence_pack_sha256": _hash(pack),
              "decision_time": decision_time, "decision_timezone": "Asia/Shanghai", "source_files": source_files,
              "evidence_pack_id": pack_id, "facts_sha256": evidence_facts_hash(pack), "local_source_review": local_review,
              "source_review_id": local_review["review_record_id"],
              "availability_policy": {"historical_download_implies_known_at": False, "missing_publication_time": None,
                                      "publication_must_bind_exact_values": True, "publication_revision_evidence_required": True},
              "units": {"raw_prices": "unadjusted_cny", "volume": "shares = Tushare vol * 100",
                        "amount": "cny = Tushare amount * 1000", "adj_factor": "validation_only_not_cash_or_shares"}}
    publication = None
    try:
        if cancel is not None and cancel():
            raise NormalizationError("NORMALIZE_CANCELLED")
        staging = store.root / ".normalization-staging"
        if staging.is_symlink():
            raise NormalizationError("NORMALIZE_UNSAFE_STAGING")
        staging.mkdir(exist_ok=True, mode=0o700)
        with tempfile.TemporaryDirectory(prefix="build-", dir=staging) as temp:
            db = sqlite3.connect(Path(temp) / "normalized.sqlite3")
            try:
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("PRAGMA cache_size=-32768")
                db.execute("CREATE TABLE raw(api TEXT,key TEXT,code TEXT,day TEXT,data TEXT,provenance TEXT,PRIMARY KEY(api,key)) WITHOUT ROWID")
                db.execute("CREATE INDEX raw_date ON raw(api,day)")
                db.execute("CREATE TABLE bars(day TEXT,sid TEXT,data TEXT,PRIMARY KEY(day,sid)) WITHOUT ROWID")
                db.execute("CREATE TABLE benchmark(day TEXT PRIMARY KEY,data TEXT) WITHOUT ROWID")
                db.execute("CREATE TABLE facts(table_name TEXT,fact_key TEXT,sid TEXT,first_day TEXT,last_day TEXT,data TEXT,valid INTEGER,PRIMARY KEY(table_name,fact_key)) WITHOUT ROWID")
                db.execute("CREATE INDEX facts_scope ON facts(table_name,sid,first_day,last_day)")
                manifests, start, end, count = _load_inputs(store, collection_ids, db, issues, max_rows, cancel)
                input_scopes = [manifest["metadata"]["config"].get("research_scope") for manifest in manifests]
                if any(scope != input_scopes[0] for scope in input_scopes) or (pack and any(scope != research_scope for scope in input_scopes)):
                    raise NormalizationError("FROZEN_CASE_COLLECTION_EVIDENCE_MISMATCH")
                declared_scope = research_scope or input_scopes[0]
                if declared_scope is not None:
                    report["input_research_scope"] = declared_scope
                if research_scope:
                    frozen = research_scope["plan"]
                    if (start != frozen["dates"]["raw_start"] or end != frozen["dates"]["raw_end"]
                            or decision_time != frozen["signal_contract"]["decision_time"]):
                        raise NormalizationError("FROZEN_CASE_NORMALIZATION_MISMATCH")
                days = _calendar(db, start, end, pack, sources, issues, declared_scope)
                securities, aliases, identity_report = _identity(db, start, end, pack, sources, issues)
                events = _actions(db, store.root, pack, sources, securities, days, start, end, issues, cancel)
                counts, preview, exclusions_report, price_decisions = _build_bars(
                    db, store.root, days, securities, aliases, pack, sources, issues, decision_time, max_rows, cancel,
                    vendor_mappings, scope_exclusions)
                if research_scope:
                    # A calendar range is not proof of sufficient real observations.
                    # Do not call an all-cash run "warmed up" when inputs are missing.
                    lookback = frozen["strategy"]["lookback"]
                    warmup_counts = {}
                    for sid in frozen["selection"]["security_ids"]:
                        available = 0
                        for (raw_bar,) in db.execute("SELECT data FROM bars WHERE sid=? AND day<=? ORDER BY day", (sid, frozen["dates"]["warmup_end"])):
                            bar = _decode(raw_bar.encode())
                            if bar.get("close") is not None and bar.get("known_at") is not None:
                                cutoff = frozen["dates"]["warmup_end"] + "T" + decision_time + ":00+08:00"
                                if _timestamp(bar["known_at"]) <= _timestamp(cutoff):
                                    available += 1
                        warmup_counts[sid] = available
                        if available < lookback:
                            issues.add("point_in_time", "FROZEN_CASE_WARMUP_INCOMPLETE", security_id=sid, required=lookback, actual=available)
                    report["frozen_case_warmup"] = warmup_counts
                benchmark_codes = {code for manifest in manifests for code in manifest["metadata"]["config"]["benchmark_codes"]}
                benchmark_code = pack.get("benchmark_code") or (next(iter(benchmark_codes)) if len(benchmark_codes) == 1 else None)
                if benchmark_code not in benchmark_codes:
                    issues.add("raw_prices", "BENCHMARK_CHOICE_REQUIRED")
                benchmark = {}
                for row, provenance in _rows(db, "index_daily"):
                    if row.get("ts_code") == benchmark_code:
                        day = _date(row["trade_date"])
                        try:
                            benchmark[day] = {"date": day, "close": str(_number(row.get("close"), positive=True)),
                                              "row_provenance": canonical(provenance).decode()}
                        except NormalizationError:
                            issues.add("raw_prices", "BENCHMARK_VALUE_INVALID", date=day)
                for day in days:
                    if day not in benchmark:
                        issues.add("raw_prices", "BENCHMARK_DATE_MISSING", date=day)
                    else:
                        db.execute("INSERT INTO benchmark VALUES(?,?)", (day, canonical(benchmark[day]).decode()))
                db.commit()
                report.update(scope={"start_date": start, "end_date": end, "universe": "all_supplied_historical_identities",
                                     "no_unverified_security_silently_removed": True},
                              counts={**counts, "input_raw_rows": count, "trading_days": len(days), "benchmark_rows": len(benchmark)},
                              identity=identity_report, normalized_preview=preview,
                              raw_scope_exclusions=exclusions_report, price_limit_decisions=price_decisions,
                              contracts={contract: {"status": "blocked" if issues.blocked(contract) else "passed"} for contract in CONTRACTS},
                              issues=issues.rows())
                if declared_scope:
                    report["scope"].update(universe="frozen_historical_case_not_full_market", research_scope=declared_scope)
                    report["normalization_version"] = SCOPED_VERSION
                passed = not report["issues"]
                report["status"] = "completed" if passed else "blocked"
                if passed:
                    metadata = {"schema_version": "lqw-snapshot-v1", "evidence": "verified", "price_basis": "raw", "volume_unit": "shares",
                                "benchmark_kind": "price_index", "benchmark_code": benchmark_code, "calendar": days,
                                "calendar_coverage": {"verified": True, "start_date": start, "end_date": end,
                                                      "exchanges": pack["calendar"]["exchanges"],
                                                      "source": {"evidence_pack_id": pack_id, "source_refs": pack["calendar"]["source_refs"]}},
                                "securities": list(securities.values()), "aliases": pack["aliases"], "rules": pack["rules"],
                                "vendor_code_mappings": vendor_mappings,
                                "raw_scope_exclusions": scope_exclusions,
                                "corporate_actions": events, "decision_time": decision_time,
                                "source": {"kind": "normalized_tushare_with_source_evidence", "collection_ids": collection_ids,
                                           "evidence_pack_sha256": _hash(pack), "evidence_pack_id": pack_id,
                                           "normalization_version": SCOPED_VERSION if research_scope else VERSION},
                                "coverage": {"start_date": start, "end_date": end, "securities": len(securities), "rows": counts["normalized_rows"]},
                                "quality": {"complete": True, "validated_contracts": list(CONTRACTS)}, "warnings": []}
                    if research_scope:
                        metadata["research_scope"] = research_scope
                        metadata["warnings"] = ["仅用于已冻结的历史个案、评价区间和固定策略；不代表全市场数据验收。"]
                    import pyarrow as pa
                    bar_fields = list(preview[0]) if preview else []
                    schemas = {"bars": pa.schema([(field, pa.bool_() if field == "suspended" else pa.string()) for field in bar_fields]),
                               "benchmark": pa.schema([(field, pa.string()) for field in ("date", "close", "row_provenance")])}
                    tables = {"bars": (_decode(row[0].encode()) for row in db.execute("SELECT data FROM bars ORDER BY day,sid")),
                              "benchmark": (_decode(row[0].encode()) for row in db.execute("SELECT data FROM benchmark ORDER BY day"))}
                    publication = write_snapshot_stream(store.root / "snapshots", metadata, tables, schemas=schemas,
                                                        max_rows=max_rows + len(days), cancel=cancel)
            finally:
                db.close()
    except NormalizationError as exc:
        if str(exc) != "NORMALIZE_CANCELLED":
            raise
        report.update(status="cancelled", issues=[{"contract": "operation", "code": "NORMALIZE_CANCELLED", "count": 1, "examples": []}])
    except DataError as exc:
        if str(exc) != "SNAPSHOT_CANCELLED":
            raise
        report.update(status="cancelled", issues=[{"contract": "operation", "code": "NORMALIZE_CANCELLED", "count": 1, "examples": []}])
    identity = "normalization-" + _hash(report)
    return {"status": report["status"], "normalization_id": identity, "snapshot_id": publication["id"] if publication else None,
            "report": report, "snapshot_publication": publication}
