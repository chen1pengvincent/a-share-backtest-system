"""Trusted bounded market transport; deliberately independent of the application.

Each compressed frame contains either a complete small canonical JSON value or
one structural operation.  Mutable containers are never referenced or shared.
The logical digest is exactly the original canonical JSON byte stream.
"""
from __future__ import annotations

import hashlib
import json
import math
import struct
import zlib

PROTOCOL = "lqw-python-framed-json-v2"
MAGIC = b"LQWJZ2\r\n"
# A 1 MB source can expand sixfold under JSON escaping.
HEADER_LIMIT = 8 * 1024 * 1024
FRAME_LIMIT = 1024 * 1024
WIRE_LIMIT = 256 * 1024 * 1024
FRAME_OVERHEAD_LIMIT = 64 * 1024 * 1024
DEPTH_LIMIT = 48
STRING_CHUNK = 65536
POOL_ITEMS = 262144
POOL_BYTES = 32 * 1024 * 1024
FRAME_HEADER = struct.Struct(">cII")


class WireError(ValueError):
    pass


class _TooLarge(Exception):
    pass


def canonical(value, *, default=None):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(",", ":"), default=default).encode("utf-8")


def _integer(value):
    if type(value) is not int or value < 0:
        raise WireError("invalid count")
    return value


def _limits(limits):
    if (type(limits) is not dict or set(limits) != {"logical_bytes", "json_items", "wire_bytes", "frame_bytes", "depth"}
            or any(type(v) is not int or v <= 0 for v in limits.values())
            or limits["frame_bytes"] > FRAME_LIMIT or limits["wire_bytes"] > WIRE_LIMIT
            or limits["depth"] > DEPTH_LIMIT
            or limits["logical_bytes"] > 3 * 1024**3 or limits["json_items"] > 64_000_000):
        raise WireError("invalid limits")
    return limits


def _cached(value, callback):
    entry = callback(value) if callback is not None else None
    if entry is None:
        return None
    if type(entry) is not tuple or len(entry) != 2:
        raise WireError("invalid internal cache")
    chunks, metrics = entry
    if (type(chunks) is not tuple or not chunks or any(type(chunk) is not bytes for chunk in chunks)
            or type(metrics) is not tuple or len(metrics) != 4
            or any(type(item) is not int or item < 0 for item in metrics)
            or metrics[0] < 1 or metrics[2] != sum(map(len, chunks)) or metrics[3] > 1024):
        raise WireError("invalid internal cache")
    return chunks, metrics


def _measure(value, *, depth, byte_limit, item_limit, max_depth, dict_types=(dict,), list_types=(list,), check=lambda: None, cached=None):
    """Exact canonical size, without allocating a full JSON string."""
    frames = [(iter((value,)), depth, None)]
    active = set()
    size = count = 0
    has_cached = False
    def add(n):
        nonlocal size
        size += n
        if size > byte_limit:
            raise _TooLarge
    def string_size(text):
        add(2)
        for offset in range(0, len(text), STRING_CHUNK):
            check()
            add(len(json.encoder.encode_basestring(text[offset:offset + STRING_CHUNK]).encode("utf-8")) - 2)
    while frames:
        iterator, current_depth, identity = frames[-1]
        try:
            item = next(iterator)
        except StopIteration:
            frames.pop()
            if identity is not None:
                active.remove(identity)
            continue
        count += 1
        if count > item_limit or current_depth > max_depth:
            raise WireError("node or depth limit")
        if count % 4096 == 0:
            check()
        kind = type(item)
        entry = _cached(item, cached) if kind in dict_types else None
        if entry is not None:
            has_cached = True
            _, (items, child_depth, byte_size, _) = entry
            count += items - 1
            if count > item_limit or current_depth + child_depth > max_depth:
                raise WireError("cached node or depth limit")
            add(byte_size)
            continue
        if kind in dict_types:
            if id(item) in active:
                raise WireError("cycle")
            add(2 + max(0, len(item) - 1))
            for key in item:
                if type(key) is not str:
                    raise WireError("non-string key")
                string_size(key)
                add(1)
            active.add(id(item))
            frames.append((iter(item.values()), current_depth + 1, id(item)))
        elif kind in list_types:
            if id(item) in active:
                raise WireError("cycle")
            add(2 + max(0, len(item) - 1))
            active.add(id(item))
            frames.append((iter(item), current_depth + 1, id(item)))
        elif kind is str:
            string_size(item)
        elif kind is bool:
            add(4 if item else 5)
        elif kind is int:
            if item.bit_length() > 1024:
                raise WireError("integer limit")
            add(len(str(item)))
        elif kind is float:
            if not math.isfinite(item):
                raise WireError("nonfinite")
            add(len(repr(item)))
        elif item is None:
            add(4)
        else:
            raise WireError("non-JSON value")
    return size, count, has_cached


def prepare(value, limits, *, dict_types=(dict,), list_types=(list,), check=lambda: None, cached=None):
    """Return bounded compressed parts and logical/wire statistics."""
    limits = _limits(limits)
    parts = []
    logical_hash, wire_hash = hashlib.sha256(), hashlib.sha256()
    logical_bytes = nodes = wire_bytes = expanded_bytes = frames = 0
    active = set()
    def default(item):
        if type(item) in dict_types:
            return dict(item.items())
        if type(item) in list_types:
            return list(item)
        raise WireError("unsupported container")
    def logical(raw):
        nonlocal logical_bytes
        logical_bytes += len(raw)
        if logical_bytes > limits["logical_bytes"]:
            raise WireError("logical byte limit")
        logical_hash.update(raw)
    def node(count=1):
        nonlocal nodes
        nodes += count
        if nodes > limits["json_items"]:
            raise WireError("node limit")
    def frame(tag, raw=b""):
        nonlocal wire_bytes, expanded_bytes, frames
        check()
        if len(raw) > limits["frame_bytes"]:
            raise WireError("frame limit")
        expanded_bytes += len(raw)
        if expanded_bytes > limits["logical_bytes"] + FRAME_OVERHEAD_LIMIT:
            raise WireError("total decompression limit")
        compressed = zlib.compress(raw, 1)
        part = FRAME_HEADER.pack(tag, len(raw), len(compressed)) + compressed
        wire_bytes += len(part)
        frames += 1
        if wire_bytes > limits["wire_bytes"] or frames > limits["json_items"] * 5 + 16:
            raise WireError("wire limit")
        wire_hash.update(part)
        parts.append(part)
    def string(text, *, key=False):
        # Canonical quoting of disjoint Unicode chunks is compositional.
        if len(text) <= STRING_CHUNK:
            raw = canonical(text)
            if len(raw) <= limits["frame_bytes"]:
                frame(b"K" if key else b"J", raw)
                logical(raw)
                if not key:
                    node()
                return
        frame(b"k" if key else b"s")
        logical(b'"')
        # The profile frame size is >= 6 * STRING_CHUNK + quotes.
        step = min(STRING_CHUNK, max(1, (limits["frame_bytes"] - 2) // 6))
        for offset in range(0, len(text), step):
            raw = canonical(text[offset:offset + step])
            frame(b"P", raw)
            logical(raw[1:-1])
        frame(b"e")
        logical(b'"')
        if not key:
            node()
    def small(item, depth):
        try:
            size, count, has_cached = _measure(item, depth=depth, byte_limit=limits["frame_bytes"],
                item_limit=limits["json_items"] - nodes, max_depth=limits["depth"],
                dict_types=dict_types, list_types=list_types, check=check, cached=cached)
        except _TooLarge:
            return None
        if not has_cached:
            raw = canonical(item, default=default)
        else:
            buffer = bytearray()
            def encode(child):
                kind = type(child)
                entry = _cached(child, cached) if kind in dict_types else None
                if entry is not None:
                    for chunk in entry[0]:
                        buffer.extend(chunk)
                elif kind in dict_types:
                    buffer.extend(b"{")
                    for index, key in enumerate(sorted(child)):
                        if index:
                            buffer.extend(b",")
                        buffer.extend(canonical(key)); buffer.extend(b":")
                        encode(child[key])
                    buffer.extend(b"}")
                elif kind in list_types:
                    buffer.extend(b"[")
                    for index, value in enumerate(child):
                        if index:
                            buffer.extend(b",")
                        encode(value)
                    buffer.extend(b"]")
                else:
                    buffer.extend(canonical(child))
                if len(buffer) > limits["frame_bytes"]:
                    raise WireError("cached frame limit")
            encode(item)
            raw = bytes(buffer)
        if len(raw) != size:
            raise WireError("size mismatch")
        return raw, count
    def emit(item, depth):
        check()
        if depth > limits["depth"] or id(item) in active:
            raise WireError("depth or cycle")
        encoded = small(item, depth)
        if encoded is not None:
            raw, count = encoded
            frame(b"J", raw)
            logical(raw)
            node(count)
            return
        kind = type(item)
        if kind is str:
            string(item)
            return
        if kind not in dict_types + list_types:
            raise WireError("oversized scalar")
        active.add(id(item))
        node()
        is_dict = kind in dict_types
        frame(b"D" if is_dict else b"L", str(len(item)).encode("ascii"))
        logical(b"{" if is_dict else b"[")
        # Group adjacent complete values up to the raw frame bound.  This
        # preserves useful cross-row compression without sharing child objects.
        batch, batch_bytes, batch_nodes, written = [], 2, 0, 0
        def flush():
            nonlocal batch, batch_bytes, batch_nodes, written
            if not batch:
                return
            raw = (b"{" if is_dict else b"[") + b",".join(batch) + (b"}" if is_dict else b"]")
            frame(b"O" if is_dict else b"A", raw)
            if written:
                logical(b",")
            logical(raw[1:-1]); node(batch_nodes)
            written += len(batch)
            batch, batch_bytes, batch_nodes = [], 2, 0
        if is_dict:
            if any(type(key) is not str for key in item):
                raise WireError("non-string key")
        children = ((key, item[key]) for key in sorted(item)) if is_dict else ((None, child) for child in item)
        for key, child in children:
            encoded = small(child, depth + 1)
            key_raw = canonical(key) if is_dict and len(key) <= STRING_CHUNK else None
            if encoded is not None and (not is_dict or key_raw is not None):
                raw, count = encoded
                if is_dict:
                    raw = key_raw + b":" + raw
                if len(raw) + 2 <= limits["frame_bytes"]:
                    if batch_bytes + len(raw) + bool(batch) > limits["frame_bytes"]:
                        flush()
                    batch.append(raw); batch_bytes += len(raw) + (len(batch) > 1); batch_nodes += count
                    continue
            flush()
            if written:
                logical(b",")
            if is_dict:
                string(key, key=True); logical(b":")
            emit(child, depth + 1)
            written += 1
        flush()
        frame(b"E")
        logical(b"}" if is_dict else b"]")
        active.remove(id(item))
    try:
        emit(value, 0)
    except (UnicodeError, TypeError, RecursionError, OverflowError) as exc:
        raise WireError("invalid JSON") from exc
    check()
    return tuple(parts), {"input_sha256": logical_hash.hexdigest(), "input_bytes": logical_bytes,
        "json_items": nodes, "wire_sha256": wire_hash.hexdigest(), "wire_bytes": wire_bytes,
        "wire_frames": frames, "wire_expanded_bytes": expanded_bytes}


class _Pool:
    def __init__(self):
        self.values = {}
        self.bytes = 0
    def string(self, value):
        # A bounded invocation-local cache; never process-global sys.intern.
        if len(value) > 4096:
            return value
        old = self.values.get(value)
        if old is not None:
            return old
        size = len(value.encode("utf-8"))
        if len(self.values) < POOL_ITEMS and self.bytes + size <= POOL_BYTES:
            self.values[value] = value
            self.bytes += size
        return value
    def object(self, pairs):
        result = {}
        for key, value in pairs:
            key = self.string(key)
            if key in result:
                raise WireError("duplicate key")
            result[key] = self.string(value) if type(value) is str else value
        return result
    def checked(self, value, depth, item_limit, max_depth, check):
        # Raw bytes have already been checked against canonical(value).  Do not
        # encode every string a second time just to recount those same bytes.
        # Pool list strings and enforce expanded node/depth/int bounds in one
        # traversal; dict strings were pooled by object_pairs_hook.
        stack = [(iter((value,)), depth)]
        count = 0
        while stack:
            iterator, current_depth = stack[-1]
            try:
                item = next(iterator)
            except StopIteration:
                stack.pop(); continue
            count += 1
            if count > item_limit or current_depth > max_depth:
                raise WireError("node or depth limit")
            if count % 4096 == 0:
                check()
            kind = type(item)
            if kind is dict:
                stack.append((iter(item.values()), current_depth + 1))
            elif kind is list:
                for index, child in enumerate(item):
                    if type(child) is str:
                        item[index] = self.string(child)
                stack.append((iter(item), current_depth + 1))
            elif kind is int and item.bit_length() > 1024:
                raise WireError("integer limit")
        return (self.string(value) if type(value) is str else value), count


def read_exact(stream, size):
    _integer(size)
    result = bytearray()
    while len(result) < size:
        part = stream.read(size - len(result))
        if not part:
            raise WireError("truncated stream")
        result.extend(part)
    return bytes(result)


def decode(stream, limits, expected, *, check=lambda: None):
    """Read exactly one complete frame stream and reject any trailing data."""
    limits = _limits(limits)
    if (type(expected) is not dict or set(expected) != {"input_sha256", "input_bytes", "json_items", "wire_sha256", "wire_bytes", "wire_frames", "wire_expanded_bytes"}
            or any(type(expected.get(k)) is not int or expected[k] < 0 for k in ("input_bytes", "json_items", "wire_bytes", "wire_frames", "wire_expanded_bytes"))
            or expected["input_bytes"] > limits["logical_bytes"] or expected["json_items"] > limits["json_items"]
            or expected["wire_bytes"] > limits["wire_bytes"]
            or expected["wire_expanded_bytes"] > limits["logical_bytes"] + FRAME_OVERHEAD_LIMIT
            or expected["wire_frames"] > limits["json_items"] * 5 + 16
            or any(type(expected.get(k)) is not str or len(expected[k]) != 64 or any(c not in "0123456789abcdef" for c in expected[k]) for k in ("input_sha256", "wire_sha256"))):
        raise WireError("invalid expected statistics")
    pool = _Pool()
    logical_hash, wire_hash = hashlib.sha256(), hashlib.sha256()
    size = nodes = consumed = expanded_bytes = 0
    stack = []
    root = []
    string_parts = None
    string_is_key = False
    def logical(raw):
        nonlocal size
        size += len(raw)
        if size > limits["logical_bytes"] or size > expected["input_bytes"]:
            raise WireError("logical byte limit")
        logical_hash.update(raw)
    def node(count=1):
        nonlocal nodes
        nodes += count
        if nodes > limits["json_items"] or nodes > expected["json_items"]:
            raise WireError("node limit")
    def before_value():
        if not stack:
            if root:
                raise WireError("multiple roots")
        else:
            parent = stack[-1]
            if parent["count"] >= parent["expected"] or (parent["dict"] and parent["key"] is None):
                raise WireError("unexpected value")
            if not parent["dict"] and parent["count"]:
                logical(b",")
    def attach(value):
        if not stack:
            root.append(value)
        else:
            parent = stack[-1]
            if parent["dict"]:
                parent["value"][parent["key"]] = value
                parent["key"] = None
            else:
                parent["value"].append(value)
            parent["count"] += 1
    def key(value):
        if not stack or not stack[-1]["dict"] or type(value) is not str:
            raise WireError("unexpected key")
        parent = stack[-1]
        if (parent["key"] is not None or parent["count"] >= parent["expected"]
                or (parent["last"] is not None and value <= parent["last"])):
            raise WireError("duplicate or unordered key")
        parent["key"] = parent["last"] = pool.string(value)
    def parse(raw):
        value = json.loads(raw, object_pairs_hook=pool.object,
            parse_constant=lambda _: (_ for _ in ()).throw(WireError("nonfinite")))
        if canonical(value) != raw:
            raise WireError("noncanonical JSON")
        return value
    try:
        for _ in range(expected["wire_frames"]):
            check()
            head = read_exact(stream, FRAME_HEADER.size)
            tag, raw_size, compressed_size = FRAME_HEADER.unpack(head)
            if raw_size > limits["frame_bytes"] or compressed_size > limits["frame_bytes"] + 1024:
                raise WireError("frame limit")
            expanded_bytes += raw_size
            if expanded_bytes > expected["wire_expanded_bytes"]:
                raise WireError("total decompression limit")
            consumed += len(head) + compressed_size
            if consumed > expected["wire_bytes"]:
                raise WireError("wire limit")
            compressed = read_exact(stream, compressed_size)
            wire_hash.update(head); wire_hash.update(compressed)
            decompressor = zlib.decompressobj()
            raw = decompressor.decompress(compressed, raw_size + 1)
            if (len(raw) != raw_size or not decompressor.eof or decompressor.unused_data
                    or decompressor.unconsumed_tail):
                raise WireError("invalid compressed frame")
            if string_parts is not None:
                if tag == b"P":
                    piece = parse(raw)
                    if type(piece) is not str:
                        raise WireError("invalid string fragment")
                    logical(raw[1:-1]); string_parts.append(piece)
                    continue
                if tag != b"e" or raw:
                    raise WireError("unclosed string")
                value = "".join(string_parts); string_parts = None
                logical(b'"')
                if string_is_key:
                    key(value); logical(b":")
                else:
                    node(); attach(pool.string(value))
                continue
            if tag in (b"K", b"k"):
                if not stack or not stack[-1]["dict"]:
                    raise WireError("unexpected key")
                if stack[-1]["count"]:
                    logical(b",")
                if tag == b"K":
                    value = parse(raw); key(value); logical(raw); logical(b":")
                else:
                    if raw:
                        raise WireError("invalid string start")
                    string_parts, string_is_key = [], True
                    logical(b'"')
                continue
            if tag == b"E":
                if raw or not stack:
                    raise WireError("unexpected end")
                item = stack.pop()
                if item["count"] != item["expected"] or item["key"] is not None:
                    raise WireError("container count mismatch")
                logical(b"}" if item["dict"] else b"]")
                continue
            if tag in (b"A", b"O"):
                if not stack or stack[-1]["dict"] != (tag == b"O") or stack[-1]["key"] is not None:
                    raise WireError("unexpected batch")
                value = parse(raw)
                if type(value) is not (dict if tag == b"O" else list) or not value:
                    raise WireError("invalid batch")
                parent = stack[-1]
                if parent["count"] + len(value) > parent["expected"]:
                    raise WireError("batch count mismatch")
                value, count = pool.checked(value, len(stack) - 1, limits["json_items"] - nodes + 1,
                                             limits["depth"], check)
                if tag == b"O":
                    first, last = next(iter(value)), next(reversed(value))
                    if parent["last"] is not None and first <= parent["last"]:
                        raise WireError("duplicate or unordered batch key")
                    parent["last"] = last
                    parent["value"].update(value)
                else:
                    parent["value"].extend(value)
                if parent["count"]:
                    logical(b",")
                logical(raw[1:-1]); node(count - 1)
                parent["count"] += len(value)
                continue
            if len(stack) > limits["depth"]:
                raise WireError("depth limit")
            before_value()
            if tag == b"J":
                value = parse(raw)
                value, count = pool.checked(value, len(stack), limits["json_items"] - nodes, limits["depth"], check)
                node(count); logical(raw); attach(value)
            elif tag in (b"D", b"L"):
                if not raw or len(raw) > 10 or not raw.isdigit() or (len(raw) > 1 and raw[0] == 48):
                    raise WireError("invalid container count")
                count = int(raw)
                if count > limits["json_items"] - nodes:
                    raise WireError("node limit")
                node(); value = {} if tag == b"D" else []
                attach(value); logical(b"{" if tag == b"D" else b"[")
                stack.append({"value": value, "dict": tag == b"D", "expected": count,
                              "count": 0, "key": None, "last": None})
            elif tag == b"s":
                if raw:
                    raise WireError("invalid string start")
                string_parts, string_is_key = [], False
                logical(b'"')
            else:
                raise WireError("unknown frame")
        if (stack or string_parts is not None or len(root) != 1 or consumed != expected["wire_bytes"]
                or expanded_bytes != expected["wire_expanded_bytes"]
                or size != expected["input_bytes"] or nodes != expected["json_items"]
                or logical_hash.hexdigest() != expected["input_sha256"]
                or wire_hash.hexdigest() != expected["wire_sha256"] or stream.read(1)):
            raise WireError("incomplete or mismatched stream")
    except WireError:
        raise
    except (ValueError, UnicodeError, TypeError, RecursionError, OverflowError, zlib.error, _TooLarge) as exc:
        raise WireError("invalid wire") from exc
    check()
    return root[0]
