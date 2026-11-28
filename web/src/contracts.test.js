import test from "node:test";
import assert from "node:assert/strict";
import {
  formatValue,
  parseObject,
  nonceFromLocation,
  seriesFromRun,
  isSuccessful,
  coverageText,
  rollingVariantLabel,
} from "./contracts.js";

test("跨年账户按逐年冻结方案显示，缺少单个变体编号不冒称固定基线", () => {
  for (const candidate_id of ["hold", "momentum"])
    for (const training_mode of ["fixed_no_fit", "train_only"])
      assert.equal(
        rollingVariantLabel({
          phase: "continuous_test",
          candidate_id,
          training_mode,
          variant_id: null,
        }),
        "按各年冻结方案",
      );
  assert.equal(
    rollingVariantLabel({ phase: "test", variant_id: "momentum/v002" }),
    "momentum/v002",
  );
  assert.equal(
    rollingVariantLabel({ phase: "train", variant_id: "momentum/v001" }),
    "momentum/v001",
  );
  assert.equal(
    rollingVariantLabel({ phase: "test", variant_id: null }),
    "固定基线",
  );
});

test("缺失、非有限值、零值不会被混为有效收益", () => {
  assert.equal(formatValue(null, "pct"), "不可计算");
  assert.equal(formatValue(Infinity, "pct"), "不可计算");
  assert.equal(formatValue(0, "pct"), "0.00%");
  assert.equal(
    formatValue({ value: null, reason: "零交易" }, "pct"),
    "不可计算",
  );
  assert.equal(formatValue({ reason: "样本不足" }), "样本不足");
});
test("策略规格只接受 JSON 对象", () => {
  assert.throws(() => parseObject("[]"), /JSON 对象/);
  assert.throws(() => parseObject("{broken}"), /不是有效/);
  assert.deepEqual(parseObject('{"weights":{}}'), { weights: {} });
});
test("一次性凭证可从启动器 fragment 读取", () => {
  assert.equal(
    nonceFromLocation({ hash: "#nonce=local-token" }),
    "local-token",
  );
  assert.equal(
    nonceFromLocation({ hash: "#bootstrap=local-token" }),
    "local-token",
  );
  assert.equal(nonceFromLocation({ hash: "" }), null);
});
test("结果曲线不会伪造缺失基准或缺失净值", () => {
  const series = seriesFromRun({
    result: {
      equity_curve: [
        { date: "2024-01-02", nav: 1 },
        { date: "2024-01-03", nav: null, benchmark_nav: 1.01 },
      ],
    },
  });
  assert.deepEqual(series.strategy, [1, null]);
  assert.deepEqual(series.benchmark, [null, 1.01]);
  assert.deepEqual(series.excess, [null, null]);
});
test("失败、阻断、排队不会被显示为完成", () => {
  for (const status of [
    "failed",
    "blocked",
    "queued",
    "incomplete",
    "partial",
    "completed_raw",
  ])
    assert.equal(isSuccessful(status), false);
  assert.equal(isSuccessful("completed"), true);
  assert.equal(coverageText({}), "覆盖范围未报告");
});
