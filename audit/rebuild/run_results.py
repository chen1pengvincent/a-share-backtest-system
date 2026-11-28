"""Reconstruct closed acquisition lots and bind a run to its actual inputs.

An acquisition and every bonus-share descendant form one position. A partial
sale is not a closed position. Cash distributions follow the registered lot,
even when the original shares were sold before the ex-date or payment date.
"""
from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from pathlib import Path

from acceptance import WIN_RATE_RULE

ZERO = Decimal(0)
POSITION_GROUPING = "acquisition_lot_with_bonus_and_exchange_descendants_v2"


def canonical_bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def object_hash(value):
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def file_hash(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def file_inventory(root, names):
    root = Path(root).resolve()
    return [{"path": str(name), "sha256": file_hash(root / name)} for name in sorted(names)]


def json_file(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def json_lines(path, rows):
    Path(path).write_text("".join(canonical_bytes(row).decode("utf-8") + "\n" for row in rows))


def money(value):
    result = Decimal(str(value))
    if not result.is_finite() or result < 0:
        raise ValueError(f"仓位收支必须为有限非负值: {value}")
    return result


def position_results(trades, corporate_events, final_account, *, initial_cash=None):
    """Rebuild cash, shares and one cost chain across dividends and exchanges."""
    lots, positions, fill_ids, distributions = {}, {}, set(), set()
    exchange_cash_ids, pending_exchanges = set(), {}
    timeline = []
    for index, event in enumerate(corporate_events):
        timeline.append((event["date"], 0, index, "corporate", event))
    for index, trade in enumerate(trades):
        timeline.append((trade["date"], 1, index, "trade", trade))
    for day, _, _, kind, row in sorted(timeline):
        if kind == "trade":
            order_id, lot_id, sid = row["order_id"], row["lot_id"], row["security_id"]
            fill_id = (row["fill_id"] if "fill_id" in row else
                       "legacy-fill-" + object_hash([day, order_id]))
            if not isinstance(fill_id, str) or not fill_id:
                raise ValueError(f"成交编号无效: {fill_id}")
            if fill_id in fill_ids:
                raise ValueError(f"成交编号重复: {fill_id}")
            fill_ids.add(fill_id)
            quantity = row["quantity"]
            if type(quantity) is not int or quantity <= 0:
                raise ValueError(f"成交数量无效: {order_id}")
            notional = money(row["notional"])
            fees = sum((money(value) for value in row["fees"].values()), ZERO)
            if row["side"] == "buy":
                if lot_id in lots:
                    raise ValueError(f"买入批次重复: {lot_id}")
                lots[lot_id] = {"root": lot_id, "security_id": sid, "quantity": quantity}
                positions[lot_id] = {
                    "position_id": lot_id, "security_id": sid, "terminal_security_id": sid,
                    "security_chain": [sid], "open_date": day, "close_date": None,
                    "buy_notional": notional, "sell_notional": ZERO, "fees": fees,
                    "cash_distributions": ZERO, "dividend_tax": ZERO, "exchange_cash_compensation": ZERO,
                    "bought_quantity": quantity, "bonus_quantity": 0, "exchange_received_quantity": 0,
                    "sold_quantity": 0, "lot_ids": [lot_id], "fill_ids": [fill_id], "order_ids": [order_id],
                    "distribution_event_ids": [], "exchange_event_ids": [],
                }
            elif row["side"] == "sell":
                lot = lots.get(lot_id)
                if lot is None or lot["security_id"] != sid or quantity > lot["quantity"]:
                    raise ValueError(f"卖出没有对应股份或数量超额: {order_id}")
                lot["quantity"] -= quantity
                position = positions[lot["root"]]
                position["sell_notional"] += notional
                position["fees"] += fees
                position["sold_quantity"] += quantity
                position["close_date"] = day
                position["fill_ids"].append(fill_id)
                if order_id not in position["order_ids"]:
                    position["order_ids"].append(order_id)
            else:
                raise ValueError(f"未知成交方向: {row['side']}")
            continue
        for event in row.get("delisting_settlements", []):
            lot = lots.get(event["lot_id"])
            if (lot is None or lot["security_id"] != event["security_id"]
                    or not lot["quantity"] or lot["quantity"] != event["quantity"]
                    or money(event["amount"]) != money(event["price"]) * lot["quantity"]):
                raise ValueError("退市模拟结算与持仓不符")
            position = positions[lot["root"]]
            position["delisting_cash"] = position.get("delisting_cash", ZERO) + money(event["amount"])
            position["close_date"] = day
            position["close_reason"] = "simulated_delisting_last_close_cash"
            lot["quantity"] = 0
        for event in row.get("bonus", []):
            created = event["created_lots"]
            if sum(item["quantity"] for item in created) != event["shares"]:
                raise ValueError(f"送股明细和总额不符: {event['event_id']}")
            for item in created:
                lot_id, parent = item["lot_id"], lots.get(item["parent_lot_id"])
                quantity = item["quantity"]
                if parent is None or parent["security_id"] != event["security_id"] or lot_id in lots:
                    raise ValueError(f"送股缺少原买入批次或批次重复: {lot_id}")
                if type(quantity) is not int or quantity <= 0:
                    raise ValueError(f"送股数量无效: {lot_id}")
                lots[lot_id] = {"root": parent["root"], "security_id": parent["security_id"], "quantity": quantity}
                position = positions[parent["root"]]
                position["bonus_quantity"] += quantity
                position["lot_ids"].append(lot_id)
                position["distribution_event_ids"].append(event["event_id"])
        for event in row.get("cash", []):
            if event["event_id"] in distributions:
                raise ValueError(f"现金分红重复: {event['event_id']}")
            distributions.add(event["event_id"])
            entries = event["entitled_lots"]
            for field in ("gross", "tax", "amount"):
                if sum((money(item[field]) for item in entries), ZERO) != money(event[field]):
                    raise ValueError(f"分红明细与总额不符: {event['event_id']} / {field}")
            for item in entries:
                lot = lots.get(item["lot_id"])
                if lot is None or lot["security_id"] != event["security_id"]:
                    raise ValueError(f"分红缺少原买入批次: {item['lot_id']}")
                if money(item["gross"]) - money(item["tax"]) != money(item["amount"]):
                    raise ValueError(f"分红税后金额不符: {event['event_id']}")
                position = positions[lot["root"]]
                position["cash_distributions"] += money(item["gross"])
                position["dividend_tax"] += money(item["tax"])
                position["distribution_event_ids"].append(event["event_id"])
        for event in row.get("exchange_entitlements", []):
            lot = lots.get(event["source_lot_id"])
            if (lot is None or lot["security_id"] != event["security_id"]
                    or lot["quantity"] != event["old_quantity"] or event["claim_id"] in pending_exchanges):
                raise ValueError(f"换股旧批次或登记数量不完整: {event.get('claim_id')}")
            if (type(event["old_quantity"]) is not int or event["old_quantity"] <= 0
                    or type(event["new_quantity"]) is not int or event["new_quantity"] < 0
                    or not event["target_security_id"] or event["target_security_id"] == event["security_id"]):
                raise ValueError(f"换股身份或数量无效: {event.get('claim_id')}")
            lot["quantity"] = 0
            position = positions[lot["root"]]
            position["exchange_event_ids"].append(event["event_id"])
            if event["new_quantity"]:
                pending_exchanges[event["claim_id"]] = {
                    "root": lot["root"], "event_id": event["event_id"],
                    "security_id": event["security_id"], "target_security_id": event["target_security_id"],
                    "source_lot_id": event["source_lot_id"], "old_quantity": event["old_quantity"],
                    "new_quantity": event["new_quantity"], "carried_cost": money(event["carried_cost"]),
                    "buy_date": event["buy_date"]}
        for event in row.get("exchange_listings", []):
            claim_id = event.get("claim_id")
            pending = pending_exchanges.pop(claim_id, None)
            if pending is None:
                raise ValueError(f"换股到账缺少待换股权益: {claim_id}")
            expected_fields = {key: pending[key] for key in
                               ("event_id", "security_id", "target_security_id", "buy_date")}
            expected_fields["parent_lot_id"] = pending["source_lot_id"]
            if (any(event.get(key) != value for key, value in expected_fields.items())
                    or event["quantity"] != pending["new_quantity"]
                    or money(event["carried_cost"]) != pending["carried_cost"]):
                raise ValueError(f"换股到账的证券身份、父批次、数量或成本与权益不符: {claim_id}")
            created = event["created_lots"]
            if not created or any(item.get("parent_lot_id") != pending["source_lot_id"] for item in created):
                raise ValueError(f"换股到账子批次的父批次不符: {claim_id}")
            if sum(item["quantity"] for item in created) != event["quantity"]:
                raise ValueError(f"换股到账子批次数量与权益不符: {claim_id}")
            root = pending["root"]
            for item in created:
                lot_id, quantity = item["lot_id"], item["quantity"]
                if type(quantity) is not int or quantity <= 0 or lot_id in lots:
                    raise ValueError(f"换股到账批次无效: {lot_id}")
                lots[lot_id] = {"root": root, "security_id": event["target_security_id"], "quantity": quantity}
                position = positions[root]
                position["lot_ids"].append(lot_id)
                position["exchange_received_quantity"] += quantity
                position["terminal_security_id"] = event["target_security_id"]
                if position["security_chain"][-1] != event["target_security_id"]:
                    position["security_chain"].append(event["target_security_id"])
                position["exchange_event_ids"].append(event["event_id"])
        for event in row.get("exchange_cash", []):
            if event["event_id"] in exchange_cash_ids:
                raise ValueError(f"零碎股现金补偿重复: {event['event_id']}")
            exchange_cash_ids.add(event["event_id"])
            for field in ("gross", "tax", "amount"):
                if sum((money(item[field]) for item in event["entitled_lots"]), ZERO) != money(event[field]):
                    raise ValueError(f"零碎股补偿明细与总额不符: {event['event_id']} / {field}")
            for item in event["entitled_lots"]:
                lot = lots.get(item["lot_id"])
                if lot is None or lot["security_id"] != event["security_id"]:
                    raise ValueError(f"零碎股补偿缺少原批次: {item['lot_id']}")
                if money(item["gross"]) - money(item["tax"]) != money(item["amount"]):
                    raise ValueError(f"零碎股补偿金额不符: {event['event_id']}")
                position = positions[lot["root"]]
                position["exchange_cash_compensation"] += money(item["amount"])
                position["exchange_event_ids"].append(event["exchange_event_id"])
        # `paid` only moves a receivable into cash, and must not add profit twice.
    account_claims = final_account.get("conversion_claims", {})
    if set(account_claims) != set(pending_exchanges):
        raise ValueError("事件账与账户账的待换股权益不一致；到账或权益记录可能丢失")
    for claim_id, pending in pending_exchanges.items():
        claim = account_claims[claim_id]
        source = claim.get("source_lot", {})
        if (source.get("lot_id") != pending["source_lot_id"]
                or source.get("security_id") != pending["security_id"]
                or source.get("quantity") != pending["old_quantity"]
                or claim.get("event_id") != pending["event_id"]
                or claim.get("security_id") != pending["security_id"]
                or claim.get("target_security_id") != pending["target_security_id"]
                or claim.get("quantity") != pending["new_quantity"]
                or money(claim.get("cost", -1)) != pending["carried_cost"]):
            raise ValueError(f"账户待换股权益与事件权益不符: {claim_id}")
        if source.get("buy_date") != pending["buy_date"] or lots[pending["source_lot_id"]]["quantity"]:
            raise ValueError(f"待换股权益对应的原批次状态不正确: {claim_id}")
    actual = {lot["lot_id"]: (lot["security_id"], lot["quantity"]) for lot in final_account["lots"]}
    expected = {identity: (lot["security_id"], lot["quantity"]) for identity, lot in lots.items() if lot["quantity"]}
    if actual != expected:
        raise ValueError("成交、送股和换股重建的剩余股份与最终账户不符")
    if initial_cash is not None:
        expected_cash = money(initial_cash) + sum((position["sell_notional"] - position["buy_notional"]
                        - position["fees"] + position["cash_distributions"] - position["dividend_tax"]
                        + position["exchange_cash_compensation"] + position.get("delisting_cash", ZERO)
                        for position in positions.values()), ZERO)
        actual_cash = money(final_account["cash"]) + sum((money(row["remaining_amount"])
                      for row in final_account.get("receivables", {}).values()), ZERO)
        if expected_cash != actual_cash:
            raise ValueError("成交、分红和换股补偿重建的现金及应收款与最终账户不符")
    pending = set()
    for registration in final_account.get("rebuild_corporate", {}).get("registrations", {}).values():
        for item in registration["lots"]:
            if item["lot_id"] not in lots:
                raise ValueError(f"待处理登记权益缺少原买入批次: {item['lot_id']}")
            pending.add(lots[item["lot_id"]]["root"])
    for claim_id in account_claims:
        pending.add(pending_exchanges[claim_id]["root"])
    closed, opened = [], []
    for identity, position in positions.items():
        remaining = sum(lots[lot_id]["quantity"] for lot_id in position["lot_ids"])
        position["remaining_quantity"] = remaining
        position["pending_registered_rights"] = identity in pending
        position["distribution_event_ids"] = sorted(set(position["distribution_event_ids"]))
        position["exchange_event_ids"] = sorted(set(position["exchange_event_ids"]))
        position["net_pnl"] = (position["sell_notional"] - position["buy_notional"] - position["fees"]
                               + position["cash_distributions"] - position["dividend_tax"]
                               + position["exchange_cash_compensation"] + position.get("delisting_cash", ZERO))
        record = {key: str(value) if isinstance(value, Decimal) else value for key, value in position.items()}
        if not remaining and identity not in pending:
            closed.append(record)
        else:
            record["last_sell_date"] = record.pop("close_date")
            opened.append(record)
    closed.sort(key=lambda item: (item["close_date"], item["position_id"]))
    return {"closed": closed, "open": opened, "closed_trades_complete": True,
            "win_rate_rule": WIN_RATE_RULE, "position_grouping": POSITION_GROUPING}


def write_manifest(out, *, tag, initial_cash, calendar, strategy, execution_config,
                   input_inventory, code_inventory, paths, result, origin, parameters):
    out = Path(out)
    files = {key: {"path": str(Path(path).relative_to(out)), "sha256": file_hash(path)}
             for key, path in paths.items()}
    manifest = {
        "schema_version": "independent-daily-run-v1", "run_id": parameters["run_id"], "tag": tag,
        "origin": origin, "execution_mode": "independent", "postprocessed": False,
        "initial_cash": str(initial_cash), "start": calendar[0], "end": calendar[-1],
        "calendar": calendar, "strategy_sha256": object_hash(strategy),
        "execution_config_sha256": object_hash(execution_config),
        "data_sha256": object_hash(input_inventory), "code_sha256": object_hash(code_inventory),
        "files": files, "win_rate_rule": result["win_rate_rule"],
        "position_grouping": result["position_grouping"],
        "closed_trades_complete": result["closed_trades_complete"],
        "parameters": parameters,
    }
    # An interrupted or failed run never publishes a complete acceptance record.
    pending = out / ".run_manifest.json.tmp"
    json_file(pending, manifest)
    pending.replace(out / "run_manifest.json")
    return manifest
