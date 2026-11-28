"""Compare two independent runs using current, hash-bound run directories.

Each directory contains run_manifest.json and files.daily (JSONL date/equity).
The manifest declares origin, execution_mode, initial_cash, start/end, calendar,
strategy_sha256, execution_config_sha256, data_sha256, code_sha256 and run_id.
Every files entry is {"path": "relative/path", "sha256": "..."}.

Win rate uses files.closed_trades under closed_position_net_pnl_v1: one record
per completely closed position, including position_id, open_date, close_date,
buy_notional, sell_notional, fees, cash_distributions, dividend_tax and net_pnl.
All fees and distributions belong to that position, including payments after
closing. Missing or differently defined win-rate evidence cannot pass.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter
from datetime import date
from decimal import Decimal
from pathlib import Path

WIN_RATE_RULE = "closed_position_net_pnl_v1"
DEFAULT_TOLERANCES = {"total_return": Decimal("0.1"), "max_drawdown": Decimal("0.1"),
                      "win_rate": Decimal("0.5")}


def decimal(value, name):
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError(f"{name}: 数值必须有限")
    return result


def day(value):
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError(f"日期格式应为 YYYY-MM-DD: {value}")
    return value


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_verified_bytes(directory, entry):
    path = (directory / entry["path"]).resolve()
    if not path.is_relative_to(directory.resolve()):
        raise ValueError("运行证据必须位于本次运行目录")
    content = path.read_bytes()
    if digest(content) != entry["sha256"]:
        raise ValueError(f"文件与本次清单哈希不一致: {path.name}")
    return content


def read_file(directory, entry):
    content = read_verified_bytes(directory, entry)
    return [json.loads(line) for line in content.decode("utf-8").splitlines() if line.strip()]


def nav_metrics(nav, initial_cash):
    """Include opening cash in the high-water mark, including a first-day loss."""
    peak = initial_cash
    drawdown = Decimal(0)
    for value in nav.values():
        peak = max(peak, value)
        drawdown = max(drawdown, (peak - value) / peak)
    return {"total_return": next(reversed(nav.values())) / initial_cash - 1,
            "max_drawdown": drawdown}


def win_metrics(rows, start, end):
    identities = set()
    winners = 0
    for row in rows:
        identity = row["position_id"]
        if not identity or identity in identities:
            raise ValueError("已平仓仓位编号缺失或重复")
        identities.add(identity)
        opened, closed = day(row["open_date"]), day(row["close_date"])
        if not start <= opened <= closed <= end:
            raise ValueError(f"已平仓仓位日期不在运行窗口: {identity}")
        values = {key: decimal(row[key], key) for key in
                  ("buy_notional", "sell_notional", "fees", "cash_distributions", "dividend_tax")}
        if any(v < 0 for v in values.values()):
            raise ValueError(f"仓位收支分项不能为负: {identity}")
        pnl = values["sell_notional"] - values["buy_notional"] - values["fees"] + values["cash_distributions"] - values["dividend_tax"]
        if pnl != decimal(row["net_pnl"], "net_pnl"):
            raise ValueError(f"仓位净盈亏与成交/分红/费用不相符: {identity}")
        winners += pnl > 0
    return {"win_rate": Decimal(winners) / len(rows) if rows else None,
            "closed_positions": len(rows), "winning_positions": winners}


def load_run(directory):
    directory = Path(directory)
    manifest_path = directory / "run_manifest.json"
    body = manifest_path.read_bytes()
    manifest = json.loads(body)
    for key in ("run_id", "origin", "execution_mode", "initial_cash", "start", "end", "calendar", "files"):
        if key not in manifest:
            raise ValueError(f"运行清单缺少 {key}")
    for key in ("strategy_sha256", "execution_config_sha256", "data_sha256", "code_sha256"):
        if not re.fullmatch(r"[0-9a-f]{64}", str(manifest.get(key, ""))):
            raise ValueError(f"运行清单缺少有效的 {key}")
    grouping = manifest.get("position_grouping")
    if not isinstance(grouping, str) or not grouping.strip():
        raise ValueError("运行清单缺少非空的仓位归并口径 position_grouping")
    initial = decimal(manifest["initial_cash"], "initial_cash")
    if initial <= 0:
        raise ValueError("initial_cash 必须为正数")
    start, end = day(manifest["start"]), day(manifest["end"])
    calendar = [day(d) for d in manifest["calendar"]]
    if not calendar or calendar != sorted(set(calendar)) or start != calendar[0] or end != calendar[-1]:
        raise ValueError("交易日清单必须完整、按日期递增，并与起止交易日一致")
    for entry in manifest["files"].values():
        read_verified_bytes(directory, entry)
    rows = read_file(directory, manifest["files"]["daily"])
    if [r["date"] for r in rows] != calendar:
        raise ValueError("逐日净值存在缺日、多日、重复日期或顺序不符")
    nav = {r["date"]: decimal(r["equity"], "equity") for r in rows}
    if any(value < 0 for value in nav.values()):
        raise ValueError("净值不能为负数")
    metrics = nav_metrics(nav, initial)
    win_issue = None
    if "closed_trades" not in manifest["files"]:
        win_issue = "缺少逐笔已平仓净盈亏清单"
    elif manifest.get("win_rate_rule") != WIN_RATE_RULE:
        win_issue = "胜率计算规则不同或未声明"
    elif manifest.get("closed_trades_complete") is not True:
        win_issue = "未确认已平仓清单涵盖全部仓位及其分红、税费"
    else:
        metrics.update(win_metrics(read_file(directory, manifest["files"]["closed_trades"]), start, end))
        if metrics["win_rate"] is None:
            win_issue = "没有已平仓仓位，胜率不可计算"
    metrics.setdefault("win_rate", None)
    return {"manifest": manifest, "manifest_sha256": digest(body), "initial_cash": initial,
            "nav": nav, "metrics": metrics, "win_issue": win_issue}


def trade_signatures(directory, run):
    manifest = run["manifest"]
    if "trades" not in manifest["files"]:
        raise ValueError("缺少逐笔成交，无法核对买卖日期、方向和数量")
    result, identities = Counter(), set()
    for row in read_file(Path(directory), manifest["files"]["trades"]):
        code = str(row.get("code", "")).replace(".XSHG", ".SH").replace(".XSHE", ".SZ")
        if not re.fullmatch(r"[0-9]{6}\.(SH|SZ)", code):
            raise ValueError("逐笔成交缺少明确的沪深证券代码")
        date_value = day(row["date"])
        amount = decimal(row["quantity"], "quantity")
        if date_value not in manifest["calendar"] or row["side"] not in {"buy", "sell"} or amount <= 0 or amount != int(amount):
            raise ValueError("成交日期、方向或数量不合法")
        identity = row.get("fill_id") or row.get("trade_id") or row.get("native_trade_id")
        if not identity or identity in identities:
            raise ValueError("实际成交编号缺失或重复")
        identities.add(identity)
        result[(date_value, code, row["side"], int(amount))] += 1
    return result


def compare_trades(local_dir, reference_dir, local, reference):
    left, right = trade_signatures(local_dir, local), trade_signatures(reference_dir, reference)
    def differences(values):
        return [{"date": key[0], "code": key[1], "side": key[2], "quantity": key[3], "count": count}
                for key, count in sorted(values.items())]
    return {"pass": left == right, "rule": "each_fill_date_security_side_quantity_exact",
            "local_fill_count": sum(left.values()), "reference_fill_count": sum(right.values()),
            "only_local": differences(left - right), "only_reference": differences(right - left)}


def compare_runs(local_dir, reference_dir, *, return_pp="0.1", drawdown_pp="0.1", win_rate_pp="0.5"):
    tolerances = {"total_return": decimal(return_pp, "return_pp"),
                  "max_drawdown": decimal(drawdown_pp, "drawdown_pp"),
                  "win_rate": decimal(win_rate_pp, "win_rate_pp")}
    if any(value < 0 for value in tolerances.values()):
        raise ValueError("容差不能为负数")
    result = {"purpose": "independent_strategy_acceptance", "pass": False,
              "verdict": "INCOMPLETE", "issues": [], "metrics": {},
              "tolerances_percentage_points": {key: str(value) for key, value in tolerances.items()},
              "runs": {"local": str(Path(local_dir).resolve()), "reference": str(Path(reference_dir).resolve())}}
    try:
        local, reference = load_run(local_dir), load_run(reference_dir)
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError) as error:
        result["issues"].append(str(error))
        return result
    runs = (("local", local, "tushare"), ("reference", reference, "joinquant"))
    for label, run, origin in runs:
        manifest = run["manifest"]
        result["runs"][label] = {"directory": result["runs"][label], "run_id": manifest["run_id"],
                                 "manifest_sha256": run["manifest_sha256"], "origin": manifest["origin"],
                                 "data_sha256": manifest["data_sha256"], "code_sha256": manifest["code_sha256"]}
        if manifest["origin"] != origin:
            result["issues"].append(f"{label}: 数据来源须为 {origin}")
        if manifest["execution_mode"] != "independent" or manifest.get("postprocessed", False):
            result["issues"].append(f"{label}: 固定订单回放或事后调整不能用于独立运行验收")
        if run["win_issue"]:
            result["issues"].append(f"{label}: {run['win_issue']}")
    for key in ("start", "end", "calendar", "strategy_sha256", "execution_config_sha256", "position_grouping"):
        if local["manifest"][key] != reference["manifest"][key]:
            result["issues"].append(f"两次运行的 {key} 不一致")
    if local["initial_cash"] != reference["initial_cash"]:
        result["issues"].append("两次运行的初始本金不一致")
    try:
        result["trades"] = compare_trades(local_dir, reference_dir, local, reference)
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError) as error:
        result["issues"].append(str(error))
    for key, tolerance in tolerances.items():
        left, right = local["metrics"][key], reference["metrics"][key]
        difference = abs(left - right) * 100 if left is not None and right is not None else None
        result["metrics"][key] = {"local": str(left) if left is not None else None,
                                  "reference": str(right) if right is not None else None,
                                  "difference_percentage_points": str(difference) if difference is not None else None,
                                  "pass": difference is not None and difference <= tolerance}
    if result["issues"]:
        return result
    result["pass"] = all(m["pass"] for m in result["metrics"].values()) and result["trades"]["pass"]
    result["verdict"] = "PASS" if result["pass"] else "FAIL"
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local-run", type=Path, required=True)
    parser.add_argument("--reference-run", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--return-pp", default="0.1")
    parser.add_argument("--drawdown-pp", default="0.1")
    parser.add_argument("--win-rate-pp", default="0.5")
    args = parser.parse_args(argv)
    try:
        result = compare_runs(args.local_run, args.reference_run, return_pp=args.return_pp,
                              drawdown_pp=args.drawdown_pp, win_rate_pp=args.win_rate_pp)
    except (ValueError, ArithmeticError) as error:
        result = {"purpose": "independent_strategy_acceptance", "pass": False,
                  "verdict": "INCOMPLETE", "issues": [str(error)]}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["pass"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
