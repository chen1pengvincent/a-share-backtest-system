import {
  aggregateBars,
  displayIndicators,
  finite,
  formulaSeries,
} from "./v04-display.js";

export const FIVE = ["volume", "macd", "kdj", "rsi", "bbi"];
export const MAINS = ["ma", "boll", "bbi"];
export const SUBS = ["volume", ...MAINS, "macd", "rsi", "kdj"];
export const LABELS = {
  volume: "成交量",
  ma: "MA 均线",
  boll: "BOLL 布林带",
  bbi: "BBI",
  macd: "MACD",
  rsi: "RSI",
  kdj: "KDJ",
};
export const initialPrefs = () => ({
  version: 1,
  period: "day",
  main: ["ma"],
  sub: null,
  personal: [],
  styles: {},
  heights: {},
});
export const clamp = (n, min, max) => Math.max(min, Math.min(max, n));
export const defaultSubs = (roomy) => (roomy ? FIVE : ["volume", "macd"]);
export const plotMinimum = (i) => (i ? 46 : 108);
const fields = {
  ma: [
    ["ma5", "MA5", "#356aa5"],
    ["ma20", "MA20", "#a15f13"],
    ["ma60", "MA60", "#935998"],
  ],
  bbi: [["bbi", "BBI", "#117c72"]],
  boll: [
    ["boll_mid", "中轨", "#82649b"],
    ["boll_upper", "上轨", "#a85c39"],
    ["boll_lower", "下轨", "#347c9b"],
  ],
  macd: [
    ["dif", "DIF", "#356aa5"],
    ["dea", "DEA", "#a15f13"],
    ["macd", "MACD", "#267c6a", "bar"],
  ],
  rsi: [["rsi", "RSI14", "#935998"]],
  kdj: [
    ["K", "K", "#356aa5"],
    ["D", "D", "#a15f13"],
    ["J", "J", "#935998"],
  ],
  volume: [["volume", "成交量", "#267c6a", "bar"]],
};

export function quoteRows(bars, until, period) {
  const clean = (Array.isArray(bars) ? bars : [])
    .filter(
      (row) =>
        typeof row?.date === "string" &&
        /^\d{4}-\d\d-\d\d$/.test(row.date) &&
        (!until || row.date <= until),
    )
    .sort((a, b) => a.date.localeCompare(b.date))
    .map((row) => {
      const values = Object.fromEntries(
        ["open", "high", "low", "close", "volume", "amount"].map((k) => [
          k,
          finite(row[k]),
        ]),
      );
      const { open, high, low, close } = values;
      if (
        [open, high, low, close].some((x) => x === null || x <= 0) ||
        high < Math.max(open, close) ||
        low > Math.min(open, close)
      ) {
        for (const k of Object.keys(values)) values[k] = null;
      }
      return { ...row, ...values };
    });
  return aggregateBars(clean, period);
}

export function groupsFor(rows, prefs, subIds) {
  const indicators = displayIndicators(rows),
    personal = new Map(prefs.personal.map((i) => [i.id, i]));
  function make(id, scope) {
    const custom = personal.get(id),
      kind = custom ? "custom" : id;
    const base = custom
      ? [["custom", custom.name, "#257b81"]]
      : Object.hasOwn(fields, id)
        ? fields[id]
        : [];
    const lines = base.map(([field, label, color, mark = "line"]) => {
      const key =
        scope + ":" + field + (custom && scope === "main" ? ":" + id : "");
      const style = prefs.styles[key] || {};
      let values, error;
      try {
        values = custom
          ? formulaSeries(custom.expr, rows)
          : field === "volume"
            ? rows.map((r) => r.volume)
            : indicators[field];
      } catch (e) {
        error = e.message;
        values = rows.map(() => null);
      }
      return {
        key,
        field,
        label,
        mark,
        baseColor: color,
        color: /^#[0-9a-f]{6}$/i.test(style.color) ? style.color : color,
        customColor: /^#[0-9a-f]{6}$/i.test(style.color),
        pattern: ["dotted", "dashed"].includes(style.pattern)
          ? style.pattern
          : "solid",
        width: clamp(Number(style.width) || 2, 1, 5),
        values,
        error,
      };
    });
    return { id, label: custom?.name || LABELS[id], kind, lines };
  }
  return [
    {
      id: "price",
      kind: "price",
      label: "价格（元）",
      lines: prefs.main.flatMap((id) => make(id, "main").lines),
    },
    ...subIds.map((id) => make(id, "pane:" + id)).filter((g) => g.lines.length),
  ];
}

export function baseCount(period, width, n) {
  const week = period === "week",
    extra = Math.max(0, width - 1100);
  return Math.min(
    n,
    week ? 65 : 155,
    (week ? 26 : 48) + Math.round(extra / (week ? 47 : 14)),
  );
}
export function visibleWindow(rows, period, width, saved) {
  const n = rows.length;
  if (!n) return { start: 0, count: 0 };
  if (!saved) {
    const count = baseCount(period, width, n);
    return { start: n - count, count };
  }
  let end = saved.follow
    ? n - 1
    : rows.findLastIndex((r) => r.source_dates[0] <= saved.end);
  end = clamp(end, 0, n - 1);
  const first = rows.findIndex((r) => r.date >= saved.start);
  const count = clamp(
    period === saved.period ? saved.count : end - Math.max(0, first) + 1,
    Math.min(5, n),
    n,
  );
  return { start: clamp(end - count + 1, 0, n - count), count };
}
export function rememberWindow(rows, period, start, count) {
  const n = rows.length;
  const size = clamp(Math.round(count), Math.min(5, n), n);
  const index = clamp(Math.round(start), 0, n - size);
  return {
    period,
    start: rows[index].source_dates[0],
    end: rows[index + size - 1].date,
    count: size,
    follow: index + size === n,
  };
}

export function defaultWeights(panes) {
  const n = panes.length - 1,
    primary = n ? Math.max(0.45, 0.7 - 0.05 * n) : 1;
  return panes.map((_, i) => (i ? (1 - primary) / n : primary));
}
export function fitHeights(weights, available) {
  const out = weights.map(() => 0);
  let open = out.map((_, i) => i);
  let left = Math.max(
    available,
    open.reduce((total, i) => total + plotMinimum(i), 0),
  );
  while (open.length) {
    const weight = open.reduce((total, i) => total + weights[i], 0);
    const constrained = open.filter(
      (i) => (left * weights[i]) / weight < plotMinimum(i) - 0.001,
    );
    if (!constrained.length) {
      for (const i of open) out[i] = (left * weights[i]) / weight;
      break;
    }
    for (const i of constrained) {
      out[i] = plotMinimum(i);
      left -= out[i];
    }
    open = open.filter((i) => !constrained.includes(i));
  }
  return out;
}
export function resizePair(sizes, index, delta) {
  const next = sizes.slice(),
    move = clamp(
      delta,
      plotMinimum(index) - next[index],
      next[index + 1] - plotMinimum(index + 1),
    );
  next[index] += move;
  next[index + 1] -= move;
  return next;
}
export function dateTicks(rows, width) {
  if (!rows.length) return [];
  const n = rows.length;
  if (n === 1) return [0];
  const max = Math.min(6, n - 2, Math.max(0, Math.floor((width - 150) / 112)));
  for (let count = max; count >= 0; count--) {
    const ids = Array.from({ length: count }, (_, j) =>
      Math.round(((n - 1) * (j + 1)) / (count + 1)),
    );
    const points = ids.map((i) => ((i + 0.5) * width) / n);
    if (
      points.every(
        (x, i) =>
          x >= 112 && x <= width - 138 && (!i || x - points[i - 1] >= 86),
      )
    )
      return [0, ...ids, n - 1];
  }
  return [0, n - 1];
}
export function parseImport(text, extension, pane) {
  const raw = text.replace(/^\uFEFF/, "").trim();
  if (!raw) throw Error("文件为空。");
  if (extension === "json") {
    const doc = JSON.parse(raw);
    if (
      doc?.version !== 1 ||
      !Array.isArray(doc.indicators) ||
      !doc.indicators.length
    )
      throw Error("JSON 需包含 version: 1 和非空 indicators 数组。");
    return doc.indicators;
  }
  if (extension !== "txt")
    throw Error("请选择 UTF-8 编码的 JSON 或 TXT 文件。");
  return raw
    .replace(/;\s*$/, "")
    .split(";")
    .map((part, i) => {
      const match = /^\s*([\p{L}_][\p{L}\p{N}_]*)\s*:\s*([^:;]+?)\s*$/u.exec(
        part,
      );
      if (!match || match[2].startsWith("="))
        throw Error("第 " + (i + 1) + " 条应写成 名称:表达式;。");
      return { name: match[1], pane, expr: match[2] };
    });
}
export function applyPersonal(
  prefs,
  subIds,
  entries,
  editing = null,
  makeId = () => crypto.randomUUID(),
) {
  const normalize = (s) => s.normalize("NFKC").trim().toLowerCase();
  const names = new Set(
    prefs.personal
      .filter((v) => v.id !== editing)
      .map((v) => normalize(v.name)),
  );
  const added = entries.map((r, i) => {
    const name = typeof r?.name === "string" ? r.name.trim() : "";
    const expr = typeof r?.expr === "string" ? r.expr.trim() : "";
    try {
      if (!name || !expr) throw Error("请填写名称和单行公式。");
      if (names.has(normalize(name)))
        throw Error("名称「" + name + "」已使用。");
      if (!["main", "sub"].includes(r.pane))
        throw Error("绘制位置须为 main 或 sub。");
      if (/[\r\n]/.test(expr)) throw Error("请为每项输入一条单行公式。");
      formulaSeries(expr, []);
    } catch (e) {
      throw Error("第 " + (i + 1) + " 项 · " + e.message);
    }
    names.add(normalize(name));
    return { id: editing || makeId(), name, expr, pane: r.pane };
  });
  const old = prefs.personal.find((v) => v.id === editing);
  if (editing && !old)
    throw Error("原指标已不存在。请先取消编辑，再按新名称保存。");
  const moved = old && old.pane !== added[0].pane;
  const updateGroup = (pane, ids) => [
    ...new Set([
      ...ids.filter((id) => !moved || id !== editing),
      ...added.filter((x) => x.pane === pane).map((x) => x.id),
    ]),
  ];
  const styles = { ...prefs.styles };
  if (moved) {
    const key = (p) =>
      p === "main" ? "main:custom:" + editing : "pane:" + editing + ":custom";
    if (styles[key(old.pane)]) {
      styles[key(added[0].pane)] = styles[key(old.pane)];
      delete styles[key(old.pane)];
    }
  }
  return {
    ...prefs,
    personal: old
      ? prefs.personal.map((x) => (x.id === editing ? added[0] : x))
      : prefs.personal.concat(added),
    styles,
    main: updateGroup("main", prefs.main),
    sub:
      added.some((x) => x.pane === "sub") || moved
        ? updateGroup("sub", subIds)
        : prefs.sub,
  };
}
