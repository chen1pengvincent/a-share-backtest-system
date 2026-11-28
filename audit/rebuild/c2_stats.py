#!/usr/bin/env python3
"""C2: honesty statistics for the delivered strategy — DSR, bootstrap CI, splits.

Deflated Sharpe Ratio (Bailey & Lopez de Prado, 2014):

    SR*  = sqrt(Var(SR)) * ((1-g) * Z(1 - 1/N) + g * Z(1 - 1/(N*e)))
    DSR  = Z( (SR - SR*) * sqrt(T-1) / sqrt(1 - skew*SR + (kurt-1)/4*SR^2) )

N is the number of independent trials.  This project's honest N is small and is
declared below rather than tuned to flatter the result.

Probability of Backtest Overfitting (PBO) is *not* reported: CSCV ranks
configurations against each other, and this strategy was frozen before any
parameter search, so there is no configuration family whose ranks could be
deflated.  Substituting a family of execution assumptions would measure
slippage sensitivity, not overfitting; the split-sample and bootstrap results
below carry that job instead.
"""
from __future__ import annotations

import json
import math
import pathlib

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
TAG = "full-capped5"
EULER = 0.5772156649015329
TRIALS = {"single_evaluation": 1, "delivered_variants": 6, "including_sensitivity_runs": 12}


def norm_cdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def norm_ppf(p):
    lo, hi = -40.0, 40.0
    for _ in range(200):
        mid = (lo + hi) / 2
        if norm_cdf(mid) < p:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def sharpe(returns):
    if len(returns) < 2 or returns.std(ddof=1) == 0:
        return float("nan")
    return float(returns.mean() / returns.std(ddof=1) * math.sqrt(252))


def main():
    rows = [json.loads(line) for line in (HERE / "out" / f"daily-{TAG}.jsonl").read_text().splitlines()]
    # Days whose holdings had no price (suspended, per spec the position is
    # frozen at the last close) carry equity=null; carry the last value forward
    # and count them so the treatment is visible.
    series, filled = [], 0
    for row in rows:
        if row["equity"] is None:
            filled += 1
            series.append(series[-1] if series else None)
        else:
            series.append(float(row["equity"]))
    first = next(i for i, value in enumerate(series) if value is not None)
    series = series[first:]
    rows = rows[first:]
    equity = np.array(series)
    dates = [row["date"] for row in rows]
    returns = np.diff(equity) / equity[:-1]

    n = len(returns)
    sr_daily = returns.mean() / returns.std(ddof=1)
    sr_annual = sr_daily * math.sqrt(252)
    skew = float(((returns - returns.mean()) ** 3).mean() / returns.std() ** 3)
    kurt = float(((returns - returns.mean()) ** 4).mean() / returns.std() ** 4)

    deflation = {}
    for label, trials in TRIALS.items():
        if trials < 2:
            deflation[label] = {"trials": trials, "sr_star": 0.0,
                                "dsr": float(norm_cdf(sr_annual / math.sqrt(1 - skew * sr_annual + (kurt - 1) / 4 * sr_annual ** 2) * math.sqrt(n - 1))),
                                "note": "N=1: no deflation, DSR is P(true SR>0)"}
            continue
        sr_var = (1 - skew * sr_annual + (kurt - 1) / 4 * sr_annual ** 2) / (n - 1)
        sr_star = math.sqrt(sr_var) * ((1 - EULER) * norm_ppf(1 - 1 / trials)
                                       + EULER * norm_ppf(1 - 1 / (trials * math.e)))
        denom = math.sqrt(1 - skew * sr_annual + (kurt - 1) / 4 * sr_annual ** 2)
        dsr = norm_cdf((sr_annual - sr_star) * math.sqrt(n - 1) / denom)
        deflation[label] = {"trials": trials, "sr_star": sr_star, "dsr": dsr}

    # Circular block bootstrap of the Sharpe ratio (block=20 sessions).
    rng = np.random.default_rng(20261101)
    block, draws = 20, 2000
    boots = np.empty(draws)
    for i in range(draws):
        starts = rng.integers(0, n - block, size=math.ceil(n / block))
        sample = np.concatenate([returns[s:s + block] for s in starts])[:n]
        boots[i] = sharpe(sample)
    ci = (float(np.percentile(boots, 2.5)), float(np.percentile(boots, 97.5)))

    splits = {}
    for label, start, end in (("2012-2021", "2012", "2021"), ("2022-2026", "2022", "2026")):
        mask = np.array([start <= day[:4] <= end for day in dates[1:]])
        sub = returns[mask]
        years = len(sub) / 252
        total = float(np.prod(1 + sub) - 1)
        cagr = (1 + total) ** (1 / years) - 1 if years > 0 else float("nan")
        t_stat = float(sub.mean() / (sub.std(ddof=1) / math.sqrt(len(sub))))
        splits[label] = {"sessions": int(len(sub)), "cagr": cagr, "t_stat": t_stat,
                         "sharpe": sharpe(sub), "total_return": total}

    annual = {}
    for year in sorted({day[:4] for day in dates}):
        mask = np.array([day[:4] == year for day in dates])
        if mask.sum() < 2:
            continue
        annual[year] = float(equity[mask][-1] / equity[mask][0] - 1)

    report = {"tag": TAG, "forward_filled_days": filled, "start": dates[0], "end": dates[-1], "sessions": len(dates),
              "annual_sharpe": sr_annual, "skew": skew, "kurtosis": kurt,
              "deflation": deflation,
              "bootstrap_sharpe_ci95": ci,
              "splits": splits, "annual_returns": annual,
              "pbo": {"reported": False,
                      "reason": "no configuration family was searched; the strategy was frozen "
                                "before parameters were chosen, so CSCV has no ranks to deflate"},
              "note": "negative Sharpe; deflation only makes the result weaker, never stronger"}
    (HERE / "out" / f"c2-stats-{TAG}.json").write_text(json.dumps(report, ensure_ascii=False, indent=1))
    print(json.dumps({key: report[key] for key in ("annual_sharpe", "bootstrap_sharpe_ci95", "splits")},
                     ensure_ascii=False, indent=1))
    print("deflation:", json.dumps({k: {kk: round(vv, 4) if isinstance(vv, float) else vv
                                        for kk, vv in v.items()} for k, v in deflation.items()}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
