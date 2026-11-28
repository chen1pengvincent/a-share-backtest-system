export const closeCashTiming = "payment_day_after_close_before_equity_and_signal";
export const openCashTiming = "payment_day_open_before_orders";
export const accountKeys = ["initial_cash", "commission_rate", "minimum_commission", "slippage_bps", "max_participation", "corporate_action_policy"];

export function dailyBaselineSpec(contract) {
  const plan = contract.plan;
  return {
    ...Object.fromEntries(accountKeys.map((key) => [key, structuredClone(plan.account[key])])),
    strategy: structuredClone(plan.strategy),
    start_date: plan.dates.evaluation_start,
    end_date: plan.dates.evaluation_end,
    decision_time: plan.signal_contract.decision_time,
    cash_payment_timing: closeCashTiming,
  };
}

export function dailyAccountParameters(contract, strategySpec = {}) {
  const baseline = dailyBaselineSpec(contract);
  const keys = [...accountKeys, "start_date", "end_date", "decision_time", "cash_payment_timing"];
  return Object.fromEntries(keys.map((key) => [key, structuredClone(strategySpec[key] ?? baseline[key])]));
}
