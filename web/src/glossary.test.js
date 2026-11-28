import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import {
  glossary,
  termsById,
  resolveTerm,
  resolveField,
  describeFields,
  pageTopics,
  statusTerms,
} from "./glossary.js";
import { statusLabels, evidenceLabels, pages } from "./contracts.js";
import {
  normalizationContracts,
  normalizationIssues,
} from "./normalization.js";

test("调参目标、风险与采用判断按路径解释且不套用自定义参数名", () => {
  for (const path of [
    "selection.metric",
    "protocol.selection.direction",
    "result.protocol.selection.tie_break",
    "folds[0].selection.foo.objective.metric",
    "folds[0].selection.foo.scores[0].objective_value",
  ])
    assert.equal(resolveField(path), "selection_goal", path);
  for (const path of [
    "risk_constraints.max_drawdown_lte",
    "protocol.risk_constraints.max_drawdown_lte",
    "folds[0].selection.foo.scores[0].risk_checks[0].actual",
  ])
    assert.equal(resolveField(path), "risk_constraints", path);
  for (const path of [
    "adoption_criteria.min_total_return",
    "daily_plan.adoption_criteria.min_incremental_total_return",
    "result.adoption_assessment.candidates[0].checks[0].threshold",
    "adoption_assessment.meets_criteria",
  ])
    assert.equal(resolveField(path), "adoption_criteria", path);
  assert.equal(resolveField("strategy.parameters.metric"), null);
  assert.equal(
    resolveField("strategy.parameters.risk_constraints.max_drawdown_lte"),
    null,
  );
  assert.equal(
    resolveField("strategy.parameters.adoption_criteria.min_total_return"),
    null,
  );
  assert.equal(
    resolveField("strategy.parameters.protocol.selection.metric"),
    null,
  );
  for (const path of [
    "strategy.parameters.adoption_assessment.meets_criteria",
    "strategy.parameters.foo.risk_constraints",
    "strategy.parameters.foo.adoption_criteria",
    "strategy.parameters.foo.selection",
    "strategy.parameters.foo.python_lifecycle",
  ])
    assert.equal(resolveField(path), null, path);
  assert.equal(resolveField("folds[0].selection.metric"), null);
  assert.equal(resolveField("metric"), null);
  assert.equal(resolveField("objective_value"), null);
});

test("任意深度自定义参数先于全部系统词条和路径特例保持未收录", () => {
  const allKeys = [...new Set(glossary.flatMap((term) => term.keys))];
  for (const prefix of [
    "parameters",
    "strategy.parameters.nested",
    "strategy.factors[0].parameters.rows[0].nested",
  ])
    for (const key of allKeys)
      assert.equal(resolveField(`${prefix}.${key}`), null, `${prefix}.${key}`);
  for (const path of [
    "metrics.observations",
    "fitted_state.training.observations",
    "factor_correlations.pairs[0].observations",
    "strategy.source",
    "detail_refs.manifest_id",
    "sources[0].sha256",
    "raw_scope_exclusions[0].code",
    "raw_scope_exclusions.rows[0].provenance",
    "vendor_limits[0].value.ts_code",
    "vendor_limits[0].provenance",
    "vendor_code_mappings[0].start_date",
    "identity_resolutions[0].kind",
    "orders[0].budget",
    "regimes[0].end_at",
    "protocol.selection.metric",
  ])
    assert.equal(
      resolveField(`strategy.parameters.rows[0].${path}`),
      null,
      path,
    );
  const value = {
    parameters: {
      nested: Object.fromEntries(allKeys.map((key) => [key, null])),
      rows: [{ metrics: { observations: 2 }, strategy: { source: "literal" } }],
    },
  };
  const before = JSON.stringify(value);
  assert.ok(
    describeFields(value, 2000).fields.every((field) => field.termId === null),
  );
  assert.equal(JSON.stringify(value), before);
});

test("JSON字面点号和方括号不伪造层级，也不与真实路径合并", () => {
  const value = {
    parameters: {
      "fake.protocol.selection.metric": 1,
      "x.metrics.observations": 2,
      "x.sources[0].sha256": 3,
      "[]": { cash: 4 },
    },
    "metrics.observations": 99,
    "": { metrics: { observations: 99 }, cash: 1 },
    cash: 2,
    metrics: { observations: 3 },
    rows: [
      { "metrics.observations": 99 },
      { metrics: { observations: 3 } },
      { parameters: { metrics: { observations: 4 } } },
    ],
  };
  const before = JSON.stringify(value);
  const { fields } = describeFields(value);
  const byPath = Object.fromEntries(
    fields.map((field) => [field.path, field.termId]),
  );
  assert.equal(byPath['parameters["x.metrics.observations"]'], null);
  assert.equal(byPath['parameters["x.sources[0].sha256"]'], null);
  assert.equal(byPath['parameters["[]"].cash'], null);
  assert.equal(byPath['["metrics.observations"]'], null);
  assert.equal(byPath['[""].metrics.observations'], null);
  assert.equal(byPath['[""].cash'], null);
  assert.equal(byPath.cash, "cash");
  assert.equal(byPath["metrics.observations"], "return_observations");
  assert.equal(byPath['rows[]["metrics.observations"]'], null);
  assert.equal(byPath["rows[].metrics.observations"], "return_observations");
  assert.equal(byPath["rows[].parameters.metrics.observations"], null);
  assert.equal(JSON.stringify(value), before);
});

test("只有明确记录入口的准确参数位置使用后端账户和标签字段白名单", () => {
  const parameters = {
    initial_cash: "1000000",
    commission_rate: "0.0003",
    minimum_commission: "5",
    slippage_bps: "10",
    max_participation: "0.01",
    start_date: "2024-01-02",
    end_date: "2024-01-31",
    decision_time: "21:30",
    corporate_action_policy: { rights_issue: "block", cash: 1 },
    cash: 1,
    nested: { known_at: "literal", initial_cash: 5 },
    "metrics.observations": 4,
    parameters: { initial_cash: 3 },
  };
  const custom = { run_kind: "backtest", kind: "backtest", parameters };
  const get = (value, context) =>
    Object.fromEntries(
      describeFields(value, 200, context).fields.map(({ path, termId }) => [
        path,
        termId,
      ]),
    );
  for (const field of describeFields(custom).fields.filter(({ path }) =>
    path.startsWith("parameters"),
  ))
    assert.equal(field.termId, null, field.path);
  for (const [context, value, prefix] of [
    [
      "run",
      {
        run_kind: "backtest",
        parameters,
        strategy: { parameters },
        unknown: { parameters },
      },
      "parameters",
    ],
    ["run", { run_kind: "macro_compare", parameters }, "parameters"],
    [
      "task",
      {
        kind: "backtest",
        payload: { parameters, strategy: { parameters } },
        parameters,
      },
      "payload.parameters",
    ],
  ]) {
    const before = JSON.stringify(value);
    const fields = get(value, context);
    for (const key of [
      "initial_cash",
      "commission_rate",
      "minimum_commission",
      "slippage_bps",
      "max_participation",
      "start_date",
      "end_date",
      "decision_time",
      "corporate_action_policy",
    ])
      assert.equal(
        fields[`${prefix}.${key}`],
        resolveField(key),
        `${context}: ${key}`,
      );
    assert.equal(
      fields[`${prefix}.corporate_action_policy.rights_issue`],
      "rights_issue",
    );
    for (const [path, termId] of Object.entries(fields))
      if (
        path.includes("parameters") &&
        ![
          ...Object.keys(parameters)
            .filter(
              (key) =>
                ![
                  "cash",
                  "nested",
                  "parameters",
                  "metrics.observations",
                ].includes(key),
            )
            .map((key) => `${prefix}.${key}`),
          `${prefix}.corporate_action_policy.rights_issue`,
        ].includes(path)
      )
        assert.equal(termId, null, path);
    assert.equal(JSON.stringify(value), before);
  }
  for (const [value, context] of [
    [{ kind: "backtest", parameters }, "run"],
    [{ run_kind: "rolling", parameters }, "run"],
    [{ run_kind: "backtest", parameters }, "task"],
    [{ kind: "python", parameters }, "task"],
    [{ run_kind: "backtest", parameters: [{ initial_cash: 3 }] }, "run"],
    [
      [
        { run_kind: "backtest", parameters },
        { kind: "python", parameters },
      ],
      "run",
    ],
  ])
    for (const field of describeFields(value, 200, context).fields.filter(
      ({ path }) => path.includes("parameters"),
    ))
      assert.equal(field.termId, null, `${context}: ${field.path}`);
  const labels = get(
    {
      run_kind: "labels",
      parameters: {
        as_of: "2024-01-31",
        anchor_start: "2024-01-02",
        anchor_end: "2024-01-03",
        horizons: [1, 3, 5],
        initial_cash: "100",
      },
    },
    "run",
  );
  for (const key of ["as_of", "anchor_start", "anchor_end", "horizons"])
    assert.equal(labels[`parameters.${key}`], resolveField(key));
  assert.equal(labels["parameters.initial_cash"], null);
  assert.equal(
    get(
      { run_kind: "backtest", parameters: { initial_cash: { cash: 3 } } },
      "run",
    )["parameters.initial_cash.cash"],
    null,
  );
});

test("任意ID映射不伪造字段，实际策略和预处理配置保留解释", () => {
  for (const path of [
    "strategy.weights.initial_cash",
    "strategy.weights.nested.cash",
    "strategy.target_weights.nested.known_at",
    "exposure_by_label.nested.lookback",
    "test_runs.nested.cash",
    "strategy.preprocessing.manifest_id",
    "strategy_by_label.manifest_id",
    "strategy.preprocessing.foo.cash",
    "strategy.preprocessing.foo.risk_constraints.max_drawdown_lte",
    "strategy.preprocessing.foo.standardize.cash",
  ])
    assert.equal(resolveField(path), null, path);
  assert.equal(
    resolveField("strategy.preprocessing.volatility.standardize"),
    "factor_preprocessing",
  );
  assert.equal(
    resolveField("strategy.preprocessing.parameters.standardize"),
    "factor_preprocessing",
  );
  assert.equal(
    resolveField("strategy_by_label.parameters.lookback"),
    "lookback",
  );
  assert.equal(resolveField("strategy_by_label.weights.lookback"), "lookback");
  assert.equal(
    resolveField("strategy_by_label.weights.parameters.nested.cash"),
    null,
  );
  for (const id of [
    "parameters",
    "weights",
    "preprocessing",
    "strategy_by_label",
  ]) {
    for (const key of ["metric", "direction", "tie_break"])
      assert.equal(
        resolveField(`folds[0].selection.${id}.objective.${key}`),
        "selection_goal",
      );
    assert.equal(
      resolveField(`folds[0].selection.${id}.scores[0].objective_value`),
      "selection_goal",
    );
    assert.equal(
      resolveField(`folds[0].selection.${id}.scores[0].eligible`),
      "risk_constraints",
    );
    assert.equal(
      resolveField(`folds[0].selection.${id}.parameters.nested.cash`),
      null,
    );
  }
});

test("each public input, table heading, metric and panel has a reviewed local explanation", () => {
  const source = ["main.jsx", "DataReview.jsx"]
    .map((name) => fs.readFileSync(new URL(name, import.meta.url), "utf8"))
    .join("\n");
  const labels = new Set();
  for (const re of [
    /<(?:Field|Metric)\s+label="([^"]+)"/g,
    /label:\s*"([^"]+)"/g,
    /<Panel\s+title="([^"]+)"/g,
  ]) {
    for (const match of source.matchAll(re)) labels.add(match[1]);
  }
  const metricBlock = source.slice(
    source.indexOf("const metricDefinitions"),
    source.indexOf("function Results"),
  );
  for (const match of metricBlock.matchAll(/\["[a-z_]+", "([^"]+)"/g))
    labels.add(match[1]);
  for (const label of [
    "起始资金（元）",
    "佣金比例",
    "最低佣金（元）",
    "单边滑点（基点）",
    "历史成交量参与上限",
    "输入 Token",
    "验证并更换 Token",
  ])
    labels.add(label);
  assert.ok(
    labels.size > 140,
    "coverage extraction must include the actual public surface",
  );
  assert.deepEqual(
    [...labels].filter((label) => !resolveTerm(label)),
    [],
  );
  const detailLabels = source.slice(
    source.indexOf("function DynamicTable"),
    source.indexOf("function PagedDetailTable"),
  );
  for (const match of detailLabels.matchAll(/\s([a-z_]+): "([^"]+)"/g))
    assert.ok(
      resolveTerm(match[2]) || resolveField(match[1]),
      `dynamic ${match[1]}: ${match[2]}`,
    );
});

test("every explicit component term ID exists, including AI previews and budgets", () => {
  for (const name of [
    "main.jsx",
    "AIControls.jsx",
    "Terminology.jsx",
    "DataReview.jsx",
  ]) {
    const source = fs.readFileSync(new URL(name, import.meta.url), "utf8");
    for (const match of source.matchAll(/termId="([a-z_]+)"/g))
      assert.ok(termsById[match[1]], `${name}: ${match[1]}`);
  }
  for (const [, , id] of normalizationContracts) assert.ok(termsById[id], id);
  for (const [code, [description, id]] of Object.entries(normalizationIssues)) {
    assert.match(description, /[\u4e00-\u9fff]/, code);
    assert.ok(termsById[id], `${code}: ${id}`);
  }
  const normalization = fs.readFileSync(
    new URL("../../lqw/normalization.py", import.meta.url),
    "utf8",
  );
  for (const match of normalization.matchAll(
    /issues\.add\([^,]+,\s*"([A-Z_]+)"/g,
  ))
    assert.ok(normalizationIssues[match[1]], match[1]);
});

test("all nine pages and every known status link to real terms", () => {
  assert.deepEqual(
    Object.keys(pageTopics),
    pages.map((page) => page[0]),
  );
  for (const ids of Object.values(pageTopics))
    for (const id of ids) assert.ok(termsById[id]);
  for (const status of [
    ...Object.keys(statusLabels),
    ...Object.keys(evidenceLabels),
  ])
    assert.ok(termsById[statusTerms[status]], status);
});

test("ambiguous money and research budgets cannot silently share one definition", () => {
  assert.equal(resolveField("result.orders[0].budget"), "frozen_budget");
  assert.equal(resolveField("protocol.budget"), "budget");
  assert.equal(resolveField("budget"), null);
  assert.equal(resolveField("source"), null);
  assert.equal(resolveField("result.strategy.source"), "python");
  assert.equal(resolveField("parameters"), null);
  assert.equal(resolveField("strategy.weights.initial_cash"), null);
  assert.equal(resolveField("strategy.preprocessing.volatility"), null);
  assert.equal(resolveField("strategy.factors[0].parameters.lookback"), null);
  assert.equal(
    resolveField("strategy.preprocessing.volatility.standardize"),
    "factor_preprocessing",
  );
  assert.equal(
    resolveField("result.descriptive.factor_correlations.pairs[0].pearson"),
    "factor_correlation",
  );
  assert.equal(
    resolveField(
      "result.descriptive.factor_correlations.pairs[0].observations",
    ),
    "factor_correlation",
  );
  assert.equal(resolveField("pearson"), null);
  assert.equal(
    resolveField(
      "result.descriptive.pairwise_comparisons[0].return_pearson_correlation",
    ),
    "correlation",
  );
  assert.equal(resolveField("made_up_profit_probability"), null);
  assert.equal(resolveTerm("任务已经通过全部验收"), null);
});

test("同名 observations 按训练证券日、因子证券日和日收益路径解释，未知结构不猜测", () => {
  const value = {
    fitted_strategy: { fitted_state: { training: { observations: 2322 } } },
    statistics: { observations: 521 },
    descriptive: {
      observations: 521,
      series_summary: [{ observations: 521 }],
      pairwise_comparisons: [{ observations: 521 }],
      ablation_comparisons: [{ observations: 521 }],
      factor_correlations: { pairs: [{ observations: 1042 }] },
    },
    continuous_accounts: { summary: [{ observations: 521 }] },
    metrics: { observations: 521 },
    ai_result: { observations: [{ text: "原始说明" }] },
  };
  const before = JSON.stringify(value);
  const { fields } = describeFields(value);
  for (const field of fields.filter(({ path }) =>
    path.endsWith("observations"),
  )) {
    const expected = field.path.includes("fitted_state")
      ? "training_observations"
      : field.path.includes("factor_correlations")
        ? "factor_correlation"
        : field.path.startsWith("ai_result")
          ? null
          : "return_observations";
    assert.equal(field.termId, expected, field.path);
  }
  for (const path of [
    "observations",
    "sample_size",
    "unknown.observations",
    "training.observations",
    "factor_correlations.unknown.observations",
  ])
    assert.equal(resolveField(path), null, path);
  assert.match(termsById.training_observations.detail, /缺失的证券日仍包含/);
  assert.match(termsById.return_observations.detail, /不乘证券数量/);
  assert.equal(JSON.stringify(value), before);
});

test("供应商原返回码与历史当日交易码分开解释，映射日期及来源只按确切路径绑定", () => {
  const mapping = {
    provider: "tushare",
    api: "daily",
    code: "920001.BJ",
    security_id: "stable-bse-1",
    start_date: "2024-01-02",
    end_date: "2024-01-31",
    collection_ids: ["collection-a"],
    source_refs: ["source-a"],
  };
  const value = {
    vendor_code_mappings: [mapping],
    bars: [
      { trading_code: "830001.BJ", row_provenance: '{"raw_code":"920001.BJ"}' },
    ],
  };
  const before = JSON.stringify(value);
  const expected = {
    provider: "vendor_code_mapping",
    api: "vendor_code_mapping",
    code: "vendor_return_code",
    security_id: "identity",
    start_date: "vendor_mapping_dates",
    end_date: "vendor_mapping_dates",
    collection_ids: "vendor_mapping_sources",
    source_refs: "vendor_mapping_sources",
  };
  for (const [key, id] of Object.entries(expected))
    assert.equal(resolveField(`pack.vendor_code_mappings[0].${key}`), id, key);
  assert.equal(resolveField("code"), "failure");
  assert.equal(resolveField("issue.code"), "failure");
  assert.equal(resolveField("unknown.api"), null);
  assert.equal(resolveField("bars[0].trading_code"), "trading_code");
  assert.equal(
    resolveField("identity_resolutions[0].start_date"),
    "vendor_mapping_dates",
  );
  assert.equal(resolveField("identity_resolutions[0].kind"), "row_provenance");
  for (const key of [
    "raw_code",
    "raw_row_sha256",
    "mapping_sha256",
    "row_provenance",
    "identical_row_sources",
    "market_inputs",
    "identity_resolutions",
  ])
    assert.ok(resolveField(`result.${key}`), key);
  const { fields } = describeFields(value);
  assert.equal(
    fields.find((field) => field.path === "bars[].row_provenance").termId,
    "row_provenance",
  );
  assert.equal(JSON.stringify(value), before);
  assert.match(termsById.vendor_return_code.detail, /不能据此认定/);
  assert.match(termsById.trading_code.detail, /不能直接用供应商新代码补上/);
});

test("范围外记录与无涨跌幅限制报告有明确解释，通用count和conflict不自动套用", () => {
  for (const key of [
    "provider",
    "api",
    "instrument_type",
    "start_date",
    "end_date",
    "collection_ids",
    "source_refs",
  ])
    assert.equal(
      resolveField(`pack.raw_scope_exclusions[0].${key}`),
      "raw_scope_exclusion",
      key,
    );
  assert.equal(
    resolveField("pack.raw_scope_exclusions[0].code"),
    "vendor_return_code",
  );
  for (const path of [
    "report.raw_scope_exclusions.count",
    "report.raw_scope_exclusions.rows",
    "report.raw_scope_exclusions.rows[0].instrument_type",
    "report.raw_scope_exclusions.rows[0].exclusion_facts[0].source_refs",
  ])
    assert.equal(resolveField(path), "raw_scope_exclusion", path);
  for (const key of [
    "basis",
    "conflict",
    "source_refs",
    "adopted_status",
    "vendor_limits_overridden",
    "vendor_limits",
    "exemption_sha256",
  ])
    assert.equal(
      resolveField(`report.price_limit_decisions.rows[0].${key}`),
      "price_limit_decision",
      key,
    );
  assert.equal(
    resolveField(
      "report.price_limit_decisions.rows[0].vendor_limits[0].provenance",
    ),
    "row_provenance",
  );
  assert.equal(
    resolveField(
      "report.price_limit_decisions.rows[0].vendor_limits[0].value.ts_code",
    ),
    "vendor_return_code",
  );
  for (const path of [
    "count",
    "conflict",
    "basis",
    "unknown.count",
    "unknown.conflict",
  ])
    assert.equal(resolveField(path), null, path);
  assert.match(termsById.raw_scope_exclusion.detail, /原始下载记录不删除/);
  assert.match(termsById.price_limit_decision.detail, /不能用豁免掩盖来源冲突/);
});

test("field explanations preserve empty values and unknown data without mutation", () => {
  const value = {
    metrics: { sharpe: null, total_return: 0 },
    protocol: { budget: { max_candidates: 2 } },
    secret_future_field: "literal",
    rows: [
      { total_return: "0.10" },
      { total_return: "0.20", unforeseen: false },
    ],
  };
  const before = JSON.stringify(value);
  const { fields } = describeFields(value);
  assert.equal(JSON.stringify(value), before);
  assert.equal(
    fields.find((field) => field.path === "metrics.sharpe").termId,
    "sharpe",
  );
  assert.equal(
    fields.find((field) => field.path === "secret_future_field").termId,
    null,
  );
  assert.equal(
    fields.find((field) => field.path === "rows[].unforeseen").termId,
    null,
  );
  assert.equal(
    fields.filter((field) => field.path === "rows[].total_return").length,
    1,
  );
});

test("large or deeply nested records have a bounded field view", () => {
  const record = Object.fromEntries(
    Array.from({ length: 500 }, (_, i) => [`unknown_${i}`, i]),
  );
  const result = describeFields(record);
  assert.equal(result.fields.length, 200);
  assert.equal(result.truncated, true);
  assert.ok(result.fields.every((field) => field.termId === null));
});

test("critical definitions state the actual calculation and its misleading counterexample", () => {
  assert.match(termsById.excess_return.detail, /净值÷基准累计净值−1/);
  assert.match(termsById.p_value.detail, /不是策略盈利概率/);
  assert.match(termsById.task_completed.detail, /统计阻断/);
  assert.match(termsById.equity.detail, /不表示已清仓/);
  assert.match(termsById.turnover.detail, /没有年化/);
  assert.match(termsById.oos.detail, /不能称为连续可交易资金曲线/);
  assert.match(termsById.label_maturity.caution, /不等于零收益/);
  assert.match(termsById.participation.detail, /不会读取 T\+1 全天成交量/);
  assert.match(termsById.factor_condition.detail, /未知取反仍为未知/);
  assert.match(termsById.factor_preprocessing.detail, /总体标准差/);
  assert.match(termsById.training.detail, /调参和测试只应用冻结参数/);
  assert.match(termsById.fitted_model.detail, /不得改变训练输入与模型参数/);
  assert.match(termsById.equity.summary, /待到资产/);
  assert.match(termsById.corporate_allocation.detail, /登记旧股/);
  assert.match(termsById.rights_issue.detail, /不借用待成交卖单的未来回款/);
});

test("every definition cites existing implementation or contract files", () => {
  for (const term of glossary) {
    assert.ok(
      term.title && term.summary && term.detail && term.source && term.caution,
      term.id,
    );
    for (const path of term.source.split(" · "))
      assert.ok(
        fs.existsSync(new URL(`../../${path}`, import.meta.url)),
        `${term.id}: ${path}`,
      );
  }
});

test("the glossary interaction module contains no network or browser storage operation", () => {
  for (const name of ["glossary.js", "Terminology.jsx"]) {
    const source = fs.readFileSync(new URL(name, import.meta.url), "utf8");
    assert.doesNotMatch(
      source,
      /\bfetch\s*\(|\bapi\s*\(|localStorage|sessionStorage|XMLHttpRequest/,
    );
  }
});
