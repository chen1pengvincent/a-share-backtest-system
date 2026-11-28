"""Reproducible qualification of the first Tushare + AKShare daily case.

Inputs are immutable, source bytes are retained, and qualification is recomputed
before new work. No historical-publication or human-review receipt is invented.
"""
from collections import defaultdict
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile

from .akshare_provider import validate_result, replay_frozen_result, digest as bytes_hash
from .contracts import ResearchBlocked, decimal
from .data import canonical, _normalise, write_snapshot
from .daily_contract import EVIDENCE, make_contract, checked_contract, WARNINGS, PLAN_HASH
from .ingestion import validate_collection
from .store import digest, utcnow, StoreError

VERSION = "lqw-daily-inputs-v1"
SID = "CN_A_SZ_SDB_1991"
CODE = "000001.SZ"
REQUIRED_FUNCTIONS = {"stock_zh_a_hist", "stock_zh_index_daily", "stock_fhps_detail_em",
                      "tool_trade_date_hist_sina", "stock_info_sz_name_code", "stock_info_sz_change_name"}
REQUIRED_PROOFS = {"trading_rules", "t_plus_one", "stamp_law", "stamp_table", "stamp_reduction",
                   "transfer_fee", "dividend_2025_06", "dividend_2025_10"}
# These exact originals were read for this fixed case. A self-signed replacement
# package cannot substitute unrelated prose for a rule or implementation.
REVIEWED_PROOF_HASHES = {
    "dividend_2025_06": "8bf97bef99283c2095f82cb20f55487c7bd1830de471d6f5446ecd2cc6b4bc29",
    "dividend_2025_10": "97e7ef8fcfa0be1acf203c0409242cff48fbe0d8b58dbbb9c4adfe0ae15a82de",
    "stamp_law": "d652677c4fe3bd554c1bd58c2752c9cad7d6d2fc19dd566f47e52ceae02edfb8",
    "stamp_reduction": "e76d5d595b044faf6dda6e1b68d18a4c32b1458e54d5f8d43f106235d477b810",
    "stamp_table": "7a8252fe595570fed7c52cd13c32b57ed02f4c23f255bd295576667a3b3597bc",
    "t_plus_one": "1b6418b1dfdbd3c52cf50e9077fdfdcd088a6af71cdf1381973eaed1e128987f",
    "trading_rules": "7018114a6e11deb239c2a72e71e49defc6e8841b3e2c093b3bbf809282c67222",
    "transfer_fee": "6a79dfa8907ca718ef47c86ae830e60409496400f9ade9db2323943dbb7be825",
}


def fail(code, message):
    raise ResearchBlocked(code, message)


def _file(root, path):
    if not isinstance(path, str) or not path or Path(path).is_absolute() or any(s in {"", ".", ".."} for s in path.split("/")):
        fail("daily_input_path", "研究输入路径不合法。")
    result = root / path
    if not result.is_file() or any(p.is_symlink() for p in [result, *result.parents] if p != root.parent):
        fail("daily_input_path", "研究输入缺失或包含符号链接。")
    return result


def check_bundle(path):
    root = Path(path).expanduser().resolve()
    manifest = json.loads(_file(root, "manifest.json").read_bytes())
    if manifest.get("schema_version") != VERSION or manifest.get("id") != digest({k: v for k, v in manifest.items() if k != "id"}):
        fail("daily_input_hash", "研究输入清单损坏。")
    declared = {"manifest.json"}
    total = 0
    for f in manifest.get("files", []):
        file = _file(root, f["path"])
        total += file.stat().st_size
        if f["path"] in declared or file.stat().st_size != f["bytes"] or bytes_hash(file.read_bytes()) != f["sha256"] or total > 50_000_000:
            fail("daily_input_hash", "研究输入原件不一致、重复或超过预算。")
        declared.add(f["path"])
    if {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()} != declared:
        fail("daily_input_files", "研究输入目录与清单不一致。")
    plan = json.loads(_file(root, manifest["plan_file"]).read_bytes())
    contract = make_contract(plan)
    if set(manifest.get("proofs", {})) != REQUIRED_PROOFS:
        fail("daily_proof_scope", "缺少本例所需制度或两份分红实施证据。")
    for name, proof in manifest["proofs"].items():
        if not proof.get("url") or not proof.get("meaning") or proof.get("path") not in declared or proof.get("source_record") not in declared:
            fail("daily_proof_scope", "制度及实施证据必须关联原件、来源和用途。")
        source = json.loads(_file(root, proof["source_record"]).read_bytes())
        original = _file(root, proof["path"]).read_bytes()
        if (bytes_hash(original) != REVIEWED_PROOF_HASHES[name] or source.get("sha256") != REVIEWED_PROOF_HASHES[name]
                or source.get("bytes") != len(original) or source.get("url", source.get("source_url")) != proof["url"]):
            fail("daily_proof_hash", "制度或分红实施原件、来源记录与本例已核读版本不一致。")
    results = {}
    for relative in manifest.get("akshare_results", []):
        r = validate_result(json.loads(_file(root, relative).read_bytes()), root / "http")
        if r.get("status") != "success":
            continue
        fn = r["call"]["function"]
        if fn in REQUIRED_FUNCTIONS:
            if fn in results:
                fail("daily_duplicate_source", "同一用途有多份候选资料，必须事先明确选用版本。")
            results[fn] = r
    if set(results) != REQUIRED_FUNCTIONS:
        fail("daily_akshare_missing", "AKShare核对资料未齐；不会以一个成功接口替代其他用途。")
    params = {"stock_zh_a_hist": {"symbol": "000001", "period": "daily", "start_date": "20241101", "end_date": "20251231", "adjust": "", "timeout": 20},
        "stock_zh_index_daily": {"symbol": "sh000300"}, "stock_fhps_detail_em": {"symbol": "000001"},
        "tool_trade_date_hist_sina": {}, "stock_info_sz_name_code": {"symbol": "A股列表"},
        "stock_info_sz_change_name": {"symbol": "简称变更"}}
    for fn, r in results.items():
        if r["call"]["params"] != params[fn] or r["call"].get("plan_sha256") != PLAN_HASH or not r.get("http_receipts"):
            fail("daily_source_scope", "AKShare接口、证券、复权方式或请求范围与计划不符。")
        replay_frozen_result(r, root / "http")
    return manifest, contract, results


def _day(value):
    from datetime import date
    if isinstance(value, str) and re.fullmatch(r"\d{8}", value):
        value = value[:4] + "-" + value[4:6] + "-" + value[6:]
    if isinstance(value, str) and re.match(r"\d{4}-\d{2}-\d{2}(?:T|$)", value):
        try:
            return date.fromisoformat(value[:10]).isoformat()
        except ValueError:
            pass
    fail("daily_date", "关键日期缺失或无法识别。")


def _unique(rows, key, label):
    output = {}
    for row in rows:
        k = key(row)
        if k in output:
            fail("daily_duplicate", label + "出现重复记录；未静默删除。")
        output[k] = row
    return output


def compile_inputs(workspace, collection_id, bundle_path):
    manifest, contract, ak = check_bundle(bundle_path)
    if not re.fullmatch(r"collection-[a-f0-9]{64}", collection_id):
        fail("daily_collection", "主数据必须引用完整Tushare采集版本。")
    collection = validate_collection(workspace, collection_id.removeprefix("collection-"))
    if collection["metadata"]["status"] != "completed":
        fail("daily_collection", "Tushare采集尚未完成。")
    import pyarrow.parquet as pq
    raw = defaultdict(list)
    primary_dir = Path(workspace) / "collections" / collection["id"]
    accepted = {r["receipt_id"] for r in collection["metadata"]["requests"] if r["status"] == "completed"}
    for f in collection["files"]:
        for r in pq.ParquetFile(primary_dir / f["path"]).read().to_pylist():
            if r["receipt_id"] in accepted:
                raw[f["table"]].append(json.loads(r["record_json"]))
    plan, proofs = contract["plan"], manifest["proofs"]
    start, end = plan["dates"]["raw_start"], plan["dates"]["raw_end"]
    for api in ("daily", "adj_factor", "stk_limit", "suspend_d", "namechange", "dividend", "stock_basic"):
        if any(r.get("ts_code") != CODE for r in raw[api]):
            fail("daily_identity", "主数据出现范围外证券，不能删行掩盖。")
    calendars = {ex: _unique([r for r in raw["trade_cal"] if r["exchange"] == ex], lambda r: _day(r["cal_date"]), "交易日历") for ex in ("SSE", "SZSE")}
    days = sorted(d for d, r in calendars["SZSE"].items() if start <= d <= end and r["is_open"] == 1)
    if len(days) != 286 or days != sorted(d for d, r in calendars["SSE"].items() if start <= d <= end and r["is_open"] == 1):
        fail("daily_calendar", "两所日历与登记的完整范围不一致。")
    akdays = [_day(r["trade_date"]) for r in ak["tool_trade_date_hist_sina"]["rows"] if start <= _day(r["trade_date"]) <= end]
    if sorted(akdays) != days:
        fail("daily_calendar", "新浪与Tushare交易日期存在重复、遗漏或多出。")
    for ex, rows in calendars.items():
        from datetime import date, timedelta
        count = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
        expected_days = {(date.fromisoformat(start) + timedelta(days=i)).isoformat() for i in range(count)}
        if set(rows) != expected_days or any(type(r["is_open"]) is not int or r["is_open"] not in {0, 1} for r in rows.values()):
            fail("daily_calendar", "原始日历未覆盖完整自然日范围。")
    master = raw["stock_basic"]
    names = [r for r in raw["namechange"] if _day(r["start_date"]) <= start and (not r.get("end_date") or _day(r["end_date"]) >= end)]
    akmaster = [r for r in ak["stock_info_sz_name_code"]["rows"] if r["A股代码"] == "000001"]
    aknames = [r for r in ak["stock_info_sz_change_name"]["rows"] if r["证券代码"] == "000001"]
    overlapping_names = [r for r in raw["namechange"] if _day(r["start_date"]) <= end and (not r.get("end_date") or _day(r["end_date"]) >= start)]
    if (len(master) != 1 or master[0]["list_date"] != "19910403" or master[0].get("delist_date") or master[0]["exchange"] != "SZSE"
            or len(names) != 1 or overlapping_names != names or names[0]["name"] != "平安银行" or len(akmaster) != 1 or _day(akmaster[0]["A股上市日期"]) != "1991-04-03"
            or not any(_day(r["变更日期"]) == "2012-08-02" and r["变更后简称"] == "平安银行" for r in aknames)
            or any(start <= _day(r["变更日期"]) <= end for r in aknames)):
        fail("daily_identity", "历史名称、代码或上市身份核对失败。")
    primary = {api: _unique(raw[api], lambda r: _day(r["trade_date"]), api) for api in ("daily", "adj_factor", "stk_limit", "index_daily")}
    for api, rows in primary.items():
        if sorted(rows) != days:
            fail("daily_coverage", api + "日期缺失或超出范围；未取交集或删日。")
    akprices = _unique(ak["stock_zh_a_hist"]["rows"], lambda r: _day(r["日期"]), "AK股票价格")
    akindex = _unique([r for r in ak["stock_zh_index_daily"]["rows"] if start <= _day(r["date"]) <= end], lambda r: _day(r["date"]), "AK指数")
    if sorted(akprices) != days or sorted(akindex) != days or any(r.get("股票代码") != "000001" for r in akprices.values()):
        fail("daily_coverage", "AKShare股票或基准身份、日期不一致。")
    if any(r.get("ts_code") != "000300.SH" for r in primary["index_daily"].values()):
        fail("daily_benchmark", "基准代码不一致。")
    # Known suspension rows cannot be concealed by a returned daily candle.
    suspensions = defaultdict(list)
    for row in raw["suspend_d"]:
        suspensions[_day(row["trade_date"])].append(row)
    bars, comparisons, benchmark = [], [], []
    tolerance = plan["cross_source_precision"]
    for day in days:
        t, a, limits, factor = primary["daily"][day], akprices[day], primary["stk_limit"][day], primary["adj_factor"][day]
        diff = {}
        for field, cn in (("open", "开盘"), ("high", "最高"), ("low", "最低"), ("close", "收盘")):
            x, y = decimal(t[field]), decimal(a[cn])
            if min(x, y) <= 0 or x % decimal(".01") or y % decimal(".01") or abs(x-y) > decimal(tolerance["ohlc_abs_cny"]):
                fail("daily_price_conflict", day + "原始价格缺失或两渠道实质冲突。")
            diff[field] = str(x-y)
        shares, akshares = decimal(t["vol"])*100, decimal(a["成交量"])*100
        amount, akamount = decimal(t["amount"])*1000, decimal(a["成交额"])
        if min(shares, akshares, amount, akamount) <= 0 or shares != shares.to_integral_value() or abs(shares-akshares) > decimal(tolerance["shares_abs"]) or abs(amount-akamount) > decimal(tolerance["amount_abs_cny"]):
            fail("daily_units_conflict", day + "成交量或成交额单位、精度核对失败。")
        if decimal(factor["adj_factor"]) <= 0:
            fail("daily_factor", "复权因子缺失；不会将复权价格与现金分红叠加。")
        if not decimal(t["low"]) <= min(decimal(t["open"]), decimal(t["close"])) <= max(decimal(t["open"]), decimal(t["close"])) <= decimal(t["high"]):
            fail("daily_price_relation", "开高低收关系不合法。")
        up, down, previous = (decimal(limits[k]) for k in ("up_limit", "down_limit", "pre_close"))
        if previous != decimal(t["pre_close"]) or up != (previous*decimal("1.1")).quantize(decimal(".01"), rounding=ROUND_HALF_UP) or down != (previous*decimal(".9")).quantize(decimal(".01"), rounding=ROUND_HALF_UP) or not down <= decimal(t["low"]) <= decimal(t["high"]) <= up:
            fail("daily_limit_conflict", day + "价格限制与普通主板规则或实际价格冲突。")
        if suspensions.get(day):
            fail("daily_suspension_conflict", day + "存在停复牌事件；需核对其范围，不能根据有日线就生成成交。")
        index_close, second_close = decimal(primary["index_daily"][day]["close"]), decimal(akindex[day]["close"])
        if min(index_close, second_close) <= 0 or abs(index_close-second_close) > decimal(tolerance["index_close_abs_points"]):
            fail("daily_benchmark_conflict", day + "基准价格缺失或冲突。")
        diff.update(volume_shares=str(shares-akshares), amount_cny=str(amount-akamount), index_points=str(index_close-second_close))
        comparisons.append({"date": day, "tushare": t, "akshare": a, "tushare_index": primary["index_daily"][day], "akshare_index": akindex[day], "differences": diff,
                            "selection": "Tushare", "reason": "pre_registered_primary_with_rounding_tolerance"})
        bars.append({"date": day, "security_id": SID, **{f: str(decimal(t[f])) for f in ("open", "high", "low", "close")},
            "volume": str(shares), "amount": str(amount), "limit_up": str(up), "limit_down": str(down), "suspended": False,
            "state": "normal", "state_basis": "dated_name_history_and_daily_limit_consistency",
            "known_at": None, "opening_state_known_at": None, "price_limits_known_at": None,
            "model_available_at": day + "T15:00:00+08:00", "opening_tradeability_basis": "no_known_suspension_daily_open_proxy",
            "source_refs": [collection_id, "daily-input-" + manifest["id"]]})
        benchmark.append({"date": day, "close": str(index_close), "known_at": None})
    actions, dividend_checks, dispositions = [], [], []
    for r in raw["dividend"]:
        related = any(r.get(k) and start <= _day(r[k]) <= end for k in ("ex_date", "record_date", "pay_date", "imp_ann_date", "ann_date"))
        if r.get("div_proc") == "实施" and related:
            if any(not r.get(k) for k in ("ex_date", "record_date", "pay_date", "imp_ann_date", "cash_div_tax")):
                fail("daily_corporate_missing", "范围相关的实施分红缺少关键金额或日期，不能先过滤后当成无事件。")
            if decimal(r.get("stk_div")) != 0 or any(r.get(k) is not None and decimal(r[k]) != 0 for k in ("stk_bo_rate", "stk_co_rate")):
                fail("daily_corporate_complex", "范围相关的送股或转增信息需要另行处理，不能只看现金字段。")
        dispositions.append({"raw": r, "use": "account_event" if r.get("div_proc") == "实施" and r.get("ex_date") and start <= _day(r["ex_date"]) <= end else "preserved_other_stage_or_outside_account_period"})
    implemented = [r for r in raw["dividend"] if r.get("div_proc") == "实施" and r.get("ex_date") and start <= _day(r["ex_date"]) <= end]
    akdiv = [r for r in ak["stock_fhps_detail_em"]["rows"] if r.get("除权除息日") and start <= _day(r["除权除息日"]) <= end]
    implemented = _unique(implemented, lambda r: _day(r["ex_date"]), "实施分红")
    akdiv = _unique(akdiv, lambda r: _day(r["除权除息日"]), "AK实施分红")
    if set(implemented) != set(akdiv) or set(implemented) != {"2025-06-12", "2025-10-15"}:
        fail("daily_corporate_coverage", "分红实施事件存在遗漏、重复或范围变化。")
    for ex, t in sorted(implemented.items()):
        a = akdiv[ex]
        amount = decimal(t["cash_div_tax"])
        record, pay, announced = _day(t["record_date"]), _day(t["pay_date"]), _day(t["imp_ann_date"])
        expected = ("2025-06-11", "2025-06-12", decimal(".362")) if ex == "2025-06-12" else ("2025-10-14", "2025-10-15", decimal(".236"))
        if ((record, pay, amount) != expected or record != _day(a["股权登记日"]) or a["方案进度"] != "实施分配"
                or abs(amount-decimal(a["现金分红-现金分红比例"])/10) > decimal(tolerance["cash_dividend_per_share_abs"])
                or not str(a["现金分红-现金分红比例描述"]).startswith("10派") or "含税" not in a["现金分红-现金分红比例描述"]
                or decimal(t["stk_div"]) != 0 or any(a.get(k) is not None and decimal(a[k]) != 0 for k in ("送转股份-送转总比例", "送转股份-送股比例", "送转股份-转股比例"))
                or not announced < record < ex <= pay
                or any(d not in days for d in (record, ex, pay))):
            fail("daily_corporate_conflict", "分红金额、每10股单位、实施阶段、关键日期或其他权益不一致。")
        proof = "dividend_2025_06" if ex == "2025-06-12" else "dividend_2025_10"
        actions.append({"id": "cash-" + ex, "security_id": SID, "kind": "cash_dividend", "record_date": record,
            "ex_date": ex, "pay_date": pay, "amount_per_share": str(amount), "known_at": None,
            "publication_date_evidence": announced, "source_refs": [collection_id, "daily-input-" + manifest["id"], proof],
            "tax_basis": "gross_before_personal_dividend_tax"})
        dividend_checks.append({"tushare": t, "akshare": a, "official_implementation": proofs[proof], "selected_amount_per_share": str(amount)})
    rule = {"id": "sz-main-normal-2024-2025-research", "board": "SZ_MAIN", "state": "normal", "effective_from": start,
        "effective_to": end, "buy_min": 100, "buy_step": 100, "sell_step": 100, "sell_odd_lot": True,
        "stamp_tax_sell": "0.0005", "transfer_fee": "0.00001", "t_plus": 1, "price_tick": "0.01", "known_at": None,
        "source": "公开制度原件及已注明的过户费通知转载；适用范围2024-11至2025-12",
        "source_refs": sorted(REQUIRED_PROOFS - {"dividend_2025_06", "dividend_2025_10"})}
    report = {"status": "passed", "data_quality": "automatically_checked", "historical_evidence": contract["historical_evidence"],
        "execution_assumptions": contract["assumptions"], "price_comparisons": comparisons, "dividend_comparisons": dividend_checks,
        "calendar_days": len(days), "evaluation_days": sum(d >= "2025-01-01" for d in days), "identity": {"tushare_master": master, "dated_name": names, "ak_current_only": akmaster, "ak_names": aknames},
        "raw_counts_preserved": {k: len(v) for k, v in raw.items()}, "event_policy": "all_raw_stages_retained_only_unique_implemented_cash_entitlements_posted", "event_dispositions": dispositions,
        "limit_policy": "Tushare_dated_limits_checked_against_price_and_normal_board_rule",
        "suspension_policy": "Tushare_empty_is_no_returned_event_not_proof_of_0930_fill; AK historical filter invalid and excluded",
        "source_independence": "Tushare plus AKShare Eastmoney/Sina/SZSE; upstream independence not guaranteed",
        "source_alternatives": manifest.get("source_alternatives", []), "proofs": proofs,
        "hard_errors": [], "limitations": WARNINGS}
    snapshot = {"evidence": EVIDENCE, "daily_research": contract, "price_basis": "raw", "volume_unit": "shares", "calendar": days,
        "securities": [{"security_id": SID, "name": "平安银行（原深圳发展银行）", "board": "SZ_MAIN", "list_date": "1991-04-03", "delist_date": None}],
        "aliases": [{"security_id": SID, "code": CODE, "effective_from": start, "effective_to": end}],
        "bars": bars, "benchmark": benchmark, "benchmark_kind": "price_index", "corporate_actions": actions, "rules": [rule],
        "quality": {"complete": True, "validated_contracts": ["identity", "calendar", "raw_prices", "corporate_cash", "applicable_rules", "model_timing"], "daily_report_sha256": digest(report)},
        "source": {"daily_input_id": "daily-input-" + manifest["id"], "collection_id": collection_id, "input_manifest_sha256": manifest["id"]},
        "warnings": WARNINGS, "coverage": {"start_date": start, "end_date": end, "securities": 1, "trading_days": len(days), "complete": True, "scope": "fixed_historical_case_daily_research"}}
    return _normalise(snapshot), report


def import_and_normalize(store, collection_id, path):
    manifest, _, _ = check_bundle(path)
    identity = "daily-input-" + manifest["id"]
    directory = store.root / "daily-inputs" / manifest["id"]
    with store.freeze():
        directory.parent.mkdir(exist_ok=True)
        if not directory.exists():
            temporary = Path(tempfile.mkdtemp(prefix=".daily-", dir=directory.parent))
            try:
                shutil.copytree(path, temporary, dirs_exist_ok=True)
                check_bundle(temporary)
                temporary.rename(directory)
            finally:
                if temporary.exists():
                    shutil.rmtree(temporary)
        check_bundle(directory)
        # Publish input ownership atomically: a killed import may leave an
        # unreferenced directory, never a document with half its files missing.
        input_payload = {"manifest_id": manifest["id"], "schema_version": VERSION}
        records = [(p.relative_to(store.root).as_posix(), identity, p.stat().st_size, bytes_hash(p.read_bytes()))
                   for p in sorted(directory.rglob("*")) if p.is_file()]
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT kind,payload_sha256 FROM documents WHERE id=?", (identity,)).fetchone()
            if prior and tuple(prior) != ("daily_input", digest(input_payload)):
                raise StoreError("日频研究输入版本冲突。")
            db.execute("INSERT OR IGNORE INTO documents VALUES(?,?,?,?,?)", (identity, "daily_input", utcnow(), canonical(input_payload).decode(), digest(input_payload)))
            for record in records:
                old = db.execute("SELECT owner_id,size,sha256 FROM files WHERE path=?", (record[0],)).fetchone()
                if old and tuple(old) != record[1:]:
                    raise StoreError("日频研究原件登记冲突。")
                db.execute("INSERT OR IGNORE INTO files VALUES(?,?,?,?)", record)
            actual = [tuple(r) for r in db.execute("SELECT path,owner_id,size,sha256 FROM files WHERE owner_id=? ORDER BY path", (identity,))]
            if actual != records:
                raise StoreError("日频研究原件登记不完整。")
        snapshot, report = compile_inputs(store.root, collection_id, directory)
        written = write_snapshot(store.root / "snapshots", snapshot)
        report_id = "daily-quality-" + digest(report)
        report_payload = {"snapshot_id": written["id"], "collection_id": collection_id, "daily_input_id": identity, "report": report}
        snap_doc = store.publish_snapshot_files(written["id"], related_document=(report_id, "daily_quality", report_payload))
        return {"status": "completed", "snapshot_id": snap_doc["id"], "quality_id": report_id, "daily_input_id": identity}


def require_qualification(store, metadata, *, purpose):
    from .multiyear_contract import VERSION as MULTIYEAR_VERSION
    if metadata.get("daily_research", {}).get("schema_version") == MULTIYEAR_VERSION:
        from .multiyear_inputs import require_qualification as require_multiyear
        return require_multiyear(store, metadata, purpose=purpose)
    if purpose not in {"backtest", "replay"}:
        fail("daily_purpose", "日频研究资料尚未验收统计检验、拟合、滚动研究或自动调度。")
    checked_contract(metadata.get("daily_research"))
    source = metadata.get("source", {})
    doc = store.get_document(source.get("daily_input_id"))
    if doc.get("kind") != "daily_input":
        fail("daily_input_document", "日频研究原件未登记。")
    expected, report = compile_inputs(store.root, source.get("collection_id"), store.root / "daily-inputs" / doc["manifest_id"])
    snapshot_id = metadata.get("snapshot_id") or metadata.get("id")
    if snapshot_id.startswith("snapshot-"):
        snapshot_id = snapshot_id.removeprefix("snapshot-")
    if bytes_hash(canonical(expected)) != snapshot_id:
        fail("daily_qualification_hash", "快照无法由原始资料及登记假设复算；没有授予研究资格。")
