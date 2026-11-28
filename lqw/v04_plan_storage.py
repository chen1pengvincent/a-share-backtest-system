"""Bounded, lossless storage for large plans inside their original transaction.

Only physical bytes change. Plan identities and commit proofs always use the
complete decoded business document, never this storage envelope.
"""
from __future__ import annotations

import base64
import binascii
import gzip
import hashlib
import json
import re
import zlib

FORMAT = "lqw-v04-plan-gzip-v1"
MIN_COMPRESS_BYTES = 256 * 1024
MAX_PLAN_BYTES = 256 * 1024**2
_KEYS = {"_plan_storage", "account_id", "execute_date", "encoding",
         "expanded_bytes", "expanded_sha256", "data"}


class PlanStorageError(ValueError):
    pass


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _loads(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate_plan_field")
            result[key] = value
        return result
    def constant(_):
        raise ValueError("nonfinite_plan_number")
    return json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)


def load_plan(raw: str) -> dict:
    """Read physical plan JSON without accepting duplicate envelope keys."""
    try:
        if len(raw.encode("utf-8")) > MAX_PLAN_BYTES:
            raise ValueError("plan_record_size")
        return decode_plan(_loads(raw))
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise PlanStorageError("计划存储记录格式或正文无效。") from None


def reject_misplaced_envelope(kind, value):
    if kind != "v04_plan" and isinstance(value, dict) and "_plan_storage" in value:
        raise PlanStorageError("计划压缩封装不能用于其他版本类型。")


def encode_plan(payload: dict) -> dict:
    """Return an inline plan or a smaller deterministic storage envelope."""
    if not isinstance(payload, dict) or "_plan_storage" in payload:
        raise PlanStorageError("计划正文不能包含存储封装。")
    raw = _canonical(payload)
    if len(raw) > MAX_PLAN_BYTES:
        raise PlanStorageError("计划正文超过安全读取上限。")
    if len(raw) < MIN_COMPRESS_BYTES:
        return payload
    if any(not isinstance(payload.get(key), str) for key in ("account_id", "execute_date")):
        raise PlanStorageError("计划缺少账户或执行日期。")
    packed = {"_plan_storage": FORMAT, "account_id": payload["account_id"],
              "execute_date": payload["execute_date"], "encoding": "gzip+base64",
              "expanded_bytes": len(raw), "expanded_sha256": hashlib.sha256(raw).hexdigest(),
              "data": base64.b64encode(gzip.compress(raw, mtime=0)).decode("ascii")}
    return packed if len(_canonical(packed)) < len(raw) else payload


def decode_plan(payload: dict) -> dict:
    """Validate one envelope and expand at most MAX_PLAN_BYTES; accept legacy inline."""
    if not isinstance(payload, dict):
        raise PlanStorageError("计划内容必须是对象。")
    if "_plan_storage" not in payload:
        return payload
    size, sha, data = (payload.get(key) for key in ("expanded_bytes", "expanded_sha256", "data"))
    if (set(payload) != _KEYS or payload["_plan_storage"] != FORMAT
            or payload["encoding"] != "gzip+base64"
            or type(size) is not int or not 0 < size <= MAX_PLAN_BYTES
            or not isinstance(sha, str) or re.fullmatch(r"[0-9a-f]{64}", sha) is None
            or not isinstance(data, str) or len(data) > ((MAX_PLAN_BYTES + 2) // 3) * 4
            or any(not isinstance(payload[key], str) for key in ("account_id", "execute_date"))):
        raise PlanStorageError("计划存储封装格式或大小无效。")
    try:
        compressed = base64.b64decode(data, validate=True)
        if base64.b64encode(compressed).decode("ascii") != data:
            raise ValueError("noncanonical_base64")
        decoder = zlib.decompressobj(wbits=31)
        raw = decoder.decompress(compressed, size + 1)
        if (len(raw) != size or not decoder.eof or decoder.unconsumed_tail or decoder.unused_data
                or hashlib.sha256(raw).hexdigest() != sha):
            raise ValueError("plan_body_integrity")
        value = _loads(raw.decode("utf-8"))
        if (not isinstance(value, dict) or "_plan_storage" in value or _canonical(value) != raw
                or any(value.get(key) != payload[key] for key in ("account_id", "execute_date"))):
            raise ValueError("plan_body_or_index")
        return value
    except (ValueError, TypeError, UnicodeError, binascii.Error, zlib.error, RecursionError):
        raise PlanStorageError("计划压缩正文损坏、超限或与索引不一致。") from None
