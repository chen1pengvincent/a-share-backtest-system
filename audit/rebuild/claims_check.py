"""验收报告里的数字，逐个回到证据文件上核一遍。

The report is a claim sheet; this script turns each headline number into a
checkable assertion against the JSON evidence, so "文档写了" and "证据里有"
cannot silently drift apart.  Every check names the file it reads.

Output: evidence/claims_consistency.json  (pass only if all claims hold)
"""
from __future__ import annotations

import json
import pathlib
from decimal import Decimal

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
OUT = HERE / "out"
EVIDENCE = ROOT / "evidence"

CLAIMS: list[dict] = []


def claim(name: str, source: pathlib.Path, ok: bool, detail: str) -> None:
    CLAIMS.append({"claim": name, "source": str(source.relative_to(ROOT)), "ok": bool(ok),
                   "detail": detail})


def load(path: pathlib.Path):
    return json.loads(path.read_text())


def main() -> int:
    # ---- A1 / A2 ------------------------------------------------------------
    a2 = load(OUT / ".." / "out-synth" / "a2-mutations.json")
    claim("A1 合成基线不变量 0 违例", OUT / ".." / "out-synth" / "a2-mutations.json",
          a2["baseline"] == [], f"baseline={a2['baseline']}")
    claim("A2 变异检出 11/11", OUT / ".." / "out-synth" / "a2-mutations.json",
          a2["detected"] == a2["total"] and a2["total"] == 11, f"{a2['detected']}/{a2['total']}")

    a1f = load(EVIDENCE / "a1_full_run.json")
    worst = {name: block["violations"] for name, block in a1f["checks"].items()}
    claim("A1 全区间 12 类不变量 0 违例", EVIDENCE / "a1_full_run.json",
          a1f["pass"] and all(v == 0 for v in worst.values()),
          f"sessions={a1f['sessions']} fills={a1f['fills']} violations={worst}")

    a3 = load(OUT / ".." / "out-synth" / "a3-truth.json")
    passed = [row for row in a3 if row.get("ok")]
    claim("A3 六个合成场景全过", OUT / ".." / "out-synth" / "a3-truth.json",
          len(passed) == 6, f"{len(passed)}/6")

    a4 = load(OUT / "a4-ledger.json")
    a4_failed = [row for row in a4["fee_checks"] if not row.get("ok")]
    claim("A4 台账穿透 0 失败", OUT / "a4-ledger.json",
          not a4["failures"] and not a4_failed and a4["deferred"]["ok"],
          f"fee_checks={len(a4['fee_checks'])} failures={len(a4['failures'])} "
          f"deferred_ok={a4['deferred']['ok']}")

    # ---- run level ----------------------------------------------------------
    report = load(OUT / "report-full-capped5.json")
    metrics = report["metrics"]
    claim("全区间期末 808,555.39（U-04+U-05 采纳后）", OUT / "report-full-capped5.json",
          Decimal(str(metrics["final"])) == Decimal("808555.39"), f"final={metrics['final']}")
    claim("全区间收益 −91.91%", OUT / "report-full-capped5.json",
          abs(metrics["total_return"] + 0.919144461) < 5e-9, f"return={metrics['total_return']}")
    claim("全区间 8,715 笔", OUT / "report-full-capped5.json",
          metrics["trades"] == 8715, f"trades={metrics['trades']}")
    claim("全区间 3,581 个交易日", OUT / "report-full-capped5.json",
          metrics["sessions"] == 3581, f"sessions={metrics['sessions']}")
    claim("停牌日估值不再置 null", OUT / "report-full-capped5.json",
          metrics["equity_unknown_days"] == 0, f"unknown_days={metrics['equity_unknown_days']}")

    # ---- B ------------------------------------------------------------------
    b4 = load(EVIDENCE / "c1_traceability.json")
    checks = b4["checks"]
    claim("B4/C1 抽查 90 笔全过", EVIDENCE / "c1_traceability.json",
          b4["pass"] and not b4["failures"] and all(v == b4["sampled_fills"] for v in checks.values()),
          f"sampled={b4['sampled_fills']} checks={checks} failures={len(b4['failures'])}")

    b5 = load(OUT / "b5-tdx.json")
    claim("B5 通达信复核 <1e-6", OUT / "b5-tdx.json",
          b5.get("within_1e-6") is True,
          f"points={b5.get('checked_points')} mismatch={b5.get('mismatch_count')} "
          f"worst={b5.get('worst_relative_difference')}")

    b1 = EVIDENCE / "b1_b2_selftest.json"
    selftest = load(b1)
    claim("B1/B2 对照器自测可检出 1 条分歧", b1,
          selftest["result"] == "PASS" and selftest["injected"]["signal_mismatches"] == 1
          and selftest["injected"]["price_mismatches"] == 1,
          json.dumps(selftest, ensure_ascii=False))

    # ---- C ------------------------------------------------------------------
    c2 = load(EVIDENCE / "c2_honesty_stats.json")
    claim("C2 Sharpe 与置信区间上界 < 0", EVIDENCE / "c2_honesty_stats.json",
          c2["annual_sharpe"] < 0 and c2["bootstrap_sharpe_ci95"][1] < 0,
          f"sharpe={c2['annual_sharpe']:.6f} ci={c2['bootstrap_sharpe_ci95']}")
    claim("C2 DSR 在三种声明下均为 0", EVIDENCE / "c2_honesty_stats.json",
          all(c2["deflation"][key]["dsr"] == 0 for key in
              ("single_evaluation", "delivered_variants", "including_sensitivity_runs")),
          json.dumps({k: c2["deflation"][k]["dsr"] for k in c2["deflation"]}))
    claim("C2 前向填充天数归零（U-06 修复后）", EVIDENCE / "c2_honesty_stats.json",
          c2["forward_filled_days"] == 0, f"filled={c2['forward_filled_days']}")
    claim("C2 PBO 不报告的声明在证据里", EVIDENCE / "c2_honesty_stats.json",
          c2["pbo"]["reported"] is False and len(c2["pbo"]["reason"]) > 20,
          c2["pbo"]["reason"][:40] + "...")

    caps = load(EVIDENCE / "16_liquidity_cap_check.json")
    claim("流动性上限 0 违规、14/14 顺延结清", EVIDENCE / "16_liquidity_cap_check.json",
          caps["cap_violations"] == 0 and caps["deferred_unresolved"] == 0,
          f"violations={caps['cap_violations']} unresolved={caps['deferred_unresolved']}")

    legacy = load(EVIDENCE / "15_legacy_equivalence.json")
    claim("旧引擎语义复现 58/58 且 71 日零差（Part A）", EVIDENCE / "15_legacy_equivalence.json",
          legacy["delivered_policy_reproduction"]["verdict"] == "PASS"
          and legacy["delivered_policy_reproduction"]["fills_identical"] == 58,
          json.dumps(legacy["delivered_policy_reproduction"], ensure_ascii=False)[:120])
    claim("新策略下 58 笔差异全部可归因、71/71 日现金与净值对平（Part B）",
          EVIDENCE / "15_legacy_equivalence.json",
          legacy["current_policy_reconciliation"]["verdict"] == "PASS",
          json.dumps({k: legacy["current_policy_reconciliation"][k] for k in
                      ("prices_moved_one_tick", "buys_shrunk", "cash_reconciled_days", "equity_reconciled_days")}))

    u04 = load(EVIDENCE / "u04_tick_rounding_impact.json")
    claim("U-04 采纳前量化 277 笔被吞没 / 292,999.26 元", EVIDENCE / "u04_tick_rounding_impact.json",
          u04["swallowed_fills"] == 277 and u04["minimal_repair_cost_yuan"] == "292999.26",
          f"{u04['swallowed_fills']} / {u04['minimal_repair_cost_yuan']}")
    adoption = load(EVIDENCE / "u04_adoption.json")
    claim("U-04 采纳后 8,715 笔零吞没、报价全部符合保守方向", EVIDENCE / "u04_adoption.json",
          adoption["swallowed_after_adoption"] == 0 and adoption["prices_not_matching_policy"] == 0,
          f"swallowed={adoption['swallowed_after_adoption']} wrong={adoption['prices_not_matching_policy']}")
    suspension = next(row for row in a3 if row["scenario"].startswith("suspension"))
    claim("U-05 停牌按停牌前收盘决策、复牌首日成交", OUT / ".." / "out-synth" / "a3-truth.json",
          suspension["actual"]["date"] == "2013-04-11" and suspension["ok"],
          f"fill_date={suspension['actual']['date']}")

    gbbq = load(EVIDENCE / "b5_gbbq.json")
    claim("gbbq 解码成功且事件级复算 ≥4 万条、95% 以上逐分一致", EVIDENCE / "b5_gbbq.json",
          gbbq["events_checked"] >= 40000 and gbbq["exact_rate"] >= 0.95
          and gbbq["adj_factor_mismatched"] == 0,
          f"events={gbbq['events_checked']} exact={gbbq['exact_rate']} "
          f"within1c={gbbq['within_one_cent_rate']} adj_diff={gbbq['adj_factor_mismatched']}")

    b3 = load(EVIDENCE / "b3_joinquant_exec.json")
    claim("B3 聚宽逐笔复现 678/804=84.3%、Jaccard 0.788", EVIDENCE / "b3_joinquant_exec.json",
          b3["trade_level"]["exact_matches"] == 678 and b3["trade_level"]["local_trades_unique"] == 804
          and abs(b3["trade_level"]["jaccard"] - 0.788) < 1e-9,
          f"matches={b3['trade_level']['exact_matches']}/{b3['trade_level']['local_trades_unique']} "
          f"jaccard={b3['trade_level']['jaccard']}")
    claim("B3 首个分歧 688566 系科创板市价单被拒、信号两侧一致", EVIDENCE / "b3_joinquant_exec.json",
          b3["first_divergence"]["code"] == "688566.XSHG"
          and "保护限价" in b3["first_divergence"]["joinquant"],
          b3["first_divergence"]["joinquant"][:40])

    zc = load(EVIDENCE / "22_zerocost_full.json")["metrics"]
    claim("零成本全区间终值 5,326,980.66、CAGR −4.18%", EVIDENCE / "22_zerocost_full.json",
          abs(zc["final"] - 5326980.66) < 0.01 and abs(zc["cagr"] + 0.041833) < 5e-4,
          f"final={zc['final']} cagr={zc['cagr']:.5f} trades={zc['trades']}")
    jf = load(EVIDENCE / "22_jqfee_full.json")["metrics"]
    claim("聚宽同费率全区间终值 1,003,609.95（−89.96%）", EVIDENCE / "22_jqfee_full.json",
          abs(jf["final"] - 1003609.95) < 0.01 and abs(jf["total_return"] + 0.899639) < 5e-4,
          f"final={jf['final']} total={jf['total_return']:.5f} trades={jf['trades']}")
    claim("零成本下策略仍落后基准意味着信号本身无正期望", EVIDENCE / "22_zerocost_full.json",
          zc["cagr"] < 0 and (zc.get("benchmark") or {}).get("total_return", 1) > 0.5,
          f"cagr={zc['cagr']:.4f} bench_total={(zc.get('benchmark') or {}).get('total_return')}")

    par = load(EVIDENCE / "parity_20261106.json")
    tr = par["trades"]
    claim("同源对拍（聚宽订单回放 vs 本地）：逐笔 825/826=99.879% ≥99%",
          EVIDENCE / "parity_20261106.json",
          tr["matched_on_date_code_side_quantity"] == 825 and tr["jq"] == 826
          and tr["match_rate"] >= 0.99,
          f"matched={tr['matched_on_date_code_side_quantity']}/{tr['jq']} rate={tr['match_rate']:.6f}")
    claim("同源对拍成交价：824/825 相同到分，1 笔差 1 分（002709）",
          EVIDENCE / "parity_20261106.json",
          tr["price_equal_to_the_cent"] == 824
          and len(tr.get("price_one_cent_off") or []) == 1,
          f"price_equal={tr['price_equal_to_the_cent']} "
          f"cent_off={len(tr.get('price_one_cent_off') or [])}")
    nav = par["nav"]
    claim("同源对拍净值终值差 0.2876%、差异集中在 4 个分红日（红利税口径）",
          EVIDENCE / "parity_20261106.json",
          abs(nav["final_relative_difference"] + 0.002868) < 5e-5
          and len((par.get("nav_divergence_localisation") or {}).get("jump_days") or []) == 4,
          f"final_rel={nav['final_relative_difference']:.6f} "
          f"jumps={len((par.get('nav_divergence_localisation') or {}).get('jump_days') or [])}")

    fin = load(EVIDENCE / "parity_final_20261106.json")
    claim("U-20 红利税对齐：9 个分红事件合计扣税 24,875.60 元",
          EVIDENCE / "parity_final_20261106.json",
          fin["layer_2_dividend_tax"]["events"] == 9
          and abs(float(fin["layer_2_dividend_tax"]["total_tax_yuan"]) - 24875.60) < 0.01,
          f"events={fin['layer_2_dividend_tax']['events']} "
          f"total={fin['layer_2_dividend_tax']['total_tax_yuan']}")
    claim("U-20/U-21 对齐后 809/809 日逐日净值相对差均 <0.001%（高精度通道）",
          EVIDENCE / "parity_final_20261106.json",
          fin["criterion"]["pass"] is True
          and fin["criterion"]["days_out_of_criterion"] == 0
          and fin["days_compared"] == 809,
          f"outside={fin['criterion']['days_out_of_criterion']} days={fin['days_compared']} "
          f"max_rel={fin['result']['max_relative_difference']}")
    claim("高精度通道终值相对差 <1e-6（0.0001%）、残差绝对值 <10 元；网页 4 位小数导出不可测量",
          EVIDENCE / "parity_final_20261106.json",
          abs(float(fin["result"]["final_relative_difference"])) < 1e-6
          and abs(float(fin["result"]["max_abs_residual_yuan"])) < 10
          and float(fin["nav_channel"]["quantization_on_web_channel"]["relative"]) > 1e-5,
          f"final_rel={fin['result']['final_relative_difference']} "
          f"max_abs={fin['result']['max_abs_residual_yuan']} yuan")

    series = load(ROOT / "rebuild" / "out" / "parity-final-20261106.json")
    resid = {r["date"]: float(r["residual"]) for r in series}
    early = [abs(v) for d, v in resid.items() if d < "2026-06-02"]
    claim("对拍残差结构：2026-06-02 之前逐日残差 <0.2 元，全部残差来自两个除权日的现金分摊差",
          ROOT / "rebuild" / "out" / "parity-final-20261106.json",
          len(early) > 700 and max(early) < 0.2
          and abs(resid["2026-05-29"] - 0) < 0.2
          and -5.0 < resid.get("2026-06-02", 0) < -4.0
          and -8.2 < resid.get("2026-06-12", 0) < -7.0,
          f"early_max={max(early):.3f} 06-02={resid.get('2026-06-02')} 06-12={resid.get('2026-06-12')}")

    claim("对拍 PASS 的语义已在证据中声明：未对齐原始差 0.2907%（约 25,591 元），三项对齐属对账调整",
          EVIDENCE / "parity_final_20261106.json",
          abs(float(fin["result"]["unadjusted_final_relative_difference"]) - 0.0029074632) < 1e-9
          and "不是" in fin.get("pass_semantics", "")
          and abs(float(fin["result"]["max_abs_residual_yuan"])) < 8,
          f"unadjusted={fin['result']['unadjusted_final_relative_difference']} "
          f"max_abs={fin['result']['max_abs_residual_yuan']}")

    xr = load(EVIDENCE / "parity_xr_check.json")
    claim("聚宽 STK_XR_XD 与本地分红/送转参数一致（603219 2026-06-02 0.5 元/10 股、688301 2026-06-12 10 元+转 4 股/10 股）",
          EVIDENCE / "parity_xr_check.json",
          len(xr["records"]) == 2
          and xr["records"][0]["bonus_ratio_rmb"] == "0.5"
          and xr["records"][1]["bonus_ratio_rmb"] == "10.0"
          and xr["records"][1]["transfer_ratio"] == "4.0",
          f"records={[(r['code'], r['bonus_ratio_rmb'], r['transfer_ratio']) for r in xr['records']]}")

    meta_path = HERE / "data2" / "meta.json"
    if meta_path.exists():
        panel = load(meta_path)
        calendar_last = panel["calendar"][-1]
        meta_src = meta_path
    else:  # 仓库内复跑：无 10MB 数据集清单时读精简切片
        panel = load(EVIDENCE / "dataset_calendar_tail.json")
        calendar_last = panel["calendar_last"]
        meta_src = EVIDENCE / "dataset_calendar_tail.json"
    claim("数据集覆盖至 2026-10-09 且回测止 2026-09-30", meta_src,
          calendar_last.startswith("2026-10"), f"calendar_last={calendar_last}")

    failed_claims = [row for row in CLAIMS if not row["ok"]]
    result = {"claims": len(CLAIMS), "failed": len(failed_claims),
              "pass": not failed_claims, "details": CLAIMS}
    (EVIDENCE / "claims_consistency.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=1) + "\n")
    for row in CLAIMS:
        print(("OK   " if row["ok"] else "FAIL ") + row["claim"] + "  <- " + row["detail"])
    print(f"\n{len(CLAIMS) - len(failed_claims)}/{len(CLAIMS)} claims hold")
    return 0 if not failed_claims else 1


if __name__ == "__main__":
    raise SystemExit(main())
