"""Independent canonical oracle, boundary attacks, and real child isolation."""
from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import random
import sys
import time
import zlib

import pytest

from lqw import v04_python as runner, v04_python_wire as wire
from lqw.contracts import ResearchBlocked
from lqw.v04_immutable import FrozenDict, FrozenList, SharedJSONPool, frozen_row
from test_v04_python_lifecycle import capture, no_live, until


def oracle(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    count, stack = 0, [value]
    while stack:
        item = stack.pop()
        count += 1
        if isinstance(item, dict):
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return encoded, count


def budget(**changes):
    return {"logical_bytes": 8_000_000, "json_items": 200_000,
        "wire_bytes": 8_000_000, "frame_bytes": 193, "depth": 48, **changes}


class ShortReads(io.BytesIO):
    def read(self, size=-1):
        return super().read(min(size, 7) if size >= 0 else 7)


def rebuild(parts, stats, limits):
    return wire.decode(ShortReads(b"".join(parts)), limits, stats)


def assert_no_shared_containers(value):
    seen, stack = set(), [value]
    while stack:
        item = stack.pop()
        if type(item) in (dict, list):
            assert id(item) not in seen
            seen.add(id(item))
            stack.extend(item.values() if type(item) is dict else item)


def signed_frames(entries, logical, nodes):
    parts = []
    for tag, raw in entries:
        compressed = zlib.compress(raw)
        parts.append(wire.FRAME_HEADER.pack(tag, len(raw), len(compressed)) + compressed)
    joined = b"".join(parts)
    return tuple(parts), {"input_sha256": hashlib.sha256(logical).hexdigest(), "input_bytes": len(logical),
        "json_items": nodes, "wire_sha256": hashlib.sha256(joined).hexdigest(), "wire_bytes": len(joined),
        "wire_frames": len(parts), "wire_expanded_bytes": sum(len(raw) for _, raw in entries)}


def test_400_seeded_values_match_independent_canonical_oracle_without_mutable_aliases():
    rng = random.Random(711709)
    # Every scalar fits the smallest 64-byte frame; strings have a separate
    # fragmentation grammar, while integers intentionally do not.
    atoms = [None, True, False, 0, -0.0, 1e-250, 1e200, -(1 << 120), "", "中文😃", "\x00\n\"\\"]
    def value(depth=0):
        if depth == 4 or rng.random() < .45:
            result = rng.choice(atoms)
            return result * rng.randrange(1, 70) if type(result) is str else result
        if rng.random() < .5:
            return [value(depth + 1) for _ in range(rng.randrange(5))]
        return {rng.choice(["键", "a", "😃", "\x00"]) + str(index): value(depth + 1)
            for index in range(rng.randrange(5))}
    for index in range(400):
        shared = value()
        original = {"one": shared, "two": [shared, shared], "extra": value()}
        raw, nodes = oracle(original)
        limits = budget(frame_bytes=(64, 193, 1024, 4096)[index % 4])
        parts, stats = wire.prepare(original, limits)
        decoded = rebuild(parts, stats, limits)
        assert decoded == original
        assert oracle(decoded) == (raw, nodes)
        assert stats["input_sha256"] == hashlib.sha256(raw).hexdigest()
        assert stats["input_bytes"] == len(raw) and stats["json_items"] == nodes
        assert stats["wire_sha256"] == hashlib.sha256(b"".join(parts)).hexdigest()
        assert_no_shared_containers(decoded)


@pytest.mark.parametrize("value", [
    {"long": "\x00中文😃\\\"" * 200},
    {"outer": [{"a": [1, 2, None], "b": "原件"}] * 30},
    {"长键😃" * 100: {"nested": [True, False, ""]}},
])
def test_exact_logical_node_and_wire_caps_have_no_off_by_one(value):
    raw, nodes = oracle(value)
    # Keep fragmentation below the separate nodes*5+16 structural-frame cap.
    limits = budget(logical_bytes=len(raw), json_items=nodes, frame_bytes=512)
    parts, stats = wire.prepare(value, limits)
    assert rebuild(parts, stats, limits) == value
    exact = {**limits, "wire_bytes": stats["wire_bytes"]}
    exact_parts, exact_stats = wire.prepare(value, exact)
    assert exact_parts == parts and exact_stats == stats
    assert rebuild(parts, stats, exact) == value
    for name in ("logical_bytes", "json_items", "wire_bytes"):
        lower = {**exact, name: exact[name] - 1}
        with pytest.raises(wire.WireError):
            wire.prepare(value, lower)
        with pytest.raises(wire.WireError):
            rebuild(parts, stats, lower)


def test_artificial_tiny_frame_rejects_unsplittable_numeric_scalar():
    # Retain the initial failed fuzz fixture as an explicit bounded rejection.
    with pytest.raises(wire.WireError, match="oversized scalar"):
        wire.prepare({"value": -(1 << 1000)}, budget(frame_bytes=64))


def test_artificial_tiny_node_budget_also_bounds_structural_frame_count():
    # A logical-node cap is not a promise of arbitrarily many string fragments.
    value = {"long": "\x00中文😃\\\"" * 200}
    raw, nodes = oracle(value)
    assert nodes == 2
    with pytest.raises(wire.WireError, match="wire limit"):
        wire.prepare(value, budget(logical_bytes=len(raw), json_items=nodes, frame_bytes=64))


def test_fixed_production_limits_fit_maximum_integer_and_long_fragmented_string():
    value = {"integer": -(1 << 1023), "long": "中" * 2_000_000}
    raw, nodes = oracle(value)
    limits = {"logical_bytes": 3 * 1024 ** 3, "json_items": 64_000_000,
        "wire_bytes": 256 * 1024 ** 2, "frame_bytes": 1024 ** 2, "depth": 48}
    parts, stats = wire.prepare(value, limits)
    decoded = wire.decode(io.BytesIO(b"".join(parts)), limits, stats)
    assert decoded == value and stats["wire_frames"] > nodes * 5 + 16
    assert stats["input_bytes"] == len(raw) and stats["input_sha256"] == hashlib.sha256(raw).hexdigest()


@pytest.mark.parametrize("entries,logical,nodes", [
    ([(b"D", b"2"), (b"O", b'{"a":1}'), (b"k", b""), (b"P", b'"a"'), (b"e", b""), (b"J", b"2"), (b"E", b"")], b'{"a":1,"a":2}', 3),
    ([(b"D", b"2"), (b"K", b'"b"'), (b"J", b"1"), (b"O", b'{"a":2}'), (b"E", b"")], b'{"b":1,"a":2}', 3),
    ([(b"D", b"1"), (b"K", b'"a"'), (b"A", b'[1]'), (b"E", b"")], b'{"a":1}', 2),
    ([(b"L", b"1"), (b"D", b"0"), (b"E", b""), (b"E", b""), (b"E", b"")], b'[{}]', 2),
    ([(b"s", b""), (b"P", b'"first"'), (b"J", b'"second"'), (b"e", b"")], b'"firstsecond"', 1),
    ([(b"D", b"0"), (b"k", b""), (b"P", b'""'), (b"e", b""), (b"J", b"null"), (b"E", b"")], b'{"":null}', 2),
])
def test_resigned_mixed_frame_structures_cannot_bypass_key_or_container_rules(entries, logical, nodes):
    parts, stats = signed_frames(entries, logical, nodes)
    with pytest.raises(wire.WireError):
        rebuild(parts, stats, budget())


def test_depth_boundary_applies_to_streamed_containers_and_fragmented_strings():
    value = "中文\x00" * 100
    for _ in range(48):
        value = [value]
    parts, stats = wire.prepare(value, budget(frame_bytes=64))
    assert rebuild(parts, stats, budget(frame_bytes=64)) == value
    with pytest.raises(wire.WireError):
        wire.prepare([value], budget(frame_bytes=64))
    with pytest.raises(wire.WireError):
        rebuild(parts, stats, budget(frame_bytes=64, depth=47))


@pytest.mark.skipif(sys.platform != "darwin", reason="real macOS guarded child")
def test_real_market_child_keeps_frozen_shared_rows_parameters_and_state_independent(monkeypatch):
    monkeypatch.setattr(wire, "FRAME_LIMIT", 193)
    original = {"close": "1.25", "proof": {"sources": ["独立原件"]}}
    shared = frozen_row(original, pool=SharedJSONPool())
    context = {"history": {"A": [shared] * 80, "B": [shared] * 80}, "current": shared}
    same = {"shared": {"values": [1]}}
    plain_context = {"history": {"A": [original] * 80, "B": [original] * 80}, "current": original}
    expected, expected_nodes = oracle({"context": plain_context, "parameters": same, "state": same})
    code = '''def evaluate(c,p,s):
    c['history']['A'][0]['proof']['sources'].append('changed')
    p['shared']['values'].append(2)
    s['shared']['values'].append(3)
    assert type(c['history']['A'][0]) is dict and type(c['history']['A']) is list
    return {'changed':c['history']['A'][0]['proof']['sources'],
      'A1':c['history']['A'][1]['proof']['sources'],'B0':c['history']['B'][0]['proof']['sources'],
      'current':c['current']['proof']['sources'], 'parameters':p,'state':s}
'''
    result = runner.run_python(code, context, same, same, resource_profile="market")
    assert result["output"] == {"changed": ["独立原件", "changed"], "A1": ["独立原件"],
        "B0": ["独立原件"], "current": ["独立原件"], "parameters": {"shared": {"values": [1, 2]}},
        "state": {"shared": {"values": [1, 3]}}}
    assert same == {"shared": {"values": [1]}} and shared["proof"]["sources"] == ["独立原件"]
    assert result["provenance"]["input_sha256"] == hashlib.sha256(expected).hexdigest()
    assert result["provenance"]["input_bytes"] == len(expected)
    assert result["provenance"]["input_json_items"] == expected_nodes


@pytest.mark.skipif(sys.platform != "darwin", reason="real macOS guarded child")
def test_resigned_duplicate_input_key_is_rejected_before_top_level_runs(monkeypatch):
    raw = b'{"context":{},"context":{},"parameters":{},"state":{}}'
    parts, stats = signed_frames([(b"J", raw)], raw, 5)
    monkeypatch.setattr(wire, "prepare", lambda *args, **kwargs: (parts, stats))
    captured = {}
    original_exchange = runner._exchange
    def exchange(*args, **kwargs):
        output, peak = original_exchange(*args, **kwargs)
        captured.update({name: bytes(data) for name, data in output.items()})
        return output, peak
    monkeypatch.setattr(runner, "_exchange", exchange)
    with pytest.raises(ResearchBlocked) as failure:
        runner.run_python('print("INDEPENDENT_USER_CODE_RAN")\ndef evaluate(c,p,s): return {}', {}, resource_profile="market")
    assert failure.value.code == "python_input"
    assert b"INDEPENDENT_USER_CODE_RAN" not in captured["stderr"]
    assert json.loads(captured["stdout"])["code"] == "python_input"


@pytest.mark.skipif(sys.platform != "darwin", reason="real macOS guarded child")
def test_market_deadline_reaps_executor_even_if_it_disables_its_alarm_and_ignores_term(monkeypatch, tmp_path):
    captured = capture(monkeypatch)
    code = '''def evaluate(c,p,s):
    g = __builtins__['__import__'].__globals__
    g['signal'].signal(g['signal'].SIGTERM, g['signal'].SIG_IGN)
    g['signal'].setitimer(g['signal'].ITIMER_REAL, 0)
    g['select'].select([],[],[],30)
    return {}
'''
    started = time.monotonic()
    with pytest.raises(ResearchBlocked) as failure:
        runner.run_python(code, {"rows": [{"proof": ["large"] * 100}] * 100},
            timeout_seconds=0.8, resource_profile="market")
    assert failure.value.code == "python_timeout"
    until(lambda: no_live((captured["guardian_pid"], captured["executor_pid"])))
    assert time.monotonic() - started < 5
    assert not Path(captured["scratch"]).exists()
    (tmp_path / "independent-lifecycle.json").write_text(json.dumps({"status": "passed", **captured}))


@pytest.mark.skipif(sys.platform != "darwin", reason="real macOS guarded child")
def test_executor_cannot_kill_its_trusted_guardian(monkeypatch):
    captured = capture(monkeypatch)
    code = '''def evaluate(c,p,s):
    g = __builtins__['__import__'].__globals__
    try:
        g['os'].kill(g['os'].getppid(), g['signal'].SIGKILL)
    except PermissionError:
        return {'guardian_signal':'denied'}
    return {'guardian_signal':'sent'}
'''
    result = runner.run_python(code, {}, resource_profile="market")
    assert result["output"] == {"guardian_signal": "denied"}
    until(lambda: no_live((captured["guardian_pid"], captured["executor_pid"])))
    assert not Path(captured["scratch"]).exists()
