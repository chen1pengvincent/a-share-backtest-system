"""Readable evidence tables for a saved simulated trading run; never reconstruct a signal."""
from collections import Counter, defaultdict
import csv
from decimal import Decimal, InvalidOperation
from heapq import merge
import io
import json
from pathlib import Path, PurePosixPath
import re

from .daily_chart import checked_hash, stamp

SOURCES = ("trades", "daily", "decisions", "execution-outcomes", "caps", "corporate")
SIDE = {"buy": "买入", "sell": "卖出"}
FEES = ("commission", "transfer_fee", "stamp_tax")
REASONS = {
    "position_slots_full": "持仓名额已满", "limit_down_no_queue_evidence": "跌停，缺少排队成交证据",
    "limit_up_no_queue_evidence": "涨停，缺少排队成交证据", "frozen_reserve_insufficient": "冻结资金不足",
    "outside_frozen_price_condition": "开盘价格不满足冻结的委托条件",
    "liquidity_participation_zero": "成交量参与上限内没有可执行数量",
}
SOURCE = ["原件文件", "原件行号"]
IDENTITY = ["证券代码", "证券名称", "证券标识"]
PARTICIPATION = {"最终候选", "冻结委托", "收盘持仓", "冻结账户持仓批次", "执行结果", "实际模拟成交", "成交量限制"}
FILES = {"fills": "模拟交割单.csv", "ledger": "逐日账本.csv", "orders": "委托与执行.csv",
         "security_evidence": "逐股逐日证据.csv", "securities": "证券索引.csv", "corporate": "公司行动与资金变动.csv"}


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _cell(value):
    if isinstance(value, (dict, list)):
        return _json(value)
    if isinstance(value, str):
        # Preserve signed numeric cells, and prevent names, reasons or IDs from becoming spreadsheet formulas.
        if (value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n"))) and not re.fullmatch(r"[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", value):
            return "'" + value
    return value


def _write(archive, name, columns, rows):
    count = 0
    with archive.open(name, "w", force_zip64=True) as entry, io.TextIOWrapper(entry, encoding="utf-8-sig", newline="") as text:
        writer = csv.writer(text)
        writer.writerow(columns)
        for row in rows:
            writer.writerow([_cell(v) for v in row])
            count += 1
    return count


def _numbers(trade):
    fees = trade.get("fees")
    if not isinstance(fees, dict) or set(fees) != set(FEES):
        return None, None
    try:
        parts = [Decimal(str(fees[k])) for k in FEES]
        if not all(v.is_finite() for v in parts):
            return None, None
        total = sum(parts)
    except InvalidOperation:
        return None, None
    try:
        value = Decimal(str(trade.get("notional")))
    except InvalidOperation:
        return total, None
    if not value.is_finite() or trade.get("side") not in SIDE:
        return total, None
    return total, (value if trade["side"] == "sell" else -value) - total


def _rows(file):
    if file is not None:
        with file.open(encoding="utf-8") as source:
            for n, line in enumerate(source, 1):
                if line.strip():
                    yield n, json.loads(line)


def _identity(directory, row):
    sid = row.get("security_id")
    master = directory.get(sid, {})
    return [row.get("code") or master.get("code"), master.get("name"), sid]


def _fill_rows(path, directory):
    for n, row in _rows(path):
        fees = row["fees"] if isinstance(row.get("fees"), dict) else {}
        total, movement = _numbers(row)
        yield [row.get("date"), *_identity(directory, row), SIDE.get(row.get("side"), row.get("side")),
               row.get("quantity"), row.get("open_price"), row.get("fill_price"), row.get("notional"),
               *(fees.get(k) for k in FEES), total, movement, row.get("fees"),
               row.get("fill_id"), row.get("order_id"), row.get("lot_id"), row.get("strategy_version"),
               row.get("exit_version"), path.name, n]


def _ledger_rows(path):
    for n, r in _rows(path):
        yield [r.get(k) for k in ("date", "cash", "holdings_value", "receivables", "conversion_claims_value",
                                  "equity", "lots", "fills", "unknown_orders", "status", "missing", "frozen")] + [path.name, n]


def _actions(daily):
    for key, records in daily.items():
        if isinstance(records, list):
            for item in records:
                if isinstance(item, dict):
                    yield key, item


def _corporate_rows(path, directory):
    for n, row in _rows(path):
        for key, action in _actions(row):
            # A cash entitlement becomes a receivable first. Only a recorded payment is cash here.
            paid = action.get("amount") if key in {"paid", "delisting_settlements"} else None
            yield [row.get("date"), *_identity(directory, action), key, action.get("event_id"), action.get("lot_id"),
                   action.get("quantity"), action.get("gross"), action.get("tax"), action.get("amount"),
                   paid, action, path.name, n]


def _reason(raw):
    if isinstance(raw, str):
        return REASONS.get(raw, raw)
    return raw


def _order_events(source, daily):
    day = daily.get("date")
    if source == "decisions":
        plan = daily.get("plan") or {}
        for key, stage in (("orders", "冻结委托"), ("excluded", "计划排除")):
            for order in plan.get(key, []):
                yield stage, order, order.get("signal_date") or day, order.get("execute_date") or plan.get("execute_date"), order.get("reason")
    elif source == "execution-outcomes":
        for result in daily.get("outcomes", []):
            yield "执行结果", result, None, day, result.get("reason")
    elif source == "caps":
        allowed, deferred = daily.get("allowed"), daily.get("deferred")
        reason = f"参与率上限允许 {allowed} 股，剩余 {deferred} 股" if allowed is not None and deferred is not None else None
        yield "成交量限制", daily, None, day, reason


def _by_date(paths, sources):
    def records(source):
        path = paths[source]
        for n, row in _rows(path):
            yield row.get("date") or "", source, n, row
    yield from merge(*(records(source) for source in sources), key=lambda record: record[0])


def _order_rows(paths, directory):
    for day, source, n, daily in _by_date(paths, ("decisions", "caps", "execution-outcomes")):
        for stage, order, signal, execution, why in _order_events(source, daily):
            yield [day, stage, signal, execution, *_identity(directory, order),
                   SIDE.get(order.get("side"), order.get("side")), order.get("quantity"), order.get("allowed"),
                   order.get("deferred"), order.get("target_weight"), order.get("reserve"), order.get("status"),
                   _reason(why), order.get("reason"), order.get("order_id"), order.get("lot_id"),
                   order.get("plan_id") or (daily.get("plan") or {}).get("plan_id"), paths[source].name, n]


def _signals(daily):
    ev = daily.get("evaluation") or {}
    for label, records in (("股票池与入场检查", ev.get("universe_results", [])), ("基础信号", ev.get("base_hits", [])),
                           ("最终候选", daily.get("candidates", [])), ("持仓退出检查", daily.get("exit_checks", [])),
                           ("缺失依据", ev.get("missing", []))):
        for rank, row in enumerate(records, 1):
            if isinstance(row, dict):
                yield label, row, row.get("status"), row.get("reason") or row.get("reasons"), rank if label == "最终候选" else None
    for layer in ev.get("layer_results", []):
        for row in layer.get("rows", []):
            yield "因子筛选与排序", {**row, "factor_version": layer.get("factor_version")}, row.get("filter_status"), row.get("reason"), None
    for row in ev.get("candidate_trace", []):
        if row.get("plan_exclusion"):
            yield "信号后排除", row, "excluded", row["plan_exclusion"], None
    for lot in ((daily.get("plan") or {}).get("baseline") or {}).get("lots", []):
        yield "冻结账户持仓批次", lot, None, None, None


def _security_events(source, row):
    if source == "decisions":
        yield from _signals(row)
    if source in {"decisions", "caps", "execution-outcomes"}:
        for stage, event, _, _, why in _order_events(source, row):
            yield stage, event, event.get("status"), why, None
    elif source == "trades":
        yield "实际模拟成交", row, row.get("side"), row.get("reason"), None
    elif source == "daily":
        weights, marks = row.get("position_weights") or {}, row.get("valuation_prices") or {}
        for sid in sorted(set(weights) | set(marks)):
            mark = marks.get(sid) or {}
            yield "收盘持仓", {"security_id": sid, "position_weight": weights.get(sid), **mark}, mark.get("status"), None, None
    elif source == "corporate":
        for key, action in _actions(row):
            yield "公司行动", action, key, None, None


def _security_rows(paths, directory, activity):
    for day, source, n, row in _by_date(paths, ("caps", "execution-outcomes", "trades", "corporate", "daily", "decisions")):
        for stage, event, status, why, rank in _security_events(source, row):
            sid = event.get("security_id")
            if not isinstance(sid, str) or not sid:
                continue
            stock = activity[sid]
            stock["counts"][stage] += 1
            if day:
                if stock["first"] is None:
                    stock["first"] = day
                stock["last"] = day
            yield [day, *_identity(directory, event), stage, status, _reason(why), rank,
                   event.get("order_id"), event.get("fill_id"), event.get("lot_id"),
                   event, paths[source].name, n]


def _catalog(root, tag, panel, manifest, trades):
    directory = {}
    status = "仅使用成交原件自带的证券代码；其他代码或名称如未保存则留空。"
    inventory = root / f"data-inventory-{tag}.json"
    ref = (manifest.get("files") or {}).get("data_inventory", {})
    if (panel is not None and ref.get("path") == inventory.name and inventory.is_file() and not inventory.is_symlink()
            and checked_hash(stamp(inventory)) == ref.get("sha256")):
        expected = next((x["sha256"] for x in json.loads(inventory.read_text()) if x["path"] == "meta.json"), None)
        meta = Path(panel) / "meta.json"
        if meta.is_file() and not meta.is_symlink() and expected and checked_hash(stamp(meta)) == expected:
            for row in json.loads(meta.read_text()).get("securities", []):
                directory[row["security_id"]] = {"code": row.get("code"), "name": row.get("name")}
            status = "证券代码与名称来自已核对原运行数据清单摘要的证券资料。"
    for _, trade in _rows(trades):
        if trade.get("security_id") and trade.get("code"):
            item = directory.setdefault(trade["security_id"], {})
            if not item.get("code"):
                item["code"] = trade["code"]
    return directory, status


def write_trading_evidence(archive, prefix, output_dir, *, tag="run", panel_dir=None):
    """Append BOM CSVs below prefix; caller supplies any authorized panel and includes original manifest-bound files."""
    if not isinstance(tag, str) or not tag or tag in {".", ".."} or re.search(r"[/\\\x00-\x1f]", tag):
        raise ValueError("运行标签无效。")
    if "\\" in prefix or PurePosixPath(prefix).is_absolute() or ".." in PurePosixPath(prefix).parts:
        raise ValueError("报告内目录无效。")
    root = Path(output_dir)
    mf = root / "run_manifest.json"
    if mf.is_symlink():
        raise ValueError("原运行清单不能是符号链接。")
    manifest = json.loads(mf.read_text()) if mf.is_file() else {}
    registered = {x["path"]: x["sha256"] for x in manifest.get("files", {}).values()}
    paths, missing = {}, []
    for source in SOURCES:
        file = root / f"{source}-{tag}.jsonl"
        if file.is_symlink() or not file.is_file() or (manifest and file.name not in registered):
            missing.append(file.name)
            paths[source] = None
        else:
            if file.name in registered and checked_hash(stamp(file)) != registered[file.name]:
                raise ValueError(f"运行原件摘要不匹配：{file.name}")
            paths[source] = file
    directory, basis = _catalog(root, tag, panel_dir, manifest, paths["trades"])
    activity = defaultdict(lambda: {"counts": Counter(), "first": None, "last": None})
    files = {k: str(PurePosixPath(prefix) / v) for k, v in FILES.items()}
    counts = {}
    def write(key, columns, rows):
        counts[key] = _write(archive, files[key], columns, rows)
    write("fills", ["交易日期", *IDENTITY, "方向", "成交数量（股）", "开盘原价（元）", "模拟成交价（元）", "成交额（元）",
                    "佣金（元）", "过户费（元）", "印花税（元）", "费用合计（元）", "现金净收付（元）", "原始费用明细",
                    "成交编号", "委托编号", "持仓批次", "策略版本", "退出规则版本", *SOURCE], _fill_rows(paths["trades"], directory))
    write("ledger", ["交易日期", "收盘现金（元）", "持仓市值（元）", "应收款（元）", "换股待收权益估值（元）",
                     "收盘总权益（元）", "持仓批次数", "当日成交笔数", "当日未知委托数", "估值状态",
                     "估值缺失", "冻结估值", *SOURCE], _ledger_rows(paths["daily"]))
    write("orders", ["事件日期", "阶段", "信号日期", "拟执行或实际执行日", *IDENTITY, "方向", "委托数量（股）",
                     "上限允许量（股）", "未执行余量（股）", "目标权重（比例）", "预留资金（元）", "该阶段状态",
                     "原因说明", "原件原因", "委托编号", "持仓批次", "计划编号", *SOURCE], _order_rows(paths, directory))
    write("corporate", ["记录日期", *IDENTITY, "原始事件类型", "事件编号", "持仓批次", "涉及数量（股）",
                        "税前金额（元）", "税额（元）", "原件金额（元）", "已付分红或退市结算收入（元）",
                        "原件事件", *SOURCE], _corporate_rows(paths["corporate"], directory))
    write("security_evidence", ["证据日期", *IDENTITY, "阶段", "原件状态或方向", "原因说明", "最终候选名次",
                                "委托编号", "成交编号", "持仓批次", "记录细节", *SOURCE], _security_rows(paths, directory, activity))
    def index_rows():
        for sid in sorted(activity):
            item = activity[sid]
            tally = item["counts"]
            yield [*_identity(directory, {"security_id": sid}), item["first"], item["last"], tally["最终候选"],
                   tally["冻结委托"], tally["收盘持仓"], tally["实际模拟成交"], sum(tally.values()), files["security_evidence"]]
    write("securities", [*IDENTITY, "首次证据日", "末次证据日", "最终候选次数", "冻结委托数", "收盘持仓日数",
                         "模拟成交笔数", "证据条数", "明细文件"], index_rows())
    return {"files": files, "counts": counts, "missing_sources": missing, "catalog_status": basis,
            "security_ids": sorted(activity),
            "participant_ids": sorted(sid for sid, row in activity.items() if PARTICIPATION.intersection(row["counts"]))}
