import test from "node:test";
import assert from "node:assert/strict";
import {
  finite,
  accountSeries,
  factorDistributions,
  candidateDifferences,
  displayIndicators,
  aggregateBars,
  formulaSeries,
} from "./v04-display.js";

test("display missing values remain gaps; drawdown starts at initial cash", () => {
  assert.equal(finite(null), null);
  assert.equal(finite(""), null);
  assert.equal(finite("0"), 0);
  const r = accountSeries({
    metrics: { initial_cash: "100" },
    equity_curve: [
      { equity: "90", holdings_value: "45" },
      { equity: null, holdings_value: null },
      { equity: "120", holdings_value: "60" },
      { equity: "96", holdings_value: "48" },
    ],
  });
  assert.ok(Math.abs(r[0].drawdown_display + 10) < 1e-10);
  assert.equal(r[1].normalized_equity, null);
  assert.equal(r[2].drawdown_display, null);
  assert.equal(r[3].drawdown_display, null);
  assert.equal(r[3].exposure_display, 50);
});

test("weekly chart aggregation uses fixed source dates and gaps do not disappear", () => {
  const data = [
    {
      date: "2026-01-05",
      open: 1,
      high: 3,
      low: 1,
      close: 2,
      volume: 10,
      amount: 20,
    },
    {
      date: "2026-01-06",
      open: 2,
      high: 4,
      low: 2,
      close: 3,
      volume: 20,
      amount: 50,
    },
    {
      date: "2026-01-12",
      open: null,
      high: null,
      low: null,
      close: null,
      volume: null,
    },
  ];
  const output = aggregateBars(data, "week");
  assert.equal(output.length, 2);
  assert.equal(output[0].open, 1);
  assert.equal(output[0].close, 3);
  assert.equal(output[0].volume, 30);
  assert.deepEqual(output[0].source_dates, ["2026-01-05", "2026-01-06"]);
  assert.equal(output[1].open, null);
  assert.equal(output[1].period_status, "boundary_not_verified_complete");
});
test("formula interpreter preserves missing data and rejects code or future references", () => {
  const rows = [1, 2, 3, 4, null, 6].map((close) => ({ close }));
  const values = formulaSeries("MA(CLOSE,2) / REF(CLOSE,1) - 1", rows);
  assert.deepEqual(values.slice(0, 3), [null, 0.5, 0.25]);
  assert.ok(Math.abs(values[3] - 1 / 6) < 1e-14);
  assert.deepEqual(values.slice(4), [null, null]);
  assert.deepEqual(formulaSeries("CLOSE / 0", rows), [
    null,
    null,
    null,
    null,
    null,
    null,
  ]);
  assert.throws(() => formulaSeries("REF(CLOSE,-1)", rows), /未来引用/);
  assert.throws(
    () => formulaSeries("fetch('https://example.com')", rows),
    /不支持/,
  );
});
test("factor distribution keeps requested denominator and known zero", () => {
  const [r] = factorDistributions([
    {
      date: "2026-01-01",
      factor_status: "known",
      factor_value: "0",
      label_status: "mature",
    },
    {
      date: "2026-01-01",
      factor_status: "missing",
      factor_value: null,
      label_status: "immature",
    },
  ]);
  assert.deepEqual(r, {
    date: "2026-01-01",
    requested: 2,
    known: 1,
    mature: 1,
    minimum: 0,
    median: 0,
    maximum: 0,
  });
});
test("candidate comparison does not infer missing saved history", () => {
  const rows = candidateDifferences(
    {
      daily: [
        {
          date: "2026-01-01",
          evaluation: { candidates: [{ security_id: "A" }] },
        },
        { date: "2026-01-02" },
      ],
    },
    {
      daily: [
        {
          date: "2026-01-01",
          evaluation: { candidates: [{ security_id: "B" }] },
        },
        { date: "2026-01-02", evaluation: { candidates: [] } },
      ],
    },
  );
  assert.equal(rows.length, 3);
  assert.equal(rows[2].security_id, null);
  assert.match(rows[2].change, /不能推断/);
});
test("display indicators use full fixed input and show warmup as null", () => {
  const bars = Array.from({ length: 80 }, (_, i) => ({
    close: String(i + 1),
    high: String(i + 2),
    low: String(i),
  }));
  const full = displayIndicators(bars),
    prefix = displayIndicators(bars.slice(0, 40));
  assert.equal(full.ma60[58], null);
  assert.equal(full.ma60[59], 30.5);
  assert.deepEqual(full.bbi.slice(0, 40), prefix.bbi);
  assert.equal(full.bbi[22], null);
  assert.equal(full.rsi[13], null);
  assert.equal(full.rsi[14], 100);
  const missing = displayIndicators([
    ...bars.slice(0, 30),
    { close: null, high: null, low: null },
    ...bars.slice(31),
  ]);
  assert.equal(missing.ma20[31], null);
  assert.equal(missing.bbi[31], null);
  assert.equal(missing.macd[30], null);
});
