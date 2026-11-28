import hashlib
import io
import json
import sys
import zlib

import pytest

from lqw import v04_python as runner
from lqw import v04_python_wire as wire
from lqw.contracts import ResearchBlocked
from lqw.v04_immutable import (FrozenDict, FrozenList, SharedJSONPool, freeze_json, frozen_row,
                              canonical_row_chunks, cached_row_json_metrics)


def limits(**overrides):
    return {"logical_bytes": 5_000_000, "json_items": 200000, "wire_bytes": 5_000_000,
            "frame_bytes": 1024, "depth": 48, **overrides}


def decode(parts, stats, budget=None):
    return wire.decode(io.BytesIO(b"".join(parts)), budget or limits(), stats)


def raw_frames(frames, logical, nodes):
    parts = []
    for tag, raw in frames:
        body = zlib.compress(raw)
        parts.append(wire.FRAME_HEADER.pack(tag, len(raw), len(body)) + body)
    data = b"".join(parts)
    return parts, {"input_sha256": hashlib.sha256(logical).hexdigest(), "input_bytes": len(logical),
        "json_items": nodes, "wire_sha256": hashlib.sha256(data).hexdigest(),
        "wire_bytes": len(data), "wire_frames": len(parts), "wire_expanded_bytes": sum(len(raw) for _, raw in frames)}


def test_complete_logical_hash_and_mutable_container_independence():
    shared = {"rule": {"name": "日常规则", "limits": [1, 2]}, "close": 1.25}
    value = {"history": {f"S{i}": [shared] * 4 for i in range(100)},
             "current": shared, "parameters": {"text": "\x00中文😃\\\"" * 2000},
             "state": {"values": [True, None, -0.0, 1e-200, 10**300]}}
    parts, stats = wire.prepare(value, limits())
    rebuilt = decode(parts, stats)
    expected = wire.canonical(value)
    assert rebuilt == value
    assert stats["input_sha256"] == hashlib.sha256(expected).hexdigest()
    assert stats["input_bytes"] == len(expected)
    assert stats["wire_frames"] > 100
    assert type(rebuilt) is dict and type(rebuilt["history"]["S0"]) is list
    rebuilt["history"]["S0"][0]["rule"]["limits"].append(3)
    assert rebuilt["history"]["S0"][1]["rule"]["limits"] == [1, 2]
    assert rebuilt["history"]["S1"][0]["rule"]["limits"] == [1, 2]
    assert rebuilt["current"]["rule"]["limits"] == [1, 2]
    assert shared["rule"]["limits"] == [1, 2]


def test_large_string_keys_and_frozen_containers_preserve_logical_bytes():
    plain = {"中文\x00" * 1000: {"rows": [{"text": "重复", "v": i} for i in range(80)]}}
    frozen = freeze_json(plain)
    parts, stats = wire.prepare(frozen, limits(), dict_types=(dict, type(frozen)), list_types=(list, type(frozen[next(iter(frozen))]["rows"])))
    assert decode(parts, stats) == plain
    assert stats["input_sha256"] == hashlib.sha256(wire.canonical(plain)).hexdigest()


def test_certified_row_fragments_keep_same_wire_and_limits():
    plain = {"rule": {"name": "公共规则", "notes": ["完整保留"] * 20}, "close": 1.25}
    pool = SharedJSONPool()
    frozen = frozen_row(plain, pool=pool)
    def cached(value):
        stats = cached_row_json_metrics(value)
        return (canonical_row_chunks(value), stats) if stats is not None else None
    a, sa = wire.prepare({"rows": [plain] * 80}, limits())
    b, sb = wire.prepare({"rows": [frozen] * 80}, limits(),
        dict_types=(dict, FrozenDict), list_types=(list, FrozenList), cached=cached)
    assert a == b and sa == sb
    assert decode(b, sb) == {"rows": [plain] * 80}
    assert cached(FrozenDict({"x": []})) is None
    for budget in (limits(json_items=5), limits(depth=2), limits(logical_bytes=20)):
        with pytest.raises(wire.WireError):
            wire.prepare({"rows": [frozen]}, budget, dict_types=(dict, FrozenDict),
                         list_types=(list, FrozenList), cached=cached)
    oversized = frozen_row({"x": 1 << 1025})
    with pytest.raises(wire.WireError):
        wire.prepare(oversized, limits(), dict_types=(dict, FrozenDict),
                     list_types=(list, FrozenList), cached=cached)


@pytest.mark.parametrize("value", [{"x": float("nan")}, {"x": float("inf")}, {1: "bad"},
    {"x": (1, 2)}, {"x": object()}, {"\ud800": 1}, {"x": "\ud800"}, {"x": 1 << 1025}])
def test_encoder_rejects_non_json(value):
    with pytest.raises((wire.WireError, ValueError)):
        wire.prepare(value, limits())


def test_cycles_and_deep_trees_reject_before_execution():
    cycle = {}; cycle["x"] = cycle
    with pytest.raises(wire.WireError):
        wire.prepare(cycle, limits())
    nested = 1
    for _ in range(50):
        nested = [nested]
    with pytest.raises(wire.WireError):
        wire.prepare(nested, limits())


@pytest.mark.parametrize("field,new_value", [("logical_bytes", 20), ("json_items", 5), ("wire_bytes", 20)])
def test_independent_encoder_limits(field, new_value):
    with pytest.raises(wire.WireError):
        wire.prepare({"rows": ["compressed value"] * 1000}, limits(**{field: new_value}))


@pytest.mark.parametrize("raw,nodes", [(b'{"x":1,"x":2}', 3), (b'{"z":1,"a":2}', 3),
    (b'{"x":NaN}', 2), (b'1.00', 1), (b'{} trailing', 1), (b'"\xff"', 1),
    (b'[' * 50 + b'0' + b']' * 50, 51)])
def test_self_consistent_invalid_json_frames_are_rejected(raw, nodes):
    parts, stats = raw_frames([(b"J", raw)], raw, nodes)
    with pytest.raises((wire.WireError, ValueError)):
        decode(parts, stats)


@pytest.mark.parametrize("frames,logical,nodes", [
    ([(b"D", b"2"), (b"K", b'"x"'), (b"J", b"1"), (b"K", b'"x"'), (b"J", b"2"), (b"E", b"")], b'{"x":1,"x":2}', 3),
    ([(b"D", b"2"), (b"K", b'"z"'), (b"J", b"1"), (b"K", b'"a"'), (b"J", b"2"), (b"E", b"")], b'{"z":1,"a":2}', 3),
    ([(b"L", b"2"), (b"J", b"1"), (b"E", b"")], b'[1]', 2),
    ([(b"D", b"1"), (b"K", b'"x"'), (b"E", b"")], b'{"x":}', 1),
    ([(b"J", b"1"), (b"J", b"2")], b'12', 2),
    ([(b"s", b""), (b"P", b'"x"')], b'"x', 1),
    ([(b"s", b""), (b"P", b'1'), (b"e", b"")], b'"1"', 1),
    ([(b"?", b"1")], b'1', 1),
    ([(b"D", b"2"), (b"O", b'{"z":1}'), (b"O", b'{"a":2}'), (b"E", b"")], b'{"z":1,"a":2}', 3),
    ([(b"D", b"2"), (b"O", b'{"a":1}'), (b"O", b'{"a":2}'), (b"E", b"")], b'{"a":1,"a":2}', 3),
    ([(b"L", b"1"), (b"A", b'[1,2]'), (b"E", b"")], b'[1,2]', 3),
    ([(b"L", b"0"), (b"A", b'[]'), (b"E", b"")], b'[]', 1),
])
def test_structural_frames_cannot_bypass_json_rules(frames, logical, nodes):
    parts, stats = raw_frames(frames, logical, nodes)
    with pytest.raises(wire.WireError):
        decode(parts, stats)


@pytest.mark.parametrize("mutation", ["truncated", "trailing", "hash", "count", "bytes", "expanded", "zlib_tail", "bomb", "oversized_frame"])
def test_wire_integrity_and_decompression_bounds(mutation):
    parts, stats = wire.prepare({"rows": ["a" * 100] * 100}, limits())
    data = b"".join(parts)
    if mutation == "truncated":
        data = data[:-1]
    elif mutation == "trailing":
        data += b"x"
    elif mutation == "hash":
        stats["input_sha256"] = "0" * 64
    elif mutation == "count":
        stats["json_items"] -= 1
    elif mutation == "bytes":
        stats["input_bytes"] -= 1
    elif mutation == "expanded":
        stats["wire_expanded_bytes"] -= 1
    else:
        if mutation == "zlib_tail":
            body = zlib.compress(b"1") + zlib.compress(b"2")
            data = wire.FRAME_HEADER.pack(b"J", 1, len(body)) + body
        elif mutation == "bomb":
            body = zlib.compress(b" " * 100000)
            data = wire.FRAME_HEADER.pack(b"J", 1, len(body)) + body
        else:
            data = wire.FRAME_HEADER.pack(b"J", 1025, 1) + b"x"
        stats.update(wire_bytes=len(data), wire_frames=1, wire_sha256=hashlib.sha256(data).hexdigest())
    with pytest.raises(wire.WireError):
        wire.decode(io.BytesIO(data), limits(), stats)


def test_deadline_abort_propagates_during_preparation_and_decoding():
    calls = 0
    def stop():
        nonlocal calls
        calls += 1
        if calls > 3:
            raise TimeoutError("test deadline")
    value = {"rows": ["value"] * 1000}
    with pytest.raises(TimeoutError):
        wire.prepare(value, limits(), check=stop)
    parts, stats = wire.prepare(value, limits())
    calls = 0
    with pytest.raises(TimeoutError):
        wire.decode(io.BytesIO(b"".join(parts)), limits(), stats, check=stop)


@pytest.mark.skipif(sys.platform != "darwin", reason="real macOS protection")
def test_real_market_child_preserves_state_parameters_and_independent_rows(monkeypatch):
    monkeypatch.setattr(wire, "FRAME_LIMIT", 1024)
    shared = {"text": "重复", "rule": {"limits": [1, 2]}}
    context = {"history": {"X": [shared] * 80}, "current": shared}
    source = '''def evaluate(c,p,s):
    c['history']['X'][0]['rule']['limits'].append(3)
    p['values'].append(9)
    s['calls'] += 1
    return {'first':c['history']['X'][0]['rule']['limits'],
      'second':c['history']['X'][1]['rule']['limits'], 'current':c['current']['rule']['limits'],
      'types':[type(c) is dict,type(c['history']['X']) is list], 'state':s, 'parameters':p}
'''
    parameters, state = {"values": [1]}, {"calls": 2}
    result = runner.run_python(source, context, parameters, state, resource_profile="market")
    assert result["output"] == {"first": [1, 2, 3], "second": [1, 2], "current": [1, 2],
        "types": [True, True], "state": {"calls": 3}, "parameters": {"values": [1, 9]}}
    assert parameters == {"values": [1]} and state == {"calls": 2}
    assert shared["rule"]["limits"] == [1, 2]
    assert result["provenance"]["wire_frames"] > 1


def test_market_preparation_timeout_keeps_timeout_error(monkeypatch):
    def late(*args, **kwargs):
        raise ResearchBlocked("python_timeout", "test")
    monkeypatch.setattr(wire, "prepare", late)
    with pytest.raises(ResearchBlocked) as error:
        runner.run_python("def evaluate(c,p,s): return {}", {}, resource_profile="market")
    assert error.value.code == "python_timeout"


@pytest.mark.skipif(sys.platform != "darwin", reason="real macOS protection")
@pytest.mark.parametrize("mutation", ["logical_hash", "wire_hash", "decompression_total"])
def test_real_child_rejects_bad_wire_before_user_top_level(monkeypatch, mutation):
    original_prepare = wire.prepare
    original_exchange = runner._exchange
    seen = {}
    def prepare(*args, **kwargs):
        parts, stats = original_prepare(*args, **kwargs)
        if mutation == "logical_hash":
            stats["input_sha256"] = "0" * 64
        elif mutation == "wire_hash":
            stats["wire_sha256"] = "0" * 64
        else:
            stats["wire_expanded_bytes"] -= 1
        return parts, stats
    def exchange(*args, **kwargs):
        buffers, peak = original_exchange(*args, **kwargs)
        seen.update({key: bytes(value) for key, value in buffers.items()})
        return buffers, peak
    monkeypatch.setattr(wire, "prepare", prepare)
    monkeypatch.setattr(runner, "_exchange", exchange)
    with pytest.raises(ResearchBlocked) as error:
        runner.run_python('print("USER_EXECUTED")\ndef evaluate(c,p,s): return {}',
                          {"x": "输入"}, resource_profile="market")
    assert error.value.code == "python_input"
    assert b"USER_EXECUTED" not in seen["stderr"]
    assert json.loads(seen["stdout"])["code"] == "python_input"


@pytest.mark.skipif(sys.platform != "darwin", reason="real macOS protection")
def test_market_header_keeps_existing_source_size_contract():
    source = '# ' + 'source comment ' * 10000 + '\ndef evaluate(c,p,s): return {"state":s}\n'
    result = runner.run_python(source, {}, state={"value": 7}, resource_profile="market")
    assert len(source.encode()) > 65536
    assert result["output"] == {"state": {"value": 7}}
    assert result["provenance"]["source_sha256"] == hashlib.sha256(source.encode()).hexdigest()
