"""Verify readable trading-report tables against the actual simulated fill and cash ledgers."""
from collections import Counter, defaultdict
import csv
from decimal import Decimal
import hashlib
import io
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np
import pytest

from lqw.research_report_trades import write_trading_evidence
from test_daily_verified_workflow import workflow, run


def report(folder, tag, panel):
    buffer = io.BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        stats = write_trading_evidence(archive, "策略/基础策略", folder, tag=tag, panel_dir=panel)
    tables = {}
    with ZipFile(buffer) as archive:
        for name, path in stats["files"].items():
            raw = archive.read(path)
            assert raw.startswith(b"\xef\xbb\xbf")
            reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
            tables[name] = list(reader)
            assert reader.fieldnames and len(tables[name]) == stats["counts"][name]
    return stats, tables


def reconcile(folder, tag, tables):
    originals = [json.loads(line) for line in (folder / f"trades-{tag}.jsonl").read_text().splitlines()]
    assert len(originals) == len(tables["fills"])
    changes = defaultdict(Decimal)
    for fee_row, source in zip(tables["fills"], originals, strict=True):
        original_fees = source["fees"]
        assert fee_row["成交编号"] == source["fill_id"] and fee_row["证券标识"] == source["security_id"]
        assert fee_row["证券代码"] == source["code"] and fee_row["委托编号"] == source["order_id"]
        assert int(fee_row["成交数量（股）"]) == source["quantity"]
        assert fee_row["模拟成交价（元）"] == source["fill_price"] and fee_row["成交额（元）"] == source["notional"]
        assert [fee_row[k] for k in ["佣金（元）", "过户费（元）", "印花税（元）"]] == [
            original_fees[k] for k in ["commission", "transfer_fee", "stamp_tax"]]
        total = sum(Decimal(v) for v in original_fees.values())
        notional = Decimal(source["notional"])
        assert Decimal(fee_row["费用合计（元）"]) == total
        movement = (notional if source["side"] == "sell" else -notional) - total
        assert Decimal(fee_row["现金净收付（元）"]) == movement
        changes[source["date"]] += movement
    for action in tables["corporate"]:
        if action["已付分红或退市结算收入（元）"]:
            changes[action["记录日期"]] += Decimal(action["已付分红或退市结算收入（元）"])
    current = Decimal(str(json.loads((folder / "run_manifest.json").read_text())["initial_cash"]))
    for row in tables["ledger"]:
        current += changes[row["交易日期"]]
        assert Decimal(row["收盘现金（元）"]) == current
    return current


def test_generated_two_fill_run_uses_each_booked_price_fee_and_cash_day(workflow):
    args, panel, out = workflow
    with np.load(panel / "bars.npz") as source:
        bars = {key: source[key] for key in source.files}
    bars["volume"][:] = 1_000_000 * 10_000
    np.savez_compressed(panel / "bars.npz", **bars)
    m = json.loads((panel / "manifest.json").read_text())
    m["files_sha256"]["bars.npz"] = hashlib.sha256((panel / "bars.npz").read_bytes()).hexdigest()
    (panel / "manifest.json").write_text(json.dumps(m))
    result = run(args)
    assert result.returncode == 0, result.stderr
    stats, tables = report(out, "run", panel)
    assert not stats["missing_sources"] and stats["counts"]["ledger"] == 5
    assert stats["participant_ids"] == ["S1"] and stats["security_ids"] == ["S1"]
    assert [x["方向"] for x in tables["fills"]] == ["买入", "卖出"]
    assert {r["证券代码"] for r in tables["security_evidence"]} == {"000001.SZ"}
    assert reconcile(out, "run", tables) < 10000
    assert set(x["阶段"] for x in tables["orders"]) == {"冻结委托", "执行结果"}


def test_original_f01_run_sixty_fills_daily_cash_including_corporate_events():
    root = Path(__file__).resolve().parents[1] / "local-data"
    folder, tag = root / "backtest-2025", "F01_BP_2025"
    if not (folder / f"trades-{tag}.jsonl").is_file():
        pytest.skip("本项历史复验需要本机冻结的 F01_BP_2025 存档")
    stats, tables = report(folder, tag, root / "current")
    assert stats["counts"]["fills"] == 60 and len(tables["ledger"]) == 243
    assert Counter(row["方向"] for row in tables["fills"]) == {"买入": 32, "卖出": 28}
    for direction, gross, commission, tax in [("买入", "8775835.00", "877.60", "0"), ("卖出", "7794815.00", "779.49", "3897.44")]:
        rows = [r for r in tables["fills"] if r["方向"] == direction]
        for field, expected in [("成交额（元）", gross), ("佣金（元）", commission), ("印花税（元）", tax), ("过户费（元）", "0")]:
            assert sum(Decimal(r[field]) for r in rows) == Decimal(expected)
    assert reconcile(folder, tag, tables) == Decimal("90402.43")
    assert len([r for r in tables["orders"] if r["原件原因"] == "limit_down_no_queue_evidence"]) == 18
    assert any(r["阶段"] == "计划排除" and r["原件原因"] == "position_slots_full" for r in tables["orders"])
    assert len([r for r in tables["orders"] if r["阶段"] == "成交量限制"]) == 11
    assert any(r["阶段"] == "最终候选" and r["最终候选名次"] == "1" for r in tables["security_evidence"])
    assert any(r["阶段"] == "收盘持仓" for r in tables["security_evidence"])


def test_empty_and_missing_inputs_report_header_only_or_unknown_amount(tmp_path):
    (tmp_path / "trades-run.jsonl").write_text("")
    stats, tables = report(tmp_path, "run", None)
    assert tables["fills"] == [] and stats["counts"]["ledger"] == 0
    assert "trades-run.jsonl" not in stats["missing_sources"] and "daily-run.jsonl" in stats["missing_sources"]
    trade = {"date": "2025-03-03", "security_id": "EXAMPLE", "quantity": 100, "notional": "120.00",
             "side": "buy", "fees": {"commission": "5.00"}, "fill_id": "unknown-extra-fees"}
    (tmp_path / "trades-run.jsonl").write_text(json.dumps(trade) + "\n")
    _, tables = report(tmp_path, "run", None)
    row = tables["fills"][0]
    assert row["佣金（元）"] == "5.00" and not row["印花税（元）"] and not row["费用合计（元）"]
    assert not row["现金净收付（元）"] and not row["证券名称"] and not row["证券代码"]
