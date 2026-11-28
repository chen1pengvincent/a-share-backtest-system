"""Immutable compressed day objects, referenced by small durable checkpoints."""
from __future__ import annotations
from collections.abc import Sequence
from copy import deepcopy
import hashlib
import json
import math

from .contracts import ResearchBlocked
from .detail_store import DetailSink, DetailReader
from .store import canonical

MAX_OBJECT_BYTES = 256 * 1024 * 1024
PART_CHARACTERS = 64 * 1024
MIN_SHARED_MANIFEST_BYTES = 64 * 1024
OBJECT_FORMATS = ("v04-day-object-1", "v04-day-object-2")
SHARED_MANIFEST_SCHEMA = "v04-shared-input-manifest-1"
SHARED_MANIFEST_PATHS = (("draft", "input_manifest"), ("draft", "request", "input_manifest"),
                         ("publication", "input_manifest"), ("publication", "request", "input_manifest"))
SUMMARY_VERSION = "v04-day-summary-2"
MAX_SUMMARY_BYTES = 64 * 1024
MAX_SUMMARY_SCALAR_BYTES = 2048
EVALUATION_ROWS = ("base_hits", "universe_results", "layer_results", "candidates", "exits",
                   "exit_checks", "position_management", "sell_quantity_constraints", "python_runs",
                   "missing", "candidate_trace")


def _shared_manifest_object(value):
    """Share only byte-identical copies at the four known day-object paths."""
    manifest = value.get("input_manifest")
    if not isinstance(manifest, dict):
        return value
    original = canonical(manifest)
    if len(original.encode("utf-8")) < MIN_SHARED_MANIFEST_BYTES:
        return value
    body, paths = dict(value), []
    for path in SHARED_MANIFEST_PATHS:
        parent = value
        for key in path[:-1]:
            parent = parent.get(key) if isinstance(parent, dict) else None
        if not isinstance(parent, dict) or path[-1] not in parent or canonical(parent[path[-1]]) != original:
            continue
        target = body
        for key in path[:-1]:
            target[key] = dict(target[key])
            target = target[key]
        target[path[-1]] = None
        paths.append(list(path))
    return {"schema": SHARED_MANIFEST_SCHEMA, "body": body, "manifest_paths": paths} if paths else value


def _expand_shared_manifest(value, reference):
    def fail():
        raise ResearchBlocked("v04_object_shared_manifest", "逐日明细共享清单的路径、内容或展开大小不一致。")
    if (set(value) != {"schema", "body", "manifest_paths"} or value.get("schema") != SHARED_MANIFEST_SCHEMA
            or not isinstance(value.get("body"), dict) or not isinstance(value.get("manifest_paths"), list)):
        fail()
    body, paths = value["body"], value["manifest_paths"]
    allowed = [list(path) for path in SHARED_MANIFEST_PATHS]
    if not paths or any(path not in allowed for path in paths) or paths != [path for path in allowed if path in paths]:
        fail()
    manifest = body.get("input_manifest")
    if not isinstance(manifest, dict):
        fail()
    manifest_bytes = len(canonical(manifest).encode("utf-8"))
    targets = []
    for path in paths:
        parent = body
        for key in path[:-1]:
            parent = parent.get(key) if isinstance(parent, dict) else None
        if not isinstance(parent, dict) or path[-1] not in parent or parent[path[-1]] is not None:
            fail()
        targets.append((parent, path[-1]))
    # Each non-overlapping null token is exactly four UTF-8 bytes. Check the
    # complete expansion size before allocating any of the restored copies.
    expanded_bytes = len(canonical(body).encode("utf-8")) + len(paths) * (manifest_bytes - 4)
    if expanded_bytes != reference["object_bytes"] or expanded_bytes > MAX_OBJECT_BYTES:
        fail()
    for parent, key in targets:
        parent[key] = deepcopy(manifest)
    if _object_identity(body) != {key: reference[key] for key in ("object_sha256", "object_bytes")}:
        fail()
    return body


def write_object(store, value):
    if not isinstance(value, dict):
        raise ResearchBlocked("v04_object_type", "逐日明细须为完整对象。")
    stored = _shared_manifest_object(value)
    shared = stored is not value
    identity = _object_identity(value) if shared else None
    sink = DetailSink(store.root / "research-details", compressed=True)
    encoder = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    pending, count, size, hasher = "", 0, 0, hashlib.sha256()
    try:
        for block in encoder.iterencode(stored):
            pending += block
            while len(pending) >= PART_CHARACTERS:
                piece, pending = pending[:PART_CHARACTERS], pending[PART_CHARACTERS:]
                raw = piece.encode()
                size += len(raw)
                if size > MAX_OBJECT_BYTES:
                    raise ResearchBlocked("v04_object_size", "单日明细超过256MiB安全边界，未截断或发布。")
                hasher.update(raw)
                sink.append("object_parts", {"index": count, "text": piece})
                count += 1
        if pending:
            raw = pending.encode()
            size += len(raw)
            if size > MAX_OBJECT_BYTES:
                raise ResearchBlocked("v04_object_size", "单日明细超过256MiB安全边界，未截断或发布。")
            hasher.update(raw)
            sink.append("object_parts", {"index": count, "text": pending})
        refs = sink.finish()
        store.publish_detail_files(refs["detail_id"])
        if shared:
            return {"format": "v04-day-object-2", **identity, "stored_object_sha256": hasher.hexdigest(),
                    "stored_object_bytes": size, "detail_refs": refs}
        return {"format": "v04-day-object-1", "object_sha256": hasher.hexdigest(), "object_bytes": size, "detail_refs": refs}
    except BaseException:
        sink.abort()
        raise


def read_object(root, reference):
    return _read_verified_object(root, reference)[0]


def _read_verified_object(root, reference):
    """Keep the identity established by this complete, synchronous read."""
    if not isinstance(reference, dict):
        raise ResearchBlocked("v04_object_reference", "逐日明细引用或展开边界无效。")
    shared = reference.get("format") == "v04-day-object-2"
    keys = {"format", "object_sha256", "object_bytes", "detail_refs"}
    if shared:
        keys |= {"stored_object_sha256", "stored_object_bytes"}
    if (set(reference) != keys or reference.get("format") not in OBJECT_FORMATS
            or type(reference["object_bytes"]) is not int or not 0 < reference["object_bytes"] <= MAX_OBJECT_BYTES
            or shared and (type(reference["stored_object_bytes"]) is not int
                           or not 0 < reference["stored_object_bytes"] < reference["object_bytes"])):
        raise ResearchBlocked("v04_object_reference", "逐日明细引用或展开边界无效。")
    expected_size = reference["stored_object_bytes"] if shared else reference["object_bytes"]
    expected_sha = reference["stored_object_sha256"] if shared else reference["object_sha256"]
    reader = DetailReader(root / "research-details", reference["detail_refs"]["detail_id"])
    if reader.refs != reference["detail_refs"] or set(reader.tables) != {"object_parts"}:
        raise ResearchBlocked("v04_object_reference", "逐日明细文件与引用不一致。")
    pieces, size, hasher = [], 0, hashlib.sha256()
    for index, row in enumerate(reader.iter_rows("object_parts")):
        if set(row) != {"index", "text"} or row["index"] != index or not isinstance(row["text"], str) or not 0 < len(row["text"]) <= PART_CHARACTERS:
            raise ResearchBlocked("v04_object_parts", "逐日明细片段次序或大小无效。")
        raw = row["text"].encode()
        size += len(raw)
        if size > expected_size:
            raise ResearchBlocked("v04_object_size", "逐日明细实际展开体积超过登记值。")
        hasher.update(raw)
        pieces.append(row["text"])
    if size != expected_size or hasher.hexdigest() != expected_sha:
        raise ResearchBlocked("v04_object_hash", "逐日明细内容摘要不一致。")
    raw = "".join(pieces)
    value = json.loads(raw)
    if not isinstance(value, dict) or canonical(value) != raw:
        raise ResearchBlocked("v04_object_content", "逐日明细不是规范对象。")
    full = _expand_shared_manifest(value, reference) if shared else value
    return full, {key: reference[key] for key in ("object_sha256", "object_bytes")}


def _legacy_prepared_summary(value):
    """Exact v1 derivation, only for validating previously saved summaries."""
    result = {key: deepcopy(item) for key,item in value.items() if key != "evaluation"}
    evaluation = value.get("evaluation", {})
    result["evaluation"] = {key: deepcopy(evaluation[key]) for key in ("status", "state", "strategy_version", "date") if key in evaluation}
    result["evaluation"]["row_counts"] = {key: len(item) for key,item in evaluation.items() if isinstance(item, list)}
    result["details_external"] = True
    return result


def _object_identity(value):
    encoder = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    hasher, size = hashlib.sha256(), 0
    for block in encoder.iterencode(value):
        raw = block.encode("utf-8")
        size += len(raw)
        if size > MAX_OBJECT_BYTES:
            raise ResearchBlocked("v04_object_size", "单日完整明细超过256MiB边界，未截断为摘要。")
        hasher.update(raw)
    return {"object_sha256": hasher.hexdigest(), "object_bytes": size}


def _scalars(value, keys):
    result = {}
    for key in keys:
        if key not in value:
            continue
        item = value[key]
        if (item is not None and type(item) not in (str, int, float, bool)
                or type(item) is float and not math.isfinite(item)
                or type(item) is str and len(item.encode("utf-8")) > MAX_SUMMARY_SCALAR_BYTES
                or type(item) is int and item.bit_length() > 128):
            raise ResearchBlocked("v04_object_summary", "逐日摘要标识不是有界标量；未截断原始内容。")
        result[key] = item
    return result


def _mapping(value, key):
    item = value.get(key)
    if item is None:
        return {}
    if not isinstance(item, dict):
        raise ResearchBlocked("v04_object_summary", "逐日明细的摘要来源不是对象。")
    return item


def _counts(value, keys):
    return {key: len(value[key]) for key in keys if isinstance(value.get(key), list)}


def prepared_summary(value):
    """Bounded v2 checkpoint metadata; the complete object remains authoritative.

    No market map, provenance array, access list, account payload or strategy
    state is retained here. The full canonical identity binds omitted values.
    """
    if not isinstance(value, dict):
        raise ResearchBlocked("v04_object_summary", "逐日明细须为完整对象。")
    return _prepared_summary(value, _object_identity(value))


def _prepared_summary(value, identity):
    """Derive bounded fields using an identity checked in the same operation."""
    result = {"summary_schema_version": SUMMARY_VERSION, "details_external": True,
              **identity, **_scalars(value, ("date", "status", "execution_date"))}
    evaluation = _mapping(value, "evaluation")
    result["evaluation"] = {**_scalars(evaluation, ("status", "strategy_version", "date")),
                            "row_counts": _counts(evaluation, EVALUATION_ROWS)}
    # State can itself contain a full market history. It is restored from the
    # verified object on resume, and is covered by object_sha256 above.
    if "state" in evaluation:
        result["evaluation"]["state_present"] = True
    if "draft" in value:
        draft = _mapping(value, "draft")
        result["draft"] = {**_scalars(draft, ("account_id", "account_revision", "strategy_family_id",
            "signal_date", "execute_date", "mode", "status", "reserved_cash", "remaining_frozen_cash")),
            "request": _scalars(_mapping(draft, "request"), ("strategy_version", "exit_version",
                "signal_date", "execute_date", "mode", "strategy_family_id")),
            "row_counts": _counts(draft, ("orders", "excluded", "cancel_buy_order_ids"))}
        result["draft"]["unknown_excluded_count"] = sum(
            isinstance(row, dict) and row.get("status") == "unknown" for row in draft.get("excluded", []))
    if "publication" in value:
        publication = _mapping(value, "publication")
        result["publication"] = {**_scalars(publication, ("plan_id", "plan_sha256", "status", "account_id",
            "signal_date", "execute_date", "account_revision")),
            "row_counts": _counts(publication, ("orders", "excluded"))}
    if "execution" in value:
        execution = _mapping(value, "execution")
        result["execution"] = {**_scalars(execution, ("status", "account_id", "execute_date", "event_id",
            "account_event_id", "opening_id", "id")), "row_counts": _counts(execution, ("fills", "outcomes"))}
    if "input_manifest" in value:
        manifest = _mapping(value, "input_manifest")
        result["input_manifest"] = {**_scalars(manifest, ("id", "dataset_id", "business_date", "decision_at",
            "input_sha256", "row_count", "source_resolution_complete", "evidence_kind", "evidence_type")),
            "source_count": len(manifest.get("sources", [])), "security_count": len(manifest.get("securities", []))}
    if "valuation" in value:
        result["valuation"] = _scalars(_mapping(value, "valuation"),
            ("date", "cash", "equity", "holdings_value", "receivables", "tax_payables", "status"))
    if "access_scope" in value:
        result["access_scope_count"] = len(value["access_scope"])
    if len(canonical(result).encode("utf-8")) > MAX_SUMMARY_BYTES:
        raise ResearchBlocked("v04_object_summary_size", "逐日摘要超过64KiB固定边界，未截断或发布。")
    return result


def validate_summary(full, summary, *, embedded=False):
    """Pure strict validation of v1/v2 metadata against one already-read object."""
    if not isinstance(full, dict) or not isinstance(summary, dict):
        raise ResearchBlocked("v04_object_summary", "逐日完整明细或摘要不是对象。")
    actual = _summary_payload(summary, embedded=embedded)
    version = actual.get("summary_schema_version")
    if version == SUMMARY_VERSION:
        expected = prepared_summary(full)
    elif "summary_schema_version" not in actual:
        expected = _legacy_prepared_summary(full)
    _check_summary(actual, expected)


def _summary_payload(summary, *, embedded=False):
    actual = {key: value for key,value in summary.items() if key != "record_ref"} if embedded else summary
    if "summary_schema_version" in actual and actual["summary_schema_version"] != SUMMARY_VERSION:
        raise ResearchBlocked("v04_object_summary_version", "不支持的逐日摘要版本，未猜测兼容内容。")
    return actual


def _check_summary(actual, expected):
    if canonical(actual) != canonical(expected):
        raise ResearchBlocked("v04_object_summary", "逐日明细与保存的摘要、状态或行数不一致。")


class DailyRecords(Sequence):
    def __init__(self, store):
        self.store, self.entries = store, []

    def append(self, record, reference=None):
        reference = reference or write_object(self.store, record)
        summary = prepared_summary(record)
        identity_keys = ("object_sha256", "object_bytes")
        if canonical({key:summary[key] for key in identity_keys}) != canonical({key:reference.get(key) for key in identity_keys}):
            raise ResearchBlocked("v04_object_summary", "逐日记录与完整明细引用不是同一对象。")
        self.entries.append({"date": record["date"], "record_ref": reference, "summary": summary})
        return reference

    def restore(self, summary, reference):
        """Read, validate and append before exposing the mutable full record.

        No caller-supplied full object or reusable verification token can enter
        this path. Generic append still revalidates arbitrary mutable objects.
        """
        if reference is None:
            record = resolve_summary(self.store.root, summary, reference)
            self.append(record)
            return record
        if not isinstance(summary, dict):
            raise ResearchBlocked("v04_object_summary", "逐日明细缺少有效摘要。")
        reference = deepcopy(reference)
        full, identity = _read_verified_object(self.store.root, reference)
        actual = _summary_payload(summary)
        if actual.get("summary_schema_version") == SUMMARY_VERSION:
            checked = _prepared_summary(full, identity)
            _check_summary(actual, checked)
        else:
            _check_summary(actual, _legacy_prepared_summary(full))
            checked = _prepared_summary(full, identity)
        self.entries.append({"date": full["date"], "record_ref": reference, "summary": checked})
        return full

    def __len__(self):
        return len(self.entries)

    def __iter__(self):
        for entry in self.entries:
            yield read_object(self.store.root, entry["record_ref"])

    def __getitem__(self, key):
        if isinstance(key, slice):
            return [read_object(self.store.root, item["record_ref"]) for item in self.entries[key]]
        return read_object(self.store.root, self.entries[key]["record_ref"])

    def summaries(self):
        return [{**entry["summary"], "record_ref": entry["record_ref"]} for entry in self.entries]


def iter_daily_records(store, result):
    for record in result.get("daily", []):
        yield resolve_summary(store.root, record, record.get("record_ref"),
                              external=result.get("daily_details_external", False), embedded=True)


def resolve_summary(root, summary, reference, *, external=False, embedded=False):
    """Missing external data must never become a successful empty decision."""
    if not isinstance(summary, dict):
        raise ResearchBlocked("v04_object_summary", "逐日明细缺少有效摘要。")
    if reference is None:
        if external or summary.get("details_external") or "summary_schema_version" in summary:
            raise ResearchBlocked("v04_object_reference", "逐日记录声明外置明细，但缺少明细引用。")
        return summary
    full = read_object(root, reference)
    validate_summary(full, summary, embedded=embedded)
    return full
