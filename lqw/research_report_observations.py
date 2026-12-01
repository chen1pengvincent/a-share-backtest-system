"""Export saved observations and older account records without rerunning their engines."""
from __future__ import annotations

import csv
import io
import json
from decimal import Decimal
from itertools import groupby
from urllib.parse import quote
from pathlib import Path

from .contracts import ResearchBlocked
from .detail_store import DetailReader


TITLES = dict(
    **{"return": "收益（比例）"}, date="日期", security_id="证券稳定标识", code="代码", name="名称", unit="单位", group="分组",
    factor_value="因子值", factor_status="因子状态", factor_reason="因子状态原因",
    label_start="标签起日", label_end="标签止日", label_value="标签收益（比例）",
    label_status="标签状态", label_reason="标签状态原因", membership_status="股票池成员状态",
    groups="分组", count="样本数", mean_label_return="组均标签收益（比例）", rank_ic="秩相关系数",
    high_minus_low="高减低组收益（比例）", valid_samples="有效样本数", diagnostic="诊断范围",
    status="状态", reason="原因", raw="原始收盘值", change="累计涨跌（比例）", start_value="起始值",
    end_value="结束值", missing_days="缺失日数", excess="期末相对基准差（比例）",
    cash="现金（元）", equity="权益（元）", market_value="持仓市值（元）", holdings_value="持仓市值（元）",
    receivables="应收（元）", tax_payables="应付税款（元）", nav="单位净值", quantity="股数",
    positions="持仓股数", lots="批次持仓", weights="目标权重", weight="权重", lot_id="持仓批次",
    cost="成本（元）", buy_date="买入日", sequence="账本顺序", event_type="事件类型",
    event_id="事件标识", kind="事件", business_event_id="业务事件", recorded_at="记录时间",
    side="买卖方向（buy 买/sell 卖）", fill_id="成交标识", order_id="订单标识",
    fill_price="成交价（元）", notional="成交额（元）", commission="佣金（元）",
    transfer_fee="过户费（元）", stamp_tax="印花税（元）", total_fees="全部费用（元）",
    cash_change="成交净收付（元）", details="原事件内容", table="证据类别", evidence="原始证据",
    strategy_version="策略版本", basis="口径", decision_date="决策日", execute_date="执行日", execution_date="执行日",
    series="资料系列", period="观察期", value="数值", published_at="原发布时间", acquired_at="取得时间",
    revision="修订版", source_url="原始来源", anchor_date="信号日", horizon="观察期（交易日）",
    entry_date="起始日", label_end_date="标签止日", entry_open="期初开盘", exit_close="期末收盘",
    initial_cash="初始资金", target_weight="目标权重", rebalance="是否重新配置", priority="优先顺序",
    entry_date_actual="建仓日", exit_date="平仓日", realized_pnl="已实现盈亏（元）", id="标识",
)


def _fail(message):
    raise ResearchBlocked("research_report_evidence", message)


def _cell(value):
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@", "\t", "\r")):
        try:
            if Decimal(value).is_finite():
                return value
        except ArithmeticError:
            pass
        return "'" + value
    return value


class _Evidence:
    def __init__(self, archive, prefix):
        self.archive = archive
        self.prefix = prefix.strip("/")
        self.files = []
        self.notes = []
        self.sids = set()
        self.partial = False

    def missing(self, message):
        self.partial = True
        self.notes.append(message)

    def file(self, filename, kind, description, rows=None):
        path = self.prefix + "/" + filename if self.prefix else filename
        item = {"path": path, "kind": kind, "description": description}
        if rows is not None:
            item["rows"] = rows
        self.files.append(item)
        return item

    def chunks(self, filename, kind, description, chunks):
        path = self.file(filename, kind, description)["path"]
        with self.archive.open(path, "w", force_zip64=True) as target:
            for chunk in chunks:
                target.write(chunk if isinstance(chunk, bytes) else chunk.encode("utf-8"))

    def json(self, filename, kind, description, value):
        self.chunks(filename, kind, description, json.JSONEncoder(ensure_ascii=False, indent=2).iterencode(value))

    def csv(self, filename, kind, description, keys, rows):
        item = self.file(filename, kind, description, 0)
        with self.archive.open(item["path"], "w", force_zip64=True) as raw:
            with io.TextIOWrapper(raw, encoding="utf-8-sig", newline="") as stream:
                writer = csv.writer(stream)
                # The last column retains exact archived fields, including custom diagnostics.
                writer.writerow([TITLES.get(key, key) for key in keys] + ["全部字段（JSON）"])
                for row in rows:
                    writer.writerow([_cell(row.get(key)) for key in keys] + [_cell(row)])
                    if row.get("security_id"):
                        self.sids.add(row["security_id"])
                    item["rows"] += 1
        return item["rows"]


def _diagnostics(out, folder, result):
    daily = (result.get("diagnostics") or {}).get("daily")
    if daily is None:
        return
    out.csv(folder + "因子逐日诊断.csv", "factor_diagnostics", "原报告的逐日秩相关与有效样本",
            ("date", "rank_ic", "valid_samples", "high_minus_low", "status", "reason"),
            ({k: v for k, v in d.items() if k != "groups"} for d in daily))
    out.csv(folder + "因子分组收益.csv", "factor_groups", "原报告的逐日分组统计",
            ("date", "group", "count", "mean_label_return"),
            ({"date": d["date"], **{k: v for k, v in group.items() if k != "members"}}
             for d in daily for group in d.get("groups", [])))


def _compact_factor(out, record, directory):
    from .daily_chart import saved_file, checked_hash, stamp, catalog, metadata
    if directory is None or not (Path(directory) / "run_manifest.json").is_file():
        out.missing("未找到本次因子任务的已归档结果清单，无法导出逐股样本。")
        return
    directory = Path(directory)
    manifest = json.loads((directory / "run_manifest.json").read_text(encoding="utf-8"))
    if record.get("input_files") and record["input_files"] != manifest.get("input_sha256"):
        _fail("因子任务清单的数据指纹与该次研究登记不一致。")
    report_path = saved_file(directory, manifest, "factor-report.json")
    rows_path = saved_file(directory, manifest, "factor-rows.jsonl")
    for name, title in (("factor.json", "因子定义"), ("study.json", "研究登记"), ("factor-report.json", "因子报告")):
        path = saved_file(directory, manifest, name)
        if path:
            out.archive.write(path, out.file("因子原件/" + name, "source", title)["path"])
    report = json.loads(report_path.read_text()) if report_path else {}
    if not report_path:
        out.missing("未归档本次因子报告，无法还原原报告的分组和诊断统计。")
    _diagnostics(out, "", report)
    names = {}
    panel = record.get("panel") or {}
    if panel.get("data_path"):
        path = Path(panel["data_path"]) / "meta.json"
        if path.is_file() and checked_hash(stamp(path)) == manifest.get("input_sha256", {}).get("meta.json"):
            names = {r["security_id"]: r for r in catalog(metadata(stamp(path)))}
    if not names:
        out.notes.append("因子证券使用归档的稳定标识；缺少可核验的同期证券目录时，代码和名称留空。")
    if rows_path is None:
        out.missing("清单未登记完整逐股样本文件；报告的预览行未充当全量样本。")
        return
    shards = {d["date"]: d["detail_refs"] for d in report.get("daily_details", [])}
    embedded = {d["date"]: d.get("groups", []) for d in report.get("diagnostics", {}).get("daily", [])}

    def rows():
        last_day, groups = None, {}
        with rows_path.open(encoding="utf-8") as source:
            for line in source:
                row = json.loads(line)
                day, sid = row["date"], row["security_id"]
                if day != last_day:
                    last_day = day
                    if day in shards:
                        ref = shards[day]
                        reader = DetailReader(directory / "research-workspace" / "research-details", ref["detail_id"])
                        if reader.refs != ref:
                            _fail("因子分组的冻结分片清单不一致。")
                        groups = {r["security_id"]: r["group"] for r in reader.iter_rows("group_members")
                                  if r["diagnostic"] == "main" and r["date"] == day}
                    else:
                        groups = {s: g["group"] for g in embedded.get(day, []) for s in g.get("members", [])}
                label = names.get(sid, {})
                yield {**row, "code": label.get("code"), "name": label.get("name"), "group": groups.get(sid)}
    count = out.csv("因子逐日逐股明细.csv", "factor_observations", "全部归档样本、主诊断分组及未来标签",
                    ("date", "security_id", "code", "name", "membership_status", "factor_value", "group",
                     "factor_status", "factor_reason", "label_start", "label_end", "label_value", "label_status", "label_reason"), rows())
    if report.get("row_count") is not None and count != report["row_count"]:
        _fail("因子逐股样本数量与已保存的报告不一致。")
    if shards:
        def supplemental():
            for day, ref in shards.items():
                reader = DetailReader(directory / "research-workspace" / "research-details", ref["detail_id"])
                if reader.refs != ref:
                    _fail("因子诊断分片与报告归档不一致。")
                for table in sorted(set(reader.tables) - {"rows"}):
                    for r in reader.iter_rows(table):
                        yield {"date": day, **r, "table": table}
        out.csv("因子分组成员与覆盖明细.csv", "factor_evidence", "原始分组成员、覆盖、条件观察以及已登记的训练与验证分段",
                ("table", "date", "security_id", "diagnostic", "group", "status", "reason"), supplemental())
    out.notes.append("独立因子研究记录因子值、标签与分组，不产生账户订单、成交或模拟交割单。")


def _macro(out, store, record):
    observation = record.get("observation")
    if observation is None:
        try:
            saved = store.get_document(record["id"] + "-observation")
        except KeyError:
            out.missing("尚无本次宏观观察结果，无法提供区间行情。")
            return
        if saved.get("kind") != "research_observation" or saved.get("run_id") != record["id"]:
            _fail("宏观观察的存档归属不一致。")
        observation = saved["result"]
    out.json("宏观观察原件.json", "source", "保存时的时段定义、基准、计算口径与行情", {
        "run_id": record["id"], "period": record.get("period"), "observation": observation})
    curves = observation["series"]
    out.csv("区间行情与基准.csv", "observation_summary", "各只股票和指数的区间表现；收益以比例记录",
            ("code", "name", "unit", "start_value", "end_value", "change", "excess", "missing_days"),
            ({k: v for k, v in curve.items() if k != "points"} for curve in curves))
    out.csv("逐日逐标的行情.csv", "observation_prices", "原始收盘、单位与累计涨跌；缺失保留空值",
            ("date", "code", "name", "unit", "raw", "change"),
            ({"code": c["code"], "name": c["name"], "unit": c["unit"], **point} for c in curves for point in c["points"]))
    out.notes.extend([observation.get("basis") or "所选区间使用已保存的观察序列。", "宏观时段观察不产生模拟成交、交割单或资金账本。"])


def _settlement(fills):
    for fill in fills:
        row = {**fill, "fill_price": fill.get("fill_price", fill.get("price"))}
        fees = fill.get("fees")
        if isinstance(fees, dict):
            row.update({key: fees.get(key) for key in ("commission", "stamp_tax", "transfer_fee")})
            if fees and all(v is not None for v in fees.values()):
                total = sum((Decimal(str(v)) for v in fees.values()), Decimal(0))
                row["total_fees"] = str(total)
                if fill.get("side") in {"buy", "sell"} and fill.get("notional") is not None:
                    amount = Decimal(str(fill["notional"]))
                    row["cash_change"] = str((amount if fill["side"] == "sell" else -amount) - total)
        yield row


def _deliveries(out, folder, fills):
    out.csv(folder + "模拟交割单.csv", "settlements", "仅含实际模拟成交；净收付按原成交额和各项费用计算",
            ("date", "security_id", "side", "quantity", "fill_price", "notional", "commission", "stamp_tax",
             "transfer_fee", "total_fees", "cash_change", "order_id", "fill_id"), _settlement(fills))


def _v04_events(store, account):
    """Trace from this result's frozen terminal event, never from today's account."""
    previous = account["last_event_id"]
    for sequence in range(account["revision"], -1, -1):
        event = store.get_document(previous)
        state = event["state"]
        if (event["kind"] != "v04_account_event" or event["sequence"] != sequence or
                event["account_id"] != account["account_id"] or state["last_event_id"] != previous or
                state["revision"] != sequence or (sequence == account["revision"] and state != account)):
            _fail("已归档账户末端与账本事件链不一致。")
        details = event["details"]
        yield {"sequence": sequence, "event_id": previous, "event_type": event["event_type"],
               "recorded_at": event["recorded_at"], "date": details.get("execute_date") or details.get("date") or state.get("latest_balance_date"),
               "business_event_id": event["business_event_id"], "cash": state["cash"], "details": details,
               "lots": state.get("lots"), "receivables": state.get("receivables"), "tax_payables": state.get("tax_payables")}
        previous = event["previous_event_id"]
    if previous is not None:
        _fail("归档账户事件链没有结束于初始事件。")


def _v04_account(out, store, folder, result):
    from .v04_objects import iter_daily_records
    from .v04_result_rows import EVALUATION_TABLES
    marks = result.get("equity_curve")
    if marks is not None:
        out.csv(folder + "每日账户估值.csv", "ledger_daily", "每日期末现金、权益、估值和当日批次",
                ("date", "cash", "holdings_value", "equity", "receivables", "tax_payables", "status"), marks)
        out.csv(folder + "逐股持仓批次.csv", "positions", "每天收盘在账的持仓批次",
                ("date", "security_id", "lot_id", "quantity", "cost", "buy_date", "weight"),
                ({"date": m["date"], **lot, "weight": m.get("position_weights", {}).get(lot["security_id"])}
                 for m in marks for lot in m.get("lots", [])))
    account = result.get("account", {})
    if account.get("last_event_id"):
        out.csv(folder + "冻结账户事件账本.csv", "ledger_events", "自报告末端向前逐笔倒查；序号为记账顺序",
                ("sequence", "date", "event_type", "cash", "event_id", "business_event_id", "recorded_at"),
                _v04_events(store, account))
    else:
        out.missing(folder + "报告未保存账户末端事件；无法提供事件级账本。")
    if "fills" in result:
        _deliveries(out, folder, result["fills"])
    else:
        out.missing(folder + "归档报告缺少成交表，无法提供交割单。")
    if "daily" in result:
        def decisions():
            for day in iter_daily_records(store, result):
                for table in sorted(EVALUATION_TABLES | {"exits"}):
                    for row in day.get("evaluation", {}).get(table, []):
                        yield {"date": day["date"], "table": table, **row}
                for table, group in (("excluded", day.get("draft", {}).get("excluded", [])),
                                     ("orders", (day.get("publication") or {}).get("orders", []))):
                    for row in group:
                        yield {"date": day["date"], "table": table, **row}
        out.csv(folder + "每日逐股决定与订单.csv", "security_decisions", "原候选、筛选、排除、退出与发布订单",
                ("date", "security_id", "table", "status", "reason", "order_id", "side", "quantity"), decisions())


def _v04(out, store, record):
    from .v04_result_rows import bounded_utf8_chunks, export_json, iter_table
    out.chunks("旧研究/完整归档报告.json", "source", "原报告和已校验的明细分片",
               bounded_utf8_chunks(export_json(store, record)))
    result = record.get("result") or {}
    for i, variant in enumerate(result.get("results", [result])):
        folder = f"旧研究/账户{i+1}/" if "results" in result else "旧研究/"
        if "account" in variant or "fills" in variant or "equity_curve" in variant:
            _v04_account(out, store, folder, variant)
        if record.get("type") == "factor" or "rows" in variant and "diagnostics" in variant:
            _diagnostics(out, folder, variant)
            for table, name, columns in (
                ("rows", "逐股因子样本", ("date", "security_id", "factor_value", "factor_status", "factor_reason", "label_value", "label_status")),
                ("group_members", "逐股分组", ("date", "security_id", "diagnostic", "group")),
            ):
                out.csv(folder + name + ".csv", table, "从完整研究归档中读取" + name, columns, iter_table(store, variant, table))
        if record.get("type") == "macro":
            for key, title in (("observations", "登记观察"), ("as_of_observations", "时点观察")):
                if isinstance(variant.get(key), list):
                    out.csv(folder + title + ".csv", key, title,
                            ("series", "period", "value", "unit", "published_at", "acquired_at", "revision", "source_url"), variant[key])
    if record.get("type") in {"macro", "factor"}:
        out.notes.append("独立观察类研究不产生模拟账户、成交或交割单。")


SNAPSHOT_TABLES = {
    "orders": ("逐笔订单", ("id", "decision_date", "execution_date", "security_id", "side", "quantity", "status", "reason")),
    "fills": ("模拟交割单", ()),
    "ledger": ("账户事件账本", ("date", "kind", "security_id", "cash", "receivables", "equity")),
    "equity_curve": ("每日账户估值", ("date", "cash", "market_value", "receivables", "equity", "nav", "positions")),
    "signals": ("每日策略信号", ("date", "weights", "reason")),
    "closed_trades": ("已平仓交易", ("security_id", "entry_date", "exit_date", "realized_pnl")),
    "open_trades": ("未平仓交易", ("security_id", "entry_date", "exit_date", "realized_pnl")),
}


def _snapshot_sheet(out, folder, table, rows, *, individual=False):
    if table == "fills":
        _deliveries(out, folder, rows)
    elif individual and table == "equity_curve":
        out.csv(folder + "逐股每日持仓.csv", "positions", "每日收盘股份数", ("date", "security_id", "quantity"),
                ({"date": mark["date"], "security_id": sid, "quantity": qty}
                 for mark in rows for sid, qty in mark.get("positions", {}).items()))
    elif individual and table == "signals":
        def targets():
            for signal in rows:
                priorities = {sid: rank for rank, sid in enumerate(signal.get("priority", []), 1)}
                for sid, weight in signal.get("weights", {}).items():
                    yield {"date": signal["date"], "security_id": sid, "target_weight": weight,
                           "priority": priorities.get(sid), "rebalance": signal.get("rebalance"), "reason": signal.get("reason")}
        out.csv(folder + "逐日逐股目标.csv", "security_signals", "原信号中明确记录的目标权重与优先顺序",
                ("date", "security_id", "target_weight", "priority", "rebalance", "reason"), targets())
    else:
        name, keys = SNAPSHOT_TABLES[table]
        out.csv(folder + name + ".csv", table, "旧快照归档的" + name, keys, rows)


def _snapshot_scenarios(out, folder, result, reader):
    # External derived_* tables are appended by the engine one whole scenario at a time.
    # A single pass per CSV projection bounds both memory and decompression work.
    declared, folders = {}, {}
    inline = result.get("derived_details", {})
    for index, item in enumerate(result.get("derived_scenarios", []), 1):
        sid = item.get("scenario_id")
        if not isinstance(sid, str) or not sid or sid in declared:
            _fail("旧快照派生情景编号为空或重复。")
        declared[sid] = item.get("detail_counts", {})
        folder_id = quote(sid, safe="-_")[:120]
        folders[sid] = folder + f"派生情景/{index}-{folder_id}/"
        out.json(folders[sid] + "情景登记.json", "scenario", "冻结情景的编号、区间、参数、指标和样本数", item)
    if set(inline) - set(declared):
        _fail("旧快照包含没有情景登记的派生账户。")
    for table, (name, _) in SNAPSHOT_TABLES.items():
        external_table = "derived_" + table
        for individual in ((False, True) if table in {"signals", "equity_curve"} else (False,)):
            observed = set()

            def write(sid, raw):
                if sid not in declared or sid in observed:
                    _fail("旧快照派生账户明细出现未知或重复的情景批次。")
                observed.add(sid)
                count = 0
                def counted():
                    nonlocal count
                    for row in raw:
                        count += 1
                        yield row
                _snapshot_sheet(out, folders[sid], table, counted(), individual=individual)
                expected = declared[sid].get(table)
                if expected is not None and count != expected:
                    _fail(f"派生情景 {sid} 的{name}实际 {count} 行，与登记的 {expected} 行不符。")

            if reader and external_table in reader.tables:
                for sid, group in groupby(reader.iter_rows(external_table), key=lambda r: r["scenario_id"]):
                    write(sid, (r["row"] for r in group))
            for sid, expected in declared.items():
                if sid in observed:
                    continue
                if table in inline.get(sid, {}):
                    write(sid, iter(inline[sid][table]))
                elif expected.get(table) == 0:
                    write(sid, iter(()))
                elif not individual:
                    missing = f"（登记 {expected[table]} 行）" if table in expected else ""
                    out.missing(f"派生情景 {sid} 未保存可读取的{name}{missing}。")


def _snapshot(out, store, record):
    from .v04_result_rows import bounded_utf8_chunks, export_json
    out.chunks("旧快照/完整归档报告.json", "source", "冻结运行报告，包含引用的完整明细表",
               bounded_utf8_chunks(export_json(store, record)))
    output = record.get("result", {})
    if record.get("run_kind") == "labels" and output.get("rows_count") is not None:
        ref = output.get("detail_refs")
        if ref:
            reader = DetailReader(store.root / "research-details", ref["detail_id"])
            if reader.refs != ref:
                _fail("旧标签研究的明细分片与归档不一致。")
            label_rows = reader.iter_rows("labels")
        else:
            label_rows = output.get("rows")
        if label_rows is not None:
            count = out.csv("旧快照/逐股标签.csv", "labels", "冻结的标签收益、价格与未成熟原因",
                            ("anchor_date", "security_id", "horizon", "entry_date", "label_end_date",
                             "entry_open", "exit_close", "return", "status", "reason"), label_rows)
            if count != output["rows_count"]:
                _fail("逐股标签数量与冻结研究的汇总不一致。")
        else:
            out.notes.append("这份标签研究仅归档统计摘要，没有逐股标签。")
        out.notes.append("标签研究不生成账户成交或模拟交割单。")
        return

    def accounts(node, location):
        if isinstance(node, dict):
            if isinstance(node.get("equity_curve"), list) and ("fills" in node or "detail_refs" in node):
                yield location, node
            else:
                for key, value in node.items():
                    if isinstance(value, (list, dict)):
                        yield from accounts(value, [*location, key])
        elif isinstance(node, list):
            for index, value in enumerate(node):
                if isinstance(value, (list, dict)):
                    yield from accounts(value, [*location, index])
    found = False
    for index, (location, result) in enumerate(accounts(output, []), 1):
        found = True
        folder = f"旧快照/账户{index}/"
        out.json(folder + "账户归属.json", "account_identity", "对应该次冻结报告的位置与输入指纹", {
            "run_id": record.get("id"), "result_path": ["result", *location],
            "spec_hash": result.get("manifest", {}).get("spec_hash"), "snapshot_id": result.get("snapshot_id"),
            "snapshot_hash": result.get("snapshot_hash")})
        ref = result.get("detail_refs")
        reader = None
        if ref:
            reader = DetailReader(store.root / "research-details", ref["detail_id"])
            if reader.refs != ref:
                _fail("旧快照报告与明细分片不相符。")
        def has(table):
            return (table in result or reader and (table in reader.tables or result.get("detail_counts", {}).get(table) == 0))
        def rows(table):
            if reader and table in reader.tables:
                yield from reader.iter_rows(table)
            else:
                yield from result.get(table, [])
        for table in SNAPSHOT_TABLES:
            if has(table):
                _snapshot_sheet(out, folder, table, rows(table))
                if table in {"equity_curve", "signals"}:
                    _snapshot_sheet(out, folder, table, rows(table), individual=True)
            elif table == "fills":
                out.missing(folder + "旧快照未保存逐笔成交。")
        _snapshot_scenarios(out, folder, result, reader)
    if not found:
        note = "这份旧快照研究未归档逐日账户曲线和成交；其原始研究结果完整收录在 JSON 中。"
        if record.get("run_kind") in {"backtest", "macro_compare"} and output.get("status") == "completed":
            out.missing(note)
        else:
            out.notes.append(note)


def write_observation_evidence(archive, store, source, record, *, result_dir=None, prefix=""):
    """Append evidence to an open ZIP. Metadata counts include only actually emitted rows."""
    out = _Evidence(archive, prefix)
    if source == "factor":
        _compact_factor(out, record, result_dir)
    elif source == "macro":
        _macro(out, store, record)
    elif source == "v04":
        _v04(out, store, record)
    elif source == "snapshot":
        _snapshot(out, store, record)
    else:
        raise ValueError("未知研究归档类型")
    return {"files": out.files, "notes": out.notes, "partial": out.partial, "security_ids": sorted(out.sids)}
