import test from "node:test";
import assert from "node:assert/strict";
import {
  adoptionLabel,
  objectiveLabel,
  objectiveValue,
  patchResearchProtocol,
} from "./research-display.js";

test("采用判断不把未登记、缺值、矛盾记录或失败补成通过", () => {
  assert.match(adoptionLabel(null), /未登记/);
  assert.match(
    adoptionLabel({ status: "not_registered", meets_criteria: null }),
    /未登记/,
  );
  assert.match(
    adoptionLabel({ status: "failed", meets_criteria: false }),
    /未达到/,
  );
  assert.match(
    adoptionLabel({ status: "passed", meets_criteria: null }),
    /尚不能判断/,
  );
  assert.match(
    adoptionLabel({ status: "failed", meets_criteria: true }),
    /尚不能判断/,
  );
  assert.match(
    adoptionLabel({ status: "blocked", meets_criteria: null }),
    /尚不能判断/,
  );
  assert.match(
    adoptionLabel({ status: "passed", meets_criteria: true }),
    /仍需人工决定/,
  );
});

test("目标方向与单位按合同显示，零值保持零，缺值不补零", () => {
  assert.match(objectiveLabel("max_drawdown", "minimize"), /越低越好/);
  assert.match(objectiveLabel("max_drawdown", "maximize"), /不一致/);
  assert.match(objectiveLabel("sharpe", "maximize"), /越高越好/);
  assert.match(objectiveLabel("unknown", "maximize"), /未收录/);
  assert.equal(objectiveValue("0", "max_drawdown"), "0.00%");
  assert.equal(objectiveValue("1E-2", "max_drawdown"), "1.00%");
  assert.equal(objectiveValue("1E999", "total_return"), "不可计算");
  assert.equal(objectiveValue(null, "max_drawdown"), "不可计算");
  assert.equal(objectiveValue("1.5", "sharpe"), "1.5");
});

test("协议便捷编辑保留完整家族与其他门槛，空字符串取消登记而零仍登记", () => {
  const original = {
    candidates: [{ id: "all", parameter_grid: { lookback: [5, 20] } }],
    selection: { metric: "total_return", tie_break: "grid_order" },
    risk_constraints: { max_drawdown_lte: "0.20" },
    adoption_criteria: { min_total_return: "0.1" },
    statistics: { bootstrap_samples: 9999 },
  };
  const changed = JSON.parse(
    patchResearchProtocol(
      JSON.stringify(original),
      "selection",
      "metric",
      "max_drawdown",
    ),
  );
  assert.deepEqual(changed.candidates, original.candidates);
  assert.deepEqual(changed.adoption_criteria, original.adoption_criteria);
  assert.deepEqual(changed.risk_constraints, original.risk_constraints);
  assert.equal(changed.selection.direction, "minimize");
  const zero = JSON.parse(
    patchResearchProtocol(
      JSON.stringify(changed),
      "adoption_criteria",
      "min_total_return",
      "0",
    ),
  );
  assert.equal(zero.adoption_criteria.min_total_return, "0");
  const cleared = JSON.parse(
    patchResearchProtocol(
      JSON.stringify(zero),
      "adoption_criteria",
      "min_total_return",
      "",
    ),
  );
  assert.deepEqual(cleared.adoption_criteria, {});
  assert.deepEqual(cleared.statistics, original.statistics);
  assert.throws(() =>
    patchResearchProtocol("{broken", "selection", "metric", "sharpe"),
  );
});
