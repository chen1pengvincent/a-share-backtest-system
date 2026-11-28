"""Independent byte equivalence, bounded buffering and API wiring checks."""
import codecs
import hashlib
import json
import tracemalloc

import pytest
from fastapi.testclient import TestClient

from lqw import v04_result_rows as rows, v04_service as service
from lqw.app import create_app
from lqw.security import SessionGuard, Keychain
from lqw.store import Store, canonical

LIMIT = 65536


@pytest.mark.parametrize("pieces", [[], [""], ["", "", ""]])
def test_empty_input_does_not_emit_empty_transport_chunks(pieces):
    assert list(rows.bounded_utf8_chunks(iter(pieces))) == []


def test_input_remains_lazy_and_does_not_read_ahead_after_a_full_chunk():
    seen = []
    def source():
        seen.append("first")
        yield "a" * LIMIT
        seen.append("second")
        yield "b" * LIMIT
        seen.append("tail")
        yield "尾"
    output = rows.bounded_utf8_chunks(source())
    assert seen == []
    assert next(output) == b"a" * LIMIT and seen == ["first"]
    assert next(output) == b"b" * LIMIT and seen == ["first", "second"]
    assert next(output) == "尾".encode() and seen == ["first", "second", "tail"]
    with pytest.raises(StopIteration):
        next(output)


@pytest.mark.parametrize("limit", [1, 2, 3, 7, 65536])
def test_multibyte_boundaries_and_oversized_text_preserve_every_byte(limit):
    pieces = ["", "开", "盘📈" * 40000, "\n\"\\\t末尾", ""]
    expected = "".join(pieces).encode("utf-8")
    blocks = list(rows.bounded_utf8_chunks(iter(pieces), chunk_bytes=limit))
    assert all(type(block) is bytes and 0 < len(block) <= limit for block in blocks)
    assert len(blocks) == (len(expected) + limit - 1) // limit
    actual = b"".join(blocks)
    assert actual == expected
    assert hashlib.sha256(actual).digest() == hashlib.sha256(expected).digest()
    decoder = codecs.getincrementaldecoder("utf-8")()
    assert "".join(decoder.decode(block) for block in blocks) + decoder.decode(b"", final=True) == "".join(pieces)


@pytest.mark.parametrize("size", [0, LIMIT - 1, LIMIT, LIMIT + 1, 2 * LIMIT])
def test_exact_full_and_partial_chunk_edges(size):
    expected = "x" * size
    output = list(rows.bounded_utf8_chunks(iter(expected)))
    assert b"".join(output) == expected.encode()
    assert [len(block) for block in output] == [LIMIT] * (size // LIMIT) + ([size % LIMIT] if size % LIMIT else [])


def test_source_error_is_propagated_without_a_false_successful_tail():
    failure = RuntimeError("independent source failure")
    def source():
        yield "a" * LIMIT
        yield "unfinished tail"
        raise failure
    output = rows.bounded_utf8_chunks(source())
    assert next(output) == b"a" * LIMIT
    with pytest.raises(RuntimeError) as error:
        next(output)
    assert error.value is failure


def test_large_single_token_keeps_pending_buffer_and_encoding_workspace_bounded(monkeypatch):
    lengths = []
    class MeasuredBuffer(bytearray):
        def extend(self, value):
            super().extend(value)
            lengths.append(len(self))
    monkeypatch.setattr(rows, "bytearray", MeasuredBuffer, raising=False)
    # Allocate upstream text before measuring additional encoder storage.
    text = "中📈文" * 500000
    expected = hashlib.sha256(text.encode()).digest()
    actual = hashlib.sha256()
    tracemalloc.start()
    try:
        for block in rows.bounded_utf8_chunks(iter([text])):
            assert 0 < len(block) <= LIMIT
            actual.update(block)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert max(lengths) <= LIMIT
    # Input is 5 MB. A bounded input slice, encoded slice, pending buffer and
    # emitted bytes can coexist, but no full-size second copy is permitted.
    assert peak < 6 * LIMIT, peak
    assert actual.digest() == expected


def test_all_three_http_export_routes_use_byte_coalescing_without_content_changes(tmp_path, monkeypatch):
    store = Store(tmp_path)
    for identity, text in (("run-one", "中文📈" * 30000), ("run-two", "第二份报告")):
        store.add_document("v04_run", {"type": "backtest", "result": {"strategy_version": "v1",
            "fills": [{"security_id": "A", "date": "2026-10-23", "note": text}]},
            "request": {"study": {}}}, identity)
    first = service.read_run(store, "run-one")
    expected_json = "".join(rows.export_json(store, first)).encode()
    expected_multi = ('{"run_ids":' + canonical(["run-one", "run-two"]) + ',"reports":['
        + ",".join("".join(rows.export_json(store, service.read_run(store, identity)))
            for identity in ("run-one", "run-two")) + "]}").encode()
    content, count = rows.csv_rows(store, first, "fills")
    expected_csv = "".join(content).encode()
    original = rows.bounded_utf8_chunks
    calls = []
    def observed(chunks, **options):
        sizes = []; calls.append(sizes)
        for block in original(chunks, **options):
            sizes.append(len(block)); yield block
    monkeypatch.setattr(rows, "bounded_utf8_chunks", observed)
    monkeypatch.setattr(Keychain, "status", lambda _: {"configured": False, "status": "mock"})
    guard = SessionGuard("127.0.0.1:8765")
    with TestClient(create_app(store, guard), base_url=guard.origin) as api:
        session = api.post("/api/v1/session", headers={"Origin": guard.origin}, json={"nonce": guard.bootstrap_nonce})
        api.headers.update({"Origin": guard.origin, "X-CSRF-Token": session.json()["csrf"]})
        single = api.get("/api/v1/v04/runs/run-one/export")
        multiple = api.get("/api/v1/v04/run-export", params={"ids": "run-one,run-two"})
        csv = api.get("/api/v1/v04/runs/run-one/export", params={"table": "fills"})
    assert single.status_code == multiple.status_code == csv.status_code == 200
    assert single.content == expected_json and multiple.content == expected_multi and csv.content == expected_csv
    assert json.loads(multiple.content)["reports"][1]["id"] == "run-two"
    assert csv.headers["x-export-row-count"] == str(count) == "1"
    assert len(calls) == 3 and all(sizes and max(sizes) <= LIMIT for sizes in calls)
    assert all(len(sizes) < 20 for sizes in calls)
