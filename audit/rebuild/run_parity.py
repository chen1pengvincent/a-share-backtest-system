# -*- coding: utf-8 -*-
"""用与聚宽完全同口径的费用模型重跑全区间，用于回答"费用对齐后结果是否收敛"。

聚宽口径（b_backtest_v3.py）：
  佣金 0.0001、最低 5 元、买卖双边；印花税卖出 0.0005（回测全程单费率）；
  无过户费；滑点 15bp。
本地默认：佣金 0.0001 最低 5；印花税按日期分段（2023-08-28 前 0.001）；
  沪市过户费按日期分段；滑点 15bp。
"""
import argparse
import json
import pathlib
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import engine as E  # noqa: E402
import indicators as I  # noqa: E402
from run_backtest import metrics, load_benchmark  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="full-jqfee")
    ap.add_argument("--start", default="2012-01-04")
    ap.add_argument("--end", default="2026-09-30")
    args = ap.parse_args()

    t0 = time.time()
    panel = I.load()
    table = I.compute(panel, "full")
    spec = json.loads((HERE / "strategy.json").read_text())
    spec["execution"]["slippage_bps"] = 15
    spec["execution"]["commission_rate"] = 0.0001
    spec["execution"]["minimum_commission"] = 5
    rules = [dict(r, stamp_tax_sell="0.0005", transfer_fee="0", transfer_minimum="0") for r in panel.meta["rules"]]
    panel = I.Panel(meta=dict(panel.meta, rules=rules), calendar=panel.calendar,
                    securities=panel.securities, arrays=panel.arrays,
                    day_ptr=panel.day_ptr, day_rows=panel.day_rows)
    eng = E.Engine(panel, table, spec, out_dir=HERE / "out", cash="10000000", kdj_mode="full",
                   tag=args.tag, fill_model="capped", participation="0.05", exit_policy="frozen_close")
    eng.create()
    eng.run(args.start, args.end)
    out = HERE / "out"
    curve = [json.loads(l) for l in (out / f"daily-{args.tag}.jsonl").read_text().splitlines()]
    trades = [json.loads(l) for l in (out / f"trades-{args.tag}.jsonl").read_text().splitlines()]
    stats = metrics(curve, load_benchmark())
    stats.update({"trades": len(trades), "tag": args.tag,
                  "fee_model": "jq-parity(commission 1e-4 min5, stamp 5e-4 flat, transfer 0, slippage 15bp)"})
    (out / f"report-{args.tag}.json").write_text(json.dumps(
        {"metrics": stats, "elapsed_seconds": round(time.time() - t0, 1)}, ensure_ascii=False, indent=1))
    print(json.dumps(stats, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
