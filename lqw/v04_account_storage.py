"""Lossless, account-bound sharing of complete corporate-right values.

Only the three account snapshot paths below use references. Components and
their parent are written in the caller's transaction; business hashes always
describe the complete expanded document.
"""
from __future__ import annotations

import base64
import binascii
from copy import deepcopy
import gzip
import hashlib
import json
import re
import zlib

FORMAT = "lqw-v04-account-rights-v1"
COMPONENT_FORMAT = "lqw-v04-account-right-gzip-v1"
REF_FORMAT = "lqw-v04-account-right-ref-v1"
COMPONENT_KIND = "v04_account_right_component"
MAX_ACCOUNT_BYTES = 256 * 1024**2
PATHS = {"v04_account_event": ("state",),
         "v04_execution_operation": ("result", "account"),
         "v04_backtest_step": ("execution", "account")}
_MARKERS = {"_account_storage", "_account_right_component", "_account_right_ref"}
_COMPONENT_KEYS = {"_account_right_component", "account_id", "event_key", "encoding",
                   "expanded_bytes", "expanded_sha256", "data"}
_REF_KEYS = {"_account_right_ref", "id", "expanded_bytes", "expanded_sha256"}


class AccountStorageError(ValueError):
    pass


def _fail():
    raise AccountStorageError("账户权利存储内容、归属或完整性校验失败。")


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _loads(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                _fail()
            result[key] = value
        return result
    return json.loads(raw, object_pairs_hook=pairs, parse_constant=lambda _: _fail())


def _no_protocol_root(value):
    # A complete right cannot itself masquerade as a storage reference. Its
    # nested business fields are opaque and are never recursively interpreted.
    if isinstance(value, dict) and _MARKERS.intersection(value):
        _fail()


def _binding(value):
    return (type(value.get("expanded_bytes")) is int
            and 0 < value["expanded_bytes"] <= MAX_ACCOUNT_BYTES
            and isinstance(value.get("expanded_sha256"), str)
            and re.fullmatch(r"[0-9a-f]{64}", value["expanded_sha256"]) is not None)


def _identity(account, key, sha):
    return "v04-account-right-" + hashlib.sha256(_canonical(
        {"account_id": account, "event_key": key, "value_sha256": sha})).hexdigest()


def _account(kind, payload):
    account = payload
    for key in PATHS.get(kind, ()):
        account = account.get(key) if isinstance(account, dict) else None
    return account if isinstance(account, dict) and kind in PATHS else None


def _owner(payload, account):
    owner = account.get("account_id")
    if (not isinstance(owner, str) or not owner
            or ("account_id" in payload and payload["account_id"] != owner)):
        _fail()
    return owner


def _component(value, identity):
    if (not isinstance(value, dict) or set(value) != _COMPONENT_KEYS
            or value["_account_right_component"] != COMPONENT_FORMAT
            or value["encoding"] != "gzip+base64" or not _binding(value)
            or any(not isinstance(value[key], str) or not value[key] for key in ("account_id", "event_key"))
            or identity != _identity(value["account_id"], value["event_key"], value["expanded_sha256"])
            or not isinstance(value["data"], str)
            or len(value["data"]) > ((MAX_ACCOUNT_BYTES + 2) // 3) * 4):
        _fail()
    compressed = base64.b64decode(value["data"], validate=True)
    if base64.b64encode(compressed).decode("ascii") != value["data"]:
        _fail()
    decoder = zlib.decompressobj(wbits=31)
    raw = decoder.decompress(compressed, value["expanded_bytes"] + 1)
    if (len(raw) != value["expanded_bytes"] or not decoder.eof
            or decoder.unconsumed_tail or decoder.unused_data
            or hashlib.sha256(raw).hexdigest() != value["expanded_sha256"]):
        _fail()
    result = _loads(raw.decode("utf-8"))
    if not isinstance(result, dict) or _canonical(result) != raw:
        _fail()
    _no_protocol_root(result)
    return result


def decode_account(db, kind, payload, identity=None):
    """Validate physical records; each reference expands into a fresh value."""
    try:
        if not isinstance(payload, dict):
            _fail()
        if kind == COMPONENT_KIND:
            value = _component(payload, identity)
            return {"account_id": payload["account_id"], "event_key": payload["event_key"], "value": value}
        if kind not in PATHS:
            return payload
        if "_account_storage" not in payload:
            account = _account(kind, payload)
            if account is not None and isinstance(account.get("corporate_rights"), dict):
                for value in account["corporate_rights"].values():
                    _no_protocol_root(value)
            return payload
        if kind not in PATHS:
            _fail()
        marker = payload["_account_storage"]
        if (not isinstance(marker, dict) or set(marker) != {"format", "expanded_bytes", "expanded_sha256"}
                or marker["format"] != FORMAT or not _binding(marker)):
            _fail()
        result = deepcopy(payload)
        del result["_account_storage"]
        account = _account(kind, result)
        if account is None or not isinstance(account.get("corporate_rights"), dict) or not account["corporate_rights"]:
            _fail()
        owner = _owner(result, account)
        # The full parent, including all other fields and JSON framing, must
        # fit before any component lookup or decompression.
        refs = account["corporate_rights"]
        expanded_size = len(_canonical(result))
        for key, ref in refs.items():
            if (not isinstance(key, str) or not key or not isinstance(ref, dict)
                    or set(ref) != _REF_KEYS or ref["_account_right_ref"] != REF_FORMAT or not _binding(ref)
                    or ref["id"] != _identity(owner, key, ref["expanded_sha256"])):
                _fail()
            expanded_size += ref["expanded_bytes"] - len(_canonical(ref))
        if expanded_size != marker["expanded_bytes"] or expanded_size > MAX_ACCOUNT_BYTES:
            _fail()
        for key, ref in list(refs.items()):
            row = db.execute("SELECT kind,payload,payload_sha256 FROM documents WHERE id=?", (ref["id"],)).fetchone()
            if (row is None or row[0] != COMPONENT_KIND or not isinstance(row[1], str)
                    or len(row[1].encode()) > MAX_ACCOUNT_BYTES
                    or hashlib.sha256(row[1].encode()).hexdigest() != row[2]):
                _fail()
            component = _loads(row[1])
            if (component.get("account_id") != owner or component.get("event_key") != key
                    or any(component.get(field) != ref[field] for field in ("expanded_bytes", "expanded_sha256"))):
                _fail()
            refs[key] = _component(component, ref["id"])
        raw = _canonical(result)
        if len(raw) != marker["expanded_bytes"] or hashlib.sha256(raw).hexdigest() != marker["expanded_sha256"]:
            _fail()
        return result
    except (ValueError, TypeError, KeyError, AttributeError, UnicodeError, RecursionError, binascii.Error, zlib.error):
        _fail()


def load_account(db, kind, raw, identity=None):
    try:
        if not isinstance(raw, str) or len(raw.encode()) > MAX_ACCOUNT_BYTES:
            _fail()
        return decode_account(db, kind, _loads(raw), identity)
    except (ValueError, TypeError, UnicodeError, RecursionError):
        _fail()


def encode_account(db, kind, payload, created_at):
    """Insert complete components using the caller's existing transaction."""
    try:
        if kind in PATHS and "_account_storage" in payload:
            _fail()
        if kind == COMPONENT_KIND:
            _fail()  # Only this writer may construct physical components.
        account = _account(kind, payload)
        if account is None or not account.get("corporate_rights"):
            return payload
        rights = account["corporate_rights"]
        if not isinstance(rights, dict):
            _fail()
        owner = _owner(payload, account)
        raw = _canonical(payload)
        if len(raw) > MAX_ACCOUNT_BYTES:
            _fail()
        result, components = deepcopy(payload), []
        target = _account(kind, result)["corporate_rights"]
        for key, value in rights.items():
            if not isinstance(key, str) or not key or not isinstance(value, dict):
                _fail()
            _no_protocol_root(value)
            value_raw = _canonical(value)
            sha = hashlib.sha256(value_raw).hexdigest()
            identity = _identity(owner, key, sha)
            component = {"_account_right_component": COMPONENT_FORMAT, "account_id": owner, "event_key": key,
                         "encoding": "gzip+base64", "expanded_bytes": len(value_raw), "expanded_sha256": sha,
                         "data": base64.b64encode(gzip.compress(value_raw, mtime=0)).decode("ascii")}
            component_raw = _canonical(component)
            if len(component_raw) > MAX_ACCOUNT_BYTES:
                return payload  # Preserve the existing limit without partial inserts.
            components.append((identity, component_raw.decode(), value))
            target[key] = {"_account_right_ref": REF_FORMAT, "id": identity,
                           "expanded_bytes": len(value_raw), "expanded_sha256": sha}
        result["_account_storage"] = {"format": FORMAT, "expanded_bytes": len(raw),
                                      "expanded_sha256": hashlib.sha256(raw).hexdigest()}
        if len(_canonical(result)) > MAX_ACCOUNT_BYTES:
            return payload
        for identity, component_raw, value in components:
            old = db.execute("SELECT kind,payload,payload_sha256 FROM documents WHERE id=?", (identity,)).fetchone()
            if old:
                if (old[0] != COMPONENT_KIND or hashlib.sha256(old[1].encode()).hexdigest() != old[2]
                        or load_account(db, old[0], old[1], identity)["value"] != value):
                    _fail()
            else:
                db.execute("INSERT INTO documents VALUES(?,?,?,?,?)", (identity, COMPONENT_KIND, created_at,
                           component_raw, hashlib.sha256(component_raw.encode()).hexdigest()))
        return result
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError):
        _fail()
