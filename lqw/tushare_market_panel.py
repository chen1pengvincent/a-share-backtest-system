"""Prepare the existing precision-panel compiler from a frozen Tushare market roster."""
from datetime import date
import json
from pathlib import Path

import numpy as np

from . import precision_bootstrap as precision
from .contracts import ResearchBlocked
from .tushare_sync import MARKETS, select_roster


def _fail(message):
    raise ResearchBlocked("tushare_market_panel", message)


def check_panel_permissions(plan, profile, done=0):
    """Recheck the exact outstanding API calls, including a frozen quarterly VIP choice."""
    if not plan.get("credential_id") or plan["credential_id"] != profile.get("credential_id"):
        _fail("研究版本绑定了原来校验的 Token，请切回原凭据再继续。")
    required = {batch["api"] for batch in plan["batches"][done:]}
    missing = sorted(required - set(profile.get("apis") or []))
    if missing:
        _fail("原 Token 当前未核验以下研究必需接口的权限：" + "、".join(missing)
              + "。请重新校验权限后继续，已经保存的批次可接着使用。")


def prepare_market_panel(store, path, plan, securities, profile):
    """Return the canonical plan consumed by pull_batch / finish_panel; perform no network I/O."""
    from .tushare_pull import GROUPS, build_plan

    if plan.get("purpose") != "panel":
        _fail("请选择生成回测用日线版本。")
    if not profile.get("apis") or not plan.get("credential_id") or plan["credential_id"] != profile.get("credential_id"):
        _fail("请先校验这次研究版本绑定的原 Token 和接口权限。")
    markets = plan["markets"]
    if "bj" in markets or any(str(row.get("ts_code", "")).endswith(".BJ") for row in securities):
        _fail("当前回测引擎尚未实现北交所交易规则。五个市场均可下载原始数据，生成回测版本时请选择沪深市场。")
    start, end = plan["start"], plan["end"]
    selected = select_roster(securities, markets, start, end)
    if not selected or len(selected) != len(securities):
        _fail("冻结名录为空，或证券、上市日期与所选市场及研究区间不一致。")
    codes = [r["ts_code"] for r in selected]
    if len(set(codes)) != len(codes):
        _fail("冻结名录中同一代码对应多次上市身份，当前精度面板无法区分，请保留原始数据。")
    if any(not r.get("list_date") for r in selected):
        _fail("冻结名录缺少证券上市日期，无法确定稳定的回测证券身份。原始名录已保留。")
    groups = list(GROUPS)
    # The original stock_basic partitions are already frozen. Reusing their membership
    # also preserves delisted securities across restarts and avoids a second live lookup.
    batches = [b for b in build_plan(groups, profile, start, end, codes) if b["api"] != "stock_basic"]
    canonical = {"start": start, "end": end, "markets": markets, "groups": groups, "codes": sorted(codes),
                 "scope": "、".join(MARKETS[k] for k in markets), "batches": batches,
                 "credential_id": plan["credential_id"]}
    check_panel_permissions(canonical, profile)
    # The writer retains NumPy columns in memory. This is a size indicator, not an
    # admission limit: exchange holidays, late starts and missing bars reduce the actual rows.
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    starts = [max(first, date.fromisoformat(row["list_date"])) for row in selected]
    ends = [min(last, date.fromisoformat(row["delist_date"])) if row.get("delist_date") else last
            for row in selected]
    weekdays = np.busday_count(np.array(starts, dtype="datetime64[D]"),
                                np.array(ends, dtype="datetime64[D]") + np.timedelta64(1, "D"))
    canonical["security_weekdays_upper_bound"] = int(weekdays.sum())

    fields = precision.STOCK_BASIC_FIELDS.split(",")
    partitions = {}
    for status in ("L", "D", "P"):
        rows = [{k: row.get(k) for k in fields} for row in selected if row.get("list_status") == status]
        partitions[Path(path) / "raw" / "master" / (status + ".json")] = {
            "api": "stock_basic", "source": "frozen_market_roster", "rows": rows}
    with store.freeze():
        for target, payload in partitions.items():
            if target.exists() and json.loads(target.read_text(encoding="utf-8")) != payload:
                _fail("已有研究名录与冻结证券名单不一致。已保存的数据保留，请核对本次任务。")
        for target, payload in partitions.items():
            if not target.exists():
                precision._atomic_write_json(target, payload)
    return canonical
