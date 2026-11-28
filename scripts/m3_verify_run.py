"""M3 独立核账：不调用回测引擎，只用落盘账本、原始数据与公告证据重算。

检查项（任一项不满足即失败关闭）：
  daily_equity_identity     每日 equity = cash + 持仓市值 + 转换权益 + 应收
  final_account_vs_daily    期末账户现金/权益与最后一日账本一致
  closed_pnl_identity       每个已平仓仓位的净盈亏 = 卖出 - 买入 - 费用 + 分红 + 换股补偿
  closed_quantity_identity  每个仓位的股数守恒（含送转、换股、剩余）
  fee_identity              每个仓位的费用 = 双边佣金（不低于最低佣金）+ 卖出印花税 + 过户费
  corporate_cash_math       公司行动现金 = Σ(登记日各批次股数 × 每股税前现金)
  corporate_bonus_math      公司行动送转股 = 各批次股数 × 送转比例（按批次取整）
  corporate_paid_math       现金发放条目与登记条目等额、发放日与公告一致
  corporate_visibility      公司行动在登记日已可见，不得使用未来信息
  bonus_availability        送转股在上市日进入可卖批次
  evidence_binding          事件引用的证据都在索引内，且索引内复核值与事件一致

用法：.venv/bin/python source/scripts/m3_verify_run.py [--run m3/formal-r020] [--data m2/data2-r020-supplemented]
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from decimal import Decimal, ROUND_FLOOR
import json
from pathlib import Path
import sqlite3
import sys

M3ROOT = Path(__file__).resolve().parents[2]
M3 = M3ROOT / "m3"
HOLDOUT = M3 / "holdout-2018.json"
D = Decimal
CENT = D("0.01")


def dec(value) -> Decimal:
    return D(str(value or "0"))


def load_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def check(name: str, ok: bool, detail: dict) -> dict:
    return {"check": name, "ok": bool(ok), **detail}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", default=str(M3 / "formal-r020"))
    parser.add_argument("--data", default=str(M3ROOT / "m2" / "data2-r020-supplemented"))
    parser.add_argument("--out", default=str(M3 / "verification-m3-formal-r020.json"))
    args = parser.parse_args()
    run, data = Path(args.run), Path(args.data)

    daily = load_jsonl(next(run.glob("daily-*.jsonl")))
    closed = load_jsonl(next(run.glob("closed-trades-*.jsonl")))
    corporate_log = load_jsonl(next(run.glob("corporate-*.jsonl")))
    final = json.loads(next(run.glob("final-account-*.json")).read_text())
    summary = json.loads(next(run.glob("summary-*.json")).read_text())
    config = json.loads(next(run.glob("execution-config-*.json")).read_text())
    events = {event["event_id"]: event for event in json.loads((data / "corporate.json").read_text())["distributions"]}
    index = json.loads((data / "evidence-index.json").read_text())
    records = {record["evidence_id"]: record for record in index["records"]}
    holdout = json.loads(HOLDOUT.read_text())["selected"]

    db = next((run / "account-workspace").rglob("workspace.sqlite3"))
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    account_events = []
    for created_at, payload in con.execute(
            "select created_at,payload from documents where kind='v04_account_event' order by created_at"):
        document = json.loads(payload)
        state = document.get("state") or {}
        account_events.append({"date": created_at[:10], "type": document.get("event_type"),
                               "business_event_id": document.get("business_event_id"),
                               "changes": (document.get("details") or {}).get("changes") or {},
                               "cash": state.get("cash"), "lots": state.get("lots") or []})
    con.close()

    lot_quantity: dict[str, int] = {}
    for day in account_events:
        for lot in day["lots"]:
            if lot.get("lot_id") and lot.get("quantity") is not None:
                lot_quantity[lot["lot_id"]] = int(lot["quantity"])

    checks: list[dict] = []

    # 1) 每日恒等式
    bad = []
    for row in daily:
        total = dec(row["cash"]) + dec(row["holdings_value"]) + dec(row["conversion_claims_value"]) + dec(row["receivables"])
        if abs(total - dec(row["equity"])) > CENT:
            bad.append({"date": row["date"], "equity": row["equity"], "recomputed": str(total)})
    checks.append(check("daily_equity_identity", not bad, {"days": len(daily), "mismatches": bad[:5]}))

    # 2) 期末账户与最后一日账本
    last = daily[-1]
    prices = {security: dec(quote["price"]) for security, quote in (last.get("valuation_prices") or {}).items()}
    lot_value = sum(dec(lot.get("quantity")) * prices.get(lot.get("security_id"), D(0))
                    for lot in final.get("lots") or [])
    checks.append(check("final_account_vs_daily",
                        abs(dec(final["cash"]) - dec(last["cash"])) <= CENT and abs(lot_value - dec(last["holdings_value"])) <= CENT,
                        {"cash": final["cash"], "daily_cash": last["cash"], "lots_value": str(lot_value),
                         "daily_holdings": last["holdings_value"], "lot_count": len(final.get("lots") or [])}))

    # 3/4/5) 已平仓仓位
    pnl_bad, qty_bad, fee_bad = [], [], []
    commission_rate, minimum = dec(config["execution"]["commission_rate"]), dec(config["execution"]["minimum_commission"])
    meta = json.loads((data / "meta.json").read_text())
    securities = {row["security_id"]: row for row in meta["securities"]}
    rule_entries = meta["historical_rule_catalog"]["entries"]

    def rule_for(security_id: str, day: str) -> dict:
        board = securities[security_id]["board"]
        candidates = [entry for entry in rule_entries
                      if entry["board"] in (None, board) and entry["effective_from"] <= day
                      and (entry["effective_to"] is None or day <= entry["effective_to"])]
        if not candidates:
            raise SystemExit(f"无法为 {security_id} {day} 解析交易规则")
        return candidates[-1]["rule"]
    for position in closed:
        expected = (dec(position["sell_notional"]) - dec(position["buy_notional"]) - dec(position["fees"])
                    + dec(position["cash_distributions"]) + dec(position["exchange_cash_compensation"]))
        if abs(expected - dec(position["net_pnl"])) > CENT:
            pnl_bad.append({"position": position["position_id"], "net_pnl": position["net_pnl"], "recomputed": str(expected)})
        quantity = (position["bought_quantity"] + position["bonus_quantity"] + position["exchange_received_quantity"]
                    - position["sold_quantity"] - position["remaining_quantity"])
        if quantity != 0:
            qty_bad.append({"position": position["position_id"], "residual": quantity})
        buy_notional, sell_notional = dec(position["buy_notional"]), dec(position["sell_notional"])
        buy_rule = rule_for(position["security_id"], position["open_date"])
        sell_rule = rule_for(position["terminal_security_id"], position["close_date"])
        expected_fee = (max(minimum, buy_notional * commission_rate)
                        + max(minimum, sell_notional * commission_rate)
                        + sell_notional * dec(sell_rule["stamp_tax_sell"])
                        + buy_notional * dec(buy_rule["transfer_fee"])
                        + sell_notional * dec(sell_rule["transfer_fee"]))
        # 逐笔按分计价会让同一仓位合计出现几分钱差异；这里限定 0.05 元，任何费率或税种错误都会远超此值。
        if abs(expected_fee - dec(position["fees"])) > D("0.05"):
            fee_bad.append({"position": position["position_id"], "fees": position["fees"],
                            "recomputed": f"{expected_fee:.4f}", "fills": len(position.get("fill_ids") or [])})
    checks.append(check("closed_pnl_identity", not pnl_bad, {"positions": len(closed), "mismatches": pnl_bad[:5]}))
    checks.append(check("closed_quantity_identity", not qty_bad, {"positions": len(closed), "mismatches": qty_bad[:5]}))
    checks.append(check("fee_identity", not fee_bad, {"positions": len(closed), "mismatches": fee_bad[:5]}))

    # 6/7/8/9) 公司行动逐批次重算
    cash_bad, bonus_bad, paid_bad, visibility_bad, availability_bad = [], [], [], [], []
    for row in holdout:
        event = events[row["event_id"]]
        code = row["code"]
        cash_entries = [e for day in account_events for e in (day["changes"].get("cash") or [])
                        if e.get("event_id") == event["event_id"]]
        bonus_entries = [e for day in account_events for e in (day["changes"].get("bonus") or [])
                         if e.get("event_id") == event["event_id"]]
        paid_entries = [e for day in account_events for e in (day["changes"].get("paid") or [])
                        if e.get("event_id") == event["event_id"]]
        rate = dec(event["cash_gross_per_share"])
        ratio = dec(event["bonus_ratio"])
        if rate > 0:
            if len(cash_entries) != 1:
                cash_bad.append({"code": code, "problem": "现金条目数量", "count": len(cash_entries)})
            elif not cash_entries[0].get("entitled_lots"):
                cash_bad.append({"code": code, "problem": "现金条目缺少登记批次"})
            else:
                entry = cash_entries[0]
                shares = sum(int(lot["quantity"]) for lot in entry["entitled_lots"])
                recomputed = sum(dec(lot["quantity"]) * rate for lot in entry["entitled_lots"])
                lot_sum = sum(dec(lot["gross"]) for lot in entry["entitled_lots"])
                if abs(recomputed - dec(entry["amount"])) > CENT or abs(lot_sum - dec(entry["amount"])) > CENT:
                    cash_bad.append({"code": code, "amount": entry["amount"], "recomputed": str(recomputed),
                                     "shares": shares, "rate": str(rate)})
        if ratio > 0:
            if len(bonus_entries) != 1:
                bonus_bad.append({"code": code, "problem": "送转条目数量", "count": len(bonus_entries)})
            else:
                entry = bonus_entries[0]
                created = entry.get("created_lots") or []
                if not created:
                    bonus_bad.append({"code": code, "problem": "送转条目没有新建批次"})
                total = 0
                for lot in created:
                    parent = lot_quantity.get(lot.get("parent_lot_id"), -1)
                    expected_lot = int((D(parent) * ratio).to_integral_value(ROUND_FLOOR)) if parent >= 0 else -1
                    total += int(lot["quantity"])
                    if expected_lot != int(lot["quantity"]):
                        bonus_bad.append({"code": code, "parent": parent, "expected": expected_lot,
                                          "actual": int(lot["quantity"])})
                if total != int(entry["shares"]):
                    bonus_bad.append({"code": code, "shares": entry["shares"], "created_total": total})
                available = event.get("share_available_date")
                if available and entry.get("sellable_date") != available:
                    availability_bad.append({"code": code, "sellable_date": entry.get("sellable_date"),
                                             "expected": available})
        if event.get("pay_date"):
            if len(paid_entries) != 1:
                paid_bad.append({"code": code, "problem": "发放条目数量", "count": len(paid_entries)})
            else:
                paid = paid_entries[0]
                same_day = paid.get("scheduled_pay_date") == event["pay_date"]
                amount_ok = not cash_entries or dec(paid["amount"]) == dec(cash_entries[0]["amount"])
                if not same_day or not amount_ok or paid.get("profile") != config["corporate_profile"]:
                    paid_bad.append({"code": code, "paid": paid["amount"], "pay_date": paid.get("scheduled_pay_date"),
                                     "expected": event["pay_date"], "profile": paid.get("profile")})
        visible = event.get("implementation_announcement_date")
        signal_day = event.get("record_date") or event.get("ex_date")
        if not visible or visible > signal_day:
            visibility_bad.append({"code": code, "visible": visible, "signal_day": signal_day})
    checks.append(check("corporate_cash_math", not cash_bad, {"events": len(holdout), "mismatches": cash_bad}))
    checks.append(check("corporate_bonus_math", not bonus_bad, {"events": len(holdout), "mismatches": bonus_bad}))
    checks.append(check("corporate_paid_math", not paid_bad, {"events": len(holdout), "mismatches": paid_bad}))
    checks.append(check("corporate_visibility", not visibility_bad, {"events": len(holdout), "mismatches": visibility_bad}))
    checks.append(check("bonus_availability", not availability_bad, {"events": len(holdout), "mismatches": availability_bad}))

    # 10) 证据绑定
    binding_bad = []
    for row in holdout:
        event = events[row["event_id"]]
        refs = list(event.get("source_refs") or [])
        missing = [ref for ref in refs if ref not in records]
        if missing:
            binding_bad.append({"code": row["code"], "missing_refs": missing})
            continue
        covering = [records[ref] for ref in refs]
        if not any("distribution_terms" in record["proves"] for record in covering):
            binding_bad.append({"code": row["code"], "problem": "没有记录证明分派条款"})
        for source in event.get("sources") or []:
            record = records.get(source.get("id"))
            if record is None:
                binding_bad.append({"code": row["code"], "problem": "sources 指向未登记证据", "id": source.get("id")})
                continue
            for field, claimed in (source.get("verified_claims") or {}).items():
                actual = event.get(field)
                if field in {"cash_gross_per_share", "bonus_ratio", "retained_ratio"}:
                    if dec(claimed) != dec(actual):
                        binding_bad.append({"code": row["code"], "field": field, "claimed": claimed, "event": actual})
                elif str(claimed) != str(actual):
                    binding_bad.append({"code": row["code"], "field": field, "claimed": claimed, "event": actual})
    checks.append(check("evidence_binding", not binding_bad,
                        {"events": len(holdout), "records": len(records), "mismatches": binding_bad[:5]}))

    # 公司行动台账与账户事件一致性（金额与股数）
    log_cash = sum(dec(entry["amount"]) for day in corporate_log for entry in day.get("cash") or [])
    log_paid = sum(dec(entry["amount"]) for day in corporate_log for entry in day.get("paid") or [])
    log_bonus = sum(int(entry["shares"]) for day in corporate_log for entry in day.get("bonus") or [])
    acc_cash = sum(dec(entry["amount"]) for day in account_events for entry in day["changes"].get("cash") or [])
    acc_bonus = sum(int(entry["shares"]) for day in account_events for entry in day["changes"].get("bonus") or [])
    checks.append(check("corporate_log_matches_account",
                        log_cash == acc_cash and log_bonus == acc_bonus and log_paid == acc_cash,
                        {"log_cash": str(log_cash), "account_cash": str(acc_cash),
                         "log_paid": str(log_paid), "log_bonus": log_bonus, "account_bonus": acc_bonus}))

    passed = all(item["ok"] for item in checks)
    report = {"schema": "m3-independent-verification-v1",
              "generated_at": datetime.now(timezone.utc).isoformat(),
              "run": str(run), "data": str(data), "passed": passed,
              "summary": {"days": len(daily), "closed_positions": len(closed),
                          "corporate_events_in_scope": len(holdout),
                          "run_complete": summary.get("run_complete"),
                          "fills": summary.get("fills"),
                          "unknown_execution_days": summary.get("unknown_execution_days"),
                          "final_equity": last["equity"]},
              "checks": checks,
              "online_engine_call_performed": False,
              "limitations": ["只复核冻结清单内 4 个公司行动事件，其余事件不在本报告范围",
                              "未核验券商真实到账与零碎股实际分配；账户按公开条款重算"]}
    Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    for item in checks:
        print(f"[{'PASS' if item['ok'] else 'FAIL'}] {item['check']}")
    print(f"[{'VERIFIED' if passed else 'FAILED'}] 报告写入 {args.out}")
    if not passed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
