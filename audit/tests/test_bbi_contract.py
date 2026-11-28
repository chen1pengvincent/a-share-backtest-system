"""Shared 60-to-80-bar BBI admission, with an independent Decimal oracle."""
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from pathlib import Path
import sys
from threading import Event, Lock

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rebuild"))
import indicators as I
import signals as S
import synth
import run_backtest as runner
from strategy_adapter import StrategyAdapter


def test_indicator_cache_is_not_visible_until_a_complete_archive_is_written(tmp_path, monkeypatch):
    panel = dataset(tmp_path / "data")
    monkeypatch.setattr(I, "CACHE", tmp_path / "cache")
    expected = I.compute(panel, "full", cache=False)
    original = np.savez_compressed
    started, resume, lock = Event(), Event(), Lock()
    writes = 0

    def delayed_write(target, **arrays):
        nonlocal writes
        with lock:
            writes += 1
            first = writes == 1
        if first:
            # A partially written archive must never appear at the public key.
            if hasattr(target, "write"):
                target.write(b"incomplete archive")
                target.flush()
            else:
                Path(target).write_bytes(b"incomplete archive")
            started.set()
            assert resume.wait(5)
            if hasattr(target, "seek"):
                target.seek(0)
                target.truncate()
        return original(target, **arrays)

    monkeypatch.setattr(np, "savez_compressed", delayed_write)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(I.compute, panel, "full")
        assert started.wait(5)
        try:
            second = I.compute(panel, "full")
        finally:
            resume.set()
        completed = first.result()
    cached = I.compute(panel, "full")
    for result in (second, completed, cached):
        for name in expected:
            np.testing.assert_array_equal(result[name], expected[name])
    assert len(list(I.CACHE.glob("*.npz"))) == 1
from lqw.v04_strategy import bbi_indicators, test_strategy as make_strategy

SID = "SYN_SSE_600001_20000104"


def dataset(tmp_path, *, pause=False, gap=False):
    days = synth.trading_days(date(2024, 1, 2), 105)
    bars, effective = [], 0
    for index, day in enumerate(days):
        if gap and index == 57:
            continue
        paused = pause and 10 <= index < 15
        p = Decimal(10) + Decimal(".1") * effective if effective < 55 else Decimal("15.4") - Decimal(".1") * (effective - 54)
        bars.append(synth.bar(day, p, p + Decimal(".02"), p - Decimal(".02"), p,
                              prev_close=p, suspended=int(paused), adj=1))
        effective += not paused
    rule = {"identity": "bbi-test", "buy_min": 100, "buy_step": 100, "sell_step": 100,
            "stamp_tax_sell": "0", "transfer_fee": "0", "t_plus": 1,
            "price_tick": ".01", "sell_odd_lot": True}
    root = synth.write_dataset(tmp_path, days,
        [synth.security(SID, "600001.SH", list_date=days[0], membership_status="known")], {SID: bars}, [rule])
    return I.load(root)


@pytest.mark.parametrize("mode", ["full", "window_restart_50"])
@pytest.mark.parametrize("pause,gap", [(False, False), (True, False), (True, True)])
def test_display_factor_preserves_bbi_entries_and_minimum_history(tmp_path, mode, pause, gap):
    panel = dataset(tmp_path, pause=pause, gap=gap)
    spec = make_strategy("bbi_pullback")
    spec["universe"]["min_circ_mv_yuan"] = None
    table = I.compute(panel, mode, cache=False)
    fast = S.Funnel(panel, table, spec)
    decorated = deepcopy(spec)
    decorated["factor_layers"] = [{"factor": {"kind": "field", "field": "close", "window": 1,
                                                   "price_basis": "raw"}, "uses": ["display"]}]
    adapter = StrategyAdapter(panel, decorated, kdj_mode=mode, table=table)
    count, triggered = 0, []
    for day in range(len(panel.calendar)):
        rows = panel.day_slice(day)
        if len(rows) and panel.arrays["suspended"][rows[0]] != 1:
            count += 1
        expected, _ = fast.candidates(day)
        actual = adapter.evaluate(day, {"cash": "100000", "lots": [], "pending_sells": {}, "receivables": {}})[0]
        assert [(x["security_id"], x["target_weight"]) for x in actual] == [
            (x["security_id"], x["target_weight"]) for x in expected]
        if count < 60:
            assert not actual
        if actual:
            triggered.append(count)
    if not gap:
        assert triggered and triggered[0] == 60


def test_window_restart_matches_decimal_prefix_at_every_boundary(tmp_path):
    panel = dataset(tmp_path)
    table = I.compute(panel, "window_restart_50", cache=False)
    adapter = StrategyAdapter(panel, make_strategy("bbi_pullback"), table=table)
    account = {"cash": "100000", "lots": []}
    for index in (58, 59, 78, 79, 80, 90, 104):
        ctx = adapter.context(index, account)
        history = ctx["history"][SID][-80:]
        oracle = bbi_indicators(history, ctx["date"])
        if index == 58:
            assert oracle["status"] == "warmup" and table["status"][index] == I.STATUS_WARMUP
        else:
            assert table["status"][index] == I.STATUS_KNOWN
            # The legacy contract starts with the available prefix on bars 1–8.
            # The production full-history oracle starts updating at bar 9.
            # This unpaused synthetic history has unit adjustment factors.
            k = d = Decimal(50)
            for end, row in enumerate(history):
                window = history[max(0, end - 8):end + 1]
                low = min(Decimal(str(r["low"])) for r in window)
                high = max(Decimal(str(r["high"])) for r in window)
                rsv = (Decimal(str(row["close"])) - low) * 100 / (high - low)
                k = (2 * k + rsv) / 3
                d = (2 * d + k) / 3
            assert table["j"][index] == pytest.approx(float(3 * k - 2 * d), abs=1e-10)
            assert table["bbi"][index] == pytest.approx(float(oracle["bbi"]), abs=1e-10)


def test_bbi_default_mode_does_not_change_when_display_factor_is_added(tmp_path):
    import json
    panel = dataset(tmp_path / "data")
    spec = make_strategy("bbi_pullback")
    for display in (False, True):
        if display:
            spec["factor_layers"] = [{"factor": {"kind": "field", "field": "close", "window": 1,
                                                   "price_basis": "raw"}, "uses": ["display"]}]
        strategy = tmp_path / "strategy.json"
        strategy.write_text(json.dumps(spec))
        args = runner.argument_parser().parse_args(["--strategy", str(strategy)])
        _, _, config, _ = runner.resolve_configuration(args, panel)
        assert config["kdj_mode"] == "full"


@pytest.mark.parametrize("listed,delisted,status,expected", [
    ("1997-01-01", None, "known", [1, 1, 1]),
    ("2024-01-06", None, "known", [-1, 1, 1]),
    ("2024-01-10", None, "known", [-1, -1, -1]),
    ("1997-01-01", "2024-01-07", "known", [1, -1, -1]),
    ("1997-01-01", "2024-01-08", "known", [1, 1, -1]),
    (None, None, "unknown", [0, 0, 0]),
    ("1997-01-01", None, "unknown", [0, 0, 0]),
])
def test_membership_dates_need_not_be_in_price_calendar(listed, delisted, status, expected):
    from types import SimpleNamespace
    from strategy_adapter import _MetadataView
    days = ["2024-01-05", "2024-01-08", "2024-01-09"]
    security = {"security_id": SID, "market": "SSE", "list_date": listed,
                "delist_date": delisted, "membership_status": status}
    panel = SimpleNamespace(calendar=days, securities=[security])
    actual = S._membership_matrix(panel)[0].tolist()
    assert actual == expected
    metadata = _MetadataView([security])
    assert actual == [{"included": 1, "excluded": -1, "unknown": 0}[
        metadata.membership(SID, day)["status"]] for day in days]


def test_membership_interval_weekend_boundaries_do_not_expand_to_whole_calendar():
    from types import SimpleNamespace
    days = ["2024-01-05", "2024-01-08", "2024-01-09"]
    security = {"security_id": SID, "market": "SSE", "membership_intervals": [
        {"start": "2024-01-06", "end_exclusive": "2024-01-09", "status": "known"}]}
    assert S._membership_matrix(SimpleNamespace(calendar=days, securities=[security]))[0].tolist() == [0, 1, 0]
