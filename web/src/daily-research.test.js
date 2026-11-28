import test from "node:test";
import assert from "node:assert/strict";
import { dailyBaselineSpec, dailyAccountParameters, closeCashTiming, openCashTiming } from "./daily-research.js";

const contract = { plan: {
  account: { initial_cash: "1000000", commission_rate: "0.0003", minimum_commission: "5", slippage_bps: "10", max_participation: "0.01", corporate_action_policy: { rights_issue: "decline" } },
  strategy: { kind: "moving_average", lookback: 20, weights: { A: "0.95" }, priority: ["A"] },
  dates: { evaluation_start: "2025-01-01", evaluation_end: "2025-12-31" },
  signal_contract: { decision_time: "21:30" },
} };

test("日频基线保留登记方案，编辑副本不改原策略", () => {
  const result = dailyBaselineSpec(contract);
  assert.equal(result.cash_payment_timing, closeCashTiming);
  assert.equal(result.strategy.lookback, 20);
  result.strategy.lookback = 25;
  result.corporate_action_policy.rights_issue = "block";
  assert.equal(contract.plan.strategy.lookback, 20);
  assert.equal(contract.plan.account.corporate_action_policy.rights_issue, "decline");
});

test("切换已保存策略时，表单保留其资金费用及替代时序", () => {
  const params = dailyAccountParameters(contract, { initial_cash: "250000", commission_rate: "0.0008", cash_payment_timing: openCashTiming });
  assert.equal(params.initial_cash, "250000");
  assert.equal(params.commission_rate, "0.0008");
  assert.equal(params.cash_payment_timing, openCashTiming);
  assert.equal(params.start_date, "2025-01-01");
  assert.equal(params.end_date, "2025-12-31");
  assert.ok(!("strategy" in params));
});
