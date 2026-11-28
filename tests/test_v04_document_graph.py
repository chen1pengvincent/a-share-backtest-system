"""Exact history equivalence and bounded work without weakening validators."""
from copy import deepcopy
import hashlib
import json
import random
import sqlite3

import pytest

from lqw.v04_document_graph import DocumentGraph
from lqw.v04_corporate import registration_from_events
from test_v04_execution import lot


def event(sequence, *, account="a", balance=None, opening=None, shares=None, quantity=100, fills=None):
    identity = f"{account}-{sequence:06}"
    value = {"account_id": account, "sequence": sequence, "event_type": "config", "state": {
        "account_id": account, "latest_balance_date": balance, "last_event_id": identity,
        "lots": [lot(quantity=quantity)], "corporate_policy": None, "tax_lots": [], "tax_days": {}}}
    if sequence == 0:
        value["event_type"] = "created"
    if opening is not None:
        value.update(event_type="opening_execution", details={"execute_date": opening, "fills": deepcopy(fills or [])})
    if shares is not None:
        value.update(event_type="corporate_event", details={"event": {"kind": "corporate_action_stage", "stage": "shares", "action": {"ex_date": shares}}})
    return identity, value


def add(graph, identity, value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"))
    graph.db.execute("INSERT INTO documents VALUES(?,?,?,?)", (identity, "v04_account_event", raw, hashlib.sha256(raw.encode()).hexdigest()))
    graph.register(identity, "v04_account_event", value)


@pytest.fixture
def graph():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE documents(id TEXT PRIMARY KEY,kind TEXT,payload TEXT,payload_sha256 TEXT)")
    result = DocumentGraph(db)
    yield result
    db.close()


def baseline_context(values, record_date):
    selected = values[0]
    for item in values[1:]:
        day = item["state"].get("latest_balance_date")
        if day and day <= record_date:
            selected = item
    economic = []
    for item in values:
        if item["event_type"] == "opening_execution" and item["details"]["execute_date"] <= record_date:
            economic.append(item)
        if item["event_type"] == "corporate_event" and item["details"]["event"]["stage"] == "shares" and item["details"]["event"]["action"]["ex_date"] <= record_date:
            economic.append(item)
    return {"selected": selected, "genesis": values[0], "tip": values[-1], "economic_events": economic}


def test_exact_context_and_registration_with_nonmonotonic_dates_prefixes_and_slices(graph):
    rng = random.Random(73)
    dates = ["2026-10-20", "2026-10-21", "2026-10-22", "2026-10-23", "2026-10-26"]
    values = [event(0)]
    for sequence in range(1, 65):
        options = {"balance": rng.choice([None, *dates]), "quantity": sequence * 100}
        if sequence % 3 == 0:
            options["opening"] = rng.choice(dates)
        elif sequence % 4 == 0:
            options["shares"] = rng.choice(dates)
        values.append(event(sequence, **options))
    shuffled = values[:]; rng.shuffle(shuffled)
    for identity, value in shuffled:
        add(graph, identity, value)
    account = graph.history("a")
    selectors = [slice(None), slice(1, 29), slice(None, 33, 2), slice(5, 43, 3), slice(None, None, -1), slice(41, 9, -3)]
    for end in (1, 2, 17, 33, len(values)):
        through = graph.history("a", through_sequence=end - 1)
        assert through._index is account._index
        for selector in selectors:
            history = through[selector]
            expected = sorted([value for _, value in values[:end]][selector], key=lambda row: row["sequence"])
            assert list(history) == expected
            assert isinstance(history._positions, range)
            if not expected:
                with pytest.raises(ValueError, match="registration_scope"):
                    history.registration_context("a", dates[0])
                continue
            for day in ["2026-10-19", *dates, "2026-11-01"]:
                context = history.registration_context("a", day)
                context["economic_events"] = list(context["economic_events"])
                assert context == baseline_context(expected, day)
                assert registration_from_events(history, "a", "A", day) == registration_from_events(expected, "a", "A", day)
    assert graph.history_index_builds == 1


def test_latest_balance_is_sequence_selected_not_largest_or_monotonic_date(graph):
    for identity, value in [event(0), event(1, balance="2026-10-26"), event(2, balance="2026-10-21"), event(3, balance="2026-10-22"), event(4, balance=None)]:
        add(graph, identity, value)
    full = graph.history("a")
    assert full.registration_context("a", "2026-10-21")["selected"]["sequence"] == 2
    assert full.registration_context("a", "2026-10-26")["selected"]["sequence"] == 3
    assert full[:2].registration_context("a", "2026-10-21")["selected"]["sequence"] == 0


def test_economic_events_keep_empty_openings_and_late_posted_shares_within_prefix(graph):
    items = [event(0), event(1, balance="2026-10-22", opening="2026-10-21"),
             event(2, balance="2026-10-26", shares="2026-10-20"),
             event(3, balance="2026-10-21", opening="2026-10-26"),
             event(4, balance="2026-10-26", opening="2026-10-22", fills=[{"order_id": "one"}])]
    for identity, value in items:
        add(graph, identity, value)
    history = graph.history("a")
    result = history.registration_context("a", "2026-10-22")
    assert [value["sequence"] for value in result["economic_events"]] == [1, 2, 4]
    assert [value["sequence"] for value in history[:2].registration_context("a", "2026-10-22")["economic_events"]] == [1]
    snapshot = registration_from_events(history, "a", "A", "2026-10-22")
    assert snapshot["reconstruction_event_ids"] == ["a-000001", "a-000004"]
    assert history.tax_fills("2026-10-21") == []
    assert history.tax_fills("2026-10-22") == [{"order_id": "one"}]
    assert history[:4].tax_fills("2026-10-22") == []


def test_account_scope_index_invalidation_and_old_view_immutability(graph):
    for identity, value in [event(0), event(1, opening="2026-10-22", fills=[{"order_id": "a-order"}]),
                            event(0, account="b"), event(1, account="b", opening="2026-10-22", fills=[{"order_id": "b-order"}])]:
        add(graph, identity, value)
    old = graph.history("a"); old_b = graph.history("b")
    assert old.tax_fills("2026-10-22") == [{"order_id": "a-order"}]
    with pytest.raises(ValueError, match="registration_scope"):
        old.registration_context("b", "2026-10-22")
    add(graph, *event(2, opening="2026-10-22", fills=[{"order_id": "new-order"}]))
    new = graph.history("a")
    assert len(old) == 2 and len(new) == 3 and old._index is not new._index
    assert graph.history("b")._index is old_b._index
    assert old.tax_fills("2026-10-22") == [{"order_id": "a-order"}]
    assert new.tax_fills("2026-10-22") == [{"order_id": "a-order"}, {"order_id": "new-order"}]


def test_repeated_prefix_registration_before_history_has_linear_index_work(graph):
    count = 4096
    add(graph, *event(0))
    for sequence in range(1, count + 1):
        add(graph, *event(sequence, balance="2026-10-22", opening="2026-10-22"))
    full = graph.history("a")
    index = full._index
    before_balances, before_economic = index.balances.query_nodes, index.economic.query_nodes
    reads = graph.read_count
    for end in range(1, count + 2):
        history = graph.history("a", through_sequence=end - 1)[:end]
        assert history._index is index and isinstance(history._positions, range)
        result = history.registration_context("a", "2026-10-21")
        assert result["selected"]["sequence"] == 0 and not list(result["economic_events"])
    assert graph.history_index_builds == 1
    assert index.balances.query_nodes - before_balances <= count + 1
    assert index.economic.query_nodes - before_economic == count + 1
    assert graph.read_count - reads <= 2 * (count + 1)


def test_missing_economic_date_fails_closed_instead_of_silently_dropping_event(graph):
    add(graph, *event(0))
    identity, value = event(1, opening="2026-10-22")
    value["details"]["execute_date"] = None
    add(graph, identity, value)
    with pytest.raises(ValueError, match="opening_date"):
        graph.history("a")
