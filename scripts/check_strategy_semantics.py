"""Verify the approved synthetic MA rule against frozen-app records.

The driver only queues the known fixture. Signal expectations and cash/share
reconciliation use raw synthetic bars and arithmetic, not the strategy engine.
"""
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lqw.store import Store, digest
from lqw.data import make_demo_snapshot


def main():
    app = ROOT / "dist/Local Quant Workbench.app"
    manifest = json.loads((app / "Contents/Resources/build-manifest.json").read_text())
    workspace = ROOT / "workspaces" / ("策略含义逐日核对-" + uuid.uuid4().hex[:10])
    store = Store(workspace)
    report_path = ROOT / "evidence/round2/strategy-semantic-frozen-check.json"
    report = {"schema": "lqw-strategy-semantic-frozen-check-v1", "status": "running",
        "source_sha256": manifest["source_sha256"], "package_manifest_sha256": hashlib.sha256(
            (app / "Contents/Resources/build-manifest.json").read_bytes()).hexdigest(),
        "workspace": str(workspace), "user_authorization_reference": "2026-10-07-713367102-choice-2B",
        "fixture": "DEMO_SH, strict close > 20-session mean including T, target 50%, next open, long only",
        "model_requests": 0, "model_output_executed": False, "new_independent_reviewer": False,
        "steps": []}

    def save():
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")

    env = {k: v for k, v in os.environ.items() if k in {"HOME", "TMPDIR", "LANG", "USER", "LOGNAME"}}
    env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"

    def run(kind, payload):
        task = store.enqueue(kind, payload)
        result = subprocess.run([str(app / "Contents/MacOS/LocalQuantWorkbench"), "--workspace",
            str(workspace), "--worker", "--once", "--no-browser"], cwd="/private/tmp", env=env,
            capture_output=True, timeout=90)
        current = store.task(task["id"])
        report["steps"].append({"task_id": task["id"], "kind": kind, "exit_code": result.returncode,
                                "status": current["status"], "error": current.get("error")})
        save()
        assert result.returncode == 0 and current["status"] == "succeeded"
        return current["result"]

    save()
    demo = run("demo", {})
    spec = {"strategy": {"kind": "moving_average", "lookback": 20,
        "weights": {"DEMO_SH": "0.5"}, "price_basis": "raw"}, "initial_cash": "100000",
        "commission_rate": "0.0003", "minimum_commission": "5", "slippage_bps": "10",
        "max_participation": "0.01"}
    strategy = store.add_document("strategy", {"name": "已授权均线样例逐日核对", "spec": spec,
        "description": "人工已明确的合成测试规格；不是模型自动采用。"})
    done = run("backtest", {"strategy_id": strategy["id"], "snapshot_id": demo["snapshot_id"], "parameters": {}})
    document = store.get_document(done["id"])
    result = document["result"]
    assert document["provenance"] == manifest and result["evidence"] == "synthetic"
    snapshot = make_demo_snapshot()
    assert demo["snapshot_id"] == snapshot["id"]
    rows = {row["date"]: row for row in snapshot["bars"] if row["security_id"] == "DEMO_SH"}
    days = snapshot["calendar"]
    closes = [Decimal(rows[day]["close"]) for day in days]
    expected = {day: (Decimal("0.5") if i >= 19 and closes[i] * 20 > sum(closes[i-19:i+1])
                      else Decimal(0)) for i, day in enumerate(days)}
    assert len(result["signals"]) == len(days)
    for signal in result["signals"]:
        assert signal["rebalance"] is True and set(signal["weights"]) == {"DEMO_SH"}
        assert Decimal(signal["weights"]["DEMO_SH"]) == expected[signal["date"]]
    next_day = dict(zip(days[:-1], days[1:], strict=True))
    orders = {row["id"]: row for row in result["orders"]}
    for order in orders.values():
        assert order["security_id"] == "DEMO_SH"
        assert order["execution_date"] == next_day[order["decision_date"]]
        assert Decimal(order["reference_close"]) == Decimal(rows[order["decision_date"]]["close"])
        if order["side"] == "buy":
            assert expected[order["decision_date"]] == Decimal("0.5")
            assert order["quantity"] >= 100 and order["quantity"] % 100 == 0
        else:
            assert order["side"] == "sell" and order["quantity"] > 0

    cents = lambda value: value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    grouped = defaultdict(list)
    for fill in result["fills"]:
        order = orders[fill["order_id"]]
        assert order["status"] == "filled" and fill["quantity"] == order["quantity"]
        assert fill["date"] == order["execution_date"] and fill["side"] == order["side"]
        opening = Decimal(rows[fill["date"]]["open"])
        expected_price = cents(opening * (Decimal("1.001") if fill["side"] == "buy" else Decimal("0.999")))
        notional = cents(expected_price * fill["quantity"])
        assert Decimal(fill["open_price"]) == opening and Decimal(fill["price"]) == expected_price
        assert Decimal(fill["notional"]) == notional
        fees = {"commission": cents(max(Decimal(5), notional * Decimal("0.0003"))),
                "transfer_fee": cents(notional * Decimal("0.00001")),
                "stamp_tax": cents(notional * Decimal("0.001")) if fill["side"] == "sell" else Decimal(0)}
        assert {key: Decimal(value) for key, value in fill["fees"].items()} == fees
        if fill["side"] == "buy":
            assert notional + sum(fees.values()) <= Decimal(order["budget"])
        grouped[fill["date"]].append(fill)
    assert {row["id"] for row in orders.values() if row["status"] == "filled"} == {
        fill["order_id"] for fill in result["fills"]}
    cash, shares = Decimal(100000), 0
    weight_differences = []
    for day, curve in zip(days, result["equity_curve"], strict=True):
        assert curve["date"] == day
        for fill in grouped[day]:
            fee = sum(Decimal(v) for v in fill["fees"].values())
            if fill["side"] == "buy":
                cash -= Decimal(fill["notional"]) + fee
                shares += fill["quantity"]
            else:
                cash += Decimal(fill["notional"]) - fee
                shares -= fill["quantity"]
        market = cents(Decimal(rows[day]["close"]) * shares)
        assert cash >= 0 and shares >= 0
        assert Decimal(curve["cash"]) == cash and Decimal(curve["market_value"]) == market
        assert Decimal(curve["equity"]) == cash + market
        assert curve["positions"] == ({"DEMO_SH": shares} if shares else {})
        if grouped[day] and shares:
            actual_weight = market / (cash + market)
            if actual_weight != Decimal("0.5"):
                weight_differences.append({"date": day, "actual_close_weight": str(actual_weight)})
    assert result["fills"] and any(fill["side"] == "sell" for fill in result["fills"])
    assert weight_differences
    report.update(status="passed", checked_at_utc=datetime.now(timezone.utc).isoformat(),
        run_id=document["id"], snapshot_id=snapshot["id"], strategy_id=strategy["id"], spec=spec,
        result_sha256=digest(result), signals_checked=len(result["signals"]),
        warmup_cash_days=19, positive_signal_days=sum(v > 0 for v in expected.values()),
        cash_target_days=sum(v == 0 for v in expected.values()), orders_checked=len(orders),
        fills_checked=len(result["fills"]), cash_share_equity_days_checked=len(days),
        actual_weight_not_exactly_target_examples=weight_differences[:3],
        end_equity=str(cash + market), remaining_tasks=[t["id"] for t in store.tasks()
            if t["status"] in {"queued", "running"}])
    save()
    print(json.dumps({key: report[key] for key in ("status", "source_sha256", "signals_checked",
        "orders_checked", "fills_checked", "cash_share_equity_days_checked", "end_equity")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
