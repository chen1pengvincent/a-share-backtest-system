import { test } from "node:test";
import assert from "node:assert/strict";
import { aggregateBars, displayIndicators } from "./v04-display.js";
import {
  quoteRows,
  groupsFor,
  initialPrefs,
  applyPersonal,
  parseImport,
  defaultSubs,
  defaultWeights,
  fitHeights,
  resizePair,
  visibleWindow,
  rememberWindow,
  dateTicks,
} from "./PickChartModel.js";
const dates = Array.from({ length: 200 }, (_, i) =>
  new Date(Date.UTC(2024, 0, 1 + i)).toISOString().slice(0, 10),
);
const bars = dates.map((date, i) => ({
  date,
  open: i + 10,
  high: i + 12,
  low: i + 9,
  close: i + 11,
  volume: 10000 + i,
  amount: 100000 + i,
}));
test("日周图在计算前截断，使用冻结价格与成交量额，缺项保留为空", () => {
  const day = quoteRows(bars.slice().reverse(), dates[99], "day");
  assert.equal(day.length, 100);
  assert.equal(day.at(-1).date, dates[99]);
  const weeks = quoteRows(bars, dates[99], "week");
  assert.deepEqual(weeks, aggregateBars(bars.slice(0, 100), "week"));
  const missing = quoteRows(
    [
      { ...bars[0], open: null },
      { ...bars[1], amount: null },
    ],
    dates[1],
    "week",
  )[0];
  assert.equal(missing.open, null);
  assert.equal(missing.close, null);
  assert.equal(missing.amount, null);
  assert.equal(missing.volume, null);
});
test("图表显示复用原计算；BBI 单线，主副图与每个个人公式样式分别固定", () => {
  const rows = quoteRows(bars, dates[120], "day"),
    p = initialPrefs();
  p.main = ["bbi", "one", "two"];
  p.sub = ["bbi", "kdj", "macd", "volume", "rsi", "boll", "ma", "three"];
  p.personal = ["one", "two", "three"].map((id, i) => ({
    id,
    name: id,
    pane: i < 2 ? "main" : "sub",
    expr: "MA(CLOSE,5)",
  }));
  p.styles = {
    "main:custom:one": { width: 4, pattern: "dotted", color: "#733385" },
  };
  const groups = groupsFor(rows, p, p.sub),
    v = displayIndicators(rows);
  assert.deepEqual(
    groups[0].lines.map((l) => l.key),
    ["main:bbi", "main:custom:one", "main:custom:two"],
  );
  assert.deepEqual(
    groups[1].lines.map((l) => l.values),
    [v.bbi],
  );
  assert.equal(groups[0].lines[1].width, 4);
  assert.equal(groups[0].lines[2].width, 2);
  assert.deepEqual(groups[0].lines[1].values, v.ma5);
  assert.deepEqual(
    groups[2].lines.map((l) => l.values),
    [v.K, v.D, v.J],
  );
  assert.deepEqual(
    groups[3].lines.map((l) => l.values),
    [v.dif, v.dea, v.macd],
  );
});
test("批量导入整批校验、固定或自动副图、编辑移动保留样式", () => {
  const p = initialPrefs(),
    subs = defaultSubs(false);
  assert.equal(defaultSubs(true).length, 5);
  const txt = parseImport("时价:REF(CLOSE,1);\n振幅:HIGH-LOW;", "txt", "sub");
  let id = 0;
  const next = applyPersonal(p, subs, txt, null, () => "" + ++id);
  assert.deepEqual(next.sub, [...subs, "1", "2"]);
  assert.equal(p.sub, null);
  const one = applyPersonal(
    p,
    subs,
    [{ name: "均价", expr: "MA(CLOSE,5)", pane: "main" }],
    null,
    () => "A",
  );
  assert.equal(one.sub, null);
  one.styles["main:custom:A"] = { color: "#123456", width: 5 };
  const moved = applyPersonal(
    one,
    subs,
    [{ name: "均价", expr: "MA(CLOSE,6)", pane: "sub" }],
    "A",
  );
  assert.equal(moved.styles["pane:A:custom"].width, 5);
  assert.deepEqual(
    moved.personal.map((i) => i.id),
    ["A"],
  );
  assert.deepEqual(moved.sub, [...subs, "A"]);
  const fromJSON = parseImport(
    JSON.stringify({
      version: 1,
      indicators: [{ name: "时价", expr: "CLOSE", pane: "sub" }],
    }),
    "json",
    "main",
  );
  assert.throws(() => applyPersonal(next, subs, fromJSON), /重复|已使用/);
  assert.throws(
    () =>
      applyPersonal(p, subs, [
        txt[0],
        { name: "错误", pane: "sub", expr: "REF(CLOSE,-1)" },
      ]),
    /未来引用/,
  );
  assert.deepEqual(p.personal, []);
});
test("分隔比率、独立相邻高度和小屏最低高度", () => {
  const groups = [0, 1, 2],
    s = fitHeights(defaultWeights(groups), 1000);
  assert.deepEqual(s, [600, 200, 200]);
  assert.deepEqual(resizePair(s, 0, 50), [650, 150, 200]);
  assert.deepEqual(resizePair(s, 1, -2000), [600, 46, 354]);
  const five = fitHeights(defaultWeights([0, 1, 2, 3, 4, 5]), 1000);
  assert.ok(Math.abs(five[0] - 450) < 1e-7);
  assert.deepEqual(fitHeights(defaultWeights(groups), 90), [108, 46, 46]);
});
test("宽屏增加日周初始窗口，缩放、切股票、信号日变化保留人工窗口", () => {
  const r = quoteRows(bars, dates.at(-1), "day");
  assert.equal(visibleWindow(r, "day", 900, null).count, 48);
  assert.equal(visibleWindow(r, "week", 900, null).count, 26);
  const wide = visibleWindow(r, "day", 2590, null);
  assert.ok(wide.count >= 125 && wide.count <= 155);
  const manual = rememberWindow(r, "day", 10, 30);
  assert.deepEqual(visibleWindow(r, "day", 1250, manual), {
    start: 10,
    count: 30,
  });
  const group = quoteRows(bars, dates.at(-1), "week");
  const w = visibleWindow(group, "week", 1200, manual);
  assert.ok(group[w.start].source_dates[0] <= r[10].date);
  assert.ok(group[w.start + w.count - 1].source_dates.includes(r[39].date));
  assert.equal(dateTicks(r.slice(10, 40), 220).length, 2);
  assert.equal(dateTicks(r, 2590).length, 8);
});
