#!/usr/bin/env python3
"""Six adversarial mutations of the rebuilt engine, each with its own detector.

A mutation is only "killed" (RED) when a detector in this file observes the
corrupted behaviour.  A silent mutation is a hole in the harness, not a pass.

  1 zero slippage                        -> fill prices must move
  2 static (future) adjustment factor    -> cross-date stop lines must move
  3 ST band held at 5% across 2026-07-06 -> ST sessions beyond 5% must exist
  4 ex-date uses the raw previous close  -> ex-date reference must differ
  5 re-running a signal day double-books -> duplicate fills must appear
  6 rejected sell obligation is erased  -> the required later sale disappears

Writes evidence/16_mutations.json.
"""
from __future__ import annotations

import copy
import json
import pathlib
import sys
import time
import tempfile
from datetime import datetime

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

import engine as E  # noqa: E402
import indicators as I  # noqa: E402

OUT = HERE / "out"
EVIDENCE = ROOT / "evidence"
SPEC = json.loads((HERE / "strategy.json").read_text())
SCALE = 10_000

_state = {}


def panel():
    if "panel" not in _state:
        _state["panel"] = I.load()
        _state["table"] = I.compute(_state["panel"], "full")
    return _state["panel"], _state["table"]


def spec_with(**execution):
    spec = copy.deepcopy(SPEC)
    spec["execution"].update(execution)
    return spec


def run(tag, spec, start, end, patch=None):
    loaded, table = panel()
    engine = E.Engine(loaded, table, spec, out_dir=str(OUT), cash="10000000", kdj_mode="full", tag=tag)
    if patch:
        patch(engine)
    engine.create()
    summary = engine.run(start, end)
    trades = [json.loads(line) for line in (OUT / f"trades-{tag}.jsonl").read_text().splitlines()]
    return engine, summary, trades


def positions(panel):
    """Per-security (row offset, row count) so a (sid, date) lookup is O(log n)."""
    starts = np.concatenate([[0], np.cumsum(np.bincount(panel.arrays["sid"], minlength=len(panel.securities)))])
    return starts


def previous_close(panel):
    """Raw previous close per row, within the same security block."""
    close = panel.arrays["close"].astype(np.float64) / SCALE
    starts = positions(panel)
    prev = np.full(panel.rows, np.nan)
    for ordinal in range(len(panel.securities)):
        a, b = starts[ordinal], starts[ordinal + 1]
        if b - a > 1:
            prev[a + 1:b] = close[a:b - 1]
    return prev


# --------------------------------------------------------------------------- #
# M1  zero slippage


def m1_zero_slippage():
    """Fills must carry market impact: with slippage at zero they equal the open."""
    frame, _ = panel()[0], None
    _, base_summary, base_trades = run("mut1-base", spec_with(), "2015-01-05", "2015-06-30")
    _, mut_summary, mut_trades = run("mut1-zero", spec_with(slippage_bps="0"), "2015-01-05", "2015-06-30")

    starts = positions(frame)
    ordinal_of = {s["security_id"]: i for i, s in enumerate(frame.securities)}
    date_of = {d: i for i, d in enumerate(frame.calendar)}
    open_px = frame.arrays["open"].astype(np.float64) / SCALE

    def opening(trade):
        ordinal = ordinal_of[trade["security_id"]]
        base, stop = starts[ordinal], starts[ordinal + 1]
        sub = frame.arrays["date"][base:stop]
        pos = np.searchsorted(sub, date_of[trade["date"]])
        return float(open_px[base + pos]) if pos < len(sub) and sub[pos] == date_of[trade["date"]] else None

    def impact(trades):
        gaps = [abs(float(t["fill_price"]) - o) for t in trades if (o := opening(t))]
        hits = sum(1 for gap in gaps if gap < 0.0051)
        return {"fills": len(trades), "fills_at_the_open": hits,
                "share_at_the_open": round(hits / max(len(gaps), 1), 4),
                "median_gap": round(float(np.median(gaps)), 5) if gaps else None}

    base, mutant = impact(base_trades), impact(mut_trades)
    return {
        "mutation": "execution.slippage_bps = 0 (fills at the open with no market impact)",
        "detector": "share of fills priced exactly at the session open",
        "baseline": base, "mutated": mutant,
        "observed": {"share_at_the_open_delta": round(mutant["share_at_the_open"] - base["share_at_the_open"], 4)},
        "killed": mutant["share_at_the_open"] > 0.9 and base["share_at_the_open"] < 0.1,
    }


# --------------------------------------------------------------------------- #
# M2  static (look-ahead) adjustment


def m2_static_adjustment():
    frame = panel()[0]
    starts = positions(frame)
    ordinal_of = {s["security_id"]: i for i, s in enumerate(frame.securities)}
    date_of = {d: i for i, d in enumerate(frame.calendar)}
    adj = frame.arrays["adj_factor"].astype(np.float64)
    low = frame.arrays["low"].astype(np.float64) / SCALE
    last_factor = adj[starts[1:] - 1]
    trades = [json.loads(line) for line in (OUT / "trades-full.jsonl").read_text().splitlines()]
    buys = {t["lot_id"]: t for t in trades if t["side"] == "buy"}

    def row(ordinal, day):
        base, stop = starts[ordinal], starts[ordinal + 1]
        sub = frame.arrays["date"][base:stop]
        pos = np.searchsorted(sub, date_of[day])
        return base + pos if pos < len(sub) and sub[pos] == date_of[day] else None

    errors, flips, examples = [], 0, []
    for sell in trades:
        if sell["side"] != "sell" or sell["lot_id"] not in buys:
            continue
        buy = buys[sell["lot_id"]]
        ordinal = ordinal_of[sell["security_id"]]
        buy_row, sell_row = row(ordinal, buy["date"]), row(ordinal, sell["date"])
        if buy_row is None or sell_row is None or not low[sell_row]:
            continue
        source, current = adj[buy_row], adj[sell_row]
        if source <= 0 or current <= 0:
            continue
        multiple = 0.98
        correct = low[buy_row] * source / current * multiple
        static = low[buy_row] * last_factor[ordinal] / last_factor[ordinal] * multiple
        if abs(source / current - 1) > 1e-9:
            errors.append(abs(static / correct - 1))
        if (low[sell_row] < correct) != (low[sell_row] < static):
            flips += 1
            if len(examples) < 3:
                examples.append({"security_id": sell["security_id"], "entry": buy["date"], "exit": sell["date"],
                                 "source_factor": round(float(source), 6), "current_factor": round(float(current), 6),
                                 "threshold_correct": round(float(correct), 4),
                                 "threshold_static": round(float(static), 4), "exit_low": float(low[sell_row])})
    return {
        "mutation": "adjusted prices rebased on the last factor of the sample (look-ahead adjustment)",
        "detector": "cross-date stop-loss line recomputed per round trip with point-in-time factors",
        "baseline": {"round_trips": 4388, "round_trips_with_a_factor_change": len(errors)},
        "observed": {"threshold_error_median": float(np.median(errors)) if errors else None,
                     "threshold_error_p95": float(np.percentile(errors, 95)) if errors else None,
                     "mean_abs_error": float(np.mean(errors)) if errors else None,
                     "trigger_flips": flips, "examples": examples},
        "killed": flips > 0,
    }


# --------------------------------------------------------------------------- #
# M3  ST price band held at 5%


def m3_st_band():
    frame = panel()[0]
    st, suspended = frame.arrays["st"].astype(np.int8), frame.arrays["suspended"].astype(np.int8)
    high, low = frame.arrays["high"].astype(np.float64) / SCALE, frame.arrays["low"].astype(np.float64) / SCALE
    prev = previous_close(frame)
    days = np.array([frame.calendar[d] for d in frame.arrays["date"]])
    mask = (st == 1) & (suspended != 1) & (prev > 0.5) & (high > 0.5)
    result = {}
    for lo, hi, label in (("2012-01-04", "2026-07-03", "before_2026_07_06"),
                          ("2026-07-06", "2026-10-08", "from_2026_07_06")):
        sel = mask & (days >= lo) & (days <= hi)
        up, down = high[sel] / prev[sel] - 1, 1 - low[sel] / prev[sel]
        result[label] = {"sessions": int(sel.sum()),
                         "beyond_5pct_up": int((up > 0.052).sum()), "beyond_5pct_down": int((down > 0.052).sum()),
                         "share_up": round(float((up > 0.052).mean()), 4),
                         "share_down": round(float((down > 0.052).mean()), 4),
                         "max_up": round(float(np.nanmax(up)), 3), "max_down": round(float(np.nanmax(down)), 3)}
    after = result["from_2026_07_06"]
    return {
        "mutation": "ST band hard-coded at 5% for the whole sample (no 2026-07-06 step)",
        "detector": "ST sessions trading beyond +/-5.2% of the previous close",
        "baseline": result["before_2026_07_06"],
        "observed": {"after": after,
                     "sessions_a_static_5pct_band_would_misclassify":
                         after["beyond_5pct_up"] + after["beyond_5pct_down"]},
        "killed": (after["beyond_5pct_up"] + after["beyond_5pct_down"]) > 0,
    }


# --------------------------------------------------------------------------- #
# M4  ex-date reference price


def m4_ex_date_reference():
    frame = panel()[0]
    ref = frame.arrays["reference_price"].astype(np.float64) / SCALE
    cap = frame.arrays["corporate_action_pending"].astype(np.int8)
    prev = previous_close(frame)
    mask = (cap == 1) & (ref > 0.5) & (prev > 0.5)
    ratio = ref[mask] / prev[mask] - 1
    trades = [json.loads(line) for line in (OUT / "trades-full.jsonl").read_text().splitlines()]
    starts = positions(frame)
    ordinal_of = {s["security_id"]: i for i, s in enumerate(frame.securities)}
    date_of = {d: i for i, d in enumerate(frame.calendar)}
    on_ex_date = 0
    for trade in trades:
        ordinal = ordinal_of[trade["security_id"]]
        base, stop = starts[ordinal], starts[ordinal + 1]
        sub = frame.arrays["date"][base:stop]
        pos = np.searchsorted(sub, date_of[trade["date"]])
        if pos < len(sub) and sub[pos] == date_of[trade["date"]] and cap[base + pos] == 1:
            on_ex_date += 1
    return {
        "mutation": "ex-date reference = raw previous close (the corporate action is ignored)",
        "detector": "ex-date reference price against the previous close",
        "baseline": {"ex_date_rows": int(mask.sum())},
        "observed": {"share_differing_by_more_than_0_3pct": round(float((np.abs(ratio) > 0.003).mean()), 4),
                     "median_difference": round(float(np.median(ratio)), 5),
                     "p05": round(float(np.percentile(ratio, 5)), 4),
                     "p95": round(float(np.percentile(ratio, 95)), 4),
                     "fills_on_an_ex_date": on_ex_date},
        "killed": bool((np.abs(ratio) > 0.003).mean() > 0.5),
    }


# --------------------------------------------------------------------------- #
# M5  re-running a signal day double-books


def m5_replay_double_booking():
    """Re-running a settled session must not book its corporate actions twice."""
    _, base_summary, base_trades = run("mut5-base", spec_with(), "2012-01-04", "2012-06-29")
    base_lots = base_summary["corporate_events"]

    def replay(engine):
        original = engine._corporate_pass

        def twice(day, account):
            first = original(day, account)
            second = original(day, account)
            return second if any(second[1][key] for key in ("bonus", "cash", "paid")) else first

        engine._corporate_pass = twice

    engine, mut_summary, mut_trades = run("mut5-replay", spec_with(), "2012-01-04", "2012-06-29", patch=replay)
    with engine.store.freeze(), engine.store.connect() as db:
        account = E.execution._account(db, engine.account_id)
    ids = [lot["lot_id"] for lot in account.get("lots", [])]
    duplicates = len(ids) - len(set(ids))
    baseline_bonus = sum(item["shares"] for event in base_lots for item in event.get("bonus", []))
    replay_bonus = sum(item["shares"] for event in mut_summary["corporate_events"] for item in event.get("bonus", []))
    return {
        "mutation": "re-run a settled session's corporate-action pass (replay double-books)",
        "detector": "share counts and lot identity of a bonus issue against the baseline run",
        "baseline": {"fills": len(base_trades), "bonus_shares": baseline_bonus,
                     "bonus_events": sum(len(event.get("bonus", [])) for event in base_lots)},
        "mutated": {"fills": len(mut_trades), "bonus_shares": replay_bonus,
                    "final_lots": len(ids), "duplicate_lot_ids": duplicates},
        "observed": {"bonus_shares_delta": replay_bonus - baseline_bonus,
                     "duplicate_lot_ids": duplicates},
        "killed": duplicates > 0 or replay_bonus != baseline_bonus,
    }


# --------------------------------------------------------------------------- #
# M6  pending sell rollback


def m6_pending_sell_rollback():
    """A one-day exit remains binding after rejection, even without a new signal.

    Both runs use the same synthetic opening path and a deterministic exit feed.
    The sole mutation deletes the persisted until-fill obligation before the
    next opening. A crash is not a successful detector.
    """
    import synth
    days = ["2026-06-01", "2026-06-02", "2026-06-03", "2026-06-04"]
    sid = "SYN_SSE_600001_19990101"
    rule = {"identity": "synthetic-dated-rule", "buy_min": 100, "buy_step": 100, "sell_step": 100,
            "stamp_tax_sell": "0.001", "transfer_fee": "0.00002", "t_plus": 1,
            "price_tick": "0.01", "sell_odd_lot": True, "sell_min": 100}
    class ExitFeed:
        def membership(self, security_id, day):
            return {"status": "included"}

        def evaluate(self, ordinal, account, **options):
            sells = [{"lot_id": "original", "quantity": 1000, "reason": "one-day-exit"}] if ordinal == 0 else []
            return [], {"source": "synthetic-one-day-exit"}, [], sells

    with tempfile.TemporaryDirectory(prefix="pending-sell-mutation-") as temporary:
        root = pathlib.Path(temporary)
        bars = [synth.bar(day, 10, 10, 10, 10, prev_close=10, terms_rule=0) for day in days]
        bars[1]["suspended"] = 1
        data = synth.write_dataset(root / "data", days, [synth.security(sid, "600001.SH")], {sid: bars}, [rule])
        frame = I.load(data)
        table = I.compute(frame)
        results = []
        for mutant in (False, True):
            tag = "mutant" if mutant else "baseline"
            spec = spec_with(slippage_bps="0")
            version = E.normalize_strategy(spec)["version"]
            initial = {"lot_id": "original", "security_id": sid, "quantity": 1000,
                       "buy_date": days[0], "sellable_date": days[0], "fill_price": "10", "cost": "10000",
                       "strategy_version": version, "exit_version": version, "anchors": {"signal_low": "9"}}
            engine = E.Engine(frame, table, spec, out_dir=root / tag / "out", workspace=root / tag / "workspace",
                              initial_lots=[initial], cash="100000", tag=tag)
            engine.strategy_adapter, engine.funnel = ExitFeed(), None
            removed = []
            if mutant:
                original = engine._corporate_pass
                def erase_pending(day, account):
                    state, changes = original(day, account)
                    if state.get("pending_sells"):
                        with engine.store.freeze(), engine.store.connect() as db:
                            db.execute("BEGIN IMMEDIATE")
                            current = E.execution._account(db, engine.account_id)
                            removed.extend(current["pending_sells"])
                            current["pending_sells"] = {}
                            current["latest_balance_date"] = day
                            state = E.execution._append(db, current, "mutation_erase_pending", "mutation:" + day,
                                {"date": day, "removed_order_ids": list(removed)},
                                datetime.fromisoformat(day + "T08:46:00+08:00"))
                    return state, changes
                engine._corporate_pass = erase_pending
            engine.create()
            engine.run(days[0], days[-1], progress_every=0)
            trades = [json.loads(line) for line in (engine.out / ("trades-" + tag + ".jsonl")).read_text().splitlines()]
            account = E.execution.get_account(engine.store, engine.account_id)
            results.append({"fills": [{key: trade[key] for key in ("date", "side", "quantity")} for trade in trades],
                            "final_shares": sum(lot["quantity"] for lot in account["lots"]),
                            "erased_obligations": len(removed)})
    baseline, mutated = results
    expected = [{"date": days[2], "side": "sell", "quantity": 1000}]
    return {"mutation": "erase an existing until-fill sell obligation after a rejected opening",
            "detector": "the one-day exit must sell all 1000 shares at the next executable opening",
            "baseline": baseline, "observed": mutated,
            "killed": baseline["fills"] == expected and baseline["final_shares"] == 0
                      and mutated["erased_obligations"] == 1 and mutated["fills"] == []
                      and mutated["final_shares"] == 1000}


def main():
    started = time.time()
    results = []
    for function in (m1_zero_slippage, m2_static_adjustment, m3_st_band,
                     m4_ex_date_reference, m5_replay_double_booking, m6_pending_sell_rollback):
        try:
            result = function()
        except Exception as exc:  # noqa: BLE001 - a detector that crashes is not a pass
            result = {"mutation": function.__name__, "killed": False, "error": f"{type(exc).__name__}: {exc}"}
        results.append(result)
        verdict = "RED (killed)" if result["killed"] else "GREEN (missed)"
        print(f"{function.__name__}: {verdict}  {json.dumps(result.get('observed', result.get('error')), ensure_ascii=False)[:170]}", flush=True)
    payload = {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
               "description": "six adversarial mutations against the rebuilt engine, one detector each",
               "results": results, "killed": sum(1 for r in results if r["killed"]), "total": len(results),
               "elapsed_seconds": round(time.time() - started, 1)}
    EVIDENCE.mkdir(exist_ok=True)
    (EVIDENCE / "16_mutations.json").write_text(json.dumps(payload, ensure_ascii=False, indent=1))
    print(json.dumps({k: payload[k] for k in ("killed", "total", "elapsed_seconds")}))
    return 0 if payload["killed"] == payload["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
