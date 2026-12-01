#!/usr/bin/env python3
"""Run the rebuilt engine over a date window and write the performance report.

Usage
  python rebuild/run_backtest.py --start 2012-01-04 --end 2026-09-30 --tag full
  python rebuild/run_backtest.py --start 2012-01-04 --end 2012-04-23 --tag legacy-window
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
import time
import uuid
from copy import deepcopy
from decimal import Decimal

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

import engine as E  # noqa: E402
import indicators as I  # noqa: E402
import run_results as R  # noqa: E402


def metrics(curve, benchmark=None, risk_free=0.02, initial_cash=None):
    equity, dates = [], []
    for row in curve:
        if row.get("equity") is not None:
            equity.append(float(row["equity"]))
            dates.append(row["date"])
    if not equity:
        return {"sessions": len(dates)}
    values = np.array(equity)
    initial = float(initial_cash) if initial_cash is not None else values[0]
    returns = values[1:] / values[:-1] - 1
    span = (np.datetime64(dates[-1]) - np.datetime64(dates[0])).astype(int)
    years = max(span / 365.25, 1e-9)
    cagr = (values[-1] / initial) ** (1 / years) - 1 if initial > 0 and span > 0 else None
    peak = np.maximum.accumulate(np.r_[initial, values])[1:]
    drawdown = values / peak - 1
    volatility = float(np.std(returns, ddof=1) * np.sqrt(252)) if len(returns) > 1 else None
    sharpe = float((np.mean(returns) - risk_free / 252) / np.std(returns, ddof=1) * np.sqrt(252)) if len(returns) > 1 and np.std(returns) > 0 else None
    result = {"sessions": len(values), "start": dates[0], "end": dates[-1],
              "initial": initial, "final": float(values[-1]),
              "total_return": float(values[-1] / initial - 1), "cagr": cagr,
              "max_drawdown": float(-drawdown.min()), "volatility": volatility, "sharpe": sharpe,
              "positive_days": int((returns > 0).sum()), "negative_days": int((returns < 0).sum())}
    if benchmark:
        index = np.array([value for day, value in benchmark if dates[0] <= day <= dates[-1]], dtype=float)
        observed_dates = [day for day, value in benchmark if dates[0] <= day <= dates[-1]]
        if observed_dates == dates and len(index) > 2:
            result["benchmark"] = {"name": "CSI300", "start": float(index[0]), "end": float(index[-1]),
                                   "total_return": float(index[-1] / index[0] - 1),
                                   "max_drawdown": float(-(index / np.maximum.accumulate(index) - 1).min()),
                                   "basis": "price_index"}
            if len(index) == len(values):
                result["benchmark"]["excess_return"] = result["total_return"] - result["benchmark"]["total_return"]
    if "benchmark" not in result:
        result["benchmark_missing_reason"] = "沪深300价格指数缺少与本次回测完全一致的交易日序列"
    return result


def load_benchmark():
    path = HERE / "ref" / "benchmark_csi300.json"
    if path.exists():
        payload = json.loads(path.read_text())
        rows = payload["rows"] if isinstance(payload, dict) else payload
        return [(row["date"], float(row["close"])) for row in rows]
    return None


def argument_parser():
    parser = argparse.ArgumentParser()
    parser.add_argument("--opening-prints", help="经Tushare分钟成交原件核验的开盘无流动性记录")
    parser.add_argument("--registered-inputs", action="store_true", help="登记策略按当日已核实的字段依赖准备输入")
    parser.add_argument("--research-window", nargs=3, metavar=("START", "END", "VERSION"),
                        help="已命名的回顾观察时段，仅在该时段允许产生新风险信号")
    parser.add_argument("--start", default="2012-01-04")
    parser.add_argument("--end", default="2026-09-30")
    parser.add_argument("--tag", default="full")
    parser.add_argument("--cash", default="10000000")
    parser.add_argument("--strategy", type=pathlib.Path, default=HERE / "strategy.json",
                        help="完整策略JSON；支持BBI、动量、均线、因子组合和Python策略")
    parser.add_argument("--kdj-mode", default=None, choices=["full", "window_restart_50"])
    parser.add_argument("--fill-model", default=None, choices=["full", "capped"],
                        help="默认聚宽口径按全天成交量限制；历史研究口径沿用full")
    parser.add_argument("--participation", default=None,
                        help="成交量比例：聚宽口径默认1；其他口径默认0.05")
    parser.add_argument("--exit-policy", default="frozen_close", choices=["frozen_close", "legacy"])
    parser.add_argument("--dividend-tax", default=None, choices=["none", "jq"],
                        help="jq=聚宽固定扣20%%，现金和送股在除权日可用；none=原税前研究口径")
    parser.add_argument("--quantity-mode", default="native", choices=["native", "jq_100"],
                        help="native=数据中的交易单位；jq_100=100股步长，科创最低200股，清仓允许碎股")
    parser.add_argument("--fractional-shares", default=None, choices=["require_evidence", "account_nearest"],
                        help="送转零碎股：要求实收证据，或按账户总数四舍五入后分配到批次；聚宽对照默认后者")
    parser.add_argument("--delisting-policy", default=None, choices=["require_evidence", "last_close_cash"],
                        help="退市：要求后续权益证据，或按最后已知收盘价无费模拟结算；聚宽对照默认后者")
    parser.add_argument('--rebalance-at-open', action='store_true', help='前日状态 selected/ rebalance 形成次日开盘等权目标；真实卖出所得可用于买入')
    parser.add_argument('--history-calendar-window', type=int, default=None, help='先取最近 N 个交易日，再剔除停牌并应用策略历史长度')
    parser.add_argument("--out", default=str(HERE / "out"))
    parser.add_argument("--data", default=None)
    parser.add_argument("--codes-file", default=None, help="6-digit+market codes (e.g. 600000.SH) to restrict the universe")
    parser.add_argument("--point-in-time-mode", default="latest_exploration",
                        choices=["latest_exploration", "historical_as_of"],
                        help="本引擎只执行最新日线业务日期探索；严格历史时点须走支持该合同的引擎")
    parser.add_argument("--jq-parity", action="store_true", help="聚宽口径：7.5bp滑点、佣金万一最低5元、卖出印花税0.05%%、无过户费、固定20%%分红税；数量模式须另行指定")
    parser.add_argument("--zero-costs", action="store_true", help="zero commission, stamp tax, transfer fee and slippage (platform parity P0)")
    parser.add_argument("--formal", action="store_true", help="正式模式：只接受绑定当前冻结数据、策略、执行配置和源码的 VERIFIED 预检")
    parser.add_argument("--preflight-only", action="store_true", help="只生成数据需求与预检，不创建 Engine、不计算指标")
    parser.add_argument("--preflight-report", type=pathlib.Path, default=None, help="正式模式绑定的预检报告")
    parser.add_argument("--resume", action="store_true", help="从最近完整交易日保存点继续；要求输入、策略和源码不变")
    parser.add_argument("--checkpoint-every", type=int, default=50, help="每多少个完整交易日保存一次进度（默认50）")
    return parser


def resolve_configuration(args, panel):
    if args.jq_parity and args.zero_costs:
        raise ValueError("--jq-parity 与 --zero-costs 不能同时使用")
    if args.jq_parity and args.dividend_tax not in (None, "jq"):
        raise ValueError("--jq-parity 必须使用固定20%的 jq 分红税模式")
    args.dividend_tax = args.dividend_tax or ("jq" if args.jq_parity else "none")
    args.fractional_shares = args.fractional_shares or ("account_nearest" if args.jq_parity else "require_evidence")
    args.delisting_policy = args.delisting_policy or ("last_close_cash" if args.jq_parity else "require_evidence")
    # Native daily matching with order_volume_ratio=1 still cannot fill more
    # than a session's traded shares. A full/unlimited local fill is different.
    args.fill_model = args.fill_model or ("capped" if args.jq_parity else "full")
    args.participation = args.participation or ("1" if args.jq_parity else "0.05")
    if args.history_calendar_window is not None and args.history_calendar_window < 1:
        raise ValueError('历史交易日窗口必须为正整数')
    spec = json.loads(args.strategy.read_text())
    rules = deepcopy(panel.meta["rules"])
    if args.zero_costs:
        spec["execution"].update(slippage_bps="0", commission_rate="0", minimum_commission="0")
        rules = [dict(rule, stamp_tax_sell="0", transfer_fee="0", transfer_minimum="0") for rule in rules]
    elif args.jq_parity:
        spec["execution"].update(slippage_bps="7.5", commission_rate="0.0001", minimum_commission="5",
                                 price_rounding="nearest")
        rules = [dict(rule, stamp_tax_sell="0.0005", transfer_fee="0", transfer_minimum="0") for rule in rules]
    if args.quantity_mode == "jq_100":
        # The STAR minimum remains 200; only its one-share increment changes.
        rules = [dict(rule, buy_step=100, sell_step=100, sell_odd_lot=True,
                      sell_min=max(100, (int(rule.get("sell_min") or rule["sell_step"]) + 99) // 100 * 100))
                 for rule in rules]
    overrides = {"quantity_mode": args.quantity_mode}
    if args.jq_parity or args.zero_costs:
        overrides["fees"] = {"stamp_tax_sell": "0.0005" if args.jq_parity else "0",
                             "transfer_fee": "0", "transfer_minimum": "0"}
    panel = I.Panel(meta=dict(panel.meta, rules=rules, execution_rule_overrides=overrides), calendar=panel.calendar,
                    securities=panel.securities, arrays=panel.arrays,
                    day_ptr=panel.day_ptr, day_rows=panel.day_rows, root=panel.root)
    if args.codes_file:
        codes = {line.strip() for line in pathlib.Path(args.codes_file).read_text().splitlines() if line.strip()}
        known = {row["code"] for row in panel.securities}
        if not codes or codes - known:
            raise ValueError(f"股票池文件为空或包含数据中不存在的代码: {sorted(codes - known)}")
        spec["universe"]["include_codes"] = sorted(codes)
    spec = E.normalize_strategy(spec)
    fast_bbi = spec["kind"] == "bbi_pullback" and not spec["factor_layers"]
    adapter_needs_kdj = not fast_bbi and (spec["kind"] == "bbi_pullback" or spec["exit"]["trend_exit"])
    args.kdj_mode = args.kdj_mode or "full"
    effective_kdj = args.kdj_mode if fast_bbi or adapter_needs_kdj else None
    costs = ("joinquant_fixed" if args.jq_parity else "zero" if args.zero_costs else "dataset_historical")
    config = {
        "schema_version": "daily-execution-v1", "execution": spec["execution"],
        "kdj_mode": effective_kdj, "fill_model": args.fill_model,
        "participation": args.participation if args.fill_model == "capped" else None,
        "exit_policy": args.exit_policy, "dividend_tax": args.dividend_tax,
        "corporate_profile": E.C.profile(args.dividend_tax)["name"],
        "fractional_shares": args.fractional_shares, "delisting_policy": args.delisting_policy,
        "quantity_mode": args.quantity_mode, "cost_profile": costs,
        "rebalance_at_open": args.rebalance_at_open, "history_calendar_window": args.history_calendar_window,
        "stamp_tax_sell": "0.0005" if args.jq_parity else "0" if args.zero_costs else "dataset_historical",
        "transfer_fee": "0" if args.jq_parity or args.zero_costs else "dataset_historical",
        "position_grouping": R.POSITION_GROUPING,
        "signal_time": "session_close", "execution_time": "next_session_open",
        "point_in_time_mode": args.point_in_time_mode,
        "unresolved_corporate_issue_policy": "check_actual_dependencies",
        "unresolved_rule_policy": "check_actual_dependencies",
        "terminal_signal": "not_evaluated", "initial_holdings": "empty",
        "initial_cash": str(Decimal(args.cash)),
    }
    if args.jq_parity and args.quantity_mode == "jq_100" and args.rebalance_at_open:
        config["target_order_style"] = "market_without_protection_price"
        config["target_fee_basis"] = "unrounded_reference_fees"
        config["target_quantity_basis"] = "whole_target_shares_before_lot"
    if args.research_window:
        from lqw.contracts import iso_date
        window_start, window_end, version = args.research_window
        if iso_date(window_start) > iso_date(window_end) or not version or args.rebalance_at_open:
            raise ValueError("回顾时段无效或与开盘目标模式不兼容")
        config["retrospective_window"] = {"start": window_start, "end": window_end, "version": version}
    if args.registered_inputs:
        config["registered_inputs"] = True
    return panel, spec, config, fast_bbi


def code_inventory():
    entries = []
    for root, names in ((E.SOURCE, [str(path.relative_to(E.SOURCE)) for path in (E.SOURCE / "lqw").rglob("*.py")]),
                        (HERE, ["run_backtest.py", "run_results.py", "engine.py", "strategy_adapter.py",
                                "indicators.py", "signals.py", "corporate_model.py", "dataset_rules.py", "acceptance.py"])):
        prefix = "source/" if root == E.SOURCE else "rebuild/"
        entries.extend({"path": prefix + row["path"], "sha256": row["sha256"]} for row in R.file_inventory(root, names))
    return sorted(entries, key=lambda row: row["path"])


def main(argv=None):
    parser = argument_parser()
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", args.tag) or args.tag in {".", ".."}:
        parser.error("tag只能包含字母、数字、下划线、点和短横线")
    cash = Decimal(args.cash)
    if not cash.is_finite() or cash <= 0:
        parser.error("初始现金必须为有限正数")
    if args.checkpoint_every < 1:
        parser.error("保存点间隔必须为正整数")

    started = time.time()
    data_root = pathlib.Path(args.data) if args.data else I.DATA
    inputs = R.file_inventory(data_root, ["meta.json", "bars.npz", "day_index.npz", "corporate.json"])
    sources = code_inventory()
    panel = I.load(data_root)
    if args.start not in panel.calendar or args.end not in panel.calendar or args.start > args.end:
        parser.error("起止日期必须是数据中有记录的交易日，且开始日不晚于结束日")
    panel, spec, config, fast_bbi = resolve_configuration(args, panel)
    recorded_openings = {}
    if args.opening_prints:
        from lqw.opening_prints import load_recorded_openings
        recorded_openings, original_hash = load_recorded_openings(pathlib.Path(args.opening_prints), panel.securities)
        config["opening_prints"] = {"index_sha256": original_hash, "no_print_sessions": len(recorded_openings)}
    if args.formal and args.preflight_only:
        parser.error("--formal 与 --preflight-only 不能同时使用")
    requirement = None
    preflight_report = None
    if args.formal or args.preflight_only:
        from lqw import data_integrity as D
        requirement = D.infer_requirement(spec, args.start, args.end, point_in_time_mode=args.point_in_time_mode)
        if args.preflight_only:
            out = pathlib.Path(args.out).resolve()
            out.mkdir(parents=True, exist_ok=True)
            plan = D.DataRequirementPlanner(panel).plan(requirement)
            preflight_report = D.DataQualityGate(panel, execution_config=config).run(plan)
            preflight_report.update(execution_config=config, code_inventory=sources)
            preflight_report["binding_hash"] = D.preflight_binding(preflight_report)
            destination = out / f"preflight-{args.tag}.json"
            R.json_file(destination, preflight_report)
            print(json.dumps({"preflight": str(destination), "status": preflight_report["status"],
                              "passed": preflight_report["passed"], "coverage": preflight_report["coverage"],
                              "blocking_units": preflight_report["blocking_units"],
                              "plain_language": preflight_report["plain_language"]}, ensure_ascii=False, indent=2))
            return preflight_report
        if args.preflight_report is None:
            raise D.DataIntegrityError("PREFLIGHT_REQUIRED", "正式运行必须提供已通过的冻结预检报告")
        preflight_report = json.loads(args.preflight_report.read_text())
        frozen = D.frozen_data_inventory(data_root)
        D.validate_formal_preflight(preflight_report, requirement=requirement,
                                    data_files=preflight_report.get("data_files"), current_data_files=frozen,
                                    execution_config=config, code_inventory=sources)
    table = I.compute(panel, args.kdj_mode) if spec["kind"] == "bbi_pullback" else None
    out = pathlib.Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    from lqw.daily_checkpoint import DailyCheckpoint, atomic_json
    from lqw.store import digest
    binding = digest({"inputs": inputs, "sources": sources, "strategy": spec, "config": config,
                      "start": args.start, "end": args.end, "tag": args.tag, "cash": args.cash,
                      "preflight_binding": (preflight_report or {}).get("binding_hash")})
    session_path = out / "run-session.json"
    if args.resume:
        session = json.loads(session_path.read_text())
        if session["binding"] != binding:
            raise ValueError("本次数据、源码、策略或执行设置已改变，请创建新的运行。")
        run_id = str(uuid.UUID(session["run_id"]))
    else:
        run_id = str(uuid.uuid4())
        atomic_json(session_path, {"binding": binding, "run_id": run_id})
    (out / "run_manifest.json").unlink(missing_ok=True)
    workspace = out / "account-workspace" / run_id
    parameters = {**vars(args), "preflight_report": str(args.preflight_report) if args.preflight_report is not None else None,
                  "run_id": run_id, "python": sys.version.split()[0],
                  "numpy": np.__version__, "loaded_lqw_source": str(E.SOURCE.resolve()),
                  "strategy": str(args.strategy.resolve()), "data": str(pathlib.Path(panel.root).resolve()),
                  "out": str(out), "account_workspace": str(workspace)}
    paths = {key: out / f"{stem}-{args.tag}.{ext}" for key, stem, ext in (
        ("daily", "daily", "jsonl"), ("trades", "trades", "jsonl"),
        ("closed_trades", "closed-trades", "jsonl"), ("open_positions", "open-positions", "jsonl"),
        ("corporate_events", "corporate", "jsonl"), ("final_account", "final-account", "json"),
        ("strategy", "resolved-strategy", "json"), ("execution_config", "execution-config", "json"),
        ("data_inventory", "data-inventory", "json"), ("code_inventory", "code-inventory", "json"),
        ("market_rules", "market-rules", "json"), ("report", "report", "json"),
        ("plans", "plans", "json"), ("summary", "summary", "json"), ("caps", "caps", "jsonl"),
        ("decisions", "decisions", "jsonl"), ("execution_outcomes", "execution-outcomes", "jsonl"))}
    for key, value in (("strategy", spec), ("execution_config", config), ("market_rules", panel.meta["rules"]),
                       ("data_inventory", inputs), ("code_inventory", sources)):
        R.json_file(paths[key], value)
    if preflight_report is not None:
        paths["preflight"] = out / f"preflight-{args.tag}.json"
        R.json_file(paths["preflight"], preflight_report)
    corporate_evidence_gaps = {}
    for finding in (preflight_report or {}).get("findings", []):
        for sample in finding["samples"]:
            if sample.get("runtime_check") == "corporate_event_evidence":
                corporate_evidence_gaps.setdefault(sample["event_id"], []).append(
                    {"kind": finding["kind"], **sample})
    engine = E.Engine(panel, table, spec, out_dir=out, cash=args.cash, kdj_mode=args.kdj_mode, tag=args.tag,
                      workspace=workspace,
                      fill_model=args.fill_model, participation=args.participation,
                      exit_policy=args.exit_policy, dividend_tax=args.dividend_tax,
                      fractional_shares=args.fractional_shares, delisting_policy=args.delisting_policy,
                      rebalance_at_open=args.rebalance_at_open, history_calendar_window=args.history_calendar_window,
                      data_requirement=requirement, corporate_evidence_gaps=corporate_evidence_gaps,
                      registered_inputs=args.registered_inputs, recorded_openings=recorded_openings,
                      research_window=config.get("retrospective_window"),
                      joinquant_reference_fees=config.get("target_fee_basis") == "unrounded_reference_fees",
                      joinquant_target_shares=config.get("target_quantity_basis") == "whole_target_shares_before_lot")
    if not args.resume:
        engine.create()
    try:
        summary = engine.run(args.start, args.end, checkpoint=DailyCheckpoint(out, binding),
                             resume=args.resume, checkpoint_every=args.checkpoint_every)
    except BaseException:
        # The ledger commits successful fills before reporting an unknown
        # order in the same opening batch. Preserve that committed state.
        account = E.execution.get_account(engine.store, engine.account_id)
        R.json_file(paths["final_account"], account)
        if paths["summary"].exists():
            failed_summary = json.loads(paths["summary"].read_text())
            R.json_lines(paths["corporate_events"], failed_summary["corporate_events"])
        R.json_lines(paths["caps"], engine.cap_log)
        raise
    curve = [json.loads(line) for line in paths["daily"].read_text().splitlines()]
    trades = [json.loads(line) for line in paths["trades"].read_text().splitlines()]
    account = E.execution.get_account(engine.store, engine.account_id)
    result = R.position_results(trades, summary["corporate_events"], account, initial_cash=args.cash)
    for key, rows in (("closed_trades", result["closed"]), ("open_positions", result["open"]),
                      ("corporate_events", summary["corporate_events"]), ("caps", engine.cap_log)):
        R.json_lines(paths[key], rows)
    R.json_file(paths["final_account"], account)
    stats = metrics(curve, initial_cash=args.cash)
    stats.update({"trades": len(trades), "buy_trades": sum(1 for t in trades if t["side"] == "buy"),
                  "sell_trades": sum(1 for t in trades if t["side"] == "sell")})
    wins = sum(Decimal(row["net_pnl"]) > 0 for row in result["closed"])
    stats.update(closed_positions=len(result["closed"]), winning_positions=wins,
                 win_rate=wins / len(result["closed"]) if result["closed"] else None,
                 win_rate_rule=result["win_rate_rule"], position_grouping=result["position_grouping"])
    stats["fill_model"] = args.fill_model
    stats["participation"] = args.participation if args.fill_model == "capped" else None
    stats["exit_policy"] = args.exit_policy
    stats["dividend_tax"] = args.dividend_tax
    stats["quantity_mode"] = args.quantity_mode
    stats["liquidity_capped_orders"] = len(engine.cap_log)
    stats["liquidity_deferred_shares"] = sum(row["deferred"] for row in engine.cap_log)
    unknown = [row["date"] for row in curve if row.get("equity") is None]
    stats["equity_unknown_days"] = len(unknown)
    stats["equity_unknown_first"] = unknown[0] if unknown else None
    from lqw.daily_statistics import research_statistics, benchmark_statistics
    stats.update(research_statistics(curve, trades, result["closed"], summary["corporate_events"], args.cash, stats))
    stats.update(benchmark_statistics(curve, args.cash, panel.meta))
    stats.pop("benchmark_missing_reason", None)
    report = {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "summary": summary, "metrics": stats,
              "elapsed_seconds": round(time.time() - started, 1)}
    R.json_file(paths["report"], report)
    if inputs != R.file_inventory(panel.root, [row["path"] for row in inputs]) or sources != code_inventory():
        raise RuntimeError("运行期间数据或源码发生变化，本轮不发布验收清单，请使用稳定输入重跑")
    calendar = [day for day in panel.calendar if args.start <= day <= args.end]
    origin = panel.meta.get("origin") or ("synthetic" if panel.meta.get("evidence_kind") == "synthetic" else "tushare")
    R.write_manifest(out, tag=args.tag, initial_cash=args.cash, calendar=calendar, strategy=spec,
                     execution_config=config, input_inventory=inputs, code_inventory=sources,
                     paths=paths, result=result, origin=origin, parameters=parameters)
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return report


if __name__ == "__main__":
    main()
