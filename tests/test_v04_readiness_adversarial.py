"""Independent readiness counterexamples for the full 2026-10-24 objective.

These tests use declared synthetic observations. They prove storage/account
invariants, never real-market completeness or a real trading-day observation.
Expected dates, money and hash bytes are derived here, not from product math.
"""
from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal
import hashlib
import json
import sqlite3
import zlib

import pytest

from lqw.contracts import ResearchBlocked
from lqw.v04_inputs import Dataset
from lqw.v04_partitioned import PartitionedDataset, write_partitioned


def calendar(count=135, start=date(2022, 12, 10)):
    return [(start + timedelta(days=i)).isoformat() for i in range(count)]


def price(sid, day, close="10", **changes):
    return {"security_id": sid, "date": day, "open": close, "high": close, "low": close,
        "close": close, "volume": "100", "amount": "1000", "adj_factor": "1",
        "suspended": False, "st": False, "delisting": False,
        "circ_mv": "500000", "circ_mv_unit": "wan_yuan", **changes}


def observations(count=135, *, sids=("A", "B"), evidence="synthetic"):
    days = calendar(count)
    return {"evidence_kind": evidence, "calendar": days,
        "securities": [{"security_id": sid, "market": "SSE", "board": "MAIN",
            "list_date": days[0], "membership_status": "known"} for sid in sids],
        "bars": [price(sid, day) for day in days for sid in sids]}


def paired(tmp_path, raw):
    memory = Dataset(raw)
    result = write_partitioned(tmp_path / "observations.sqlite", raw, memory.iter_bars())
    disk = PartitionedDataset(tmp_path / "observations.sqlite", expected_sha256=result["file_sha256"],
        expected_identity=memory.identity)
    return memory, disk


def test_partition_identity_matches_independently_serialized_full_observations(tmp_path):
    raw = observations()
    normalized = {**raw, "schema_version": "v04-dataset-1"}
    expected = hashlib.sha256(json.dumps(normalized, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    memory, disk = paired(tmp_path, raw)
    try:
        assert memory.identity == disk.identity == expected
        assert list(disk.iter_bars()) == raw["bars"]
        assert disk.manifest["partition_count"] == 10  # 2 securities × Dec–Apr.
        for day in ("2022-12-31", "2023-01-01", "2023-01-31", "2023-02-01", raw["calendar"][-1]):
            assert disk.context(day) == memory.context(day)
    finally:
        disk.close()


def test_partition_long_suspension_and_missing_day_do_not_shorten_effective_warmup(tmp_path):
    raw = observations()
    days = raw["calendar"]
    raw["securities"][1]["membership_status"] = "unknown"
    raw["bars"] = [r for r in raw["bars"] if not (r["security_id"] == "A" and r["date"] == days[17])]
    for row in raw["bars"]:
        if row["security_id"] == "A" and days[20] <= row["date"] <= days[109]:
            row["suspended"] = True
    memory, disk = paired(tmp_path, raw)
    try:
        actual = disk.context(days[-1], history_window=80)
        expected_dates = [day for i, day in enumerate(days) if i != 17 and not 20 <= i <= 109]
        assert len(expected_dates) == 44
        assert [r["date"] for r in actual["history"]["A"]] == expected_dates
        assert actual["history_gaps"]["A"] == [days[17]]
        assert actual["membership"]["B"]["status"] == "unknown"
        assert set(actual["securities"]) == {"A", "B"}
        assert actual == memory.context(days[-1], history_window=80)
        coverage = disk.coverage([days[-1]])
        assert coverage["expected"] == 2 and coverage["covered"] == 1
        assert coverage["counts"]["unknown_membership"] == 1
    finally:
        disk.close()


def test_partition_old_row_revision_and_field_clock_are_selected_by_observation_day(tmp_path):
    raw = observations(65, sids=("A",), evidence="recorded")
    for row in raw["bars"]:
        row.update(source_ref="synthetic-recorded-original", published_at=row["date"] + "T16:00:00+08:00",
            acquired_at=row["date"] + "T16:00:01+08:00", validated_at=row["date"] + "T16:00:02+08:00")
    old = next(r for r in raw["bars"] if r["date"] == "2022-12-31")
    revision = {**old, "revision": "corrected", "open": "11", "high": "11", "low": "11", "close": "11",
        "published_at": "2023-01-31T16:00:00+08:00", "acquired_at": "2023-01-31T16:00:01+08:00",
        "validated_at": "2023-01-31T16:00:02+08:00", "field_times": {"circ_mv": {
            "published_at": "2023-02-02T20:00:00+08:00", "acquired_at": "2023-02-02T20:00:01+08:00",
            "validated_at": "2023-02-02T20:00:02+08:00"}}}
    raw["bars"].append(revision)
    memory, disk = paired(tmp_path, raw)
    try:
        for day, expected_close, expected_mv in (("2023-01-30", "10", "500000"),
                ("2023-01-31", "11", None), ("2023-02-02", "11", "500000")):
            actual = next(r for r in disk.history("A", day, formal=True) if r["date"] == "2022-12-31")
            assert actual["close"] == expected_close and actual.get("circ_mv") == expected_mv
            assert disk.context(day, history_window=60, formal=True) == memory.context(day, history_window=60, formal=True)
    finally:
        disk.close()


def test_partition_does_not_hide_conflicting_old_revision_outside_short_window(tmp_path):
    raw = observations()
    row = deepcopy(raw["bars"][0])
    row.update(revision="contradiction", open="12", high="12", low="12", close="12")
    raw["bars"].append(row)
    memory, disk = paired(tmp_path, raw)
    try:
        for data in (memory, disk):
            with pytest.raises(ResearchBlocked) as exc:
                data.context(raw["calendar"][-1], history_window=2)
            assert exc.value.code == "ambiguous_revision"
    finally:
        disk.close()


def test_partition_conflict_waits_for_both_recorded_versions_to_be_acquired(tmp_path):
    raw = observations(65, sids=("A",), evidence="recorded")
    for row in raw["bars"]:
        row.update(source_ref="synthetic-recorded-original", published_at=row["date"] + "T16:00:00+08:00",
            acquired_at=row["date"] + "T16:00:01+08:00", validated_at=row["date"] + "T16:00:02+08:00")
    row = {**raw["bars"][0], "revision": "late-copy", "open": "11", "high": "11", "low": "11", "close": "11",
        "acquired_at": "2023-02-01T20:00:01+08:00", "validated_at": "2023-02-01T20:00:02+08:00"}
    raw["bars"].append(row)
    memory, disk = paired(tmp_path, raw)
    try:
        assert disk.context("2023-01-31", formal=True) == memory.context("2023-01-31", formal=True)
        for data in (memory, disk):
            with pytest.raises(ResearchBlocked):
                data.context("2023-02-01", formal=True)
    finally:
        disk.close()


def test_partition_cached_read_rejects_replaced_original_file(tmp_path):
    raw = observations()
    _, disk = paired(tmp_path, raw)
    try:
        disk.context(raw["calendar"][-1])  # Prime both the decoded and day caches.
        path = tmp_path / "observations.sqlite"
        path.chmod(0o644)
        with path.open("ab") as stream:
            stream.write(b"changed-after-validation")
        with pytest.raises(ResearchBlocked) as exc:
            disk.context(raw["calendar"][-1])
        assert exc.value.code == "v04_partition_changed"
    finally:
        disk.close()


def test_partition_tampered_chunk_cannot_pass_with_locally_repaired_chunk_hash(tmp_path):
    raw = observations()
    memory, disk = paired(tmp_path, raw)
    disk.close()
    path = tmp_path / "observations.sqlite"
    path.chmod(0o644)
    with sqlite3.connect(path) as db:
        identity, payload = db.execute("SELECT id,payload FROM chunks ORDER BY id LIMIT 1").fetchone()
        rows = json.loads(zlib.decompress(payload))
        rows[0].update(open="12", high="12", low="12", close="12")
        encoded = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        db.execute("UPDATE chunks SET payload=?,sha256=?,raw_bytes=? WHERE id=?",
            (zlib.compress(encoded), hashlib.sha256(encoded).hexdigest(), len(encoded), identity))
    with pytest.raises(ResearchBlocked):
        PartitionedDataset(path, expected_identity=memory.identity)


def test_partition_cancelled_writer_has_no_published_partial_input(tmp_path):
    raw = observations()
    memory = Dataset(raw)
    calls = 0

    def cancelled():
        nonlocal calls
        calls += 1
        return calls == 73

    path = tmp_path / "incomplete.sqlite"
    with pytest.raises(ResearchBlocked) as exc:
        write_partitioned(path, raw, memory.iter_bars(), cancelled=cancelled)
    assert exc.value.code == "cancelled"
    assert not path.exists()
    assert not list(tmp_path.glob(".v04-partition-*"))


def study_for(days, start, end):
    return {"question": "分区不得改变登记范围和连续账户", "hypothesis": "存储前后完全等价",
        "control": "完整内存输入", "seen_history": "公开工程夹具，已见，不是市场效果证据",
        "selection_process": "只用固定参数，不搜索", "conclusion_policy": "保留失败与未知",
        "start_date": start, "end_date": end, "scope": "declared_subset", "groups": 2,
        "label": {"definition": "next_open_raw_close", "horizon": 3, "as_of": days[-1]},
        "split": {"train_end": "2022-12-31", "validation_start": "2023-01-01"}}


def test_partition_factor_ranking_and_future_labels_keep_one_cross_section(tmp_path):
    from lqw.v04_research import factor_study

    raw = observations(40, sids=("A", "B", "C", "D"))
    for i, row in enumerate(raw["bars"]):
        index = raw["calendar"].index(row["date"])
        number = ord(row["security_id"]) - ord("A") + 1
        value = str(Decimal(10) + Decimal(index * number) / 100)
        row.update(open=value, high=value, low=value, close=value, volume=str(number * 100))
    memory, disk = paired(tmp_path, raw)
    study = study_for(raw["calendar"], "2022-12-29", "2023-01-03")
    factor = {"name": "固定四股成交量", "kind": "field", "field": "volume", "window": 1, "price_basis": "raw"}
    try:
        actual = factor_study(disk, factor, study)
        assert actual == factor_study(memory, factor, study)
        assert len(actual["rows"]) == 24
        assert {(r["security_id"], r["factor_value"]) for r in actual["rows"] if r["date"] == "2022-12-31"} == {
            ("A", "100"), ("B", "200"), ("C", "300"), ("D", "400")}
        cross_boundary = next(r for r in actual["rows"] if r["date"] == "2022-12-31" and r["security_id"] == "A")
        assert (cross_boundary["label_start"], cross_boundary["label_end"]) == ("2023-01-01", "2023-01-03")
        # Dec 10 is row zero: entry Jan 1 has 10.22, exit Jan 3 has 10.24.
        assert Decimal(cross_boundary["label_value"]) == Decimal("10.24") / Decimal("10.22") - 1
        purged = actual["label_split"]["purged_overlap"]
        assert {r["date"] for r in purged} == {"2022-12-29", "2022-12-30", "2022-12-31"}
        assert not any(r["date"] <= "2022-12-31" for r in actual["label_split"]["validation"])
        # A strategy view cannot receive any Jan 1–3 label endpoints on Dec 31.
        context = disk.context("2022-12-31")
        assert all(r["date"] <= "2022-12-31" for rows in context["history"].values() for r in rows)
        assert max(context["calendar_through_date"]) == "2022-12-31"
    finally:
        disk.close()


def executable_observations():
    raw = observations(40)
    days = raw["calendar"]
    rule = {"identity": "declared-synthetic-mainboard", "buy_min": 100, "buy_step": 100, "sell_step": 100,
        "stamp_tax_sell": "0.0005", "transfer_fee": "0.00001", "t_plus": 1,
        "price_tick": "0.01", "sell_odd_lot": True}
    for row in raw["bars"]:
        index = days.index(row["date"])
        value = Decimal("10") + Decimal(index) / 100
        row.update(open=str(value), high=str(value), low=str(value), close=str(value), rule=rule,
            volume="200" if row["security_id"] == "B" else "100", limit_up="15", limit_down="5")
        if index + 1 < len(days):
            row["next_session"] = {"execute_date": days[index + 1], "rule": rule, "reference_price": str(value),
                "upper_price": "15", "lower_price": "5", "corporate_action_policy": "synthetic_no_events"}
    return raw


@pytest.mark.parametrize("python_state", [False, True])
def test_partition_restart_preserves_one_account_and_python_state_across_year_boundary(tmp_path, monkeypatch, python_state):
    from lqw.store import Store
    from lqw import v04_service as service, v04_execution as execution

    raw = executable_observations()
    memory, disk = paired(tmp_path, raw)
    strategy = service.test_strategy()
    strategy["entry"]["window"] = 2
    strategy["exit"]["max_hold_days"] = 3
    strategy["portfolio"].update(max_positions=1, max_buy_securities=1)
    strategy["execution"]["slippage_bps"] = "0"
    strategy["factor_layers"] = [{"factor": {"name": "整体成交量排序", "kind": "field", "field": "volume", "window": 1,
        "price_basis": "raw"}, "uses": ["rank"], "direction": "descending"}]
    if python_state:
        strategy.update(kind="python", source='''def evaluate(context, parameters, state):
    if context["phase"] == "position_management":
        return {"exits": [], "state": state}
    assert all(row["date"] <= context["date"] for rows in context["history"].values() for row in rows)
    return {"candidates": [{"security_id": sid, "target_weight": "0.2", "score": "1"} for sid in context["securities"]],
            "state": {"n": state.get("n", 0) + 1, "last_date": context["date"]}}
''')
    baseline_store = Store(tmp_path / "whole")
    resumed_store = Store(tmp_path / "resumed")
    baseline_strategy = service.save_strategy(baseline_store, strategy)["definition"]
    resumed_strategy = service.save_strategy(resumed_store, strategy)["definition"]
    study = study_for(raw["calendar"], "2022-12-28", "2023-01-05")
    expected = service.backtest(baseline_store, memory, baseline_strategy, study, account_id="continuous", initial_cash="10000")
    original_add = resumed_store.add_document
    interrupted = False

    def crash_after_published_plan(kind, value, identity=None, *args, **kwargs):
        nonlocal interrupted
        if kind == "v04_backtest_step" and value.get("date") == "2023-01-01" and not interrupted:
            interrupted = True
            raise RuntimeError("independent crash after publication before durable day checkpoint")
        return original_add(kind, value, identity, *args, **kwargs)

    monkeypatch.setattr(resumed_store, "add_document", crash_after_published_plan)
    try:
        with pytest.raises(RuntimeError, match="independent crash"):
            service.backtest(resumed_store, disk, resumed_strategy, study, account_id="continuous", initial_cash="10000")
        assert interrupted
        disk.close()
        # Reopen both store and input, eliminating the original in-memory state.
        reopened = Store(tmp_path / "resumed")
        disk = PartitionedDataset(tmp_path / "observations.sqlite", expected_identity=memory.identity)
        actual = service.backtest(reopened, disk, resumed_strategy, study, account_id="continuous", initial_cash="10000")
        assert actual["status"] == expected["status"] == "completed"
        for key in ("economic_account", "equity_curve", "fills", "metrics", "time_validation", "strategy_factor_diagnostics"):
            assert actual[key] == expected[key]
        assert actual["fills"] and all(f["security_id"] == "B" for f in actual["fills"])
        assert actual["time_validation"][1]["beginning_equity"] == actual["time_validation"][0]["ending_equity"]
        assert actual["time_validation"][1]["beginning_equity"] != "10000.00"
        assert execution.replay_account(reopened, "continuous")["account"] == actual["account"]
        assert len(reopened.documents("v04_account_event")) == len(baseline_store.documents("v04_account_event"))
        if python_state:
            version = resumed_strategy["version"]
            assert [r["evaluation"]["state"]["entry_by_version"][version]["n"] for r in actual["daily"]] == list(range(1, 9))
    finally:
        disk.close()
