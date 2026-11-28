"""Assemble the already acquired case inputs; no network or credentials."""
from pathlib import Path
import json
import shutil
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lqw.akshare_provider import ledger_root, digest, canonical, validate_result
from lqw.daily_research import check_bundle, REQUIRED_FUNCTIONS

root = Path(__file__).resolve().parents[1]
ev = root / "evidence/daily-research-20261011"
old = root / "evidence/real-pilot-20261011"
out = ev / "frozen-inputs-v1"
if out.exists():
    print(check_bundle(out)[0]["id"])
    raise SystemExit(0)
out.mkdir()
shutil.copy2(ev / "research-plan-v2.json", out / "plan.json")
manifest = {"schema_version": "lqw-daily-inputs-v1", "plan_file": "plan.json", "proofs": {}, "akshare_results": [],
    "source_alternatives": [
        {"purpose": "benchmark", "first": "stock_zh_index_daily_em/sh000300", "outcome": "two_ProxyError_attempts_preserved",
         "selected": "stock_zh_index_daily/sh000300", "reason": "supported_Sina_unadjusted_price_index_explicit_market"},
        {"purpose": "suspension_crosscheck", "interface": "stock_tfp_em", "requested_date": "20250612",
         "outcome": "invalid_historical_filter_returns_2026_rows", "use": "excluded_from_historical_no_suspension_evidence"}], "files": []}
sources = [
    ("trading_rules", old / "public-sources-supplement/szse-rules-2023-formal.pdf", "2023年正式交易规则；普通主板数量、价格单位、卖出约束；适用2024—2025"),
    ("t_plus_one", ev / "official-rules/szse-a-share-t-plus-one-20210108.html", "普通A股当日买入、下一交易日可卖；不声称全部账户交收同刻"),
    ("stamp_law", old / "public-sources-supplement/stamp-tax-law-2021.html", "证券交易印花税基准及出让方纳税"),
    ("stamp_table", old / "tax-fee-supplement/stamp-tax-table-2.jpg", "税目表证券交易千分之一；须结合减半通知"),
    ("stamp_reduction", old / "public-sources/stamp-tax-2023.html", "2023年8月28日起证券交易印花税减半"),
    ("transfer_fee", old / "fee-notice-image/xyzq-transfer-fee-notice.png", "中登通知的券商转载图：2022年4月29日起A股成交金额0.01‰双向；保留转载身份"),
    ("dividend_2025_06", old / "public-sources/dividend-2025-june.pdf", "普通无限售A股登记6月11日、除息及派息6月12日，每10股3.62元税前"),
    ("dividend_2025_10", old / "public-sources/dividend-2025-october.pdf", "普通无限售A股登记10月14日、除息及派息10月15日，每10股2.36元税前"),
]
(out / "proofs").mkdir()
for name, path, meaning in sources:
    side = path.with_suffix(".source.json") if name == "t_plus_one" else path.with_suffix(".json")
    source = json.loads(side.read_bytes())
    if digest(path.read_bytes()) != source["sha256"]:
        raise ValueError("proof changed: " + name)
    dest = "proofs/" + name + path.suffix
    shutil.copy2(path, out / dest)
    shutil.copy2(side, out / ("proofs/" + name + ".source.json"))
    manifest["proofs"][name] = {"path": dest, "url": source.get("url", source.get("source_url")), "meaning": meaning,
        "source_record": "proofs/" + name + ".source.json", "known_at": None}
(out / "results").mkdir()
selected = set()
for path in sorted((ev / "akshare").glob("*.receipt.json")):
    result = validate_result(json.loads(path.read_bytes()))
    fn = result["call"]["function"]
    include = result["status"] != "success" or fn not in REQUIRED_FUNCTIONS or fn != "stock_zh_a_hist" or result["call"]["params"]["end_date"] == "20251231"
    if not include:
        continue
    dest = "results/" + path.name
    shutil.copy2(path, out / dest)
    manifest["akshare_results"].append(dest)
    for ref in result["http_receipts"]:
        relative = ref["receipt"]
        receipt = json.loads((ledger_root() / relative).read_bytes())
        target = out / "http" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ledger_root() / relative, target)
        if "body_path" in receipt:
            target = out / "http" / receipt["body_path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ledger_root() / receipt["body_path"], target)
for path in sorted(out.rglob("*")):
    if path.is_file():
        manifest["files"].append({"path": path.relative_to(out).as_posix(), "bytes": path.stat().st_size, "sha256": digest(path.read_bytes())})
manifest["id"] = digest(canonical(manifest))
(out / "manifest.json").write_bytes(canonical(manifest))
print(check_bundle(out)[0]["id"])
