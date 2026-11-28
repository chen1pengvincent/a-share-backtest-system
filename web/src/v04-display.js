// Display-only calculations. They do not feed strategy, account or order logic.
export const array = (value) => (Array.isArray(value) ? value : []);
export const finite = (value) =>
  value === null ||
  value === undefined ||
  value === "" ||
  !Number.isFinite(Number(value))
    ? null
    : Number(value);
export function accountSeries(result) {
  const initial = finite(result.metrics?.initial_cash);
  let peak = initial && initial > 0 ? initial : null;
  let peakKnown = true;
  return array(result.equity_curve).map((row) => {
    const equity = finite(row.equity),
      holdings = finite(row.holdings_value);
    if (equity === null) peakKnown = false;
    if (equity !== null) peak = peak === null ? equity : Math.max(peak, equity);
    return {
      ...row,
      normalized_equity:
        equity !== null && initial > 0 ? equity / initial : null,
      drawdown_display:
        peakKnown && equity !== null && peak > 0
          ? (equity / peak - 1) * 100
          : null,
      exposure_display:
        equity !== null && equity > 0 && holdings !== null
          ? (holdings / equity) * 100
          : null,
    };
  });
}
export function factorDistributions(input) {
  const dates = new Map();
  for (const row of array(input)) {
    if (!dates.has(row.date)) dates.set(row.date, []);
    dates.get(row.date).push(row);
  }
  return [...dates]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([date, rows]) => {
      const known = rows
        .filter((r) => r.factor_status === "known")
        .map((r) => finite(r.factor_value))
        .filter((v) => v !== null)
        .sort((a, b) => a - b);
      const n = known.length;
      return {
        date,
        requested: rows.length,
        known: n,
        mature: rows.filter((r) => r.label_status === "mature").length,
        minimum: n ? known[0] : null,
        median: n
          ? (known[Math.floor((n - 1) / 2)] + known[Math.floor(n / 2)]) / 2
          : null,
        maximum: n ? known[n - 1] : null,
      };
    });
}
export function securitiesIn(result) {
  const ids = new Set(array(result.security_ids));
  for (const row of [...array(result.rows), ...array(result.fills)])
    if (row.security_id) ids.add(row.security_id);
  for (const day of array(result.daily))
    for (const key of [
      "base_hits",
      "candidates",
      "candidate_trace",
      "exit_checks",
      "universe_results",
    ])
      for (const row of array(day.evaluation?.[key]))
        if (row.security_id) ids.add(row.security_id);
  return [...ids].sort();
}
export function candidateDifferences(baseline, variant) {
  if (baseline.daily_details_external || variant.daily_details_external)
    return [{ date: null, security_id: null, change: "完整候选按日保存，请在完整明细中选择候选差异、日期和变体。" }];
  const byDate = (result) =>
    new Map(
      array(result.daily)
        .filter((r) => r.evaluation)
        .map((day) => [
          day.date,
          new Set(array(day.evaluation.candidates).map((r) => r.security_id)),
        ]),
    );
  const left = byDate(baseline),
    right = byDate(variant),
    output = [];
  for (const date of [...new Set([...left.keys(), ...right.keys()])].sort()) {
    if (!left.has(date) || !right.has(date)) {
      output.push({
        date,
        security_id: null,
        change: "一侧未保存当日候选，不能推断差异",
      });
      continue;
    }
    for (const sid of [...left.get(date)].filter(
      (id) => !right.get(date).has(id),
    ))
      output.push({ date, security_id: sid, change: "仅基线候选" });
    for (const sid of [...right.get(date)].filter(
      (id) => !left.get(date).has(id),
    ))
      output.push({ date, security_id: sid, change: "仅变体候选" });
  }
  return output;
}
function sma(values, window) {
  return values.map((_, index) => {
    const part = values.slice(index - window + 1, index + 1);
    return index + 1 >= window &&
      part.length === window &&
      part.every((v) => v !== null)
      ? part.reduce((a, b) => a + b, 0) / window
      : null;
  });
}
function ema(values, window) {
  let previous = null;
  const alpha = 2 / (window + 1);
  return values.map((v) => {
    previous =
      v === null
        ? null
        : previous === null
          ? v
          : alpha * v + (1 - alpha) * previous;
    return previous;
  });
}
export function displayIndicators(rows) {
  const closes = array(rows).map((r) => finite(r.close));
  const averages = Object.fromEntries(
    [3, 5, 6, 10, 12, 20, 24, 60].map((n) => [n, sma(closes, n)]),
  );
  const bbi = closes.map((_, i) =>
    [3, 6, 12, 24].every((n) => averages[n][i] !== null)
      ? [3, 6, 12, 24].reduce((sum, n) => sum + averages[n][i], 0) / 4
      : null,
  );
  const deviation = closes.map((_, i) =>
    averages[20][i] === null
      ? null
      : Math.sqrt(
          closes
            .slice(i - 19, i + 1)
            .reduce((sum, v) => sum + (v - averages[20][i]) ** 2, 0) / 20,
        ),
  );
  const fast = ema(closes, 12),
    slow = ema(closes, 26),
    dif = closes.map((v, i) => (v === null ? null : fast[i] - slow[i])),
    dea = ema(dif, 9);
  let k = 50,
    d = 50,
    averageGain = null,
    averageLoss = null;
  const rsi = [],
    K = [],
    D = [],
    J = [];
  for (let i = 0; i < closes.length; i++) {
    const prior = closes.slice(i - 14, i + 1);
    if (i < 14 || prior.length !== 15 || prior.some((v) => v === null)) {
      rsi.push(null);
      averageGain = averageLoss = null;
    } else {
      const change = closes[i] - closes[i - 1];
      if (averageGain === null) {
        const changes = prior.slice(1).map((v, n) => v - prior[n]);
        averageGain = changes.reduce((s, v) => s + Math.max(0, v), 0) / 14;
        averageLoss = changes.reduce((s, v) => s + Math.max(0, -v), 0) / 14;
      } else {
        averageGain = (averageGain * 13 + Math.max(0, change)) / 14;
        averageLoss = (averageLoss * 13 + Math.max(0, -change)) / 14;
      }
      rsi.push(
        averageGain === 0 && averageLoss === 0
          ? null
          : averageLoss === 0
            ? 100
            : 100 - 100 / (1 + averageGain / averageLoss),
      );
    }
    const window = rows.slice(i - 8, i + 1),
      highs = window.map((r) => finite(r.high)),
      lows = window.map((r) => finite(r.low));
    if (
      i < 8 ||
      highs.some((v) => v === null) ||
      lows.some((v) => v === null) ||
      closes[i] === null
    ) {
      K.push(null);
      D.push(null);
      J.push(null);
      k = d = 50;
    } else {
      const hi = Math.max(...highs),
        lo = Math.min(...lows);
      if (hi === lo) {
        K.push(null);
        D.push(null);
        J.push(null);
        k = d = 50;
      } else {
        const rsv = (100 * (closes[i] - lo)) / (hi - lo);
        k = (2 * k) / 3 + rsv / 3;
        d = (2 * d) / 3 + k / 3;
        K.push(k);
        D.push(d);
        J.push(3 * k - 2 * d);
      }
    }
  }
  return {
    ma5: averages[5],
    ma10: averages[10],
    ma20: averages[20],
    ma60: averages[60],
    bbi,
    boll_mid: averages[20],
    boll_upper: deviation.map((v, i) =>
      v === null ? null : averages[20][i] + 2 * v,
    ),
    boll_lower: deviation.map((v, i) =>
      v === null ? null : averages[20][i] - 2 * v,
    ),
    dif,
    dea,
    macd: dif.map((v, i) => (v === null ? null : 2 * (v - dea[i]))),
    rsi,
    K,
    D,
    J,
  };
}

export function aggregateBars(rows, interval = "day") {
  if (interval === "day")
    return array(rows).map((r) => ({ ...r, source_dates: [r.date] }));
  const key = (day) => {
    if (interval === "month") return day.slice(0, 7);
    const d = new Date(`${day}T00:00:00Z`),
      weekday = d.getUTCDay() || 7;
    d.setUTCDate(d.getUTCDate() - weekday + 1);
    return d.toISOString().slice(0, 10);
  };
  const groups = new Map();
  for (const row of array(rows)) {
    const name = key(row.date);
    if (!groups.has(name)) groups.set(name, []);
    groups.get(name).push(row);
  }
  return [...groups].map(([period, group], index) => {
    const known = group.every((r) =>
      [r.open, r.high, r.low, r.close].every((v) => finite(v) !== null),
    );
    const sum = (field) =>
      group.every((r) => finite(r[field]) !== null)
        ? group.reduce((s, r) => s + finite(r[field]), 0)
        : null;
    return {
      date: group.at(-1).date,
      period,
      source_dates: group.map((r) => r.date),
      open: known ? finite(group[0].open) : null,
      close: known ? finite(group.at(-1).close) : null,
      high: known ? Math.max(...group.map((r) => finite(r.high))) : null,
      low: known ? Math.min(...group.map((r) => finite(r.low))) : null,
      volume: sum("volume"),
      amount: sum("amount"),
      status: known ? "known" : "missing_source_bar",
      period_status:
        index === 0 || index === groups.size - 1
          ? "boundary_not_verified_complete"
          : "complete_within_saved_calendar",
    };
  });
}

// Small arithmetic grammar, never JavaScript eval. Every operation propagates gaps.
export function formulaSeries(source, rows) {
  if (typeof source !== "string" || source.length > 1000)
    throw new Error("公式最长1000字符。");
  const tokens =
    source.toUpperCase().match(/(?:\d+(?:\.\d+)?|[A-Z_]+|[()+\-*/,])/g) || [];
  if (
    tokens.join("") !== source.toUpperCase().replace(/\s/g, "") ||
    tokens.length > 256
  )
    throw new Error("公式含不支持的字符或超过256项。");
  let pos = 0,
    depth = 0;
  const constant = (number) => {
    if (!Number.isFinite(number)) throw new Error("常数超出可显示数值范围。");
    return { values: rows.map(() => number), number };
  };
  const op = (left, right, fn) => ({
    values: left.values.map((v, i) =>
      v === null || right.values[i] === null
        ? null
        : finite(fn(v, right.values[i])),
    ),
  });
  const atom = () => {
    if (++depth > 32) throw new Error("公式嵌套不能超过32层。");
    const token = tokens[pos++];
    let value;
    if (token === "+" || token === "-") {
      const inner = atom();
      value = token === "+" ? inner : op(constant(0), inner, (a, b) => a - b);
    } else if (token === "(") {
      value = expression();
      if (tokens[pos++] !== ")") throw new Error("公式括号未配对。");
    } else if (token && /^\d/.test(token)) value = constant(Number(token));
    else if (
      ["OPEN", "HIGH", "LOW", "CLOSE", "VOLUME", "AMOUNT"].includes(token)
    )
      value = { values: rows.map((r) => finite(r[token.toLowerCase()])) };
    else if (["MA", "EMA", "REF", "ABS"].includes(token)) {
      if (tokens[pos++] !== "(") throw new Error("函数需要括号。");
      const input = expression();
      if (token === "ABS")
        value = {
          values: input.values.map((v) => (v === null ? null : Math.abs(v))),
        };
      else {
        if (tokens[pos++] !== ",")
          throw new Error("MA、EMA、REF需要整数窗口参数。");
        const window = tokens[pos++];
        if (
          !/^\d+$/.test(window || "") ||
          Number(window) < 1 ||
          Number(window) > 2500
        )
          throw new Error("窗口须为1至2500的整数；不支持未来引用。");
        const n = Number(window);
        value = {
          values:
            token === "MA"
              ? sma(input.values, n)
              : token === "EMA"
                ? ema(input.values, n)
                : input.values.map((_, i) =>
                    i < n ? null : input.values[i - n],
                  ),
        };
      }
      if (tokens[pos++] !== ")") throw new Error("函数括号未配对。");
    } else
      throw new Error("支持开高低收、成交量额、MA、EMA、REF、ABS和四则运算。");
    depth--;
    return value;
  };
  const product = () => {
    let v = atom();
    while (["*", "/"].includes(tokens[pos])) {
      const operator = tokens[pos++],
        right = atom();
      v = op(
        v,
        right,
        operator === "*" ? (a, b) => a * b : (a, b) => (b === 0 ? null : a / b),
      );
    }
    return v;
  };
  const expression = () => {
    let v = product();
    while (["+", "-"].includes(tokens[pos])) {
      const operator = tokens[pos++],
        right = product();
      v = op(v, right, operator === "+" ? (a, b) => a + b : (a, b) => a - b);
    }
    return v;
  };
  const output = expression();
  if (pos !== tokens.length) throw new Error("公式包含未解析部分。");
  return output.values;
}
